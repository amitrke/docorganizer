"""People: find spellings of the same person in `documents.primary_person` and merge them.

Merging renames `primary_person` on the documents, remembers each old spelling as an alias
(so later AI results are normalised on write) and logs per-document old names so a merge
can be undone. Self-contained on purpose: database.update_document_fields imports
`canonical_person` from here.
"""
from __future__ import annotations

import json
import re
import sqlite3
from difflib import SequenceMatcher

FUZZY_RATIO = 0.85
_MULTI_RE = re.compile(r"[,;&/]|\band\b|\+", re.IGNORECASE)


def _tokens(name: str) -> list[str]:
    return re.sub(r"[^a-z0-9]+", " ", name.lower()).split()


def collapse(name: object) -> str:
    return " ".join(str(name or "").split())


def alias_key(name: object) -> str:
    return collapse(name).lower()


def is_multi_person(name: str) -> bool:
    """'Amit Kumar, Charu Kush' - several people in one value; never auto-grouped."""
    return bool(_MULTI_RE.search(name))


# --- write-time normalisation -------------------------------------------------------

def canonical_person(conn: sqlite3.Connection, name: str) -> str:
    """Map a person name to its canonical spelling: a merge alias wins, then the most common
    existing spelling that differs only by case/spacing, else the name itself (collapsed)."""
    name = collapse(name)
    if not name:
        return name
    key = alias_key(name)
    try:
        row = conn.execute("SELECT canonical FROM person_aliases WHERE alias_key = ?", (key,)).fetchone()
        if row:
            return row[0]
        row = conn.execute(
            "SELECT TRIM(primary_person) AS p, COUNT(*) AS c FROM documents "
            "WHERE LOWER(TRIM(primary_person)) = ? GROUP BY p ORDER BY c DESC, p LIMIT 1",
            (key,),
        ).fetchone()
    except sqlite3.OperationalError:
        return name  # tables not created yet (very old DB)
    return row[0] if row else name


# --- grouping ---------------------------------------------------------------------------

def _pick_canonical(variants: list[dict]) -> str:
    def score(v: dict):
        name = v["name"]
        mixed = name != name.upper() and name != name.lower()
        return (mixed, len(_tokens(name)), v["count"], len(name))

    return max(variants, key=score)["name"]


def suggest_groups(people: list[dict]) -> list[dict]:
    """Cluster likely-same names. `people` = [{"name", "count"}]. Returns groups of 2+ spellings.

    Linked when: same letters ignoring case/order/spacing ("KUMAR AMIT" ~ "Amit Kumar",
    "CHARUKUSH" ~ "Charu Kush"), a near-identical spelling (typos), or a single-word name that
    is part of exactly one fuller name ("Charu" -> "Charu Kush"). Multi-person values are skipped.
    """
    singles = [p for p in people if not is_multi_person(p["name"]) and _tokens(p["name"])]
    n = len(singles)
    parent = list(range(n))

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    def union(i: int, j: int) -> None:
        parent[find(i)] = find(j)

    keys = ["".join(sorted(_tokens(p["name"]))) for p in singles]
    for i in range(n):
        for j in range(i + 1, n):
            if keys[i] == keys[j]:
                union(i, j)
            elif (min(len(keys[i]), len(keys[j])) >= 6 and keys[i][:1] == keys[j][:1]
                  and SequenceMatcher(None, keys[i], keys[j]).ratio() >= FUZZY_RATIO):
                union(i, j)

    # One-word names that sit inside exactly one other cluster's fuller names.
    clusters: dict[int, list[int]] = {}
    for i in range(n):
        clusters.setdefault(find(i), []).append(i)
    for root, members in list(clusters.items()):
        if any(len(_tokens(singles[i]["name"])) > 1 for i in members):
            continue
        words = {_tokens(singles[i]["name"])[0] for i in members}
        hits = {
            other for other, others in clusters.items() if other != root
            and any(len(_tokens(singles[k]["name"])) > 1 and words & set(_tokens(singles[k]["name"]))
                    for k in others)
        }
        if len(hits) == 1:
            union(root, hits.pop())

    groups: dict[int, list[dict]] = {}
    for i in range(n):
        groups.setdefault(find(i), []).append(singles[i])
    result = []
    for variants in groups.values():
        if len(variants) < 2:
            continue
        variants = sorted(variants, key=lambda v: (-v["count"], v["name"].lower()))
        result.append({
            "canonical": _pick_canonical(variants),
            "variants": variants,
            "documents": sum(v["count"] for v in variants),
        })
    return sorted(result, key=lambda g: (-g["documents"], g["canonical"].lower()))


def people_overview(conn: sqlite3.Connection) -> dict:
    rows = conn.execute(
        "SELECT TRIM(primary_person) AS name, COUNT(*) AS count FROM documents "
        "WHERE primary_person IS NOT NULL AND TRIM(primary_person) != '' "
        "GROUP BY name ORDER BY name COLLATE NOCASE"
    ).fetchall()
    people = [{"name": r["name"], "count": r["count"], "multi": is_multi_person(r["name"])} for r in rows]
    merges = conn.execute(
        "SELECT m.id, m.canonical, m.created_at, "
        "(SELECT COUNT(*) FROM person_merge_log l WHERE l.merge_id = m.id) AS documents "
        "FROM person_merges m WHERE m.undone_at IS NULL ORDER BY m.id DESC LIMIT 10"
    ).fetchall()
    return {
        "people": people,
        "suggestions": suggest_groups([{"name": p["name"], "count": p["count"]} for p in people]),
        "merges": [dict(m) for m in merges],
    }


# --- merge / undo ---------------------------------------------------------------------------

def merge_people(conn: sqlite3.Connection, variants: list[str], canonical: str) -> dict:
    """Rename every document whose primary_person is one of `variants` to `canonical`."""
    canonical = collapse(canonical)
    if not canonical:
        raise ValueError("canonical name is required")
    olds = list(dict.fromkeys(collapse(v) for v in variants if collapse(v) and collapse(v) != canonical))
    cur = conn.execute("INSERT INTO person_merges(canonical) VALUES (?)", (canonical,))
    merge_id = cur.lastrowid

    updated = 0
    docs = conn.execute("SELECT id, primary_person FROM documents WHERE primary_person IS NOT NULL").fetchall()
    for old in olds:
        # Compare with collapsed whitespace, so "Amit  Kumar" (double space) is found too.
        for r in (d for d in docs if collapse(d["primary_person"]) == old):
            conn.execute("INSERT INTO person_merge_log(merge_id, doc_id, old_name, new_name) VALUES (?,?,?,?)",
                         (merge_id, r["id"], r["primary_person"], canonical))
            conn.execute("UPDATE documents SET primary_person = ? WHERE id = ?", (canonical, r["id"]))
            updated += 1
        if alias_key(old) != alias_key(canonical):
            conn.execute(
                "INSERT INTO person_aliases(alias_key, canonical, merge_id) VALUES (?,?,?) "
                "ON CONFLICT(alias_key) DO UPDATE SET canonical = excluded.canonical, merge_id = excluded.merge_id",
                (alias_key(old), canonical, merge_id),
            )

    # Aliases that pointed at a now-renamed spelling follow it; the canonical is never an alias.
    for old in olds:
        conn.execute("UPDATE person_aliases SET canonical = ? WHERE canonical = ?", (canonical, old))
    conn.execute("DELETE FROM person_aliases WHERE alias_key = ?", (alias_key(canonical),))

    _merge_assignments(conn, {alias_key(o) for o in olds}, canonical)
    conn.commit()
    return {"merge_id": merge_id, "canonical": canonical, "updated": updated}


def _merge_assignments(conn: sqlite3.Connection, old_keys: set[str], canonical: str) -> None:
    """Checklist assignments follow the merge: templates of all spellings are combined."""
    ckey = alias_key(canonical)
    rows = conn.execute("SELECT person, templates FROM checklist_assignments").fetchall()
    involved = [r for r in rows if alias_key(r["person"]) in old_keys or alias_key(r["person"]) == ckey]
    if not involved or all(r["person"] == canonical for r in involved):
        return
    templates: list[str] = []
    for r in involved:
        try:
            keys = json.loads(r["templates"])
        except (TypeError, json.JSONDecodeError):
            keys = []
        templates.extend(str(k) for k in keys if isinstance(keys, list))
    for r in involved:
        conn.execute("DELETE FROM checklist_assignments WHERE person = ?", (r["person"],))
    conn.execute("INSERT INTO checklist_assignments(person, templates) VALUES (?, ?)",
                 (canonical, json.dumps(list(dict.fromkeys(templates)))))


def undo_merge(conn: sqlite3.Connection, merge_id: int) -> dict | None:
    """Restore the old spellings of a merge. Documents edited since (no longer holding the
    merged name) are left alone. Checklist assignments are not split back out."""
    merge = conn.execute("SELECT id FROM person_merges WHERE id = ? AND undone_at IS NULL", (merge_id,)).fetchone()
    if not merge:
        return None
    restored = 0
    for r in conn.execute("SELECT doc_id, old_name, new_name FROM person_merge_log WHERE merge_id = ?",
                          (merge_id,)).fetchall():
        cur = conn.execute("UPDATE documents SET primary_person = ? WHERE id = ? AND primary_person = ?",
                           (r["old_name"], r["doc_id"], r["new_name"]))
        restored += cur.rowcount
    conn.execute("DELETE FROM person_aliases WHERE merge_id = ?", (merge_id,))
    conn.execute("DELETE FROM person_merge_log WHERE merge_id = ?", (merge_id,))
    conn.execute("UPDATE person_merges SET undone_at = strftime('%Y-%m-%dT%H:%M:%S', 'now') WHERE id = ?", (merge_id,))
    conn.commit()
    return {"merge_id": merge_id, "restored": restored}
