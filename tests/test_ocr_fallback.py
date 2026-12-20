import types
from pathlib import Path
from unittest.mock import patch

import pytest

from docorg import extractor
from docorg.reextract import reextract_document

fitz = pytest.importorskip("fitz")
PIL = pytest.importorskip("PIL")
from PIL import Image  # noqa: E402


def _fake_tesseract(by_psm: dict):
    """image_to_string that returns different text depending on the --psm in config."""
    calls: list = []

    def image_to_string(_image, config=""):
        psm = int(config.split()[-1]) if "--psm" in config else None
        calls.append(psm)
        return by_psm.get(psm, "")

    return types.SimpleNamespace(image_to_string=image_to_string), calls


# --- OCR mode fallback ---------------------------------------------------------

def test_default_mode_is_enough_when_it_finds_text():
    fake, calls = _fake_tesseract({None: "x" * 60})
    with patch.dict("sys.modules", {"pytesseract": fake}):
        assert extractor._ocr_image(object()) == "x" * 60
    assert calls == [None]  # no needless retries


def test_falls_back_to_sparse_modes_and_keeps_the_longest():
    fake, calls = _fake_tesseract({None: "", 6: "a" * 100, 11: "b" * 300})
    with patch.dict("sys.modules", {"pytesseract": fake}):
        assert extractor._ocr_image(object()) == "b" * 300
    assert calls == [None, 6, 11]


def test_a_short_default_result_is_kept_if_fallbacks_find_less():
    fake, _ = _fake_tesseract({None: "hello", 6: "", 11: "hi"})
    with patch.dict("sys.modules", {"pytesseract": fake}):
        assert extractor._ocr_image(object()) == "hello"


def test_ocr_errors_are_swallowed():
    def boom(*_a, **_k):
        raise RuntimeError("tesseract not installed")

    with patch.dict("sys.modules", {"pytesseract": types.SimpleNamespace(image_to_string=boom)}):
        assert extractor._ocr_image(object()) == ""


# --- adaptive DPI ----------------------------------------------------------------

def _page(w, h):
    return types.SimpleNamespace(rect=types.SimpleNamespace(width=w, height=h))


def test_normal_pages_keep_200_dpi():
    assert extractor._ocr_dpi(_page(595, 842)) == 200  # A4


def test_tiny_pages_are_rendered_at_higher_dpi_with_a_cap():
    assert extractor._ocr_dpi(_page(198, 281)) == 512   # 2.75 x 3.9 in card copy
    assert extractor._ocr_dpi(_page(20, 20)) == 600     # capped


# --- why is it empty? --------------------------------------------------------------

def _pdf(path: Path, *, text: str | None = None, password: str | None = None) -> Path:
    doc = fitz.open()
    page = doc.new_page()
    if text:
        page.insert_text((72, 100), text, fontsize=24)
    kwargs = {}
    if password:
        kwargs = {"encryption": fitz.PDF_ENCRYPT_AES_256, "user_pw": password, "owner_pw": password + "x"}
    doc.save(str(path), **kwargs)
    return path


def test_blank_pdf_is_reported_blank(tmp_path):
    assert extractor.empty_reason(_pdf(tmp_path / "blank.pdf")) == "blank"


def test_pdf_with_content_is_not_blank(tmp_path):
    assert extractor.empty_reason(_pdf(tmp_path / "t.pdf", text="Hello world")) is None


def test_password_protected_pdf_is_detected(tmp_path):
    assert extractor.empty_reason(_pdf(tmp_path / "locked.pdf", text="secret", password="pw")) == "password_protected"


def test_extracting_a_password_protected_pdf_returns_empty_instead_of_raising(tmp_path):
    assert extractor.extract_text(_pdf(tmp_path / "locked.pdf", text="secret", password="pw")) == ""
    assert extractor.is_password_protected(tmp_path / "locked.pdf") is True
    assert extractor.is_password_protected(_pdf(tmp_path / "open.pdf", text="hi")) is False


def test_blank_and_non_blank_images(tmp_path):
    white = tmp_path / "white.png"
    Image.new("RGB", (300, 300), "white").save(white)
    assert extractor.empty_reason(white) == "blank"

    marked = tmp_path / "marked.png"
    img = Image.new("RGB", (300, 300), "white")
    for x in range(100, 200):
        for y in range(140, 160):
            img.putpixel((x, y), (0, 0, 0))
    img.save(marked)
    assert extractor.empty_reason(marked) is None


def test_empty_reason_never_raises_on_garbage(tmp_path):
    bad = tmp_path / "bad.pdf"
    bad.write_bytes(b"not a pdf")
    assert extractor.empty_reason(bad) is None
    assert extractor.empty_reason(tmp_path / "missing.pdf") is None
    assert extractor.empty_reason(tmp_path / "notes.txt") is None


def test_reextract_reports_reason_for_empty_files(tmp_path):
    from docorg.database import get_connection, init_db, insert_document

    db_path = str(tmp_path / "t.db")
    init_db(db_path)
    with get_connection(db_path) as conn:
        doc_id = insert_document(conn, filename="b.pdf", filepath="documents/b.pdf", extracted_text="",
                                 detected_date=None, category=None, filing_status="filed")
        blank = _pdf(tmp_path / "blank.pdf")
        locked = _pdf(tmp_path / "locked.pdf", text="secret", password="pw")
        assert reextract_document(conn, doc_id, blank) == {"status": "blank"}
        assert reextract_document(conn, doc_id, locked) == {"status": "password_protected"}
