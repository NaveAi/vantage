"""Surface-web search and encyclopedia lookups."""

from __future__ import annotations

import asyncio
import os
import re
from urllib.parse import quote, urlparse

from backend.app.parsers import (
    parse_ddg,
    parse_gdelt_articles,
    parse_google_news_rss,
    parse_searxng,
    parse_wikidata_coord,
    parse_wikipedia_search,
    parse_wikipedia_summary,
)
from backend.app.tools.util import http_failure, pivot, require
from backend.app.types import ToolSpec, fail_result, ok_result


def _ddgs_sync(query: str) -> list[dict]:
    try:
        from ddgs import DDGS
    except ImportError:
        try:
            from duckduckgo_search import DDGS
        except ImportError:
            return []
    rows = []
    with DDGS(timeout=8) as client:
        hits = client.text(query, max_results=6) or []
    for item in hits:
        if not isinstance(item, dict):
            continue
        url = item.get("href") or item.get("url") or ""
        if not str(url).startswith("http"):
            continue
        rows.append(
            {
                "title": item.get("title") or url,
                "url": url,
                "snippet": item.get("body") or item.get("snippet") or "",
                "engine": "ddgs",
            }
        )
    return rows


async def _engine_ddgs(query: str) -> tuple[list[dict], str]:
    if os.environ.get("VANTAGE_DISABLE_DDGS") == "1":
        return [], "ddgs skipped"
    try:
        rows = await asyncio.wait_for(asyncio.to_thread(_ddgs_sync, query), timeout=12)
    except Exception as exc:  # noqa: BLE001
        return [], f"ddgs: {type(exc).__name__}"
    if not rows:
        return [], "ddgs: no hits"
    return rows, ""


async def _engine_news(ctx, query: str, hebrew: bool) -> tuple[list[dict], str]:
    params = {"q": query, "hl": "he" if hebrew else "en", "gl": "IL" if hebrew else "US", "ceid": "IL:he" if hebrew else "US:en"}
    resp = await ctx.http.request(
        "GET",
        "https://news.google.com/rss/search",
        params=params,
        timeout=10,
        cache_ttl=900,
        min_interval=0.2,
        headers={"Accept": "application/rss+xml, application/xml, text/xml"},
    )
    if not resp.ok:
        return [], resp.error or f"google-news HTTP {resp.status}"
    rows = parse_google_news_rss(resp.text)
    return rows, "" if rows else "google-news: no hits"


async def _engine_gdelt(ctx, query: str) -> tuple[list[dict], str]:
    gdelt_query = query if " " not in query else f'"{query}"'
    resp = await ctx.http.request(
        "GET",
        "https://api.gdeltproject.org/api/v2/doc/doc",
        params={"query": gdelt_query, "mode": "artlist", "format": "json", "maxrecords": 8, "timespan": "180d"},
        timeout=10,
        cache_ttl=900,
        min_interval=0.2,
        headers={"Accept": "application/json"},
    )
    if not resp.ok:
        return [], resp.error or f"gdelt HTTP {resp.status}"
    try:
        rows = parse_gdelt_articles(resp.json())
    except ValueError:
        return [], "gdelt: non-JSON"
    return rows, "" if rows else "gdelt: no hits"


async def _engine_wiki(ctx, query: str, hebrew: bool) -> tuple[list[dict], str]:
    lang = "he" if hebrew else "en"
    resp = await ctx.http.request(
        "GET",
        f"https://{lang}.wikipedia.org/w/api.php",
        params={"action": "query", "list": "search", "srsearch": query, "utf8": 1, "format": "json", "srlimit": 3},
        timeout=8,
        cache_ttl=86400,
        min_interval=0.2,
        headers={"Accept": "application/json"},
    )
    if not resp.ok:
        return [], resp.error or f"wikipedia HTTP {resp.status}"
    try:
        hits = parse_wikipedia_search(resp.json())
    except ValueError:
        return [], "wikipedia: non-JSON"
    rows = []
    for hit in hits[:3]:
        title = hit.get("title") or ""
        if not title:
            continue
        rows.append(
            {
                "title": title,
                "url": f"https://{lang}.wikipedia.org/wiki/{quote(title.replace(' ', '_'))}",
                "snippet": hit.get("snippet") or "",
                "engine": "wikipedia",
            }
        )
    return rows, "" if rows else "wikipedia: no hits"


async def _engine_searx(ctx, query: str, base: str) -> tuple[list[dict], str]:
    resp = await ctx.http.request(
        "GET",
        base + "/search",
        params={"q": query, "format": "json", "language": "all"},
        timeout=10,
        cache_ttl=900,
        min_interval=0.2,
        headers={"Accept": "application/json"},
    )
    if not resp.ok:
        return [], resp.error or f"searxng HTTP {resp.status}"
    try:
        rows = parse_searxng(resp.json())
    except ValueError:
        return [], "searxng: non-JSON"
    for row in rows:
        row["engine"] = "searxng"
    return rows, "" if rows else "searxng: no hits"


async def _engine_ddg_html(ctx, query: str) -> tuple[list[dict], str]:
    """Last-resort HTML scrape. Used only when the structured engines returned nothing."""
    lite = await ctx.http.request(
        "GET",
        "https://lite.duckduckgo.com/lite/",
        params={"q": query},
        timeout=10,
        cache_ttl=900,
        min_interval=0.4,
        headers={"Accept": "text/html"},
    )
    if lite.ok and "captcha" not in (lite.text or "").lower():
        rows = parse_ddg(lite.text)
        for row in rows:
            row["engine"] = "ddg_html"
        if rows:
            return rows, ""
    return [], "ddg-html: no hits"


def _merge(batches: list[tuple[str, list[dict]]]) -> list[dict]:
    rows = []
    seen = set()
    for _name, batch in batches:
        for row in batch or []:
            url = str(row.get("url") or "")
            if not url.startswith("http") or url in seen:
                continue
            seen.add(url)
            rows.append(row)
            if len(rows) >= 10:
                return rows
    return rows


async def web_search(args: dict, ctx):
    query = require(args, "query")
    if not query:
        return fail_result("web_search", "missing query")
    hebrew = bool(re.search(r"[\u0590-\u05FF]", query))
    searx = (ctx.settings.get("searxng_url") or "").strip().rstrip("/")
    jobs = [
        ("ddgs", _engine_ddgs(query)),
        ("google_news", _engine_news(ctx, query, hebrew)),
        ("gdelt", _engine_gdelt(ctx, query)),
        ("wikipedia", _engine_wiki(ctx, query, hebrew)),
    ]
    if searx:
        jobs.append(("searxng", _engine_searx(ctx, query, searx)))
    names = [name for name, _job in jobs]
    outcomes = await asyncio.gather(*(job for _name, job in jobs), return_exceptions=True)
    batches = []
    notes = []
    for name, outcome in zip(names, outcomes):
        if isinstance(outcome, Exception):
            notes.append(f"{name}: {type(outcome).__name__}")
            continue
        rows, note = outcome
        if note:
            notes.append(note)
        if rows:
            batches.append((name, rows))
    if not batches:
        html_rows, html_note = await _engine_ddg_html(ctx, query)
        if html_note:
            notes.append(html_note)
        if html_rows:
            batches.append(("ddg_html", html_rows))
    rows = _merge(batches)
    engines = []
    for row in rows:
        engine = row.get("engine") or ""
        if engine and engine not in engines:
            engines.append(engine)
    if not rows:
        detail = "; ".join(notes) or "no search hits"
        if any("HTTP" in note or note.endswith("non-JSON") or "Exception" in note for note in notes) and not any(
            note.endswith("no hits") or note.endswith("skipped") for note in notes
        ):
            return fail_result("web_search", detail, source_url="https://news.google.com/rss/search")
        return ok_result(
            "web_search",
            f"חיפוש: {query}",
            "0 results",
            text=f"No search hits for {query}. {detail}",
            source_url="https://news.google.com/rss/search",
            facts={"count": 0, "query": query, "engines": engines, "notes": notes},
            rows=[],
        )
    prose = [f"{row.get('title') or row['url']}\n{row.get('snippet') or ''}\n{row['url']}" for row in rows[:8]]
    pivots = []
    entities = []
    seen_hosts = set()
    for row in rows[:4]:
        pivots.append(pivot("url", row["url"]))
        entities.append({"type": "url", "value": row["url"]})
        host = (urlparse(row["url"]).hostname or "").lower()
        if host and host not in seen_hosts and not host.endswith("google.com"):
            seen_hosts.add(host)
            if len([item for item in pivots if item["kind"] == "domain"]) < 2:
                pivots.append(pivot("domain", host))
                entities.append({"type": "domain", "value": host})
    summary = f"{len(rows)} results ({', '.join(engines)})"
    return ok_result(
        "web_search",
        f"חיפוש: {query}",
        summary,
        text="\n\n".join(prose),
        source_url=rows[0]["url"],
        facts={"count": len(rows), "query": query, "engines": engines, "notes": notes},
        rows=rows,
        pivots=pivots[:6],
        entities=entities,
    )


async def wikipedia_search(args: dict, ctx):
    query = require(args, "query")
    if not query:
        return fail_result("wikipedia_search", "missing query")
    langs = ["he", "en"] if re.search(r"[\u0590-\u05FF]", query) else ["en", "he"]
    hits = []
    lang_used = langs[0]
    for lang in langs:
        resp = await ctx.http.request(
            "GET",
            f"https://{lang}.wikipedia.org/w/api.php",
            params={"action": "query", "list": "search", "srsearch": query, "utf8": 1, "format": "json", "srlimit": 5},
            timeout=20,
            cache_ttl=86400,
            min_interval=0.3,
            headers={"Accept": "application/json"},
        )
        failed = http_failure("wikipedia_search", resp, resp.url)
        if failed:
            continue
        try:
            hits = parse_wikipedia_search(resp.json())
        except ValueError:
            hits = []
        if hits:
            lang_used = lang
            break
    if not hits:
        return ok_result(
            "wikipedia_search",
            f"ויקיפדיה: {query}",
            "0 pages",
            text=f"No encyclopedia page matched {query}.",
            source_url=f"https://{lang_used}.wikipedia.org/w/api.php",
            facts={"count": 0},
        )
    rows = []
    entities = []
    pivots = []
    for hit in hits[:2]:
        title = hit["title"]
        summary_resp = await ctx.http.request(
            "GET",
            f"https://{lang_used}.wikipedia.org/api/rest_v1/page/summary/{quote(title)}",
            timeout=20,
            cache_ttl=86400,
            min_interval=0.3,
            headers={"Accept": "application/json"},
        )
        if not summary_resp.ok:
            rows.append({"title": title, "snippet": hit.get("snippet") or "", "url": ""})
            continue
        try:
            summary = parse_wikipedia_summary(summary_resp.json())
        except ValueError:
            continue
        if not summary["coordinate"] and summary["wikibase"]:
            entity_resp = await ctx.http.request(
                "GET",
                f"https://www.wikidata.org/wiki/Special:EntityData/{summary['wikibase']}.json",
                timeout=20,
                cache_ttl=86400,
                min_interval=0.3,
                headers={"Accept": "application/json"},
            )
            if entity_resp.ok:
                try:
                    summary["coordinate"] = parse_wikidata_coord(entity_resp.json(), summary["wikibase"])
                except ValueError:
                    pass
        rows.append(
            {
                "title": summary["title"] or title,
                "description": summary["description"],
                "extract": summary["extract"],
                "url": summary["url"],
                "wikibase": summary["wikibase"],
                "lat": summary["coordinate"][0] if summary["coordinate"] else "",
                "lon": summary["coordinate"][1] if summary["coordinate"] else "",
            }
        )
        entities.append({"type": "topic", "value": summary["title"] or title})
        if summary["url"]:
            entities.append({"type": "url", "value": summary["url"]})
            if not pivots:
                pivots.append(pivot("url", summary["url"]))
        if summary["coordinate"]:
            lat, lon = summary["coordinate"]
            entities.append({"type": "place", "value": summary["title"] or title})
            entities.append({"type": "coordinate", "value": f"{lat:.5f},{lon:.5f}"})
    text_parts = []
    for row in rows:
        text_parts.append(f"{row['title']}\n{row.get('description') or ''}\n{row.get('extract') or ''}\n{row.get('url') or ''}")
    return ok_result(
        "wikipedia_search",
        f"ויקיפדיה: {query}",
        f"{len(rows)} pages",
        text="\n\n".join(text_parts),
        source_url=rows[0].get("url") if rows else "",
        facts={"lang": lang_used, "count": len(rows)},
        rows=rows,
        entities=entities,
        pivots=pivots,
    )


TOOLS = [
    ToolSpec(
        name="web_search",
        group="surface",
        title_he="חיפוש באינטרנט",
        title_en="Web search",
        description="Search the public web. Runs ddgs, Google News RSS, GDELT, and Wikipedia in parallel, then SearXNG if configured.",
        parameters={
            "type": "object",
            "properties": {"query": {"type": "string", "description": "Search query"}},
            "required": ["query"],
            "additionalProperties": False,
        },
        fn=web_search,
    ),
    ToolSpec(
        name="wikipedia_search",
        group="surface",
        title_he="ויקיפדיה וויקינתונים",
        title_en="Wikipedia and Wikidata",
        description="Search Wikipedia and read a short summary, including coordinates when the article has them.",
        parameters={
            "type": "object",
            "properties": {"query": {"type": "string"}},
            "required": ["query"],
            "additionalProperties": False,
        },
        fn=wikipedia_search,
    ),
]
