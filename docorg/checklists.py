"""Document checklists: which documents a person should have, and whether they are in date.

Templates are plain data and compose through ``extends`` (e.g. a work-permit holder
extends a worker, who extends a person). Documents are matched to checklist items by
their ``document_type`` or by keywords in the filename, then judged by ``expiry_date``.

The built-in templates are only a starting point. Requirements differ per person and
change over time, so users can add or override templates under ``checklists.templates``
in the config file, and should verify against official sources.
"""
from __future__ import annotations

import re
from datetime import date

# Item fields: id, label, types (exact document_type matches), keywords (substring of
# filename/document_type), expires (needs a valid expiry date), warn_days.
BUILTIN_TEMPLATES: dict[str, dict] = {
    "person": {
        "label": "Person — identity documents",
        "extends": [],
        "items": [
            {"id": "passport", "label": "Passport", "types": ["passport"], "keywords": ["passport"],
             "expires": True, "warn_days": 180},
            {"id": "government_id", "label": "Government photo ID (e.g. driver's licence)",
             "types": ["driver licence", "driver license", "drivers license", "driver s license",
                       "government id", "photo id", "identity card", "id card"],
             "keywords": ["driverslicense", "driver licen", "drivers licen", "driver s licen", "photo id"],
             "expires": True, "warn_days": 60},
            {"id": "birth_certificate", "label": "Birth certificate",
             "types": ["birth certificate", "certificate of birth", "certificate of live birth"],
             "keywords": ["birth cert", "birthcert", "certificate of birth", "certificate of live birth"],
             "expires": False},
        ],
    },
    "worker": {
        "label": "Worker — employment documents",
        "extends": ["person"],
        "items": [
            {"id": "employment_letter", "label": "Employment letter",
             "types": ["employment letter", "offer letter", "job offer"],
             "keywords": ["employment letter", "offer letter", "job offer"], "expires": False},
            {"id": "pay_stub", "label": "Pay stub",
             "types": ["pay stub", "paystub", "payslip", "pay slip"],
             "keywords": ["paystub", "pay stub", "payslip", "pay slip"], "expires": False},
            {"id": "tax_slip", "label": "Annual tax slip (T4 / W-2)",
             "types": ["t4", "w 2", "tax slip"], "keywords": ["t4", "w2", "w 2"], "expires": False},
        ],
    },
    "canada_resident": {
        "label": "Canada — resident basics",
        "extends": ["person"],
        "items": [
            {"id": "sin_confirmation", "label": "SIN confirmation",
             "types": ["sin confirmation", "social insurance number", "sin letter", "sin card"],
             "keywords": ["sin confirmation", "sin application", "sin card", "social insurance"],
             "expires": False},
            {"id": "health_card", "label": "Provincial health card",
             "types": ["health card", "health insurance card"],
             "keywords": ["health card", "healthcard"], "expires": True, "warn_days": 60},
            {"id": "proof_of_address", "label": "Proof of address",
             "types": ["proof of address", "utility bill", "lease", "rental agreement"],
             "keywords": ["proof of address", "utility bill", "lease"], "expires": False},
        ],
    },
    "canada_work_permit": {
        "label": "Canada — work permit holder",
        "extends": ["canada_resident", "worker"],
        "items": [
            {"id": "work_permit", "label": "Work permit",
             "types": ["work permit"], "keywords": ["work permit", "workpermit"],
             "expires": True, "warn_days": 120},
        ],
    },
    "us_resident": {
        "label": "United States — resident basics",
        "extends": ["person"],
        "items": [
            {"id": "ssn", "label": "Social Security card (SSN)",
             "types": ["ssn", "ssn card", "social security card", "social security number"],
             "keywords": ["ssn", "social security card", "social security number"], "expires": False},
        ],
    },
    "india_resident": {
        "label": "India — resident basics",
        "extends": ["person"],
        "items": [
            {"id": "aadhaar", "label": "Aadhaar card",
             "types": ["aadhaar", "aadhaar card", "aadhar", "aadhar card"],
             "keywords": ["aadhaar", "aadhar", "adhaar"], "expires": False},
        ],
    },
}

DEFAULT_WARN_DAYS = 90

STATUS_ORDER = {"expired": 0, "missing": 1, "undated": 2, "expiring": 3, "valid": 4}


def norm(value: object) -> str:
    """Lowercase, strip punctuation/underscores so 'Driver's_Licence' ~ 'driver s licence'."""
    return re.sub(r"[^a-z0-9]+", " ", str(value or "").lower()).strip()


def merged_templates(cfg: dict | None = None) -> dict[str, dict]:
    """Built-in templates overlaid with any user templates from config."""
    templates = {k: dict(v) for k, v in BUILTIN_TEMPLATES.items()}
    custom = ((cfg or {}).get("checklists") or {}).get("templates") or {}
    if isinstance(custom, dict):
        for key, tpl in custom.items():
            if isinstance(tpl, dict):
                templates[str(key)] = {
                    "label": str(tpl.get("label") or key),
                    "extends": [str(e) for e in (tpl.get("extends") or [])],
                    "items": [i for i in (tpl.get("items") or []) if isinstance(i, dict) and i.get("id")],
                }
    return templates


def resolve_items(keys: list[str], templates: dict[str, dict]) -> list[dict]:
    """Flatten the templates (and everything they extend) into one de-duplicated item list.

    Parents come before children; when two templates define the same item id, the one
    defined lower in the hierarchy (the child) wins. Unknown keys and cycles are ignored.
    """
    items: dict[str, dict] = {}
    visiting: set[str] = set()
    done: set[str] = set()

    def visit(key: str) -> None:
        if key in done or key in visiting or key not in templates:
            return
        visiting.add(key)
        tpl = templates[key]
        for parent in tpl.get("extends", []):
            visit(parent)
        for item in tpl.get("items", []):
            items[item["id"]] = {**item, "template": key}
        visiting.discard(key)
        done.add(key)

    for key in keys:
        visit(key)
    return list(items.values())


def person_matches(doc_person: object, person: str) -> bool:
    """Names match when equal, or one's words are all contained in the other's."""
    a, b = norm(doc_person).split(), norm(person).split()
    if not a or not b:
        return False
    shorter, longer = (a, b) if len(a) <= len(b) else (b, a)
    return set(shorter) <= set(longer)


def doc_matches_item(doc, item: dict) -> bool:
    doc_type = norm(doc["document_type"])
    types = {norm(t) for t in item.get("types", [])}
    if doc_type and doc_type in types:
        return True
    haystack = f"{norm(doc['filename'])} {doc_type}"
    # A keyword must start at a word boundary so "t4" matches "T4 2025" but not "format4".
    return any(
        norm(k) and re.search(r"(?<![a-z0-9])" + re.escape(norm(k)), haystack)
        for k in item.get("keywords", [])
    )


def _parse_date(value: object) -> date | None:
    try:
        return date.fromisoformat(str(value)[:10]) if value else None
    except ValueError:
        return None


def _doc_ref(doc) -> dict:
    return {
        "id": doc["id"],
        "filename": doc["filename"],
        "expiry_date": doc["expiry_date"],
        "archived": doc["archived_at"] is not None,
    }


def evaluate_item(item: dict, docs: list, today: date) -> dict:
    """Status of one item given the person's documents.

    valid / expiring / expired apply to items that expire; "undated" means a matching
    document exists but has no expiry date to check; "missing" means nothing matched.
    """
    matches = [d for d in docs if doc_matches_item(d, item)]
    # Every matching file, newest expiry first, so the UI can show prior passports etc.
    ordered = sorted(matches, key=lambda d: (str(d["expiry_date"] or ""), d["id"]), reverse=True)
    base = {"id": item["id"], "label": item["label"], "template": item.get("template"),
            "expires": bool(item.get("expires")), "matches": len(matches),
            "documents": [_doc_ref(d) for d in ordered]}
    if not matches:
        return {**base, "status": "missing", "days_left": None, "document": None}

    newest = max(matches, key=lambda d: (str(d["detected_date"] or ""), d["id"]))
    if not item.get("expires"):
        return {**base, "status": "valid", "days_left": None, "document": _doc_ref(newest)}

    dated = [(d, _parse_date(d["expiry_date"])) for d in matches]
    dated = [(d, e) for d, e in dated if e]
    if not dated:
        return {**base, "status": "undated", "days_left": None, "document": _doc_ref(newest)}

    # A renewed document supersedes an older one: judge by the latest expiry.
    best, expiry = max(dated, key=lambda pair: pair[1])
    days_left = (expiry - today).days
    warn = int(item.get("warn_days", DEFAULT_WARN_DAYS))
    status = "expired" if days_left < 0 else "expiring" if days_left <= warn else "valid"
    return {**base, "status": status, "days_left": days_left, "document": _doc_ref(best)}


def build_checklist(person: str, template_keys: list[str], all_docs: list,
                    templates: dict[str, dict], today: date | None = None) -> dict:
    today = today or date.today()
    docs = [d for d in all_docs if person_matches(d["primary_person"], person)]
    results = [evaluate_item(i, docs, today) for i in resolve_items(template_keys, templates)]
    summary = {status: 0 for status in STATUS_ORDER}
    for r in results:
        summary[r["status"]] += 1
    return {
        "person": person,
        "templates": template_keys,
        "summary": summary,
        "document_count": len(docs),
        "items": results,
    }
