"""Persist tool results and manual material into the indication pool."""

from __future__ import annotations

import json
from pathlib import Path

from backend.app.extract import extract_text, normalize
from backend.app.types import ToolResult
from backend.app.util import json_safe, new_id, sha256_bytes, sha256_text, utcnow


def store_tool_result(db, case_id: str, result: ToolResult, *, run_id: str | None, origin: str, data_dir: Path) -> dict | None:
    if not result.ok:
        return None
    text = _render_text(result)
    if not text.strip() and not result.rows and not result.facts and not result.media:
        return None
    if result.media:
        digest = sha256_bytes(result.media[0])
    else:
        digest = sha256_text(text if text else result.title)
    source = result.source_url or ""
    existing = db.find_duplicate(case_id, source, digest)
    if existing:
        return {"indication": existing, "duplicate": True}
    extracted = extract_text(text)
    entities = _merge_entities(extracted.entities, result.entities)
    ind_id = new_id()
    media_path = ""
    media_mime = ""
    if result.media:
        blob, mime = result.media
        ext = _ext_for_mime(mime)
        rel = f"media/{ind_id}{ext}"
        dest = Path(data_dir) / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(blob)
        media_path = rel
        media_mime = mime
        digest = sha256_bytes(blob)
    meta = {
        "summary": result.summary,
        "facts": result.facts or {},
        "rows": (result.rows or [])[:80],
        "attributes": result.attributes or {},
        "dates": extracted.dates,
        "blocked_onions": result.blocked_onions or [],
    }
    provenance = {
        "tool": result.tool,
        "origin": origin,
        "run_id": run_id,
        "source_url": source,
        "retrieved_at": utcnow(),
        "sha256_of": "file_bytes" if result.media else "archived_text",
    }
    record = {
        "id": ind_id,
        "case_id": case_id,
        "run_id": run_id,
        "title": (result.title or result.tool)[:240],
        "kind": result.tool,
        "source_url": source,
        "source_tool": result.tool,
        "collected_at": utcnow(),
        "sha256": digest,
        "text": text,
        "media_path": media_path,
        "media_mime": media_mime,
        "provenance_json": json.dumps(json_safe(provenance), ensure_ascii=False),
        "meta_json": json.dumps(json_safe(meta), ensure_ascii=False),
        "origin": origin,
    }
    db.insert_indication(record)
    _attach(db, case_id, ind_id, entities, result.relations)
    return {"indication": db.get_indication(ind_id), "duplicate": False}


def store_manual_text(db, case_id: str, title: str, text: str, kind: str = "field_note") -> dict:
    text = text or ""
    digest = sha256_text(text)
    source = ""
    existing = db.find_duplicate(case_id, source, digest)
    if existing and existing["kind"] == kind:
        return {"indication": existing, "duplicate": True}
    extracted = extract_text(text)
    ind_id = new_id()
    meta = {"dates": extracted.dates, "attributes": {}, "facts": {}, "rows": []}
    provenance = {"tool": kind, "origin": "manual", "retrieved_at": utcnow(), "sha256_of": "archived_text"}
    record = {
        "id": ind_id,
        "case_id": case_id,
        "run_id": None,
        "title": (title or "הערת שטח")[:240],
        "kind": kind,
        "source_url": "",
        "source_tool": kind,
        "collected_at": utcnow(),
        "sha256": digest,
        "text": text,
        "media_path": "",
        "media_mime": "",
        "provenance_json": json.dumps(provenance, ensure_ascii=False),
        "meta_json": json.dumps(json_safe(meta), ensure_ascii=False),
        "origin": "manual",
    }
    db.insert_indication(record)
    _attach(db, case_id, ind_id, extracted.entities, [])
    return {"indication": db.get_indication(ind_id), "duplicate": False}


def store_manual_file(db, case_id: str, data_dir: Path, filename: str, blob: bytes, mime: str, text: str, meta: dict) -> dict:
    digest = sha256_bytes(blob)
    existing = db.find_duplicate(case_id, "", digest)
    if existing:
        return {"indication": existing, "duplicate": True}
    ind_id = new_id()
    ext = Path(filename).suffix.lower()[:8] or _ext_for_mime(mime)
    if ext not in {".png", ".jpg", ".jpeg", ".webp", ".pdf", ".txt", ".csv", ".json"}:
        ext = _ext_for_mime(mime)
    rel = f"media/{ind_id}{ext}"
    dest = Path(data_dir) / rel
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(blob)
    extracted = extract_text(text)
    meta = dict(meta or {})
    meta.setdefault("dates", extracted.dates)
    meta["original_name"] = filename
    provenance = {
        "tool": "file_upload",
        "origin": "manual",
        "retrieved_at": utcnow(),
        "sha256_of": "file_bytes",
        "original_name": filename,
    }
    record = {
        "id": ind_id,
        "case_id": case_id,
        "run_id": None,
        "title": filename[:240] or "קובץ",
        "kind": "file",
        "source_url": "",
        "source_tool": "file_upload",
        "collected_at": utcnow(),
        "sha256": digest,
        "text": text or "",
        "media_path": rel,
        "media_mime": mime,
        "provenance_json": json.dumps(json_safe(provenance), ensure_ascii=False),
        "meta_json": json.dumps(json_safe(meta), ensure_ascii=False),
        "origin": "manual",
    }
    db.insert_indication(record)
    entities = list(extracted.entities)
    coord = (meta.get("exif") or {}).get("coordinate")
    if coord and len(coord) == 2:
        entities.append({"type": "coordinate", "value": f"{coord[0]:.5f},{coord[1]:.5f}"})
    _attach(db, case_id, ind_id, entities, [])
    return {"indication": db.get_indication(ind_id), "duplicate": False}


def attach_entities(db, case_id: str, indication_id: str, entities: list[dict]) -> None:
    _attach(db, case_id, indication_id, entities, [])


def _attach(db, case_id: str, indication_id: str, entities: list[dict], relations: list[dict]) -> None:
    ids = {}
    for entity in entities:
        etype = entity.get("type") or ""
        value = str(entity.get("value") or "").strip()
        if not etype or not value:
            continue
        try:
            normalize(etype, value)
        except (ValueError, IndexError):
            continue
        eid = db.upsert_entity(case_id, etype, value)
        db.link_entity(eid, indication_id)
        ids[(etype, normalize(etype, value))] = eid
    for rel in relations or []:
        try:
            src = db.upsert_entity(case_id, rel["src_type"], str(rel["src"]))
            dst = db.upsert_entity(case_id, rel["dst_type"], str(rel["dst"]))
        except (KeyError, ValueError):
            continue
        db.link_entity(src, indication_id)
        db.link_entity(dst, indication_id)
        db.add_relation(case_id, src, dst, rel.get("rel") or "related", indication_id, rel.get("note") or "")


def _merge_entities(extracted: list[dict], extra: list[dict]) -> list[dict]:
    out = []
    seen = set()
    for entity in list(extra or []) + list(extracted or []):
        etype = entity.get("type")
        value = str(entity.get("value") or "").strip()
        if not etype or not value:
            continue
        try:
            key = (etype, normalize(etype, value))
        except (ValueError, IndexError):
            continue
        if key in seen:
            continue
        seen.add(key)
        out.append({"type": etype, "value": value})
    return out


def _render_text(result: ToolResult) -> str:
    if result.text and result.text.strip():
        return result.text.strip()[:100_000]
    parts = []
    if result.summary:
        parts.append(result.summary.strip())
    if result.facts:
        for key, value in result.facts.items():
            rendered = value if isinstance(value, str) else json.dumps(json_safe(value), ensure_ascii=False)
            parts.append(f"{key}: {rendered}")
    if result.rows:
        for row in result.rows[:40]:
            if isinstance(row, dict):
                parts.append(" | ".join(f"{k}={v}" for k, v in row.items() if k != "tags"))
    return "\n".join(parts)[:100_000]


def _ext_for_mime(mime: str) -> str:
    mime = (mime or "").lower()
    if "png" in mime:
        return ".png"
    if "webp" in mime:
        return ".webp"
    if "jpeg" in mime or "jpg" in mime:
        return ".jpg"
    if "pdf" in mime:
        return ".pdf"
    if "json" in mime:
        return ".json"
    if "csv" in mime:
        return ".csv"
    return ".txt"
