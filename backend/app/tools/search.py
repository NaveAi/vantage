"""Surface-web search and encyclopedia lookups."""

from __future__ import annotations

import re
from urllib.parse import quote

from backend.app.parsers import (
    parse_ddg,
    parse_searxng,
    parse_wikidata_coord,
    parse_wikipedia_search,
    parse_wikipedia_summary,
)
from backend.app.tools.util import http_failure, pivot, readable, require
from backend.app.types import ToolSpec, fail_result, ok_result


async def web_search(args: dict, ctx):
    query = require(args, "query")
    if not query:
        return fail_result("web_search", "missing query")
    searx = (ctx.settings.get("searxng_url") or "").strip().rstrip("/")
    rows = []
    source = ""
    if searx:
        resp = await ctx.http.request(
            "GET",
            searx + "/search",
            params={"q": query, "format": "json", "language": "all"},
            timeout=20,
            cache_ttl=1800,
            min_interval=0.8,
            headers={"Accept": "application/json"},
        )
        if resp.ok:
            try:
                rows = parse_searxng(resp.json())
                source = resp.url
            except ValueError:
                rows = []
    if not rows:
        lite = await ctx.http.request(
            "GET",
            "https://lite.duckduckgo.com/lite/",
            params={"q": query},
            timeout=20,
            cache_ttl=1800,
            min_interval=1.0,
            headers={"Accept": "text/html"},
        )
        if lite.ok and "captcha" not in lite.text.lower():
            rows = parse_ddg(lite.text)
            source = lite.url
        if not rows:
            html = await ctx.http.request(
                "POST",
                "https://html.duckduckgo.com/html/",
                data={"q": query},
                timeout=20,
                cache_ttl=1800,
                min_interval=1.0,
                headers={"Accept": "text/html"},
            )
            if html.error or html.status >= 400:
                return http_failure("web_search", html if not lite.ok else lite, "https://lite.duckduckgo.com/lite/") or fail_result(
                    "web_search", "search returned no parseable results", source_url=source
                )
            if "captcha" in html.text.lower() or "anomaly" in html.text.lower():
                return fail_result("web_search", "search engine returned a challenge page", source_url=html.url)
            rows = parse_ddg(html.text)
            source = html.url
    if not rows:
        return ok_result(
            "web_search",
            f"חיפוש: {query}",
            "0 results",
            text=f"No search hits for {query}.",
            source_url=source,
            facts={"count": 0, "query": query},
            rows=[],
        )
    pivots = [pivot("url", row["url"]) for row in rows[:2]]
    entities = []
    for row in rows:
        entities.append({"type": "url", "value": row["url"]})
    return ok_result(
        "web_search",
        f"חיפוש: {query}",
        f"{len(rows)} hits",
        text=readable(rows, intro=f"Search results for {query}"),
        source_url=source,
        facts={"count": len(rows), "query": query},
        rows=rows,
        pivots=pivots,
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
        description="Search the public web for a query. Uses SearXNG when configured, otherwise DuckDuckGo.",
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
