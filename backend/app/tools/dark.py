"""Dark-web index search, leak-site intelligence, and Tor-routed text fetch.

onion_fetch retrieves text only. It refuses binaries, caps size and time,
and does not execute JavaScript. Ransomware claim URLs are recorded and not fetched.
"""

from __future__ import annotations

from urllib.parse import quote, urljoin

from backend.app.netutil import host_of, is_onion_host
from backend.app.parsers import clean_html, looks_binary, parse_ahmia, parse_ransomware
from backend.app.sanitize import sanitize_text
from backend.app.tools.util import http_failure, pivot, readable, require, tor_proxy
from backend.app.types import ToolSpec, fail_result, ok_result


async def ahmia_search(args: dict, ctx):
    query = require(args, "query")
    if not query:
        return fail_result("ahmia_search", "missing query")
    url = "https://ahmia.fi/search/"
    resp = await ctx.http.request(
        "GET",
        url,
        params={"q": query},
        timeout=25,
        cache_ttl=1800,
        min_interval=1.0,
        headers={"Accept": "text/html"},
    )
    failed = http_failure("ahmia_search", resp, url)
    if failed:
        return failed
    rows = parse_ahmia(resp.text)
    pivots = []
    if rows:
        pivots.append(pivot("onion", rows[0]["url"]))
    entities = [{"type": "onion", "value": host_of(row["url"]) or row["url"]} for row in rows]
    return ok_result(
        "ahmia_search",
        f"Ahmia: {query}",
        f"{len(rows)} onion results",
        text=readable(rows, intro=f"Ahmia clearnet index for {query}. Onion pages are not opened by this search."),
        source_url=resp.url,
        facts={"count": len(rows)},
        rows=rows,
        entities=entities,
        pivots=pivots,
    )


async def ransomware_intel(args: dict, ctx):
    query = require(args, "query")
    if not query:
        return fail_result("ransomware_intel", "missing query")
    url = f"https://api.ransomware.live/v2/searchvictims/{quote(query)}"
    resp = await ctx.http.request(
        "GET",
        url,
        timeout=25,
        cache_ttl=1800,
        min_interval=1.0,
        headers={"Accept": "application/json"},
    )
    if resp.status == 404:
        rows = []
    else:
        failed = http_failure("ransomware_intel", resp, url)
        if failed:
            return failed
        try:
            payload = resp.json()
        except ValueError:
            return fail_result("ransomware_intel", "ransomware.live returned non-JSON", source_url=url)
        rows = parse_ransomware(payload, query)
    blocked = []
    entities = []
    relations = []
    pivots = []
    for row in rows:
        claim = row.get("claim_url_not_fetched") or ""
        if claim and ".onion" in claim:
            blocked.append(claim)
        if row.get("victim"):
            entities.append({"type": "organization", "value": row["victim"]})
        if row.get("group"):
            entities.append({"type": "handle", "value": row["group"]})
            if row.get("victim"):
                relations.append(
                    {
                        "src_type": "organization",
                        "src": row["victim"],
                        "dst_type": "handle",
                        "dst": row["group"],
                        "rel": "claimed_by_leak_site",
                        "note": "Unverified leak-site allegation",
                    }
                )
        domain = (row.get("domain") or "").strip().lower()
        if domain and "." in domain and " " not in domain:
            entities.append({"type": "domain", "value": domain})
            if len(pivots) < 1:
                pivots.append(pivot("domain", domain))
    intro = (
        f"Leak-site monitor results for {query}. "
        "These are unverified allegations. Onion claim pages were not fetched."
    )
    return ok_result(
        "ransomware_intel",
        f"דליפות כופר: {query}",
        f"{len(rows)} records",
        text=readable(rows, intro=intro),
        source_url=url,
        facts={"count": len(rows), "claim_pages_fetched": 0},
        rows=rows,
        entities=entities,
        relations=relations,
        pivots=pivots,
        blocked_onions=blocked,
    )


async def onion_fetch(args: dict, ctx):
    url = require(args, "url")
    if url and "://" not in url:
        url = "http://" + url
    host = host_of(url)
    if not is_onion_host(host):
        return fail_result("onion_fetch", "onion_fetch only retrieves .onion URLs", source_url=url)
    proxy = tor_proxy(ctx.settings)
    if not proxy:
        return fail_result(
            "onion_fetch",
            "Tor SOCKS proxy is not configured. Vantage is in clearnet-only mode.",
            source_url=url,
        )
    current = url
    resp = None
    for _ in range(3):
        if not is_onion_host(host_of(current)):
            return fail_result("onion_fetch", "refused redirect off .onion", source_url=current)
        resp = await ctx.http.request(
            "GET",
            current,
            timeout=30,
            max_bytes=400_000,
            follow_redirects=False,
            proxy=proxy,
            headers={"Accept": "text/html,text/plain"},
        )
        if resp.error:
            return fail_result("onion_fetch", f"Tor fetch failed: {resp.error}", source_url=current)
        if resp.status in {301, 302, 303, 307, 308}:
            location = resp.headers.get("location")
            if not location:
                break
            current = urljoin(current, location)
            continue
        break
    if resp is None or resp.status >= 400:
        status = resp.status if resp else 0
        return fail_result("onion_fetch", f"HTTP {status}", source_url=current)
    ctype = (resp.headers.get("content-type") or "").lower()
    if looks_binary(resp.content) or any(token in ctype for token in ("image/", "audio/", "video/", "pdf", "zip", "octet-stream")):
        return fail_result("onion_fetch", "refused binary or file download from .onion", source_url=current)
    if ctype and not any(token in ctype for token in ("text/html", "text/plain", "application/xhtml", "text/xml")):
        # Allow missing content-type if the body decodes as text.
        if "text/" not in ctype and "html" not in ctype:
            return fail_result("onion_fetch", f"refused content type {ctype}", source_url=current)
    if "html" in ctype or resp.text.lstrip()[:15].lower().startswith(("<!doctype", "<html")):
        cleaned = clean_html(resp.text, current)
        title = cleaned["title"] or current
        text = cleaned["text"]
    else:
        title = current
        text = sanitize_text(resp.text, 40_000)
    if not text.strip():
        return fail_result("onion_fetch", "no readable text", source_url=current)
    return ok_result(
        "onion_fetch",
        title[:240],
        f"{len(text)} characters via Tor",
        text=text,
        source_url=current,
        facts={"via": "tor", "content_type": ctype, "truncated": resp.truncated, "bytes": len(resp.content)},
        entities=[{"type": "onion", "value": host}],
    )


TOOLS = [
    ToolSpec(
        name="ahmia_search",
        group="dark",
        title_he="חיפוש Ahmia",
        title_en="Ahmia search",
        description="Search Ahmia's clearnet index of .onion services. Does not open the onion pages.",
        parameters={"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"], "additionalProperties": False},
        fn=ahmia_search,
    ),
    ToolSpec(
        name="ransomware_intel",
        group="dark",
        title_he="מודיעין דליפות כופר",
        title_en="Ransomware leak intelligence",
        description="Search the public ransomware.live monitor for leak-site allegations. Does not fetch onion claim pages.",
        parameters={"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"], "additionalProperties": False},
        fn=ransomware_intel,
    ),
    ToolSpec(
        name="onion_fetch",
        group="dark",
        title_he="שליפת טקסט מ־onion",
        title_en="Onion text fetch",
        description="Fetch readable text from a .onion URL through the configured Tor SOCKS proxy. Text only, no files.",
        parameters={"type": "object", "properties": {"url": {"type": "string"}}, "required": ["url"], "additionalProperties": False},
        fn=onion_fetch,
    ),
]
