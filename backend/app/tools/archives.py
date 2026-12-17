"""Wayback Machine and Common Crawl index."""

from __future__ import annotations

from backend.app.parsers import clean_html, latest_commoncrawl, parse_cdx, parse_commoncrawl_index
from backend.app.sanitize import sanitize_text
from backend.app.tools.util import http_failure, readable, require
from backend.app.types import ToolSpec, fail_result, ok_result


async def wayback_recover(ctx, url: str) -> dict:
    """Pull the newest clean Wayback snapshot of a gated URL."""
    cdx_url = "https://web.archive.org/cdx/search/cdx"
    resp = await ctx.http.request(
        "GET",
        cdx_url,
        params={
            "url": url,
            "output": "json",
            "fl": "timestamp,original,statuscode,mimetype,length",
            "filter": "statuscode:200",
            "limit": "15",
            "collapse": "digest",
        },
        timeout=18,
        cache_ttl=21600,
        min_interval=0.2,
        headers={"Accept": "application/json"},
    )
    if not resp.ok:
        return {"ok": False, "text": "", "snapshot": "", "error": resp.error or f"HTTP {resp.status}"}
    try:
        rows = parse_cdx(resp.json())
    except ValueError:
        return {"ok": False, "text": "", "snapshot": "", "error": "Wayback CDX returned non-JSON"}
    if not rows:
        return {"ok": False, "text": "", "snapshot": "", "error": "no archived snapshot"}
    chosen = rows[-1]
    for row in reversed(rows):
        mime = str(row.get("mimetype") or "")
        if "html" in mime or "text" in mime or not mime:
            chosen = row
            break
    timestamp = chosen.get("timestamp") or ""
    original = chosen.get("original") or url
    if original and not str(original).startswith("http"):
        original = "http://" + str(original)
    if not timestamp or not original:
        return {"ok": False, "text": "", "snapshot": "", "error": "snapshot index was incomplete"}
    snapshot_url = f"https://web.archive.org/web/{timestamp}id_/{original}"
    snap = await ctx.http.request(
        "GET",
        snapshot_url,
        timeout=18,
        max_bytes=1_000_000,
        cache_ttl=86400,
        min_interval=0.2,
        headers={"Accept": "text/html,text/plain"},
    )
    if not snap.ok or not snap.text:
        return {"ok": False, "text": "", "snapshot": snapshot_url, "error": snap.error or f"HTTP {snap.status}"}
    if "html" in (snap.headers.get("content-type") or "") or snap.text.lstrip()[:15].lower().startswith(("<!doctype", "<html")):
        text = clean_html(snap.text, snapshot_url)["text"]
    else:
        text = sanitize_text(snap.text, 40_000)
    if not text.strip():
        return {"ok": False, "text": "", "snapshot": snapshot_url, "error": "archived snapshot had no text"}
    return {"ok": True, "text": text, "snapshot": snapshot_url, "error": ""}


async def wayback_search(args: dict, ctx):
    target = require(args, "url")
    if not target:
        return fail_result("wayback_search", "missing url")
    cdx_url = "https://web.archive.org/cdx/search/cdx"
    resp = await ctx.http.request(
        "GET",
        cdx_url,
        params={
            "url": target,
            "output": "json",
            "fl": "timestamp,original,statuscode,mimetype,length",
            "filter": "statuscode:200",
            "limit": "15",
            "collapse": "digest",
        },
        timeout=25,
        cache_ttl=21600,
        min_interval=0.8,
        headers={"Accept": "application/json"},
    )
    failed = http_failure("wayback_search", resp, cdx_url)
    if failed:
        return failed
    try:
        rows = parse_cdx(resp.json())
    except ValueError:
        return fail_result("wayback_search", "Wayback CDX returned non-JSON", source_url=resp.url)
    archive_text = ""
    snapshot_url = ""
    if rows:
        chosen = rows[-1]
        for row in reversed(rows):
            mime = str(row.get("mimetype") or "")
            if "html" in mime or "text" in mime or not mime:
                chosen = row
                break
        timestamp = chosen.get("timestamp") or ""
        original = chosen.get("original") or target
        if original and not str(original).startswith("http"):
            original = "http://" + str(original)
        if timestamp and original:
            snapshot_url = f"https://web.archive.org/web/{timestamp}id_/{original}"
            snap = await ctx.http.request(
                "GET",
                snapshot_url,
                timeout=25,
                max_bytes=1_000_000,
                cache_ttl=86400,
                min_interval=0.5,
                headers={"Accept": "text/html,text/plain"},
            )
            if snap.ok and snap.text:
                if "html" in (snap.headers.get("content-type") or "") or snap.text.lstrip()[:15].lower().startswith(("<!doctype", "<html")):
                    archive_text = clean_html(snap.text, snapshot_url)["text"]
                else:
                    archive_text = sanitize_text(snap.text, 40_000)
    intro = f"Wayback index for {target}. {len(rows)} snapshots."
    if archive_text:
        intro += " Archived text was pulled into the case."
    elif rows:
        intro += " Snapshot text could not be retrieved; the index is still stored."
    return ok_result(
        "wayback_search",
        f"Wayback {target}",
        f"{len(rows)} snapshots",
        text=readable(rows, intro=intro) + ("\n\n" + archive_text if archive_text else ""),
        source_url=snapshot_url or resp.url,
        facts={"count": len(rows), "snapshot": snapshot_url, "archived_chars": len(archive_text)},
        rows=rows,
        entities=[{"type": "url", "value": snapshot_url}] if snapshot_url else [],
    )


async def commoncrawl_search(args: dict, ctx):
    target = require(args, "url")
    if not target:
        return fail_result("commoncrawl_search", "missing url")
    info = await ctx.http.request(
        "GET",
        "https://index.commoncrawl.org/collinfo.json",
        timeout=20,
        cache_ttl=86400,
        min_interval=0.5,
        headers={"Accept": "application/json"},
    )
    failed = http_failure("commoncrawl_search", info, "https://index.commoncrawl.org/collinfo.json")
    if failed:
        return failed
    try:
        cdx = latest_commoncrawl(info.json())
    except ValueError:
        cdx = ""
    if not cdx:
        return fail_result("commoncrawl_search", "could not read the Common Crawl collection list", source_url=info.url)
    query_url = target if "://" in target or target.endswith("*") else f"{target}/*"
    resp = await ctx.http.request(
        "GET",
        cdx,
        params={"url": query_url, "output": "json", "limit": "12"},
        timeout=25,
        cache_ttl=21600,
        min_interval=0.8,
        headers={"Accept": "application/json"},
    )
    failed = http_failure("commoncrawl_search", resp, cdx)
    if failed:
        return failed
    rows = parse_commoncrawl_index(resp.text)
    intro = (
        f"Common Crawl index for {target}. These are index records only; "
        "the WARC payload was not downloaded."
    )
    return ok_result(
        "commoncrawl_search",
        f"Common Crawl {target}",
        f"{len(rows)} index records",
        text=readable(rows, intro=intro),
        source_url=resp.url,
        facts={"count": len(rows), "index": cdx},
        rows=rows,
    )


TOOLS = [
    ToolSpec(
        name="wayback_search",
        group="deep",
        title_he="ארכיון Wayback",
        title_en="Wayback Machine",
        description="List Wayback snapshots for a URL or domain and pull the archived text of one snapshot into the case.",
        parameters={"type": "object", "properties": {"url": {"type": "string"}}, "required": ["url"], "additionalProperties": False},
        fn=wayback_search,
    ),
    ToolSpec(
        name="commoncrawl_search",
        group="deep",
        title_he="Common Crawl",
        title_en="Common Crawl",
        description="Search the latest Common Crawl index for a domain or URL. Returns index records, not WARC bodies.",
        parameters={"type": "object", "properties": {"url": {"type": "string"}}, "required": ["url"], "additionalProperties": False},
        fn=commoncrawl_search,
    ),
]
