"""Re-run text extraction (including OCR) for documents already in the database."""
from __future__ import annotations

import sqlite3
from pathlib import Path

from .database import set_extracted_text
from .extractor import empty_reason, extract_text, is_password_protected, is_supported


def reextract_document(conn: sqlite3.Connection, doc_id: int, path: Path) -> dict:
    """Re-extract text for one document from *path* and store it if any was found.

    Returns {"status": ...} where status is one of:
      "updated"      – text found and stored (also resets the document's AI retry state)
      "empty"        – extraction ran but still found no text; nothing changed
      "blank"        – like "empty", but the pages are visually blank
      "password_protected" – like "empty", but the PDF needs a password
      "missing_file" – the file is not on disk
      "unsupported"  – file type cannot be extracted
      "failed"       – extraction raised (message included)
    """
    if not path.exists() or not path.is_file():
        return {"status": "missing_file"}
    if not is_supported(path):
        return {"status": "unsupported"}
    if is_password_protected(path):
        return {"status": "password_protected"}
    try:
        text = extract_text(path)
    except Exception as exc:
        return {"status": "failed", "message": str(exc)}
    if not text.strip():
        # Say why when we can (blank page / password-protected) instead of a bare "empty".
        return {"status": empty_reason(path) or "empty"}
    set_extracted_text(conn, doc_id, text)
    return {"status": "updated", "chars": len(text)}
