from datetime import date
from pathlib import Path

import pytest

from docorg.checklists import (
    BUILTIN_TEMPLATES,
    build_checklist,
    merged_templates,
    person_matches,
    resolve_items,
)
from docorg.database import (
    get_checklist_assignments,
    get_connection,
    init_db,
    insert_document,
    list_documents_for_checklists,
    list_person_names,
    set_checklist_assignment,
    update_document_fields,
)

TODAY = date(2026, 12, 20)


@pytest.fixture
def db(tmp_path: Path):
    path = str(tmp_path / "t.db")
    init_db(path)
    with get_connection(path) as conn:
        yield conn


def add(conn, filename, person="Amit Kumar", doc_type=None, expiry=None, archived=False):
    doc_id = insert_document(
        conn, filename=filename, filepath=f"documents/{filename}", extracted_text="x",
        detected_date="2026-01-01", category=None, filing_status="filed", primary_person=person,
    )
    update_document_fields(
        conn, doc_id, document_type=doc_type, expiry_date=expiry,
        archived_at="2026-12-01T00:00:00" if archived else None,
        archived_reason="expired" if archived else None,
    )
    return doc_id


def status_by_id(checklist):
    return {i["id"]: i for i in checklist["items"]}


def run(conn, keys, person="Amit Kumar"):
    return build_checklist(person, keys, list_documents_for_checklists(conn), merged_templates(), TODAY)


# --- templates / inheritance -------------------------------------------------

def test_child_inherits_parent_items_without_duplicates():
    ids = [i["id"] for i in resolve_items(["canada_work_permit"], BUILTIN_TEMPLATES)]
    # person -> (canada_resident, worker) -> canada_work_permit; "person" reached twice
    assert ids.count("passport") == 1
    assert {"passport", "government_id", "sin_confirmation", "pay_stub", "work_permit"} <= set(ids)
    assert ids.index("passport") < ids.index("work_permit")  # parents first


def test_child_overrides_parent_item_with_same_id():
    templates = {
        "base": {"label": "b", "extends": [], "items": [{"id": "x", "label": "Base X", "expires": False}]},
        "kid": {"label": "k", "extends": ["base"], "items": [{"id": "x", "label": "Kid X", "expires": True}]},
    }
    (item,) = resolve_items(["kid"], templates)
    assert item["label"] == "Kid X" and item["template"] == "kid"


def test_cycles_and_unknown_keys_are_ignored():
    templates = {
        "a": {"label": "a", "extends": ["b"], "items": [{"id": "1", "label": "1"}]},
        "b": {"label": "b", "extends": ["a", "nope"], "items": [{"id": "2", "label": "2"}]},
    }
    assert {i["id"] for i in resolve_items(["a", "ghost"], templates)} == {"1", "2"}


def test_config_templates_extend_and_override_builtins():
    cfg = {"checklists": {"templates": {
        "my_job": {"label": "My job", "extends": ["worker"],
                   "items": [{"id": "badge", "label": "Badge", "keywords": ["badge"]}]},
    }}}
    templates = merged_templates(cfg)
    ids = {i["id"] for i in resolve_items(["my_job"], templates)}
    assert {"badge", "pay_stub", "passport"} <= ids
    assert "person" in templates  # built-ins still present


# --- people --------------------------------------------------------------------

def test_person_matching_tolerates_middle_names_and_punctuation():
    assert person_matches("Amit Rajesh Kumar", "Amit Kumar")
    assert person_matches("KUMAR, AMIT", "Amit Kumar")
    assert not person_matches("Charu Kumar", "Amit Kumar")
    assert not person_matches(None, "Amit Kumar")


# --- statuses ------------------------------------------------------------------

def test_missing_valid_expiring_expired_and_undated(db):
    add(db, "passport.pdf", doc_type="passport", expiry="2030-01-01")           # valid
    add(db, "licence.pdf", doc_type="driver licence", expiry="2028-01-10")      # > 60 days -> valid
    add(db, "permit.pdf", doc_type="work permit", expiry="2026-06-01", archived=True)  # expired + archived
    add(db, "t4-2025.pdf")                                                      # keyword match, no expiry needed
    c = run(db, ["canada_work_permit"])
    s = status_by_id(c)
    assert s["passport"]["status"] == "valid"
    assert s["government_id"]["status"] == "valid"
    assert s["work_permit"]["status"] == "expired"
    assert s["work_permit"]["days_left"] < 0
    assert s["work_permit"]["document"]["archived"] is True    # archived docs still count
    assert s["tax_slip"]["status"] == "valid"
    assert s["pay_stub"]["status"] == "missing"
    assert c["summary"]["expired"] == 1 and c["summary"]["missing"] >= 1


def test_expiring_soon_uses_item_warn_window(db):
    add(db, "p.pdf", doc_type="passport", expiry="2027-05-01")   # 132 days, warn 180
    add(db, "dl.pdf", doc_type="driver licence", expiry="2027-01-30")  # 41 days, warn 60
    s = status_by_id(run(db, ["person"]))
    assert s["passport"]["status"] == "expiring" and s["passport"]["days_left"] == 132
    assert s["government_id"]["status"] == "expiring"


def test_expiring_boundary_and_expired_yesterday(db):
    add(db, "p.pdf", doc_type="passport", expiry="2026-12-19")
    assert status_by_id(run(db, ["person"]))["passport"]["status"] == "expired"
    other = "Dana Lee"
    add(db, "p2.pdf", person=other, doc_type="passport", expiry="2026-12-20")  # today: 0 days left
    assert status_by_id(run(db, ["person"], other))["passport"]["status"] == "expiring"


def test_expiring_item_without_dates_needs_review(db):
    add(db, "passport-scan.pdf", doc_type="passport")
    assert status_by_id(run(db, ["person"]))["passport"]["status"] == "undated"


def test_renewal_supersedes_old_document(db):
    add(db, "old-passport.pdf", doc_type="passport", expiry="2020-01-01", archived=True)
    add(db, "new-passport.pdf", doc_type="passport", expiry="2032-01-01")
    item = status_by_id(run(db, ["person"]))["passport"]
    assert item["status"] == "valid" and item["document"]["filename"] == "new-passport.pdf"
    assert item["matches"] == 2


def test_three_passports_are_all_listed_newest_first(db):
    add(db, "passport-2010.pdf", doc_type="passport", expiry="2020-01-01", archived=True)
    add(db, "passport-2015.pdf", doc_type="passport", expiry="2025-01-01", archived=True)
    add(db, "passport-2025.pdf", doc_type="passport", expiry="2035-01-01")
    item = status_by_id(run(db, ["person"]))["passport"]
    assert [d["filename"] for d in item["documents"]] == [
        "passport-2025.pdf", "passport-2015.pdf", "passport-2010.pdf"]
    assert [d["archived"] for d in item["documents"]] == [False, True, True]
    assert item["document"]["filename"] == "passport-2025.pdf"


def test_documents_of_other_people_do_not_count(db):
    add(db, "passport.pdf", person="Charu Kumar", doc_type="passport", expiry="2030-01-01")
    assert status_by_id(run(db, ["person"]))["passport"]["status"] == "missing"


def test_short_keywords_respect_word_boundaries(db):
    add(db, "format4.pdf")
    add(db, "release-notes.pdf")
    s = status_by_id(run(db, ["canada_work_permit"]))
    assert s["tax_slip"]["status"] == "missing"          # "t4" must not match "format4"
    assert s["proof_of_address"]["status"] == "missing"  # "lease" must not match "release"


def test_filename_keyword_matches_without_document_type(db):
    add(db, "driverslicense.pdf", expiry="2028-01-01")
    assert status_by_id(run(db, ["person"]))["government_id"]["status"] == "valid"

@pytest.mark.parametrize("filename, doc_type", [
    ("scan001.pdf", "Birth Certificate"),
    ("scan002.pdf", "certificate of live birth"),
    ("Rayan_birth-certificate.pdf", None),
])
def test_birth_certificate_is_on_file_without_expiry(db, filename, doc_type):
    add(db, filename, doc_type=doc_type)
    assert status_by_id(run(db, ["person"]))["birth_certificate"]["status"] == "valid"

@pytest.mark.parametrize("template, item_id, filename, doc_type", [
    ("us_resident", "ssn", "scan1.pdf", "ssn card"),
    ("us_resident", "ssn", "Amit SSN.pdf", None),
    ("india_resident", "aadhaar", "scan2.pdf", "Aadhaar Card"),
    ("india_resident", "aadhaar", "e-aadhar.pdf", None),
    ("canada_resident", "sin_confirmation", "scan3.pdf", "sin card"),
])
def test_national_numbers_match_by_type_or_filename(db, template, item_id, filename, doc_type):
    add(db, filename, doc_type=doc_type)
    assert status_by_id(run(db, [template]))[item_id]["status"] == "valid"


def test_country_templates_combine_without_duplicating_person_items():
    ids = [i["id"] for i in resolve_items(
        ["canada_resident", "us_resident", "india_resident"], BUILTIN_TEMPLATES)]
    assert ids.count("passport") == 1
    assert {"sin_confirmation", "ssn", "aadhaar"} <= set(ids)


# --- storage ---------------------------------------------------------------------

def test_migration_adds_document_type_and_assignments_to_old_db(tmp_path: Path):
    path = str(tmp_path / "old.db")
    init_db(path)
    with get_connection(path) as conn:
        conn.execute("ALTER TABLE documents DROP COLUMN document_type")
        conn.execute("DROP TABLE checklist_assignments")
        conn.commit()
    init_db(path)  # what the NAS container does on startup with its existing DB
    with get_connection(path) as conn:
        cols = {r[1] for r in conn.execute("PRAGMA table_info(documents)")}
        assert "document_type" in cols
        set_checklist_assignment(conn, "Amit Kumar", ["person"])
        assert get_checklist_assignments(conn) == {"Amit Kumar": ["person"]}



def test_assignments_roundtrip_update_and_remove(db):
    set_checklist_assignment(db, "Amit Kumar", ["worker"])
    set_checklist_assignment(db, "Amit Kumar", ["canada_work_permit", "worker"])
    assert get_checklist_assignments(db) == {"Amit Kumar": ["canada_work_permit", "worker"]}
    set_checklist_assignment(db, "Amit Kumar", [])
    assert get_checklist_assignments(db) == {}


def test_person_names_distinct_and_trimmed(db):
    add(db, "a.pdf", person="Amit Kumar")
    add(db, "b.pdf", person=" Amit Kumar ")
    add(db, "c.pdf", person="Charu Kumar")
    add(db, "d.pdf", person="")
    assert list_person_names(db) == ["Amit Kumar", "Charu Kumar"]
