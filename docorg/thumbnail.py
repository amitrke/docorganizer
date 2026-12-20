from __future__ import annotations

from pathlib import Path

from .extractor import PDF_EXTENSIONS, is_image

THUMBNAIL_WIDTH = 240


def is_pdf_like(path: str | Path) -> bool:
    return Path(path).suffix.lower() in PDF_EXTENSIONS


def thumbnail_path(doc_id: int, cfg: dict) -> Path:
    return Path(cfg["paths"]["documents"]) / ".thumbnails" / f"{doc_id}.jpg"


def generate_thumbnail(pdf_path: str | Path, dest_path: str | Path, *, max_width: int = THUMBNAIL_WIDTH) -> None:
    """Render the first page of *pdf_path* to a JPEG thumbnail at *dest_path*."""
    dest_path = Path(dest_path)
    dest_path.parent.mkdir(parents=True, exist_ok=True)

    if is_image(pdf_path):
        from PIL import Image, ImageOps

        with Image.open(pdf_path) as img:
            img = ImageOps.exif_transpose(img).convert("RGB")
            img.thumbnail((max_width, max_width * 4))
            img.save(dest_path, "JPEG", quality=85)
        return

    if not is_pdf_like(pdf_path):
        # Plain-text files have no visual preview.
        raise ValueError("No thumbnail for this file type")

    import fitz  # PyMuPDF

    with fitz.open(str(pdf_path)) as doc:
        page = doc[0]
        zoom = max_width / page.rect.width
        pix = page.get_pixmap(matrix=fitz.Matrix(zoom, zoom), alpha=False)
        pix.save(str(dest_path))


def ensure_thumbnail(doc_id: int, pdf_path: str | Path, cfg: dict) -> Path | None:
    """Return the thumbnail path for *doc_id*, generating it if missing.

    Returns None if generation fails (e.g. corrupt/empty PDF) rather than
    raising, since a missing thumbnail should never block filing or viewing.
    """
    dest = thumbnail_path(doc_id, cfg)
    if dest.exists():
        return dest
    try:
        generate_thumbnail(pdf_path, dest)
    except Exception:
        return None
    return dest
