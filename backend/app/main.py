"""HTTP API and the single-port static workstation."""

from __future__ import annotations

import asyncio
import json
import socket
import time
from pathlib import Path
from urllib.parse import urlparse

from fastapi import FastAPI, File, HTTPException, Request, UploadFile
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from backend.app.agent import execute_run
from backend.app.analyst import answer as analyst_answer
from backend.app.brief import build_brief, render_html, render_markdown
from backend.app.controls import RunControl, ensure_control
from backend.app.config import (
    COLLECTOR_GROUPS,
    USER_AGENT,
    VERSION,
    effective_tor_proxy,
    frontend_dir,
    llm_configured,
    resolve_data_dir,
)
from backend.app.db import DB
from backend.app.diagnostics import run_diagnostics
from backend.app.evidence import build_graph, refresh_contradictions
from backend.app.extract import extract_text
from backend.app.forensics import (
    embedded_strings,
    error_level,
    hamming,
    phash_file,
    read_exif,
    read_pdf,
    read_text_file,
    run_ocr,
    save_ela,
    save_enhance,
)
from backend.app.http import HttpClient
from backend.app.ingest import attach_entities, store_manual_file, store_manual_text, store_tool_result
from backend.app.llm import LLMClient, apply_preset, public_presets
from backend.app.present import clean_excerpt, decorate
from backend.app.tools import INDEX, STORE_SKIP, catalog, run_tool
from backend.app.tools.infra import default_resolver
from backend.app.types import ToolContext
from backend.app.util import json_safe, utcnow

_TOR_CACHE = {"at": 0.0, "proxy": "", "value": None}
_MAX_UPLOAD = 20 * 1024 * 1024

CSP = (
    "default-src 'self'; "
    "img-src 'self' data: blob: https://tile.openstreetmap.org https://*.tile.openstreetmap.org "
    "https://server.arcgisonline.com https://gibs.earthdata.nasa.gov; "
    "style-src 'self' 'unsafe-inline'; script-src 'self'; font-src 'self'; "
    "connect-src 'self'; media-src 'self'; frame-src 'none'; object-src 'none'; base-uri 'self'"
)


class CollectIn(BaseModel):
    lead: str = Field(min_length=2, max_length=2000)
    budget: int = Field(default=8, ge=1, le=30)
    time_limit_sec: int = Field(default=180, ge=15, le=900)
    groups: list[str] = Field(default_factory=lambda: list(COLLECTOR_GROUPS))
    wait: bool = False


class TextIn(BaseModel):
    title: str = ""
    text: str = Field(min_length=1, max_length=200_000)


class UrlIn(BaseModel):
    url: str = Field(min_length=4, max_length=2000)


class CaseIn(BaseModel):
    title: str = Field(min_length=1, max_length=200)


class SettingsIn(BaseModel):
    llm_preset: str | None = None
    llm_base_url: str | None = None
    llm_model: str | None = None
    llm_api_key: str | None = None
    tor_socks_proxy: str | None = None
    searxng_url: str | None = None
    abusech_key: str | None = None
    opensanctions_key: str | None = None
    locale: str | None = None


class TestIn(BaseModel):
    llm_preset: str | None = None
    llm_base_url: str | None = None
    llm_model: str | None = None
    llm_api_key: str | None = None


class ToolIn(BaseModel):
    args: dict = Field(default_factory=dict)
    store: bool | None = None


class EvidenceIn(BaseModel):
    statement: str = Field(min_length=2, max_length=4000)
    status: str = "hypothesis"
    confidence: float = 0.4
    notes: str = ""
    indication_ids: list[str] = Field(min_length=1)
    quotes: dict[str, str] = Field(default_factory=dict)


class EvidencePatch(BaseModel):
    statement: str | None = None
    status: str | None = None
    confidence: float | None = None
    notes: str | None = None


class AnalystIn(BaseModel):
    question: str = Field(default="", max_length=4000)
    indication_ids: list[str] = Field(default_factory=list)
    evidence_ids: list[str] = Field(default_factory=list)


class PromoteIn(BaseModel):
    indication_id: str = Field(min_length=4, max_length=64)
    statement: str = ""
    status: str = "hypothesis"


def create_app(data_dir: Path | None = None, http: HttpClient | None = None, resolver=None, llm=None) -> FastAPI:
    folder = resolve_data_dir(data_dir)
    db = DB(folder / "vantage.db")
    app = FastAPI(title="Vantage", version=VERSION)
    app.state.db = db
    app.state.data_dir = folder
    app.state.http = http or HttpClient(db, USER_AGENT)
    app.state.resolver = resolver or default_resolver
    app.state.llm = llm
    app.state.tasks = set()
    app.state.controls = {}

    @app.middleware("http")
    async def headers(request: Request, call_next):
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Content-Security-Policy"] = CSP
        if request.url.path == "/" or request.url.path.startswith("/static"):
            response.headers["Cache-Control"] = "no-cache"
        return response

    @app.exception_handler(HTTPException)
    async def http_error(_request, exc: HTTPException):
        detail = exc.detail if isinstance(exc.detail, str) else json.dumps(exc.detail)
        return JSONResponse({"ok": False, "error": detail}, status_code=exc.status_code)

    @app.exception_handler(RequestValidationError)
    async def invalid(_request, _exc: RequestValidationError):
        return JSONResponse({"ok": False, "error": "invalid request"}, status_code=422)

    _routes(app)
    static = frontend_dir()
    if static.exists():
        app.mount("/static", StaticFiles(directory=static), name="static")
    return app


def _routes(app: FastAPI) -> None:
    @app.get("/api/health")
    def health():
        return {"ok": True, "name": "Vantage", "version": VERSION}

    @app.get("/")
    def index():
        page = frontend_dir() / "index.html"
        if not page.exists():
            raise HTTPException(404, "frontend is missing")
        return FileResponse(page)

    @app.get("/api/bootstrap")
    def bootstrap(request: Request):
        db: DB = request.app.state.db
        case = db.ensure_case()
        settings = db.get_settings()
        return {
            "version": VERSION,
            "case": case,
            "cases": db.list_cases(),
            "settings": _public_settings(settings),
            "presets": public_presets(),
            "groups": catalog(),
            "tor": probe_tor(effective_tor_proxy(settings)),
            "llm_ready": llm_configured(settings),
        }

    @app.get("/api/tor")
    def tor_status(request: Request):
        settings = request.app.state.db.get_settings()
        return probe_tor(effective_tor_proxy(settings), force=True)

    @app.post("/api/cases")
    def create_case(body: CaseIn, request: Request):
        return request.app.state.db.create_case(body.title)

    @app.patch("/api/cases/{case_id}")
    def rename_case(case_id: str, body: CaseIn, request: Request):
        _case(request, case_id)
        updated = request.app.state.db.rename_case(case_id, body.title)
        return updated

    @app.get("/api/cases/{case_id}/workspace")
    def workspace(case_id: str, request: Request):
        db: DB = request.app.state.db
        _case(request, case_id)
        return _workspace_payload(db, case_id)

    @app.get("/api/cases/{case_id}/graph")
    def graph(case_id: str, request: Request):
        _case(request, case_id)
        return build_graph(request.app.state.db, case_id)

    @app.post("/api/cases/{case_id}/collect")
    async def collect(case_id: str, body: CollectIn, request: Request):
        db: DB = request.app.state.db
        _case(request, case_id)
        groups = [group for group in body.groups if group in COLLECTOR_GROUPS]
        if not groups:
            raise HTTPException(400, _msg(request, "בחרו לפחות קבוצת מקורות אחת.", "Select at least one source group."))
        run = db.create_run(case_id, body.lead.strip(), body.budget, groups)
        request.app.state.controls[run["id"]] = RunControl(body.time_limit_sec)
        if body.wait:
            await execute_run(request.app.state, run["id"])
            return db.get_run(run["id"])
        task = asyncio.create_task(execute_run(request.app.state, run["id"]))
        request.app.state.tasks.add(task)
        task.add_done_callback(request.app.state.tasks.discard)
        return db.get_run(run["id"])

    @app.get("/api/runs/{run_id}")
    def get_run(run_id: str, request: Request):
        run = request.app.state.db.get_run(run_id)
        if not run:
            raise HTTPException(404, "run not found")
        return run

    @app.get("/api/runs/{run_id}/stream")
    async def stream_run(run_id: str, request: Request):
        db: DB = request.app.state.db
        if not db.get_run(run_id):
            raise HTTPException(404, "run not found")

        async def events():
            seen = 0
            while True:
                if await request.is_disconnected():
                    break
                current = db.get_run(run_id)
                if not current:
                    break
                for event in current["events"][seen:]:
                    yield "data: " + json.dumps(event, ensure_ascii=False) + "\n\n"
                seen = len(current["events"])
                if current["status"] in {"completed", "failed", "stopped"}:
                    yield "data: " + json.dumps(
                        {"kind": "status", "status": current["status"], "stop_reason": current.get("stop_reason") or ""},
                        ensure_ascii=False,
                    ) + "\n\n"
                    break
                await asyncio.sleep(0.35)

        return StreamingResponse(events(), media_type="text/event-stream", headers={"Cache-Control": "no-cache"})

    @app.post("/api/runs/{run_id}/pause")
    def pause_run(run_id: str, request: Request):
        return _control_run(request, run_id, "pause")

    @app.post("/api/runs/{run_id}/resume")
    def resume_run(run_id: str, request: Request):
        return _control_run(request, run_id, "resume")

    @app.post("/api/runs/{run_id}/stop")
    def stop_run(run_id: str, request: Request):
        return _control_run(request, run_id, "stop")

    @app.post("/api/cases/{case_id}/indications/text")
    def add_text(case_id: str, body: TextIn, request: Request):
        _case(request, case_id)
        return store_manual_text(request.app.state.db, case_id, body.title, body.text)

    @app.post("/api/cases/{case_id}/indications/url")
    async def add_url(case_id: str, body: UrlIn, request: Request):
        _case(request, case_id)
        ctx = _context(request)
        result = await run_tool("page_fetch", {"url": body.url.strip()}, ctx)
        if not result.ok:
            raise HTTPException(409, result.error or result.summary)
        stored = store_tool_result(
            request.app.state.db,
            case_id,
            result,
            run_id=None,
            origin="manual",
            data_dir=request.app.state.data_dir,
        )
        return stored

    @app.post("/api/cases/{case_id}/indications/file")
    async def add_file(case_id: str, request: Request, file: UploadFile = File(...)):
        _case(request, case_id)
        blob = await file.read()
        if len(blob) > _MAX_UPLOAD:
            raise HTTPException(413, _msg(request, "הקובץ גדול מדי.", "File is too large."))
        sniffed = _sniff(blob, file.filename or "")
        if not sniffed:
            raise HTTPException(415, _msg(request, "סוג הקובץ אינו נתמך.", "Unsupported file type."))
        mime, _ext = sniffed
        text = ""
        meta: dict = {}
        data_dir = request.app.state.data_dir
        # Write through the ingest helper after a temp inspection.
        if mime == "application/pdf":
            tmp = data_dir / "cache" / "upload-preview.pdf"
            tmp.write_bytes(blob)
            try:
                doc = read_pdf(tmp)
            finally:
                tmp.unlink(missing_ok=True)
            text = doc["text"]
            meta = {"document": {"metadata": doc["metadata"], "page_count": doc["page_count"], "tables": doc["tables"]}}
        elif mime.startswith("text/") or mime == "application/json":
            text = blob.decode("utf-8-sig", "replace")
            meta = {"document": {"bytes": len(blob)}}
        elif mime.startswith("image/"):
            tmp = data_dir / "cache" / "upload-preview.img"
            tmp.write_bytes(blob)
            try:
                exif = read_exif(tmp)
                meta["exif"] = exif
                meta["phash"] = format(phash_file(tmp), "x")
            finally:
                tmp.unlink(missing_ok=True)
            text = f"Image {file.filename or ''} {meta['exif'].get('width')}x{meta['exif'].get('height')}"
        return store_manual_file(
            request.app.state.db,
            case_id,
            data_dir,
            file.filename or "upload",
            blob,
            mime,
            text,
            meta,
        )

    @app.get("/api/indications/{indication_id}")
    def get_indication(indication_id: str, request: Request):
        row = request.app.state.db.get_indication(indication_id)
        if not row:
            raise HTTPException(404, "indication not found")
        return row

    @app.delete("/api/indications/{indication_id}")
    def delete_indication(indication_id: str, request: Request):
        row = request.app.state.db.delete_indication(indication_id)
        if not row:
            raise HTTPException(404, "indication not found")
        _unlink_media(request.app.state.data_dir, row.get("media_path") or "")
        ela = ((row.get("meta") or {}).get("ela")) or ""
        _unlink_media(request.app.state.data_dir, ela)
        return {"ok": True}

    @app.get("/api/indications/{indication_id}/file")
    def indication_file(indication_id: str, request: Request):
        row = _indication(request, indication_id)
        path = _safe_media(request.app.state.data_dir, row.get("media_path") or "")
        if path is None:
            raise HTTPException(404, "no file")
        return FileResponse(path, media_type=row.get("media_mime") or "application/octet-stream")

    @app.get("/api/indications/{indication_id}/exif")
    def indication_exif(indication_id: str, request: Request):
        row = _indication(request, indication_id)
        path = _safe_media(request.app.state.data_dir, row.get("media_path") or "")
        if path is None or not (row.get("media_mime") or "").startswith("image/"):
            raise HTTPException(404, "not an image")
        data = read_exif(path)
        meta = dict(row.get("meta") or {})
        meta["exif"] = data
        request.app.state.db.update_meta(indication_id, meta)
        return data

    @app.get("/api/indications/{indication_id}/ela.png")
    def indication_ela(indication_id: str, request: Request):
        row = _indication(request, indication_id)
        path = _safe_media(request.app.state.data_dir, row.get("media_path") or "")
        if path is None:
            raise HTTPException(404, "not an image")
        rel = f"media/{indication_id}-ela.png"
        dest = request.app.state.data_dir / rel
        save_ela(path, dest)
        meta = dict(row.get("meta") or {})
        meta["ela"] = rel
        request.app.state.db.update_meta(indication_id, meta)
        return FileResponse(dest, media_type="image/png")

    @app.get("/api/indications/{indication_id}/enhance.png")
    def indication_enhance(indication_id: str, request: Request, mode: str = "luma"):
        row = _indication(request, indication_id)
        path = _safe_media(request.app.state.data_dir, row.get("media_path") or "")
        if path is None or not (row.get("media_mime") or "").startswith("image/"):
            raise HTTPException(404, "not an image")
        chosen = "edge" if mode == "edge" else "luma"
        rel = f"media/{indication_id}-{chosen}.png"
        dest = request.app.state.data_dir / rel
        save_enhance(path, dest, chosen)
        return FileResponse(dest, media_type="image/png")

    @app.get("/api/indications/{indication_id}/strings")
    def indication_strings(indication_id: str, request: Request):
        row = _indication(request, indication_id)
        path = _safe_media(request.app.state.data_dir, row.get("media_path") or "")
        if path is None:
            blob = (row.get("text") or "").encode("utf-8")
        else:
            blob = path.read_bytes()[:2_000_000]
        return {"strings": embedded_strings(blob)}

    @app.post("/api/indications/{indication_id}/ocr")
    def indication_ocr(indication_id: str, request: Request):
        row = _indication(request, indication_id)
        path = _safe_media(request.app.state.data_dir, row.get("media_path") or "")
        if path is None:
            raise HTTPException(404, "not an image")
        result = run_ocr(path)
        meta = dict(row.get("meta") or {})
        meta["ocr"] = result
        request.app.state.db.update_meta(indication_id, meta)
        if result.get("text"):
            attach_entities(request.app.state.db, row["case_id"], indication_id, extract_text(result["text"]).entities)
        return result

    @app.get("/api/indications/{indication_id}/document")
    def indication_document(indication_id: str, request: Request):
        row = _indication(request, indication_id)
        mime = row.get("media_mime") or ""
        path = _safe_media(request.app.state.data_dir, row.get("media_path") or "")
        if path is None:
            text = row.get("text") or ""
            extracted = extract_text(text)
            return {"metadata": {}, "text": text, "page_count": 1, "tables": [], "entities": extracted.entities, "dates": extracted.dates}
        if mime == "application/pdf" or path.suffix.lower() == ".pdf":
            doc = read_pdf(path)
        elif mime.startswith("text/") or mime == "application/json" or path.suffix.lower() in {".txt", ".csv", ".json"}:
            doc = read_text_file(path, mime or "text/plain")
        else:
            raise HTTPException(404, "not a document")
        extracted = extract_text(doc.get("text") or "")
        doc["entities"] = extracted.entities
        doc["dates"] = extracted.dates
        return doc

    @app.get("/api/cases/{case_id}/duplicates")
    def duplicates(case_id: str, request: Request):
        _case(request, case_id)
        db: DB = request.app.state.db
        images = []
        for brief in db.list_indications(case_id):
            if not brief.get("has_media"):
                continue
            full = db.get_indication(brief["id"])
            if not full or not (full.get("media_mime") or "").startswith("image/"):
                continue
            ph = (full.get("meta") or {}).get("phash")
            path = _safe_media(request.app.state.data_dir, full.get("media_path") or "")
            if ph is None and path is not None:
                ph = format(phash_file(path), "x")
                meta = dict(full.get("meta") or {})
                meta["phash"] = ph
                db.update_meta(full["id"], meta)
            if not ph:
                continue
            images.append({"id": full["id"], "title": full["title"], "phash": int(str(ph), 16)})
        pairs = []
        for i, left in enumerate(images):
            for right in images[i + 1 :]:
                distance = hamming(left["phash"], right["phash"])
                if distance <= 10:
                    pairs.append(
                        {
                            "a": left["id"],
                            "b": right["id"],
                            "a_title": left["title"],
                            "b_title": right["title"],
                            "distance": distance,
                        }
                    )
        return {"pairs": pairs}

    @app.post("/api/cases/{case_id}/tools/{name}")
    async def invoke_tool(case_id: str, name: str, body: ToolIn, request: Request):
        _case(request, case_id)
        if name not in INDEX:
            raise HTTPException(404, "unknown tool")
        result = await run_tool(name, body.args or {}, _context(request))
        store = body.store if body.store is not None else name not in STORE_SKIP
        indication = None
        if store and result.ok:
            stored = store_tool_result(
                request.app.state.db,
                case_id,
                result,
                run_id=None,
                origin="analyst",
                data_dir=request.app.state.data_dir,
            )
            if stored:
                indication = _brief_from_full(stored["indication"])
        payload = result.as_public()
        payload["facts"] = json_safe(result.facts)
        payload["rows"] = json_safe(result.rows)
        payload["indication"] = indication
        if indication and indication.get("has_media"):
            payload["media_url"] = f"/api/indications/{indication['id']}/file"
        return payload

    @app.post("/api/indications/{indication_id}/investigate")
    async def investigate(indication_id: str, body: CollectIn, request: Request):
        row = _indication(request, indication_id)
        lead = row.get("source_url") or row.get("title") or (row.get("text") or "")[:500]
        started = CollectIn(lead=lead, budget=body.budget, groups=body.groups, wait=body.wait)
        return await collect(row["case_id"], started, request)

    @app.post("/api/cases/{case_id}/evidence")
    def create_evidence(case_id: str, body: EvidenceIn, request: Request):
        db: DB = request.app.state.db
        _case(request, case_id)
        _check_indications(db, case_id, body.indication_ids)
        confidence = min(1.0, max(0.0, body.confidence))
        try:
            created = db.create_evidence(
                case_id,
                body.statement,
                body.status,
                confidence,
                body.notes,
                body.indication_ids,
                body.quotes,
                actor="human",
            )
        except PermissionError as exc:
            raise HTTPException(403, str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        locale = db.get_settings().get("locale") or "he"
        contradictions = refresh_contradictions(db, case_id, locale)
        return {"evidence": created, "contradictions": contradictions}

    @app.post("/api/cases/{case_id}/evidence/promote")
    def promote_indication(case_id: str, body: PromoteIn, request: Request):
        db: DB = request.app.state.db
        _case(request, case_id)
        if body.status == "manual":
            raise HTTPException(403, "manual verification can only be set by the analyst")
        row = db.get_indication(body.indication_id)
        if not row or row["case_id"] != case_id:
            raise HTTPException(400, "indication is not in this case")
        statement = (body.statement or "").strip() or clean_excerpt(row) or (row.get("title") or "")
        statement = " ".join(statement.split())
        if len(statement) < 2:
            statement = row.get("title") or "indication"
        status = body.status if body.status in {"hypothesis", "supported", "contradicted"} else "hypothesis"
        try:
            created = db.create_evidence(
                case_id,
                statement[:4000],
                status,
                0.45,
                "",
                [body.indication_id],
                {},
                actor="human",
            )
        except PermissionError as exc:
            raise HTTPException(403, str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        locale = db.get_settings().get("locale") or "he"
        contradictions = refresh_contradictions(db, case_id, locale)
        return {"evidence": created, "contradictions": contradictions}

    @app.patch("/api/evidence/{evidence_id}")
    def patch_evidence(evidence_id: str, body: EvidencePatch, request: Request):
        db: DB = request.app.state.db
        current = db.get_evidence(evidence_id)
        if not current:
            raise HTTPException(404, "evidence not found")
        fields = body.model_dump(exclude_none=True)
        if "confidence" in fields:
            fields["confidence"] = min(1.0, max(0.0, float(fields["confidence"])))
        try:
            updated = db.update_evidence(evidence_id, "human", **fields)
        except PermissionError as exc:
            raise HTTPException(403, str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        locale = db.get_settings().get("locale") or "he"
        contradictions = refresh_contradictions(db, updated["case_id"], locale)
        return {"evidence": updated, "contradictions": contradictions}

    @app.post("/api/cases/{case_id}/contradictions/scan")
    def scan(case_id: str, request: Request):
        db: DB = request.app.state.db
        _case(request, case_id)
        locale = db.get_settings().get("locale") or "he"
        return {"contradictions": refresh_contradictions(db, case_id, locale)}

    @app.post("/api/cases/{case_id}/analyst")
    async def analyst(case_id: str, body: AnalystIn, request: Request):
        db: DB = request.app.state.db
        _case(request, case_id)
        settings = db.get_settings()
        llm = request.app.state.llm if request.app.state.llm is not None else LLMClient(settings)
        groups = set(COLLECTOR_GROUPS)
        try:
            return await analyst_answer(
                db,
                case_id,
                body.question,
                body.indication_ids,
                body.evidence_ids,
                llm,
                settings.get("locale") or "he",
                groups,
            )
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(502, str(exc)) from exc

    @app.get("/api/cases/{case_id}/brief")
    def case_brief(case_id: str, request: Request, format: str = "html"):
        db: DB = request.app.state.db
        case = _case(request, case_id)
        locale = db.get_settings().get("locale") or "he"
        payload = build_brief(case, _workspace_payload(db, case_id), build_graph(db, case_id), locale)
        if format == "md":
            body = render_markdown(payload)
            return Response(body, media_type="text/markdown; charset=utf-8")
        body = render_html(payload)
        return Response(body, media_type="text/html; charset=utf-8")

    @app.post("/api/diagnostics")
    async def diagnostics(request: Request):
        db: DB = request.app.state.db
        settings = dict(db.get_settings())
        settings["effective_tor_proxy"] = effective_tor_proxy(settings)
        return await run_diagnostics(request.app.state.http, settings)

    @app.get("/api/settings")
    def get_settings(request: Request):
        settings = request.app.state.db.get_settings()
        return _public_settings(settings)

    @app.put("/api/settings")
    def put_settings(body: SettingsIn, request: Request):
        db: DB = request.app.state.db
        current = db.get_settings()
        patch = body.model_dump(exclude_unset=True)
        if "locale" in patch and patch["locale"] not in {"he", "en"}:
            raise HTTPException(400, "locale must be he or en")
        preset = patch.get("llm_preset", current.get("llm_preset") or "")
        base = patch.get("llm_base_url", current.get("llm_base_url") or "")
        model = patch.get("llm_model", current.get("llm_model") or "")
        if "llm_preset" in patch or "llm_base_url" in patch or "llm_model" in patch:
            base, model = apply_preset(preset or "", base or "", model or "")
            patch["llm_preset"] = preset or ""
            patch["llm_base_url"] = base
            patch["llm_model"] = model
        updated = db.update_settings(patch)
        return _public_settings(updated)

    @app.post("/api/settings/test")
    async def test_settings(body: TestIn, request: Request):
        current = request.app.state.db.get_settings()
        trial = dict(current)
        if body.llm_preset is not None:
            trial["llm_preset"] = body.llm_preset
        if body.llm_base_url is not None:
            trial["llm_base_url"] = body.llm_base_url
        if body.llm_model is not None:
            trial["llm_model"] = body.llm_model
        if body.llm_api_key:
            trial["llm_api_key"] = body.llm_api_key
        base, model = apply_preset(trial.get("llm_preset") or "", trial.get("llm_base_url") or "", trial.get("llm_model") or "")
        trial["llm_base_url"] = base
        trial["llm_model"] = model
        client = LLMClient(trial)
        if not client.configured() and trial.get("llm_preset") != "ollama":
            return {"ok": False, "error": _msg(request, "חסרים כתובת, מודל או מפתח.", "Base URL, model, or API key is missing.")}
        return await client.test_connection()

    @app.get("/api/settings/ollama-models")
    async def ollama_models(request: Request):
        settings = dict(request.app.state.db.get_settings())
        if not settings.get("llm_base_url"):
            settings["llm_base_url"] = "http://localhost:11434/v1"
            settings["llm_preset"] = "ollama"
        models = await LLMClient(settings).list_models()
        return {"models": models}


def _workspace_payload(db: DB, case_id: str) -> dict:
    indications = db.list_indications(case_id)
    evidence = db.list_evidence(case_id)
    contradictions = db.list_contradictions(case_id)
    entities = db.list_entities(case_id)
    links = db.list_entity_links(case_id)
    decorate(indications, entities, links, evidence)
    return {
        "indications": indications,
        "evidence": evidence,
        "contradictions": contradictions,
        "runs": db.list_runs(case_id),
        "counts": {
            "indications": len(indications),
            "entities": len(entities),
            "evidence": len(evidence),
            "contradictions": len(contradictions),
        },
    }


def _control_run(request: Request, run_id: str, action: str) -> dict:
    db: DB = request.app.state.db
    run = db.get_run(run_id)
    if not run:
        raise HTTPException(404, "run not found")
    if run["status"] not in {"queued", "running", "paused"}:
        return {"ok": False, "status": run["status"]}
    control = ensure_control(request.app.state, run_id)
    if action == "pause":
        control.request_pause()
        db.set_run_status(run_id, "paused")
        return {"ok": True, "status": "paused"}
    if action == "resume":
        control.request_resume()
        db.set_run_status(run_id, "running")
        return {"ok": True, "status": "running"}
    control.request_stop()
    return {"ok": True, "status": "stopping"}


def _context(request: Request) -> ToolContext:
    db: DB = request.app.state.db
    settings = db.get_settings()
    return ToolContext(
        http=request.app.state.http,
        settings=settings,
        data_dir=request.app.state.data_dir,
        resolver=request.app.state.resolver,
        locale=settings.get("locale") or "he",
    )


def _case(request: Request, case_id: str) -> dict:
    row = request.app.state.db.get_case(case_id)
    if not row:
        raise HTTPException(404, "case not found")
    return row


def _indication(request: Request, indication_id: str) -> dict:
    row = request.app.state.db.get_indication(indication_id)
    if not row:
        raise HTTPException(404, "indication not found")
    return row


def _check_indications(db: DB, case_id: str, ids: list[str]) -> None:
    for indication_id in ids:
        row = db.get_indication(indication_id)
        if not row or row["case_id"] != case_id:
            raise HTTPException(400, "indication is not in this case")


def _msg(request: Request, he: str, en: str) -> str:
    locale = request.app.state.db.get_settings().get("locale") or "he"
    return he if locale == "he" else en


def _public_settings(settings: dict) -> dict:
    key = settings.get("llm_api_key") or ""
    return {
        "llm_preset": settings.get("llm_preset") or "",
        "llm_base_url": settings.get("llm_base_url") or "",
        "llm_model": settings.get("llm_model") or "",
        "has_api_key": bool(key),
        "api_key_last4": key[-4:] if len(key) >= 4 else "",
        "tor_socks_proxy": settings.get("tor_socks_proxy") or "",
        "effective_tor_proxy": effective_tor_proxy(settings),
        "searxng_url": settings.get("searxng_url") or "",
        "has_abusech_key": bool(settings.get("abusech_key")),
        "has_opensanctions_key": bool(settings.get("opensanctions_key")),
        "locale": settings.get("locale") or "he",
        "llm_ready": llm_configured(settings),
    }


def probe_tor(proxy: str, force: bool = False) -> dict:
    now = time.monotonic()
    if not force and _TOR_CACHE["value"] is not None and _TOR_CACHE["proxy"] == proxy and now - _TOR_CACHE["at"] < 5:
        return _TOR_CACHE["value"]
    if not proxy:
        value = {"mode": "clearnet", "proxy": "", "reachable": False, "detail": "no proxy configured"}
    else:
        parsed = urlparse(proxy)
        host = parsed.hostname or "127.0.0.1"
        port = parsed.port or 9050
        try:
            with socket.create_connection((host, port), 0.4):
                value = {"mode": "connected", "proxy": proxy, "reachable": True, "detail": "SOCKS port is open"}
        except OSError as exc:
            value = {"mode": "clearnet", "proxy": proxy, "reachable": False, "detail": type(exc).__name__}
    _TOR_CACHE["at"] = now
    _TOR_CACHE["proxy"] = proxy
    _TOR_CACHE["value"] = value
    return value


def _sniff(data: bytes, filename: str) -> tuple[str, str] | None:
    suffix = Path(filename).suffix.lower()
    if suffix in {".html", ".htm", ".exe", ".js", ".svg"}:
        return None
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png", ".png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg", ".jpg"
    if data.startswith(b"RIFF") and len(data) >= 12 and data[8:12] == b"WEBP":
        return "image/webp", ".webp"
    if data.startswith(b"%PDF"):
        return "application/pdf", ".pdf"
    if suffix in {".txt", ".csv", ".json"} and _looks_text(data):
        if suffix == ".csv":
            return "text/csv", ".csv"
        if suffix == ".json":
            return "application/json", ".json"
        return "text/plain", ".txt"
    return None


def _looks_text(data: bytes) -> bool:
    sample = data[:4000]
    if b"\x00" in sample:
        return False
    try:
        sample.decode("utf-8")
    except UnicodeDecodeError:
        return False
    lowered = sample[:200].lstrip().lower()
    if lowered.startswith(b"<!doctype") or lowered.startswith(b"<html") or lowered.startswith(b"<script"):
        return False
    return True


def _safe_media(data_dir: Path, relative: str) -> Path | None:
    if not relative or relative.startswith("/") or ".." in Path(relative).parts:
        return None
    root = Path(data_dir).resolve()
    path = (root / relative).resolve()
    if not path.is_relative_to(root) or not path.is_file():
        return None
    return path


def _unlink_media(data_dir: Path, relative: str) -> None:
    path = _safe_media(data_dir, relative)
    if path is not None:
        path.unlink(missing_ok=True)


def _brief_from_full(row: dict | None) -> dict | None:
    if not row:
        return None
    data = dict(row)
    text = data.pop("text", "") or ""
    data["preview"] = text[:500]
    data["text_len"] = len(text)
    return data


app = create_app()
