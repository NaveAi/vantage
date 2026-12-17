"""SQLite storage for cases, indications, evidence, and the HTTP cache."""

from __future__ import annotations

import json
import sqlite3
import threading
from pathlib import Path

from backend.app.config import DEFAULT_SETTINGS
from backend.app.extract import normalize
from backend.app.util import json_safe, new_id, utcnow

_SCHEMA = """
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS cases (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS runs (
    id TEXT PRIMARY KEY,
    case_id TEXT NOT NULL,
    lead TEXT NOT NULL,
    budget INTEGER NOT NULL,
    status TEXT NOT NULL,
    groups_json TEXT NOT NULL,
    error TEXT,
    created_at TEXT NOT NULL,
    finished_at TEXT
);
CREATE TABLE IF NOT EXISTS events (
    id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL,
    seq INTEGER NOT NULL,
    kind TEXT NOT NULL,
    tool TEXT,
    args_json TEXT,
    reasoning TEXT,
    output_preview TEXT,
    ok INTEGER,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS indications (
    id TEXT PRIMARY KEY,
    case_id TEXT NOT NULL,
    run_id TEXT,
    title TEXT NOT NULL,
    kind TEXT NOT NULL,
    source_url TEXT,
    source_tool TEXT,
    collected_at TEXT NOT NULL,
    sha256 TEXT NOT NULL,
    text TEXT,
    media_path TEXT,
    media_mime TEXT,
    provenance_json TEXT NOT NULL,
    meta_json TEXT NOT NULL,
    origin TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS entities (
    id TEXT PRIMARY KEY,
    case_id TEXT NOT NULL,
    etype TEXT NOT NULL,
    value TEXT NOT NULL,
    norm TEXT NOT NULL,
    UNIQUE(case_id, etype, norm)
);
CREATE TABLE IF NOT EXISTS entity_links (
    entity_id TEXT NOT NULL,
    indication_id TEXT NOT NULL,
    PRIMARY KEY (entity_id, indication_id)
);
CREATE TABLE IF NOT EXISTS relations (
    id TEXT PRIMARY KEY,
    case_id TEXT NOT NULL,
    src_entity TEXT NOT NULL,
    dst_entity TEXT NOT NULL,
    rel TEXT NOT NULL,
    indication_id TEXT,
    note TEXT
);
CREATE TABLE IF NOT EXISTS evidence (
    id TEXT PRIMARY KEY,
    case_id TEXT NOT NULL,
    statement TEXT NOT NULL,
    status TEXT NOT NULL,
    confidence REAL NOT NULL,
    notes TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    actor TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS evidence_sources (
    evidence_id TEXT NOT NULL,
    indication_id TEXT NOT NULL,
    quote TEXT,
    PRIMARY KEY (evidence_id, indication_id)
);
CREATE TABLE IF NOT EXISTS contradictions (
    id TEXT PRIMARY KEY,
    case_id TEXT NOT NULL,
    left_id TEXT NOT NULL,
    right_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    reason TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS http_cache (
    cache_key TEXT PRIMARY KEY,
    stored_at REAL NOT NULL,
    ttl REAL NOT NULL,
    status INTEGER,
    final_url TEXT,
    content_type TEXT,
    body BLOB
);
CREATE INDEX IF NOT EXISTS idx_ind_case ON indications(case_id, collected_at);
CREATE INDEX IF NOT EXISTS idx_events_run ON events(run_id, seq);
CREATE INDEX IF NOT EXISTS idx_ent_case ON entities(case_id, etype);
CREATE INDEX IF NOT EXISTS idx_ev_case ON evidence(case_id);
"""

EVIDENCE_STATUSES = {"hypothesis", "supported", "contradicted", "manual"}


def _loads(value: str | None, fallback):
    if not value:
        return fallback
    try:
        return json.loads(value)
    except json.JSONDecodeError:
        return fallback


class DB:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(self.path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.executescript(_SCHEMA)
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA busy_timeout=3000")
            self._conn.commit()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def _one(self, sql: str, args: tuple = ()):
        with self._lock:
            row = self._conn.execute(sql, args).fetchone()
            return dict(row) if row else None

    def _all(self, sql: str, args: tuple = ()):
        with self._lock:
            return [dict(row) for row in self._conn.execute(sql, args).fetchall()]

    def _exec(self, sql: str, args: tuple = ()):
        with self._lock:
            self._conn.execute(sql, args)
            self._conn.commit()

    # ----- settings -----
    def get_settings(self) -> dict:
        rows = self._all("SELECT key, value FROM settings")
        data = dict(DEFAULT_SETTINGS)
        for row in rows:
            if row["key"] in data:
                data[row["key"]] = row["value"]
        return data

    def update_settings(self, patch: dict) -> dict:
        current = self.get_settings()
        with self._lock:
            for key, value in patch.items():
                if key not in DEFAULT_SETTINGS or value is None:
                    continue
                current[key] = str(value)
                self._conn.execute(
                    "INSERT INTO settings(key, value) VALUES(?, ?) "
                    "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                    (key, current[key]),
                )
            self._conn.commit()
        return current

    # ----- cases -----
    def create_case(self, title: str) -> dict:
        cid = new_id()
        now = utcnow()
        self._exec("INSERT INTO cases(id, title, created_at) VALUES(?, ?, ?)", (cid, title.strip() or "תיק פתוח", now))
        return {"id": cid, "title": title.strip() or "תיק פתוח", "created_at": now}

    def list_cases(self) -> list[dict]:
        return self._all("SELECT id, title, created_at FROM cases ORDER BY created_at DESC")

    def get_case(self, case_id: str) -> dict | None:
        return self._one("SELECT id, title, created_at FROM cases WHERE id=?", (case_id,))

    def rename_case(self, case_id: str, title: str) -> dict | None:
        self._exec("UPDATE cases SET title=? WHERE id=?", (title.strip(), case_id))
        return self.get_case(case_id)

    def ensure_case(self) -> dict:
        existing = self.list_cases()
        if existing:
            return existing[0]
        return self.create_case("תיק פתוח")

    # ----- runs -----
    def create_run(self, case_id: str, lead: str, budget: int, groups: list[str]) -> dict:
        rid = new_id()
        now = utcnow()
        self._exec(
            "INSERT INTO runs(id, case_id, lead, budget, status, groups_json, created_at) VALUES(?, ?, ?, ?, ?, ?, ?)",
            (rid, case_id, lead, budget, "queued", json.dumps(groups, ensure_ascii=False), now),
        )
        return self.get_run(rid)

    def set_run_status(self, run_id: str, status: str, error: str | None = None) -> None:
        finished = utcnow() if status in {"completed", "failed", "stopped"} else None
        if error is None:
            self._exec(
                "UPDATE runs SET status=?, finished_at=COALESCE(?, finished_at) WHERE id=?",
                (status, finished, run_id),
            )
            return
        self._exec(
            "UPDATE runs SET status=?, error=?, finished_at=COALESCE(?, finished_at) WHERE id=?",
            (status, error, finished, run_id),
        )

    def add_event(
        self,
        run_id: str,
        kind: str,
        *,
        tool: str | None = None,
        args: dict | None = None,
        reasoning: str | None = None,
        preview: str | None = None,
        ok: bool | None = None,
    ) -> dict:
        eid = new_id()
        now = utcnow()
        with self._lock:
            seq = self._conn.execute("SELECT COALESCE(MAX(seq), 0) + 1 FROM events WHERE run_id=?", (run_id,)).fetchone()[0]
            self._conn.execute(
                "INSERT INTO events(id, run_id, seq, kind, tool, args_json, reasoning, output_preview, ok, created_at) "
                "VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    eid,
                    run_id,
                    seq,
                    kind,
                    tool,
                    json.dumps(json_safe(args or {}), ensure_ascii=False),
                    reasoning,
                    preview,
                    None if ok is None else int(bool(ok)),
                    now,
                ),
            )
            self._conn.commit()
        return {"id": eid, "seq": seq, "kind": kind, "created_at": now}

    def get_run(self, run_id: str) -> dict | None:
        row = self._one("SELECT * FROM runs WHERE id=?", (run_id,))
        if not row:
            return None
        events = self._all("SELECT * FROM events WHERE run_id=? ORDER BY seq", (run_id,))
        return _present_run(row, events)

    def list_runs(self, case_id: str, limit: int = 15) -> list[dict]:
        rows = self._all(
            "SELECT * FROM runs WHERE case_id=? ORDER BY created_at DESC LIMIT ?",
            (case_id, limit),
        )
        return [_present_run(row, []) for row in rows]

    # ----- indications -----
    def find_duplicate(self, case_id: str, source_url: str, digest: str) -> dict | None:
        row = self._one(
            "SELECT * FROM indications WHERE case_id=? AND IFNULL(source_url,'')=? AND sha256=?",
            (case_id, source_url or "", digest),
        )
        return _present_indication(row, brief=False) if row else None

    def insert_indication(self, record: dict) -> dict:
        self._exec(
            "INSERT INTO indications(id, case_id, run_id, title, kind, source_url, source_tool, collected_at, "
            "sha256, text, media_path, media_mime, provenance_json, meta_json, origin) "
            "VALUES(:id, :case_id, :run_id, :title, :kind, :source_url, :source_tool, :collected_at, "
            ":sha256, :text, :media_path, :media_mime, :provenance_json, :meta_json, :origin)",
            record,
        )
        return self.get_indication(record["id"])

    def get_indication(self, indication_id: str) -> dict | None:
        row = self._one("SELECT * FROM indications WHERE id=?", (indication_id,))
        return _present_indication(row, brief=False) if row else None

    def list_indications(self, case_id: str, limit: int = 500) -> list[dict]:
        rows = self._all(
            "SELECT * FROM indications WHERE case_id=? ORDER BY collected_at DESC LIMIT ?",
            (case_id, limit),
        )
        return [_present_indication(row, brief=True) for row in rows]

    def update_indication_fields(self, indication_id: str, **fields) -> None:
        allowed = {"meta_json", "text", "media_path", "media_mime", "title"}
        sets = []
        args = []
        for key, value in fields.items():
            if key not in allowed:
                continue
            sets.append(f"{key}=?")
            args.append(value)
        if not sets:
            return
        args.append(indication_id)
        self._exec(f"UPDATE indications SET {', '.join(sets)} WHERE id=?", tuple(args))

    def update_meta(self, indication_id: str, meta: dict) -> None:
        self.update_indication_fields(indication_id, meta_json=json.dumps(json_safe(meta), ensure_ascii=False))

    def delete_indication(self, indication_id: str) -> dict | None:
        row = self.get_indication(indication_id)
        if not row:
            return None
        with self._lock:
            linked = [
                r[0]
                for r in self._conn.execute(
                    "SELECT entity_id FROM entity_links WHERE indication_id=?", (indication_id,)
                ).fetchall()
            ]
            self._conn.execute("DELETE FROM entity_links WHERE indication_id=?", (indication_id,))
            self._conn.execute("DELETE FROM relations WHERE indication_id=?", (indication_id,))
            self._conn.execute("DELETE FROM evidence_sources WHERE indication_id=?", (indication_id,))
            self._conn.execute("DELETE FROM indications WHERE id=?", (indication_id,))
            for eid in linked:
                left = self._conn.execute("SELECT 1 FROM entity_links WHERE entity_id=? LIMIT 1", (eid,)).fetchone()
                used = self._conn.execute(
                    "SELECT 1 FROM relations WHERE src_entity=? OR dst_entity=? LIMIT 1", (eid, eid)
                ).fetchone()
                if not left and not used:
                    self._conn.execute("DELETE FROM entities WHERE id=?", (eid,))
            self._conn.commit()
        return row

    # ----- entities -----
    def upsert_entity(self, case_id: str, etype: str, value: str) -> str:
        norm = normalize(etype, value)
        with self._lock:
            row = self._conn.execute(
                "SELECT id FROM entities WHERE case_id=? AND etype=? AND norm=?",
                (case_id, etype, norm),
            ).fetchone()
            if row:
                return row[0]
            eid = new_id()
            self._conn.execute(
                "INSERT INTO entities(id, case_id, etype, value, norm) VALUES(?, ?, ?, ?, ?)",
                (eid, case_id, etype, value.strip(), norm),
            )
            self._conn.commit()
            return eid

    def link_entity(self, entity_id: str, indication_id: str) -> None:
        self._exec(
            "INSERT OR IGNORE INTO entity_links(entity_id, indication_id) VALUES(?, ?)",
            (entity_id, indication_id),
        )

    def add_relation(self, case_id: str, src: str, dst: str, rel: str, indication_id: str | None, note: str = "") -> None:
        if src == dst:
            return
        self._exec(
            "INSERT INTO relations(id, case_id, src_entity, dst_entity, rel, indication_id, note) VALUES(?, ?, ?, ?, ?, ?, ?)",
            (new_id(), case_id, src, dst, rel, indication_id, note),
        )

    def list_entities(self, case_id: str) -> list[dict]:
        return self._all("SELECT id, case_id, etype, value, norm FROM entities WHERE case_id=?", (case_id,))

    def list_entity_links(self, case_id: str) -> list[dict]:
        return self._all(
            "SELECT l.entity_id, l.indication_id FROM entity_links l "
            "JOIN entities e ON e.id=l.entity_id WHERE e.case_id=?",
            (case_id,),
        )

    def list_relations(self, case_id: str) -> list[dict]:
        return self._all(
            "SELECT id, src_entity, dst_entity, rel, indication_id, note FROM relations WHERE case_id=?",
            (case_id,),
        )

    # ----- evidence -----
    def create_evidence(
        self,
        case_id: str,
        statement: str,
        status: str,
        confidence: float,
        notes: str,
        indication_ids: list[str],
        quotes: dict | None,
        actor: str,
    ) -> dict:
        if status not in EVIDENCE_STATUSES:
            raise ValueError("unknown evidence status")
        if status == "manual" and actor != "human":
            raise PermissionError("manual verification can only be set by the analyst")
        eid = new_id()
        now = utcnow()
        with self._lock:
            self._conn.execute(
                "INSERT INTO evidence(id, case_id, statement, status, confidence, notes, created_at, updated_at, actor) "
                "VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (eid, case_id, statement.strip(), status, float(confidence), notes or "", now, now, actor),
            )
            for iid in indication_ids:
                quote = ""
                if quotes and iid in quotes:
                    quote = str(quotes[iid])[:500]
                self._conn.execute(
                    "INSERT OR IGNORE INTO evidence_sources(evidence_id, indication_id, quote) VALUES(?, ?, ?)",
                    (eid, iid, quote),
                )
            self._conn.commit()
        return self.get_evidence(eid)

    def update_evidence(self, evidence_id: str, actor: str, **fields) -> dict:
        current = self.get_evidence(evidence_id)
        if not current:
            raise KeyError(evidence_id)
        status = fields.get("status", current["status"])
        if status not in EVIDENCE_STATUSES:
            raise ValueError("unknown evidence status")
        if status == "manual" and actor != "human":
            raise PermissionError("manual verification can only be set by the analyst")
        statement = fields.get("statement", current["statement"]).strip()
        confidence = float(fields.get("confidence", current["confidence"]))
        notes = fields.get("notes", current["notes"]) or ""
        now = utcnow()
        self._exec(
            "UPDATE evidence SET statement=?, status=?, confidence=?, notes=?, updated_at=?, actor=? WHERE id=?",
            (statement, status, confidence, notes, now, actor, evidence_id),
        )
        return self.get_evidence(evidence_id)

    def get_evidence(self, evidence_id: str) -> dict | None:
        row = self._one("SELECT * FROM evidence WHERE id=?", (evidence_id,))
        if not row:
            return None
        sources = self._all(
            "SELECT indication_id, quote FROM evidence_sources WHERE evidence_id=?",
            (evidence_id,),
        )
        return _present_evidence(row, sources)

    def list_evidence(self, case_id: str) -> list[dict]:
        rows = self._all("SELECT * FROM evidence WHERE case_id=? ORDER BY updated_at DESC", (case_id,))
        out = []
        for row in rows:
            sources = self._all(
                "SELECT indication_id, quote FROM evidence_sources WHERE evidence_id=?",
                (row["id"],),
            )
            out.append(_present_evidence(row, sources))
        return out

    def replace_contradictions(self, case_id: str, items: list[dict]) -> list[dict]:
        now = utcnow()
        with self._lock:
            self._conn.execute("DELETE FROM contradictions WHERE case_id=?", (case_id,))
            for item in items:
                self._conn.execute(
                    "INSERT INTO contradictions(id, case_id, left_id, right_id, kind, reason, created_at) "
                    "VALUES(?, ?, ?, ?, ?, ?, ?)",
                    (new_id(), case_id, item["left_id"], item["right_id"], item["kind"], item["reason"], now),
                )
            self._conn.commit()
        return self.list_contradictions(case_id)

    def list_contradictions(self, case_id: str) -> list[dict]:
        return self._all(
            "SELECT id, left_id, right_id, kind, reason, created_at FROM contradictions WHERE case_id=? ORDER BY created_at",
            (case_id,),
        )

    # ----- http cache -----
    def cache_get(self, key: str) -> dict | None:
        import time

        row = self._one("SELECT * FROM http_cache WHERE cache_key=?", (key,))
        if not row:
            return None
        if time.time() > row["stored_at"] + row["ttl"]:
            self._exec("DELETE FROM http_cache WHERE cache_key=?", (key,))
            return None
        return row

    def cache_set(self, key: str, status: int, final_url: str, content_type: str, body: bytes, ttl: float) -> None:
        import time

        with self._lock:
            self._conn.execute(
                "INSERT INTO http_cache(cache_key, stored_at, ttl, status, final_url, content_type, body) "
                "VALUES(?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(cache_key) DO UPDATE SET stored_at=excluded.stored_at, ttl=excluded.ttl, "
                "status=excluded.status, final_url=excluded.final_url, content_type=excluded.content_type, body=excluded.body",
                (key, time.time(), ttl, status, final_url, content_type, body),
            )
            count = self._conn.execute("SELECT COUNT(*) FROM http_cache").fetchone()[0]
            if count > 2000:
                self._conn.execute(
                    "DELETE FROM http_cache WHERE cache_key IN (SELECT cache_key FROM http_cache ORDER BY stored_at LIMIT 200)"
                )
            self._conn.commit()


def _present_run(row: dict, events: list[dict]) -> dict:
    presented = []
    for event in events:
        presented.append(
            {
                "id": event["id"],
                "seq": event["seq"],
                "kind": event["kind"],
                "tool": event["tool"],
                "args": _loads(event.get("args_json"), {}),
                "reasoning": event.get("reasoning") or "",
                "preview": event.get("output_preview") or "",
                "ok": None if event.get("ok") is None else bool(event["ok"]),
                "created_at": event["created_at"],
            }
        )
    return {
        "id": row["id"],
        "case_id": row["case_id"],
        "lead": row["lead"],
        "budget": row["budget"],
        "status": row["status"],
        "groups": _loads(row.get("groups_json"), []),
        "error": row.get("error"),
        "created_at": row["created_at"],
        "finished_at": row.get("finished_at"),
        "steps_done": sum(1 for event in presented if event["kind"] == "tool_result"),
        "stop_reason": next((event["reasoning"] for event in reversed(presented) if event["kind"] == "done"), ""),
        "events": presented,
    }


def _present_indication(row: dict, brief: bool) -> dict:
    text = row.get("text") or ""
    meta = _loads(row.get("meta_json"), {})
    provenance = _loads(row.get("provenance_json"), {})
    if brief and isinstance(meta.get("rows"), list) and len(meta["rows"]) > 6:
        meta = dict(meta)
        meta["rows_total"] = len(meta["rows"])
        meta["rows"] = meta["rows"][:6]
    data = {
        "id": row["id"],
        "case_id": row["case_id"],
        "run_id": row.get("run_id"),
        "title": row["title"],
        "kind": row["kind"],
        "source_url": row.get("source_url") or "",
        "source_tool": row.get("source_tool") or "",
        "collected_at": row["collected_at"],
        "sha256": row["sha256"],
        "media_path": row.get("media_path") or "",
        "media_mime": row.get("media_mime") or "",
        "has_media": bool(row.get("media_path")),
        "provenance": provenance,
        "meta": meta,
        "origin": row.get("origin") or "",
        "text_len": len(text),
    }
    if brief:
        data["preview"] = text[:500]
    else:
        data["text"] = text
        data["preview"] = text[:500]
    return data


def _present_evidence(row: dict, sources: list[dict]) -> dict:
    return {
        "id": row["id"],
        "case_id": row["case_id"],
        "statement": row["statement"],
        "status": row["status"],
        "confidence": row["confidence"],
        "notes": row.get("notes") or "",
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
        "actor": row["actor"],
        "sources": [{"indication_id": s["indication_id"], "quote": s.get("quote") or ""} for s in sources],
    }
