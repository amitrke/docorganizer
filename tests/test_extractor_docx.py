from pathlib import Path

import pytest

from docorg import extractor
from docorg.thumbnail import generate_thumbnail

docx = pytest.importorskip("docx")


def _make(path: Path) -> Path:
    d = docx.Document()
    d.add_paragraph("Lease Agreement")
    table = d.add_table(rows=2, cols=2)
    table.cell(0, 0).text = "Tenant"
    table.cell(0, 1).text = "Jane Doe"
    table.cell(1, 0).text = "Rent"
    table.cell(1, 1).text = "$1,500.00"
    d.add_paragraph("Signed on 2026-01-15")
    d.sections[0].footer.paragraphs[0].text = "Page footer note"
    d.save(str(path))
    return path


def test_docx_supported():
    assert extractor.is_supported("a.docx")
    assert extractor.is_supported("A.DOCX")
    assert not extractor.is_supported("a.doc")


def test_docx_text_keeps_order_tables_and_footer(tmp_path: Path):
    text = extractor.extract_text(_make(tmp_path / "lease.docx"))
    lines = text.splitlines()
    assert lines[0] == "Lease Agreement"
    assert "Tenant | Jane Doe" in lines
    assert "Rent | $1,500.00" in lines
    assert lines.index("Rent | $1,500.00") < lines.index("Signed on 2026-01-15")
    assert lines[-1] == "Page footer note"


def test_docx_has_no_thumbnail(tmp_path: Path):
    with pytest.raises(ValueError):
        generate_thumbnail(_make(tmp_path / "a.docx"), tmp_path / "t.jpg")
