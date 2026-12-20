from pathlib import Path
from unittest.mock import patch

import pytest

from docorg.database import (
    ai_queue_counts,
    get_connection,
    get_document_by_id,
    init_db,
    insert_document,
    list_docs_without_text,
    record_ai_failure,
)
from docorg.reextract import reextract_document


@pytest.fixture
def db(tmp_path: Path):
    path = str(tmp_path / "t.db")
    init_db(path)
    with get_connection(path) as conn:
        yield conn


def _doc(conn, name, text):
    return insert_document(
        conn, filename=name, filepath=f"documents/{name}", extracted_text=text,
        detected_date=None, category=None, filing_status="filed",
    )


def test_lists_only_docs_without_text(db):
    empty = _doc(db, "a.pdf", "")
    blank = _doc(db, "b.pdf", "  \n ")
    _doc(db, "c.pdf", "real text")
    archived = _doc(db, "d.pdf", "")
    db.execute("UPDATE documents SET archived_at = '2026-01-01' WHERE id = ?", (archived,))
    db.commit()

    assert [r["id"] for r in list_docs_without_text(db)] == [empty, blank]
    assert ai_queue_counts(db, max_attempts=5)["no_text"] == 2


def test_updated_stores_text_and_resets_ai_state(db, tmp_path):
    doc_id = _doc(db, "scan.pdf", "")
    record_ai_failure(db, doc_id, "no text", next_attempt_at="2099-01-01T00:00:00")
    f = tmp_path / "scan.pdf"
    f.write_bytes(b"%PDF")

    with patch("docorg.reextract.extract_text", return_value="Driver License\nJane"):
        result = reextract_document(db, doc_id, f)

    assert result == {"status": "updated", "chars": len("Driver License\nJane")}
    row = get_document_by_id(db, doc_id)
    assert row["extracted_text"] == "Driver License\nJane"
    assert row["ai_attempts"] == 0
    assert row["ai_last_error"] is None
    assert row["ai_next_attempt_at"] is None
    assert list_docs_without_text(db) == []


def test_empty_result_changes_nothing(db, tmp_path):
    doc_id = _doc(db, "blank.pdf", "")
    record_ai_failure(db, doc_id, "no text", next_attempt_at="2099-01-01T00:00:00")
    f = tmp_path / "blank.pdf"
    f.write_bytes(b"%PDF")

    with patch("docorg.reextract.extract_text", return_value="  "):
        assert reextract_document(db, doc_id, f) == {"status": "empty"}
    assert get_document_by_id(db, doc_id)["ai_attempts"] == 1


def test_missing_unsupported_and_failed(db, tmp_path):
    doc_id = _doc(db, "x.pdf", "")
    assert reextract_document(db, doc_id, tmp_path / "nope.pdf") == {"status": "missing_file"}

    odd = tmp_path / "x.xyz"
    odd.write_bytes(b"1")
    assert reextract_document(db, doc_id, odd) == {"status": "unsupported"}

    bad = tmp_path / "bad.pdf"
    bad.write_bytes(b"1")
    with patch("docorg.reextract.extract_text", side_effect=RuntimeError("boom")):
        assert reextract_document(db, doc_id, bad) == {"status": "failed", "message": "boom"}
