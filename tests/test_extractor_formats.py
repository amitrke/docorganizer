from pathlib import Path
from unittest.mock import patch

import pytest

from docorg import extractor
from docorg.thumbnail import generate_thumbnail

PIL = pytest.importorskip("PIL")
from PIL import Image  # noqa: E402


def test_is_supported():
    for name in ("a.pdf", "A.PNG", "b.jpeg", "c.txt", "d.MD", "e.webp"):
        assert extractor.is_supported(name), name
    for name in ("a.docx", "b.exe", "noext"):
        assert not extractor.is_supported(name), name


def test_extract_text_file_utf8_and_cp1252(tmp_path: Path):
    utf = tmp_path / "a.txt"
    utf.write_bytes("\ufeffInvoice café".encode("utf-8"))
    assert extractor.extract_text(utf) == "Invoice café"

    legacy = tmp_path / "b.txt"
    legacy.write_bytes("caf\xe9 total".encode("latin-1"))
    assert extractor.extract_text(legacy) == "café total"


def test_extract_image_uses_ocr(tmp_path: Path):
    img = tmp_path / "shot.png"
    Image.new("RGB", (40, 20), "white").save(img)
    with patch("docorg.extractor._ocr_image", return_value="hello screenshot") as ocr:
        assert extractor.extract_text(img) == "hello screenshot"
    ocr.assert_called_once()


def test_extract_image_corrupt_returns_empty(tmp_path: Path):
    bad = tmp_path / "bad.png"
    bad.write_bytes(b"not an image")
    assert extractor.extract_text(bad) == ""


def test_image_thumbnail_is_jpeg(tmp_path: Path):
    src = tmp_path / "big.png"
    Image.new("RGBA", (1000, 500), (255, 0, 0, 128)).save(src)
    dest = tmp_path / "t" / "1.jpg"
    generate_thumbnail(src, dest)
    with Image.open(dest) as out:
        assert out.format == "JPEG"
        assert out.width == 240


def test_text_file_has_no_thumbnail(tmp_path: Path):
    src = tmp_path / "a.txt"
    src.write_text("hi")
    with pytest.raises(ValueError):
        generate_thumbnail(src, tmp_path / "x.jpg")
