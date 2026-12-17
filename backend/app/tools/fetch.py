"""Full-page fetch with robots.txt, redirect checks, and HTML cleaning."""

from __future__ import annotations

import urllib.robotparser
from urllib.parse import urljoin, urlparse

from backend.app.config import ROBOTS_AGENT
from backend.app.gates import detect_gate
from backend.app.netutil import host_of, is_blocked_host, is_blocked_ip, is_ip, is_onion_host, is_public_ip
from backend.app.parsers import clean_html, looks_binary
from backend.app.sanitize import sanitize_text
from backend.app.tools.archives import wayback_recover
from backend.app.tools.util import pivot, same_site_links
from backend.app.types import ToolSpec, fail_result, ok_result


async def robots_allows(ctx, url: str) -> tuple[bool, str]:
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        return False, "invalid-url"
    robots_url = f"{parsed.scheme}://{parsed.netloc}/robots.txt"
    resp = await ctx.http.request("GET", robots_url, timeout=8, cache_ttl=86400, max_bytes=200_000)
    if resp.error or resp.status >= 400 or not resp.text.strip():
        return True, "robots-unavailable"
    parser = urllib.robotparser.RobotFileParser()
    parser.parse(resp.text.splitlines())
    allowed = parser.can_fetch(ROBOTS_AGENT, url)
    return allowed, "allowed" if allowed else "disallowed"


def host_allowed(host: str, resolver) -> tuple[bool, str]:
    if not host:
        return False, "missing host"
    if is_onion_host(host):
        return False, "onion addresses must use onion_fetch"
    if is_blocked_host(host):
        return False, "blocked host"
    if is_ip(host):
        return (not is_blocked_ip(host), "public" if is_public_ip(host) else "private address")
    try:
        resolved = resolver(host) or {}
    except Exception:
        return True, "dns-unchecked"
    ips = list(resolved.get("A") or []) + list(resolved.get("AAAA") or [])
    if not ips:
        return True, "dns-unchecked"
    public = [ip for ip in ips if is_public_ip(ip)]
    if not public:
        return False, "resolves to a private address"
    return True, "ok"


async def page_fetch(args: dict, ctx):
    url = str((args or {}).get("url") or "").strip()
    if not url.startswith("http://") and not url.startswith("https://"):
        return fail_result("page_fetch", "url must be http or https", source_url=url)
    if len(url) > 2000:
        return fail_result("page_fetch", "url too long", source_url=url)
    current = url
    resp = None
    robots_state = ""
    for _ in range(4):
        ok, why = host_allowed(host_of(current), ctx.resolver)
        if not ok:
            return fail_result("page_fetch", why, source_url=current)
        allowed, robots_state = await robots_allows(ctx, current)
        if not allowed:
            return fail_result("page_fetch", "blocked by robots.txt", source_url=current)
        resp = await ctx.http.request(
            "GET",
            current,
            timeout=20,
            max_bytes=1_500_000,
            follow_redirects=False,
            min_interval=0.2,
            headers={"Accept": "text/html,application/xhtml+xml,text/plain,application/json,image/*,application/pdf"},
        )
        if resp.error:
            return fail_result("page_fetch", resp.error, source_url=current)
        if resp.status in {301, 302, 303, 307, 308}:
            location = resp.headers.get("location")
            if not location:
                break
            current = urljoin(current, location)
            continue
        break
    if resp is None:
        return fail_result("page_fetch", "no response", source_url=url)
    gate = detect_gate(resp.status, resp.text or "", resp.headers)
    if gate:
        recovered = await wayback_recover(ctx, resp.url or current)
        if recovered.get("ok") and recovered.get("text"):
            snapshot = recovered.get("snapshot") or ""
            body = recovered["text"]
            return ok_result(
                "page_fetch",
                (host_of(current) or current)[:240],
                f"Recovered via Wayback after {gate}",
                text=body,
                source_url=snapshot or current,
                facts={
                    "gate": gate,
                    "recovered_via": "wayback",
                    "snapshot": snapshot,
                    "original_url": current,
                    "robots": robots_state,
                },
                entities=[{"type": "url", "value": current}] + ([{"type": "url", "value": snapshot}] if snapshot else []),
                pivots=[pivot("url", current)],
            )
        detail = recovered.get("error") or "no archived snapshot"
        return fail_result("page_fetch", f"{gate}. Wayback: {detail}", source_url=resp.url or current)
    if resp.status >= 400:
        return fail_result("page_fetch", f"HTTP {resp.status}", source_url=resp.url or current)
    ctype = (resp.headers.get("content-type") or "").lower()
    final = resp.url or current
    if looks_binary(resp.content) and not ctype.startswith("image/") and "pdf" not in ctype:
        return fail_result("page_fetch", "refused binary content", source_url=final)
    if ctype.startswith("image/") or resp.content.startswith((b"\x89PNG", b"\xff\xd8\xff")) or (
        resp.content.startswith(b"RIFF") and resp.content[8:12] == b"WEBP"
    ):
        mime = ctype.split(";")[0] if ctype.startswith("image/") else "image/jpeg"
        if resp.content.startswith(b"\x89PNG"):
            mime = "image/png"
        elif resp.content.startswith(b"\xff\xd8\xff"):
            mime = "image/jpeg"
        elif resp.content.startswith(b"RIFF"):
            mime = "image/webp"
        return ok_result(
            "page_fetch",
            final,
            "image stored",
            text=f"Image fetched from {final}",
            source_url=final,
            facts={"content_type": mime, "bytes": len(resp.content), "robots": robots_state},
            media=(resp.content, mime),
        )
    if "pdf" in ctype or resp.content.startswith(b"%PDF"):
        return ok_result(
            "page_fetch",
            final,
            "pdf stored",
            text=f"PDF fetched from {final}. Open it in the document lab to read extracted text.",
            source_url=final,
            facts={"content_type": "application/pdf", "bytes": len(resp.content), "robots": robots_state},
            media=(resp.content, "application/pdf"),
        )
    if "html" in ctype or resp.text.lstrip()[:32].lower().startswith(("<!doctype", "<html", "<head", "<body")):
        cleaned = clean_html(resp.text, final)
        title = cleaned["title"] or final
        body = cleaned["text"]
        if resp.truncated:
            body += "\n[truncated]"
        links = cleaned["links"]
        pivots = [pivot("url", item) for item in same_site_links(links, host_of(final), 2)]
        entities = [{"type": "url", "value": final}]
        text = f"{title}\n\n{body}"
        return ok_result(
            "page_fetch",
            title[:240],
            f"{len(body)} characters",
            text=text,
            source_url=final,
            facts={
                "content_type": ctype,
                "robots": robots_state,
                "truncated": resp.truncated,
                "links": len(links),
                "images": cleaned["images"][:8],
            },
            rows=[{"title": item["text"], "url": item["url"]} for item in links[:12]],
            pivots=pivots,
            entities=entities,
        )
    if ctype.startswith("text/") or "json" in ctype or "xml" in ctype or not looks_binary(resp.content):
        text = sanitize_text(resp.text)
        return ok_result(
            "page_fetch",
            final,
            f"{len(text)} characters",
            text=text,
            source_url=final,
            facts={"content_type": ctype, "robots": robots_state, "truncated": resp.truncated},
        )
    return fail_result("page_fetch", f"unsupported content type {ctype}", source_url=final)


TOOLS = [
    ToolSpec(
        name="page_fetch",
        group="surface",
        title_he="שליפת דף",
        title_en="Page fetch",
        description="Fetch a public http(s) page, respect robots.txt, and extract readable text, links, and metadata.",
        parameters={
            "type": "object",
            "properties": {"url": {"type": "string"}},
            "required": ["url"],
            "additionalProperties": False,
        },
        fn=page_fetch,
    )
]
