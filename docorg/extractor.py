from pathlib import Path

PDF_EXTENSIONS = {".pdf"}
IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".tif", ".tiff", ".bmp", ".webp", ".gif"}
TEXT_EXTENSIONS = {".txt", ".md", ".text"}
DOCX_EXTENSIONS = {".docx"}
SUPPORTED_EXTENSIONS = PDF_EXTENSIONS | IMAGE_EXTENSIONS | TEXT_EXTENSIONS | DOCX_EXTENSIONS

# Plain-text files larger than this are almost certainly not documents worth indexing whole.
_MAX_TEXT_BYTES = 5 * 1024 * 1024


def is_supported(path: str | Path) -> bool:
    return Path(path).suffix.lower() in SUPPORTED_EXTENSIONS


def is_image(path: str | Path) -> bool:
    return Path(path).suffix.lower() in IMAGE_EXTENSIONS


def _ocr_image(image) -> str:
    """Run Tesseract on a PIL image; return "" if OCR is unavailable or fails."""
    try:
        import pytesseract
    except ImportError:
        return ""
    try:
        return pytesseract.image_to_string(image).strip()
    except Exception:
        # If Tesseract binary is missing or OCR fails, keep pipeline non-blocking.
        return ""


def _ocr_page_text(page) -> str:
    """Render a PDF page to an image and run OCR if dependencies are available."""
    try:
        from PIL import Image
    except ImportError:
        return ""

    # 200 DPI is usually enough for OCR while keeping memory reasonable.
    pix = page.get_pixmap(dpi=200, alpha=False)
    image = Image.frombytes("RGB", [pix.width, pix.height], pix.samples)
    return _ocr_image(image)


def _extract_image_text(path: Path) -> str:
    try:
        from PIL import Image, ImageOps
    except ImportError:
        return ""
    try:
        with Image.open(path) as img:
            # Honour phone-camera rotation and flatten palette/alpha modes for Tesseract.
            img = ImageOps.exif_transpose(img).convert("RGB")
            return _ocr_image(img)
    except Exception:
        return ""


def _extract_plain_text(path: Path) -> str:
    with path.open("rb") as f:
        raw = f.read(_MAX_TEXT_BYTES)
    # UTF-16 decodes almost any even-length byte string, so only trust it with a BOM.
    encodings = ["utf-8-sig"]
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        encodings.insert(0, "utf-16")
    encodings.append("cp1252")
    for encoding in encodings:
        try:
            return raw.decode(encoding).strip()
        except UnicodeError:
            continue
    return raw.decode("utf-8", errors="replace").strip()


def _extract_docx_text(path: Path) -> str:
    """Extract paragraphs and table cells from a .docx, in document order."""
    try:
        import docx
        from docx.table import Table
        from docx.text.paragraph import Paragraph
    except ImportError as exc:
        raise RuntimeError("python-docx is not installed. Run: pip install python-docx") from exc

    document = docx.Document(str(path))
    parts: list[str] = []
    # Walk the body so tables stay interleaved with the paragraphs around them.
    for child in document.element.body.iterchildren():
        tag = child.tag.rsplit("}", 1)[-1]
        if tag == "p":
            text = Paragraph(child, document).text.strip()
            if text:
                parts.append(text)
        elif tag == "tbl":
            for row in Table(child, document).rows:
                cells: list[str] = []
                for cell in row.cells:
                    value = cell.text.strip().replace("\n", " ")
                    # Merged cells repeat the same cell object; skip adjacent duplicates.
                    if value and (not cells or cells[-1] != value):
                        cells.append(value)
                if cells:
                    parts.append(" | ".join(cells))
    for section in document.sections:
        for block in (section.header, section.footer):
            text = "\n".join(p.text.strip() for p in block.paragraphs if p.text.strip())
            if text and text not in parts:
                parts.append(text)
    return "\n".join(parts).strip()


def extract_text(path: str | Path) -> str:
    """Extract plain text from a PDF, image (OCR), text file or .docx, chosen by extension."""
    path = Path(path)
    suffix = path.suffix.lower()
    if suffix in DOCX_EXTENSIONS:
        return _extract_docx_text(path)
    if suffix in IMAGE_EXTENSIONS:
        return _extract_image_text(path)
    if suffix in TEXT_EXTENSIONS:
        return _extract_plain_text(path)
    return _extract_pdf_text(path)


def _extract_pdf_text(pdf_path: str | Path) -> str:
    """
    Extract plain text from a PDF using PyMuPDF.

    If no selectable text is found, attempt OCR fallback with pytesseract
    (when optional OCR dependencies are installed).
    """
    try:
        import fitz  # PyMuPDF
    except ImportError as exc:
        raise RuntimeError(
            "PyMuPDF is not installed. Run: pip install pymupdf"
        ) from exc

    text_parts: list[str] = []
    ocr_parts: list[str] = []

    with fitz.open(str(pdf_path)) as doc:
        for page in doc:
            page_text = page.get_text().strip()
            if page_text:
                text_parts.append(page_text)
                continue

            # OCR only for pages without selectable text.
            ocr_text = _ocr_page_text(page)
            if ocr_text:
                ocr_parts.append(ocr_text)

    merged = text_parts + ocr_parts
    return "\n".join(merged).strip()
