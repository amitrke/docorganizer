from __future__ import annotations

import json
import mimetypes
import tempfile
from contextlib import asynccontextmanager
from datetime import date
from pathlib import Path

from fastapi import APIRouter, FastAPI, File, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from .ai import (
    DEFAULT_AI_SETTINGS,
    PROVIDER_DEFAULTS,
    ensure_ai_profiles_seeded,
    resolve_ai_profiles,
    run_suggestion_pool,
    test_provider_connection,
)
from .ai_worker import AiWorker, apply_ai_suggestion, pending_suggestion
from .checklists import build_checklist, merged_templates, resolve_items
from .people import alias_key, merge_people, people_overview, undo_merge
from .config import add_configured_category, get_configured_categories, remove_configured_category
from .database import (
    SORT_COLUMNS,
    ai_queue_counts,
    archive_document,
    clear_pending_ai_suggestion,
    delete_ai_profile,
    get_ai_profile,
    get_ai_queue_settings,
    get_checklist_assignments,
    get_connection,
    get_document_by_id,
    insert_ai_profile,
    list_ai_profiles,
    list_categories,
    list_docs_without_text,
    list_documents,
    list_documents_for_checklists,
    list_person_names,
    parse_extracted_fields,
    reorder_ai_profiles,
    reset_ai_retries,
    search_documents,
    set_ai_profile_enabled,
    set_ai_queue_settings,
    set_checklist_assignment,
    sweep_expired_documents,
    unarchive_document,
    update_ai_profile,
    update_document_fields,
)
from .filer import file_document
from .pathing import resolve_stored_path, to_stored_path
from .processor import process_pdf
from .extractor import is_supported
from .reextract import reextract_document
from .thumbnail import ensure_thumbnail, thumbnail_path
from .watcher import start_observer


def _valid_iso_date(value: str | None) -> str | None:
    if not value:
        return None
    try:
        date.fromisoformat(value)
    except ValueError:
        return None
    return value


def _safe_float(value: str | None) -> float | None:
    if not value:
        return None
    try:
        return float(value)
    except ValueError:
        return None


def _sort_rows(rows: list, sort_by: str, sort_dir: str) -> list:
    """Sort FTS results the same way list_documents sorts via SQL: nulls always last."""
    column = sort_by if sort_by in SORT_COLUMNS else "detected_date"
    reverse = sort_dir != "asc"
    with_value = [r for r in rows if r[column] is not None]
    without_value = [r for r in rows if r[column] is None]
    with_value.sort(key=lambda r: r[column], reverse=reverse)
    return with_value + without_value


def _resolve_doc_path(filepath: str) -> Path:
    doc_path = Path(filepath)
    if not doc_path.is_absolute():
        doc_path = Path.cwd() / doc_path
    return doc_path.resolve()


def _apply_path_rewrites(filepath: str, rewrites: list[dict]) -> str:
    """Apply configured path prefix rewrites (e.g. Windows share path → container path).

    Rewrites are applied in order; the first matching rule wins.
    Comparison is case-insensitive to handle Windows drive-letter casing.
    """
    for rule in rewrites:
        src = rule.get("from", "")
        dst = rule.get("to", "")
        if not src:
            continue
        norm_filepath = filepath.replace("\\", "/")
        norm_src = src.replace("\\", "/")
        if norm_filepath.lower().startswith(norm_src.lower()):
            remainder = filepath[len(src):].lstrip("/\\")
            return dst.rstrip("/") + "/" + remainder if remainder else dst.rstrip("/")
    return filepath


def _translate_filepath(filepath: str, base_from: str | None, base_to: str | None, rewrites: list[dict]) -> str:
    """Translate stored file paths for the web host.

    Priority:
    1) Single base mapping (`base_from` -> `base_to`) for common split-host setups.
    2) Legacy/advanced list mapping via `path_rewrite`.
    """
    if base_from and base_to:
        norm_filepath = filepath.replace("\\", "/")
        norm_from = base_from.replace("\\", "/")
        if norm_filepath.lower().startswith(norm_from.lower()):
            remainder = filepath[len(base_from):].lstrip("/\\")
            return base_to.rstrip("/") + "/" + remainder if remainder else base_to.rstrip("/")

    return _apply_path_rewrites(filepath, rewrites)


def _resolve_db_filepath(filepath: str, cfg: dict, base_from: str | None,
                         base_to: str | None, rewrites: list[dict]) -> Path:
    """Resolve DB filepath supporting both host-neutral and legacy absolute records."""
    normalized = filepath.replace("\\", "/")
    if normalized.startswith("documents/") or normalized.startswith("inbox/"):
        return resolve_stored_path(filepath, cfg)

    translated = _translate_filepath(filepath, base_from, base_to, rewrites)
    return _resolve_doc_path(translated)


def _doc_to_dict(row) -> dict:
    return {
        "id": row["id"],
        "filename": row["filename"],
        "filepath": row["filepath"],
        "content_hash": row["content_hash"],
        "file_size": row["file_size"],
        "detected_date": row["detected_date"],
        "category": row["category"],
        "ai_suggested_category": row["ai_suggested_category"],
        "classification_source": row["classification_source"],
        "ai_rationale": row["ai_rationale"],
        "ai_summary": row["ai_summary"],
        "extracted_fields": parse_extracted_fields(row["extracted_fields"]),
        "primary_person": row["primary_person"],
        "issuing_organization": row["issuing_organization"],
        "reference_number": row["reference_number"],
        "amount": row["amount"],
        "effective_date": row["effective_date"],
        "expiry_date": row["expiry_date"],
        "document_type": row["document_type"],
        "archived_at": row["archived_at"],
        "archived_reason": row["archived_reason"],
        "archived": row["archived_at"] is not None,
        "filing_status": row["filing_status"],
        "last_reviewed_at": row["last_reviewed_at"],
        "skipped": bool(row["skipped"]),
        "ai_attempts": row["ai_attempts"],
        "ai_last_error": row["ai_last_error"],
        "ai_next_attempt_at": row["ai_next_attempt_at"],
        "ai_model": row["ai_model"],
        "ai_pending_suggestion": pending_suggestion(row),
        "has_text": bool((row["extracted_text"] or "").strip()),
        "created_at": row["created_at"],
    }


class DocumentPatch(BaseModel):
    detected_date: str | None = None
    category: str | None = None
    document_type: str | None = None


class ChecklistAssignment(BaseModel):
    person: str
    templates: list[str] = []


class PeopleMerge(BaseModel):
    variants: list[str]
    canonical: str


class ApplyAiRequest(BaseModel):
    detected_date: str | None = None
    category: str | None = None
    rationale: str | None = None
    summary: str | None = None
    fields: dict[str, str] = {}
    primary_person: str | None = None
    issuing_organization: str | None = None
    reference_number: str | None = None
    amount: str | None = None
    effective_date: str | None = None
    expiry_date: str | None = None
    document_type: str | None = None
    profile: str | None = None  # "profile · model" that produced the suggestion


class AiQueueSettingsUpdate(BaseModel):
    mode: str | None = None
    auto_apply: bool | None = None
    background_enabled: bool | None = None
    max_attempts: int | None = None


class AiProfileReorder(BaseModel):
    ids: list[int]


class BulkAskAiRequest(BaseModel):
    doc_ids: list[int]


class BulkArchiveRequest(BaseModel):
    doc_ids: list[int]


class CategoryCreate(BaseModel):
    name: str


class AiProfileCreate(BaseModel):
    name: str
    provider: str = "ollama"
    model: str = ""
    base_url: str = ""
    api_key: str = ""
    timeout: int = 180
    max_tokens: int = 1200


class AiProfileUpdate(BaseModel):
    name: str | None = None
    provider: str | None = None
    model: str | None = None
    base_url: str | None = None
    api_key: str | None = None
    timeout: int | None = None
    max_tokens: int | None = None
    is_active: bool | None = None


class AiProfileTestPayload(BaseModel):
    provider: str = "ollama"
    model: str = ""
    base_url: str = ""
    api_key: str = ""
    timeout: int = 180
    max_tokens: int = 1200


def create_app(cfg: dict, config_path: Path | None = None) -> FastAPI:
    worker = AiWorker(cfg)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        observer = start_observer(cfg)
        worker.start()
        try:
            yield
        finally:
            worker.stop()
            observer.stop()
            observer.join()

    app = FastAPI(title="docorg api", lifespan=lifespan)
    db_path = cfg["paths"]["database"]
    web_cfg = cfg.get("web", {})
    path_rewrites: list[dict] = web_cfg.get("path_rewrite", [])
    path_base_from: str | None = web_cfg.get("path_base_from")
    path_base_to: str | None = web_cfg.get("path_base_to")
    cfg_path = config_path or Path("config.yaml")

    _PAGE_SIZE = 25

    def _profile_to_dict(row) -> dict:
        return {
            "id": row["id"],
            "name": row["name"],
            "provider": row["provider"],
            "model": row["model"],
            "base_url": row["base_url"],
            "timeout": row["timeout"],
            "max_tokens": row["max_tokens"],
            "is_active": bool(row["is_active"]),
            "priority": row["priority"],
            "has_key": bool(row["api_key"]),
        }

    api = APIRouter(prefix="/api")

    @api.get("/documents")
    def api_list_documents(
        q: str = Query(default="", max_length=200),
        status: str = Query(default="all", pattern="^(all|pending|filed|archived)$"),
        category: str | None = Query(default=None),
        date_from: str | None = Query(default=None),
        date_to: str | None = Query(default=None),
        expiry_from: str | None = Query(default=None),
        expiry_to: str | None = Query(default=None),
        amount_min: float | None = Query(default=None),
        amount_max: float | None = Query(default=None),
        person: str | None = Query(default=None),
        organization: str | None = Query(default=None),
        reference_number: str | None = Query(default=None),
        sort_by: str = Query(default="detected_date"),
        sort_dir: str = Query(default="desc", pattern="^(asc|desc)$"),
        page: int = Query(default=1, ge=1),
    ):
        resolved_from = _valid_iso_date(date_from)
        resolved_to = _valid_iso_date(date_to)
        resolved_expiry_from = _valid_iso_date(expiry_from)
        resolved_expiry_to = _valid_iso_date(expiry_to)
        resolved_sort_by = sort_by if sort_by in SORT_COLUMNS else "detected_date"
        archived_only = status == "archived"
        with get_connection(db_path) as conn:
            sweep_expired_documents(conn)
            db_categories = list_categories(conn)
            if q.strip():
                rows = search_documents(conn, q.strip())
                rows = [r for r in rows if (r["archived_at"] is not None) == archived_only]
                if status not in ("all", "archived"):
                    rows = [r for r in rows if r["filing_status"] == status]
                if category:
                    rows = [r for r in rows if r["category"] == category]
                if person:
                    rows = [r for r in rows if person.lower() in (r["primary_person"] or "").lower()]
                if organization:
                    rows = [r for r in rows if organization.lower() in (r["issuing_organization"] or "").lower()]
                if reference_number:
                    rows = [r for r in rows if reference_number.lower() in (r["reference_number"] or "").lower()]
                if resolved_from:
                    rows = [r for r in rows if (r["detected_date"] or "") >= resolved_from]
                if resolved_to:
                    rows = [r for r in rows if (r["detected_date"] or "") <= resolved_to]
                if resolved_expiry_from:
                    rows = [r for r in rows if (r["expiry_date"] or "") >= resolved_expiry_from]
                if resolved_expiry_to:
                    rows = [r for r in rows if (r["expiry_date"] or "") <= resolved_expiry_to]
                if amount_min is not None:
                    rows = [r for r in rows if _safe_float(r["amount"]) is not None and _safe_float(r["amount"]) >= amount_min]
                if amount_max is not None:
                    rows = [r for r in rows if _safe_float(r["amount"]) is not None and _safe_float(r["amount"]) <= amount_max]
                rows = _sort_rows(rows, resolved_sort_by, sort_dir)
            else:
                rows = list_documents(conn, status=status, category=category,
                                      date_from=resolved_from, date_to=resolved_to,
                                      expiry_from=resolved_expiry_from, expiry_to=resolved_expiry_to,
                                      amount_min=amount_min, amount_max=amount_max,
                                      person=person, organization=organization,
                                      reference_number=reference_number,
                                      sort_by=resolved_sort_by, sort_dir=sort_dir,
                                      archived_only=archived_only)
        total = len(rows)
        offset = (page - 1) * _PAGE_SIZE
        page_rows = rows[offset: offset + _PAGE_SIZE]
        categories_all = sorted(set(cfg.get("categories", [])) | set(db_categories))
        return {
            "items": [_doc_to_dict(r) for r in page_rows],
            "total": total,
            "page": page,
            "page_size": _PAGE_SIZE,
            "categories": categories_all,
        }

    @api.get("/documents/{doc_id}")
    def api_get_document(doc_id: int):
        with get_connection(db_path) as conn:
            row = get_document_by_id(conn, doc_id)
        if not row:
            raise HTTPException(status_code=404, detail="Document not found")
        doc_path = _resolve_db_filepath(row["filepath"], cfg, path_base_from, path_base_to, path_rewrites)
        data = _doc_to_dict(row)
        data["file_exists"] = doc_path.exists()
        return data

    @api.get("/documents/{doc_id}/content")
    def api_document_content(doc_id: int):
        with get_connection(db_path) as conn:
            row = get_document_by_id(conn, doc_id)
        if not row:
            raise HTTPException(status_code=404, detail="Document not found")
        doc_path = _resolve_db_filepath(row["filepath"], cfg, path_base_from, path_base_to, path_rewrites)
        if not doc_path.exists() or not doc_path.is_file():
            raise HTTPException(status_code=404, detail="Document file is missing")
        media_type = mimetypes.guess_type(doc_path.name)[0] or "application/octet-stream"
        if doc_path.suffix.lower() in {".txt", ".md", ".text"}:
            media_type = "text/plain; charset=utf-8"
        return FileResponse(path=doc_path, filename=doc_path.name, media_type=media_type)

    @api.get("/documents/{doc_id}/thumbnail")
    def api_document_thumbnail(doc_id: int):
        with get_connection(db_path) as conn:
            row = get_document_by_id(conn, doc_id)
        if not row:
            raise HTTPException(status_code=404, detail="Document not found")
        thumb = thumbnail_path(doc_id, cfg)
        if not thumb.exists():
            doc_path = _resolve_db_filepath(row["filepath"], cfg, path_base_from, path_base_to, path_rewrites)
            if not doc_path.exists() or ensure_thumbnail(doc_id, doc_path, cfg) is None:
                raise HTTPException(status_code=404, detail="Thumbnail unavailable")
        return FileResponse(path=thumb, media_type="image/jpeg")

    @api.patch("/documents/{doc_id}")
    def api_patch_document(doc_id: int, patch: DocumentPatch):
        fields_set = patch.model_fields_set
        with get_connection(db_path) as conn:
            row = get_document_by_id(conn, doc_id)
            if not row:
                raise HTTPException(status_code=404, detail="Document not found")

            kwargs: dict = {}
            if "detected_date" in fields_set and patch.detected_date:
                try:
                    date.fromisoformat(patch.detected_date)
                except ValueError:
                    raise HTTPException(status_code=422, detail="detected_date must be YYYY-MM-DD")
                kwargs["detected_date"] = patch.detected_date
            if "category" in fields_set:
                cleaned = (patch.category or "").strip()
                if cleaned:
                    kwargs["category"] = cleaned
                else:
                    kwargs["clear_category"] = True

            if kwargs:
                update_document_fields(conn, doc_id, classification_source="manual", skipped=0, **kwargs)
            if "document_type" in fields_set:
                # Not a classification change, so don't flip classification_source to "manual".
                update_document_fields(
                    conn, doc_id, document_type=(patch.document_type or "").strip().lower()[:60],
                    touch_reviewed_at=False,
                )
            row = get_document_by_id(conn, doc_id)
        return _doc_to_dict(row)

    @api.post("/documents/{doc_id}/ask-ai")
    def api_ask_ai(doc_id: int):
        with get_connection(db_path) as conn:
            row = get_document_by_id(conn, doc_id)
            if not row:
                raise HTTPException(status_code=404, detail="Document not found")
            profiles = resolve_ai_profiles(cfg, conn)
            mode = get_ai_queue_settings(conn)["mode"]
        suggestion, error, model = run_suggestion_pool(
            text=row["extracted_text"] or "",
            filename=row["filename"],
            categories=cfg.get("categories", []),
            profiles=profiles,
            mode=mode,
        )
        if not suggestion:
            return {"suggestion": None, "error": error or "AI suggestion unavailable.", "profile": None}
        return {"suggestion": suggestion, "error": None, "profile": model}

    @api.post("/documents/{doc_id}/apply-ai")
    def api_apply_ai(doc_id: int, payload: ApplyAiRequest):
        with get_connection(db_path) as conn:
            row = get_document_by_id(conn, doc_id)
            if not row:
                raise HTTPException(status_code=404, detail="Document not found")

            if not (payload.category or "").strip():
                raise HTTPException(status_code=422, detail="Refusing to apply a suggestion with no category")
            if payload.detected_date and not _valid_iso_date(payload.detected_date):
                raise HTTPException(status_code=422, detail="detected_date must be YYYY-MM-DD")

            row = apply_ai_suggestion(
                conn, cfg, row,
                {
                    "date": payload.detected_date, "category": payload.category.strip(),
                    "rationale": payload.rationale, "summary": payload.summary,
                    "fields": payload.fields, "primary_person": payload.primary_person,
                    "issuing_organization": payload.issuing_organization,
                    "reference_number": payload.reference_number, "amount": payload.amount,
                    "effective_date": payload.effective_date, "expiry_date": payload.expiry_date,
                    "document_type": payload.document_type,
                },
                model=payload.profile,
            )
        return _doc_to_dict(row)

    @api.post("/documents/{doc_id}/dismiss-ai")
    def api_dismiss_ai(doc_id: int):
        """Discard a stored pending suggestion; the document re-enters the AI queue."""
        with get_connection(db_path) as conn:
            if not get_document_by_id(conn, doc_id):
                raise HTTPException(status_code=404, detail="Document not found")
            clear_pending_ai_suggestion(conn, doc_id)
            row = get_document_by_id(conn, doc_id)
        worker.wake()
        return _doc_to_dict(row)

    @api.post("/documents/{doc_id}/refile")
    def api_refile(doc_id: int):
        with get_connection(db_path) as conn:
            row = get_document_by_id(conn, doc_id)
            if not row:
                raise HTTPException(status_code=404, detail="Document not found")
            if not row["detected_date"]:
                raise HTTPException(status_code=400, detail="Cannot refile without a detected date")
            src = resolve_stored_path(row["filepath"], cfg)
            if not src.exists():
                raise HTTPException(status_code=400, detail="Source file missing on disk")
            doc_date = date.fromisoformat(row["detected_date"])
            dest = file_document(
                src, documents_root=cfg["paths"]["documents"], doc_date=doc_date, category=row["category"],
            )
            update_document_fields(
                conn, doc_id, filepath=to_stored_path(dest, cfg), filing_status="filed", skipped=0,
            )
            ensure_thumbnail(doc_id, dest, cfg)
            row = get_document_by_id(conn, doc_id)
        return _doc_to_dict(row)

    @api.post("/documents/{doc_id}/reextract")
    def api_reextract(doc_id: int):
        """Re-run text extraction (with OCR) for one document, even if it already has text."""
        with get_connection(db_path) as conn:
            row = get_document_by_id(conn, doc_id)
            if not row:
                raise HTTPException(status_code=404, detail="Document not found")
            path = _resolve_db_filepath(row["filepath"], cfg, path_base_from, path_base_to, path_rewrites)
            result = reextract_document(conn, doc_id, path)
            row = get_document_by_id(conn, doc_id)
        if result["status"] == "updated":
            worker.wake()
        return {**result, "document": _doc_to_dict(row)}

    @api.post("/documents/reextract-empty")
    def api_reextract_empty():
        """Re-run extraction for every active document that has no stored text."""
        summary = {"total": 0, "updated": 0, "empty": 0, "blank": 0, "password_protected": 0,
                   "missing_file": 0, "unsupported": 0, "failed": 0}
        with get_connection(db_path) as conn:
            for row in list_docs_without_text(conn):
                path = _resolve_db_filepath(row["filepath"], cfg, path_base_from, path_base_to, path_rewrites)
                result = reextract_document(conn, row["id"], path)
                summary["total"] += 1
                summary[result["status"]] += 1
        if summary["updated"]:
            worker.wake()
        return summary

    @api.post("/documents/{doc_id}/skip")
    def api_skip(doc_id: int):
        with get_connection(db_path) as conn:
            row = get_document_by_id(conn, doc_id)
            if not row:
                raise HTTPException(status_code=404, detail="Document not found")
            update_document_fields(conn, doc_id, skipped=1)
            row = get_document_by_id(conn, doc_id)
        return _doc_to_dict(row)

    @api.post("/documents/{doc_id}/archive")
    def api_archive(doc_id: int):
        with get_connection(db_path) as conn:
            row = get_document_by_id(conn, doc_id)
            if not row:
                raise HTTPException(status_code=404, detail="Document not found")
            archive_document(conn, doc_id, reason="manual")
            row = get_document_by_id(conn, doc_id)
        return _doc_to_dict(row)

    @api.post("/documents/{doc_id}/unarchive")
    def api_unarchive(doc_id: int):
        with get_connection(db_path) as conn:
            row = get_document_by_id(conn, doc_id)
            if not row:
                raise HTTPException(status_code=404, detail="Document not found")
            unarchive_document(conn, doc_id)
            row = get_document_by_id(conn, doc_id)
        return _doc_to_dict(row)

    @api.post("/documents/bulk-archive")
    def api_bulk_archive(payload: BulkArchiveRequest):
        archived_ids: list[int] = []
        with get_connection(db_path) as conn:
            for doc_id in payload.doc_ids:
                if get_document_by_id(conn, doc_id):
                    archive_document(conn, doc_id, reason="manual")
                    archived_ids.append(doc_id)
        return {"archived_ids": archived_ids}

    @api.delete("/documents/{doc_id}", status_code=204)
    def api_delete(doc_id: int):
        with get_connection(db_path) as conn:
            row = get_document_by_id(conn, doc_id)
            if not row:
                raise HTTPException(status_code=404, detail="Document not found")
            conn.execute("DELETE FROM documents WHERE id = ?", (doc_id,))
            conn.commit()
        return None

    @api.post("/upload")
    def api_upload(file: UploadFile = File(...)):
        # Staged in a private temp dir, never the watched inbox folder — writing
        # into `inbox` would race the background watcher, which would also pick
        # up the same file and process it concurrently.
        name = Path(file.filename or "").name
        if not is_supported(name):
            # Status key kept as "not_pdf" for frontend compatibility.
            return {"status": "not_pdf", "filename": name}

        with get_connection(db_path) as conn:
            with tempfile.TemporaryDirectory() as tmp_dir:
                staged = Path(tmp_dir) / name
                with staged.open("wb") as out:
                    out.write(file.file.read())
                try:
                    result = process_pdf(staged, cfg=cfg, conn=conn)
                except Exception as exc:
                    return {"status": "failed", "filename": name, "message": str(exc)}

        if result["status"] == "filed":
            worker.wake()
            return {
                "status": "filed",
                "filename": name,
                "doc_id": result["doc_id"],
                "dest": result["dest"],
                "detected_date": result["detected_date"],
                "category": result["category"],
            }
        if result["status"] == "duplicate":
            return {"status": "duplicate", "filename": name, "path": result["path"]}
        return {"status": result["status"], "filename": name}

    @api.post("/documents/bulk-ask-ai")
    def api_bulk_ask_ai(payload: BulkAskAiRequest):
        doc_ids = payload.doc_ids

        def _events():
            with get_connection(db_path) as conn:
                profiles = resolve_ai_profiles(cfg, conn)
                mode = get_ai_queue_settings(conn)["mode"]
                categories_cfg = cfg.get("categories", [])
                if not profiles:
                    for doc_id in doc_ids:
                        yield f"data: {json.dumps({'doc_id': doc_id, 'status': 'error', 'error': 'No AI profile is enabled. Enable one in Settings.'})}\n\n"
                    yield f"data: {json.dumps({'status': 'done'})}\n\n"
                    return
                for doc_id in doc_ids:
                    row = get_document_by_id(conn, doc_id)
                    if not row:
                        yield f"data: {json.dumps({'doc_id': doc_id, 'status': 'error', 'error': 'Document not found'})}\n\n"
                        continue
                    suggestion, error, model = run_suggestion_pool(
                        text=row["extracted_text"] or "",
                        filename=row["filename"],
                        categories=categories_cfg,
                        profiles=profiles,
                        mode=mode,
                    )
                    if not suggestion:
                        yield f"data: {json.dumps({'doc_id': doc_id, 'status': 'error', 'error': error or 'AI suggestion unavailable.'})}\n\n"
                    else:
                        yield f"data: {json.dumps({'doc_id': doc_id, 'status': 'suggested', 'suggestion': suggestion, 'profile': model})}\n\n"
            yield f"data: {json.dumps({'status': 'done'})}\n\n"

        return StreamingResponse(_events(), media_type="text/event-stream")

    def _reload_categories() -> None:
        # cfg is shared with the watcher and AI worker, so update it in place.
        cfg["categories"] = get_configured_categories(cfg_path)

    @api.get("/categories")
    def api_list_categories():
        configured = get_configured_categories(cfg_path)
        with get_connection(db_path) as conn:
            db_cats = list_categories(conn)
        return {"configured": configured, "db_only": sorted(set(db_cats) - set(configured))}

    @api.post("/categories", status_code=201)
    def api_add_category(payload: CategoryCreate):
        name = payload.name.strip()
        if not name:
            raise HTTPException(status_code=422, detail="Category name is required")
        added = add_configured_category(cfg_path, name)
        if not added:
            raise HTTPException(status_code=409, detail="Category already exists")
        _reload_categories()
        return {"name": name}

    @api.delete("/categories/{name}", status_code=204)
    def api_remove_category(name: str):
        removed = remove_configured_category(cfg_path, name)
        if not removed:
            raise HTTPException(status_code=404, detail="Category not found")
        _reload_categories()
        return None

    @api.get("/ai-profiles")
    def api_list_ai_profiles():
        with get_connection(db_path) as conn:
            ensure_ai_profiles_seeded(cfg, conn)
            rows = list_ai_profiles(conn)
        return [_profile_to_dict(r) for r in rows]

    @api.post("/ai-profiles", status_code=201)
    def api_create_ai_profile(payload: AiProfileCreate):
        name = payload.name.strip()
        if not name:
            raise HTTPException(status_code=422, detail="Profile name is required")
        if payload.provider == "custom" and not payload.base_url.strip():
            raise HTTPException(status_code=422, detail="Custom provider requires a Base URL")
        with get_connection(db_path) as conn:
            profile_id = insert_ai_profile(
                conn, name=name, provider=payload.provider, model=payload.model.strip(),
                base_url=payload.base_url.strip(), api_key=payload.api_key.strip(),
                timeout=payload.timeout, max_tokens=payload.max_tokens,
            )
            row = get_ai_profile(conn, profile_id)
        return _profile_to_dict(row)

    @api.patch("/ai-profiles/{profile_id}")
    def api_update_ai_profile(profile_id: int, payload: AiProfileUpdate):
        fields_set = payload.model_fields_set
        with get_connection(db_path) as conn:
            existing = get_ai_profile(conn, profile_id)
            if not existing:
                raise HTTPException(status_code=404, detail="AI profile not found")

            kwargs: dict = {}
            if "name" in fields_set:
                name = (payload.name or "").strip()
                if not name:
                    raise HTTPException(status_code=422, detail="Profile name is required")
                kwargs["name"] = name
            if "provider" in fields_set:
                kwargs["provider"] = payload.provider
            if "model" in fields_set:
                kwargs["model"] = (payload.model or "").strip()
            if "base_url" in fields_set:
                kwargs["base_url"] = (payload.base_url or "").strip()
            if "api_key" in fields_set and (payload.api_key or "").strip():
                kwargs["api_key"] = payload.api_key.strip()
            if "timeout" in fields_set:
                kwargs["timeout"] = payload.timeout
            if "max_tokens" in fields_set:
                kwargs["max_tokens"] = payload.max_tokens
            enabled = payload.is_active if "is_active" in fields_set else None

            resolved_provider = kwargs.get("provider", existing["provider"])
            resolved_base_url = kwargs.get("base_url", existing["base_url"])
            if resolved_provider == "custom" and not resolved_base_url.strip():
                raise HTTPException(status_code=422, detail="Custom provider requires a Base URL")

            if kwargs:
                update_ai_profile(conn, profile_id, **kwargs)
            if enabled is not None:
                set_ai_profile_enabled(conn, profile_id, enabled)
            row = get_ai_profile(conn, profile_id)
        return _profile_to_dict(row)

    @api.delete("/ai-profiles/{profile_id}", status_code=204)
    def api_delete_ai_profile(profile_id: int):
        with get_connection(db_path) as conn:
            existing = get_ai_profile(conn, profile_id)
            if not existing:
                raise HTTPException(status_code=404, detail="AI profile not found")
            delete_ai_profile(conn, profile_id)
        return None

    @api.post("/ai-profiles/{profile_id}/activate")
    def api_activate_ai_profile(profile_id: int):
        with get_connection(db_path) as conn:
            existing = get_ai_profile(conn, profile_id)
            if not existing:
                raise HTTPException(status_code=404, detail="AI profile not found")
            set_ai_profile_enabled(conn, profile_id, True)
            row = get_ai_profile(conn, profile_id)
        worker.wake()
        return _profile_to_dict(row)

    @api.post("/ai-profiles/{profile_id}/deactivate")
    def api_deactivate_ai_profile(profile_id: int):
        with get_connection(db_path) as conn:
            if not get_ai_profile(conn, profile_id):
                raise HTTPException(status_code=404, detail="AI profile not found")
            set_ai_profile_enabled(conn, profile_id, False)
            row = get_ai_profile(conn, profile_id)
        return _profile_to_dict(row)

    @api.post("/ai-profiles/reorder")
    def api_reorder_ai_profiles(payload: AiProfileReorder):
        with get_connection(db_path) as conn:
            reorder_ai_profiles(conn, payload.ids)
            rows = list_ai_profiles(conn)
        return [_profile_to_dict(r) for r in rows]

    @api.get("/ai/queue")
    def api_ai_queue():
        with get_connection(db_path) as conn:
            settings = get_ai_queue_settings(conn)
            counts = ai_queue_counts(conn, max_attempts=settings["max_attempts"])
        return {**counts, "settings": settings}

    @api.put("/ai/settings")
    def api_ai_settings(payload: AiQueueSettingsUpdate):
        if payload.mode is not None and payload.mode not in {"fallback", "round_robin", "consensus"}:
            raise HTTPException(status_code=422, detail="mode must be fallback, round_robin or consensus")
        if payload.max_attempts is not None and payload.max_attempts < 1:
            raise HTTPException(status_code=422, detail="max_attempts must be at least 1")
        with get_connection(db_path) as conn:
            set_ai_queue_settings(
                conn, mode=payload.mode, auto_apply=payload.auto_apply,
                background_enabled=payload.background_enabled, max_attempts=payload.max_attempts,
            )
            settings = get_ai_queue_settings(conn)
        worker.wake()
        return settings

    @api.post("/ai/retry-unsummarised")
    def api_ai_retry_unsummarised():
        with get_connection(db_path) as conn:
            count = reset_ai_retries(conn)
        worker.wake()
        return {"queued": count}

    @api.get("/checklists")
    def api_checklists():
        templates = merged_templates(cfg)
        with get_connection(db_path) as conn:
            assignments = get_checklist_assignments(conn)
            docs = list_documents_for_checklists(conn)
            # One entry per name regardless of case/spacing (merge duplicates on the People page).
            people = list({alias_key(p): p for p in reversed(list_person_names(conn))}.values())[::-1]
        return {
            "templates": [
                {"key": key, "label": tpl["label"], "extends": tpl["extends"],
                 "item_count": len(resolve_items([key], templates))}
                for key, tpl in templates.items()
            ],
            "people": people,
            "checklists": [
                build_checklist(person, [k for k in keys if k in templates], docs, templates)
                for person, keys in assignments.items()
            ],
        }

    @api.put("/checklists/assignment")
    def api_set_checklist_assignment(payload: ChecklistAssignment):
        person = payload.person.strip()
        if not person:
            raise HTTPException(status_code=422, detail="person is required")
        templates = merged_templates(cfg)
        unknown = [k for k in payload.templates if k not in templates]
        if unknown:
            raise HTTPException(status_code=422, detail=f"Unknown template(s): {', '.join(unknown)}")
        keys = list(dict.fromkeys(payload.templates))  # de-duplicate, keep order
        with get_connection(db_path) as conn:
            set_checklist_assignment(conn, person, keys)
        return {"person": person, "templates": keys}

    @api.get("/people")
    def api_people():
        with get_connection(db_path) as conn:
            return people_overview(conn)

    @api.post("/people/merge")
    def api_people_merge(payload: PeopleMerge):
        if not payload.canonical.strip():
            raise HTTPException(status_code=422, detail="canonical name is required")
        if not any(v.strip() for v in payload.variants):
            raise HTTPException(status_code=422, detail="pick at least one name to merge")
        with get_connection(db_path) as conn:
            return merge_people(conn, payload.variants, payload.canonical)

    @api.post("/people/merges/{merge_id}/undo")
    def api_people_undo(merge_id: int):
        with get_connection(db_path) as conn:
            result = undo_merge(conn, merge_id)
        if result is None:
            raise HTTPException(status_code=404, detail="Merge not found or already undone")
        return result

    @api.post("/ai-profiles/test")
    def api_test_ai_profile_draft(payload: AiProfileTestPayload):
        if payload.provider == "custom" and not payload.base_url.strip():
            return {"ok": False, "message": "Custom provider requires a Base URL."}
        ok, message = test_provider_connection({
            "provider": payload.provider, "model": payload.model, "base_url": payload.base_url,
            "api_key": payload.api_key, "timeout": payload.timeout, "max_tokens": payload.max_tokens,
        })
        return {"ok": ok, "message": message}

    @api.post("/ai-profiles/{profile_id}/test")
    def api_test_ai_profile(profile_id: int, payload: AiProfileTestPayload):
        with get_connection(db_path) as conn:
            existing = get_ai_profile(conn, profile_id)
        if not existing:
            raise HTTPException(status_code=404, detail="AI profile not found")
        if payload.provider == "custom" and not payload.base_url.strip():
            return {"ok": False, "message": "Custom provider requires a Base URL."}
        api_key = payload.api_key.strip() or existing["api_key"]
        ok, message = test_provider_connection({
            "provider": payload.provider, "model": payload.model, "base_url": payload.base_url,
            "api_key": api_key, "timeout": payload.timeout, "max_tokens": payload.max_tokens,
        })
        return {"ok": ok, "message": message}

    @api.get("/meta")
    def api_meta():
        return {"provider_defaults": PROVIDER_DEFAULTS, "default_settings": DEFAULT_AI_SETTINGS}

    app.include_router(api)

    # Built frontend assets (present in the Docker image after the Node build
    # stage; absent in local dev, where the Vite dev server is used instead).
    static_dir = Path(__file__).resolve().parent / "static"
    if static_dir.exists():
        assets_dir = static_dir / "assets"
        if assets_dir.exists():
            app.mount("/assets", StaticFiles(directory=assets_dir), name="assets")

        index_file = static_dir / "index.html"

        @app.get("/{full_path:path}")
        def spa_fallback(full_path: str):
            if full_path.startswith("api/"):
                raise HTTPException(status_code=404, detail="Not found")
            candidate = static_dir / full_path
            if full_path and candidate.is_file():
                return FileResponse(candidate)
            return FileResponse(index_file)

    return app
