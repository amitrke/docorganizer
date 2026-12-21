import pytest

from docorg.database import (
    get_checklist_assignments, get_connection, init_db, insert_document,
    set_checklist_assignment, update_document_fields,
)
from docorg.people import (
    canonical_person, merge_people, people_overview, suggest_groups, undo_merge,
)

NAMES = {
    "Amit Kumar": 5, "AMIT KUMAR": 2, "KUMAR AMIT": 1, "Kumar Amit": 1,
    "Charu Kush": 4, "CHARU KUSH": 1, "CHARUKUSH": 1, "Charu": 2,
    "Rayansh Kumar": 3, "RAYANSH KUMAR": 1, "Rayansh": 1, "Ravansh Kumar": 1,
    "Amit Kumar, Charu Kush": 1, "student": 1, "V CANKUMAR": 1,
}


def _groups(names=NAMES):
    return suggest_groups([{"name": n, "count": c} for n, c in names.items()])


def _group_of(groups, name):
    return next((sorted(v["name"] for v in g["variants"]) for g in groups
                 if any(v["name"] == name for v in g["variants"])), None)


def test_amit_variants_group_together_by_case_and_order():
    assert _group_of(_groups(), "Amit Kumar") == sorted(["Amit Kumar", "AMIT KUMAR", "KUMAR AMIT", "Kumar Amit"])


def test_charu_variants_include_missing_space_and_first_name_only():
    assert _group_of(_groups(), "Charu Kush") == sorted(["Charu Kush", "CHARU KUSH", "CHARUKUSH", "Charu"])


def test_typo_and_first_name_join_rayansh():
    assert _group_of(_groups(), "Rayansh Kumar") == sorted(
        ["Rayansh Kumar", "RAYANSH KUMAR", "Rayansh", "Ravansh Kumar"])


def test_people_are_not_mixed_and_junk_and_multi_are_left_out():
    groups = _groups()
    assert len(groups) == 3
    for junk in ("student", "V CANKUMAR", "Amit Kumar, Charu Kush"):
        assert _group_of(groups, junk) is None


def test_ambiguous_single_word_is_not_linked():
    names = {"Amit Kumar": 2, "Rayansh Kumar": 2, "Kumar": 1}
    assert _group_of(_groups(names), "Kumar") is None


def test_suggested_canonical_prefers_proper_case_full_name():
    amit = next(g for g in _groups() if any(v["name"] == "Amit Kumar" for v in g["variants"]))
    assert amit["canonical"] == "Amit Kumar"


@pytest.fixture
def conn(tmp_path):
    db = str(tmp_path / "t.db")
    init_db(db)
    with get_connection(db) as c:
        yield c


_counter = iter(range(10_000))


def _add(conn, person):
    n = next(_counter)
    doc_id = insert_document(conn, filename=f"{n}.pdf", filepath=f"documents/{n}.pdf", extracted_text="t",
                             detected_date=None, category=None, filing_status="filed")
    conn.execute("UPDATE documents SET primary_person = ? WHERE id = ?", (person, doc_id))
    conn.commit()
    return doc_id


def _person(conn, doc_id):
    return conn.execute("SELECT primary_person FROM documents WHERE id = ?", (doc_id,)).fetchone()[0]


def test_merge_renames_documents_and_normalises_future_writes(conn):
    a, b, c = _add(conn, "Amit Kumar"), _add(conn, "KUMAR AMIT"), _add(conn, "Charu Kush")
    res = merge_people(conn, ["KUMAR AMIT", "Amit Kumar"], "Amit Kumar")
    assert res["updated"] == 1  # only KUMAR AMIT needed renaming
    assert [_person(conn, i) for i in (a, b, c)] == ["Amit Kumar", "Amit Kumar", "Charu Kush"]

    # A new AI result with the old spelling is mapped to the canonical one on write.
    new = _add(conn, "placeholder")
    update_document_fields(conn, new, primary_person="  kumar   amit ")
    assert _person(conn, new) == "Amit Kumar"


def test_case_only_variants_follow_the_existing_spelling(conn):
    _add(conn, "Charu Kush"); _add(conn, "Charu Kush")
    doc = _add(conn, "x")
    update_document_fields(conn, doc, primary_person="CHARU KUSH")
    assert _person(conn, doc) == "Charu Kush"
    assert canonical_person(conn, "Brand New") == "Brand New"


def test_merge_moves_and_combines_checklist_assignments(conn):
    _add(conn, "Charu"); _add(conn, "Charu Kush")
    set_checklist_assignment(conn, "Charu", ["person"])
    set_checklist_assignment(conn, "Charu Kush", ["worker"])
    merge_people(conn, ["Charu"], "Charu Kush")
    result = get_checklist_assignments(conn)
    assert list(result) == ["Charu Kush"]
    assert sorted(result["Charu Kush"]) == ["person", "worker"]


def test_undo_restores_original_spellings_but_not_edited_docs(conn):
    a, b, c = _add(conn, "KUMAR AMIT"), _add(conn, "Kumar Amit"), _add(conn, "Amit Kumar")
    res = merge_people(conn, ["KUMAR AMIT", "Kumar Amit"], "Amit Kumar")
    conn.execute("UPDATE documents SET primary_person = 'Someone Else' WHERE id = ?", (b,))
    conn.commit()

    assert undo_merge(conn, res["merge_id"]) == {"merge_id": res["merge_id"], "restored": 1}
    assert [_person(conn, i) for i in (a, b, c)] == ["KUMAR AMIT", "Someone Else", "Amit Kumar"]
    assert conn.execute("SELECT COUNT(*) FROM person_aliases").fetchone()[0] == 0
    assert undo_merge(conn, res["merge_id"]) is None  # already undone


def test_overview_lists_counts_suggestions_and_recent_merges(conn):
    for n in ("Amit Kumar", "AMIT KUMAR", "Amit Kumar, Charu Kush"):
        _add(conn, n)
    ov = people_overview(conn)
    assert {p["name"]: p["count"] for p in ov["people"]}["Amit Kumar"] == 1
    assert next(p for p in ov["people"] if "," in p["name"])["multi"] is True
    assert len(ov["suggestions"]) == 1 and ov["merges"] == []
    merge_people(conn, ["AMIT KUMAR"], "Amit Kumar")
    assert people_overview(conn)["merges"][0]["canonical"] == "Amit Kumar"


def test_merge_requires_a_canonical_name(conn):
    with pytest.raises(ValueError):
        merge_people(conn, ["a"], "   ")
