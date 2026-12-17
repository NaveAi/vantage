"""Public channels and community indexes. No login and no private messages."""

from __future__ import annotations

import re

from backend.app.config import USER_AGENT
from backend.app.parsers import parse_github_repos, parse_github_users, parse_hn, parse_reddit, parse_reddit_rss, parse_telegram
from backend.app.tools.util import http_failure, pivot, readable, require
from backend.app.types import ToolSpec, fail_result, ok_result

_CHANNEL = re.compile(r"^[A-Za-z][A-Za-z0-9_]{3,}$")


async def telegram_public_channel(args: dict, ctx):
    channel = require(args, "channel").strip().lstrip("@")
    channel = channel.replace("https://", "").replace("http://", "")
    if channel.startswith("t.me/"):
        channel = channel[5:]
    if channel.startswith("s/"):
        channel = channel[2:]
    channel = channel.strip("/").split("/")[0]
    if not _CHANNEL.match(channel):
        return fail_result("telegram_public_channel", "channel name is not a public Telegram handle")
    url = f"https://t.me/s/{channel}"
    resp = await ctx.http.request(
        "GET",
        url,
        timeout=20,
        cache_ttl=900,
        min_interval=0.8,
        headers={"Accept": "text/html"},
    )
    failed = http_failure("telegram_public_channel", resp, url)
    if failed:
        return failed
    rows = parse_telegram(resp.text, channel)
    entities = [{"type": "telegram", "value": channel}]
    text = "\n\n".join(f"{row['datetime']}\n{row['text']}" for row in rows) or f"No public preview posts for {channel}."
    return ok_result(
        "telegram_public_channel",
        f"Telegram @{channel}",
        f"{len(rows)} public posts",
        text=text,
        source_url=url,
        facts={"count": len(rows), "channel": channel},
        rows=rows,
        entities=entities,
    )


async def github_osint(args: dict, ctx):
    query = require(args, "query").lstrip("@")
    if not query:
        return fail_result("github_osint", "missing query")
    headers = {"Accept": "application/vnd.github+json"}
    rows = []
    entities = []
    pivots = []
    notes = []
    if " " not in query and re.match(r"^[A-Za-z0-9-]{1,39}$", query):
        user = await ctx.http.request(
            "GET",
            f"https://api.github.com/users/{query}",
            timeout=20,
            cache_ttl=3600,
            min_interval=0.5,
            headers=headers,
        )
        if user.status == 403:
            notes.append("GitHub rate limit")
        elif user.ok:
            try:
                rows.extend(parse_github_users(user.json()))
            except ValueError:
                notes.append("GitHub user JSON failed")
    repos = await ctx.http.request(
        "GET",
        "https://api.github.com/search/repositories",
        params={"q": query, "per_page": 5},
        timeout=20,
        cache_ttl=3600,
        min_interval=0.5,
        headers=headers,
    )
    if repos.status == 403:
        notes.append("GitHub rate limit on repository search")
    elif repos.ok:
        try:
            rows.extend(parse_github_repos(repos.json()))
        except ValueError:
            notes.append("GitHub repository JSON failed")
    elif not rows:
        return http_failure("github_osint", repos, repos.url) or fail_result("github_osint", "GitHub search failed")
    users = await ctx.http.request(
        "GET",
        "https://api.github.com/search/users",
        params={"q": query, "per_page": 5},
        timeout=20,
        cache_ttl=3600,
        min_interval=0.5,
        headers=headers,
    )
    if users.ok:
        try:
            rows.extend(parse_github_users(users.json()))
        except ValueError:
            pass
    for row in rows:
        if row.get("login"):
            entities.append({"type": "handle", "value": row["login"]})
        if row.get("company"):
            entities.append({"type": "organization", "value": row["company"]})
        blog = (row.get("blog") or "").strip()
        if blog.startswith("http") and not pivots:
            pivots.append(pivot("url", blog))
    if not rows and notes:
        return fail_result("github_osint", "; ".join(notes))
    return ok_result(
        "github_osint",
        f"GitHub {query}",
        f"{len(rows)} records",
        text=readable(rows, intro="; ".join(notes) or f"GitHub public metadata for {query}"),
        source_url=f"https://github.com/search?q={query}",
        facts={"count": len(rows), "notes": notes},
        rows=rows,
        entities=entities,
        pivots=pivots,
    )


async def reddit_search(args: dict, ctx):
    query = require(args, "query")
    if not query:
        return fail_result("reddit_search", "missing query")
    headers = {"Accept": "application/json", "User-Agent": USER_AGENT}
    resp = await ctx.http.request(
        "GET",
        "https://www.reddit.com/search.json",
        params={"q": query, "limit": 8, "sort": "relevance"},
        timeout=12,
        cache_ttl=1800,
        min_interval=0.4,
        headers=headers,
    )
    rows = []
    source = resp.url
    engine = "reddit_json"
    if resp.ok:
        try:
            rows = parse_reddit(resp.json())
        except ValueError:
            rows = []
    if not rows:
        rss = await ctx.http.request(
            "GET",
            "https://www.reddit.com/search.rss",
            params={"q": query, "sort": "relevance"},
            timeout=12,
            cache_ttl=1800,
            min_interval=0.4,
            headers={"Accept": "application/rss+xml, application/xml", "User-Agent": USER_AGENT},
        )
        if rss.ok:
            rows = parse_reddit_rss(rss.text)
            source = rss.url
            engine = "reddit_rss"
        elif not resp.ok:
            return fail_result(
                "reddit_search",
                f"Reddit refused the request (HTTP {resp.status or rss.status})",
                source_url=rss.url or resp.url,
            )
    entities = []
    for row in rows:
        if row.get("author"):
            entities.append({"type": "handle", "value": row["author"]})
    return ok_result(
        "reddit_search",
        f"Reddit {query}",
        f"{len(rows)} posts",
        text=readable(rows, intro=f"Reddit public search for {query} via {engine}"),
        source_url=source,
        facts={"count": len(rows), "engine": engine},
        rows=rows,
        entities=entities,
    )


async def hackernews_search(args: dict, ctx):
    query = require(args, "query")
    if not query:
        return fail_result("hackernews_search", "missing query")
    resp = await ctx.http.request(
        "GET",
        "https://hn.algolia.com/api/v1/search",
        params={"query": query, "hitsPerPage": 8, "tags": "story"},
        timeout=20,
        cache_ttl=1800,
        min_interval=0.4,
        headers={"Accept": "application/json"},
    )
    failed = http_failure("hackernews_search", resp, resp.url)
    if failed:
        return failed
    try:
        rows = parse_hn(resp.json())
    except ValueError:
        return fail_result("hackernews_search", "Hacker News returned non-JSON", source_url=resp.url)
    entities = []
    for row in rows:
        if row.get("author"):
            entities.append({"type": "handle", "value": row["author"]})
    return ok_result(
        "hackernews_search",
        f"Hacker News {query}",
        f"{len(rows)} stories",
        text=readable(rows, intro=f"Hacker News stories for {query}"),
        source_url=resp.url,
        facts={"count": len(rows)},
        rows=rows,
        entities=entities,
    )


TOOLS = [
    ToolSpec(
        name="telegram_public_channel",
        group="social",
        title_he="ערוץ טלגרם ציבורי",
        title_en="Public Telegram channel",
        description="Read the public web preview of a Telegram channel. No login.",
        parameters={"type": "object", "properties": {"channel": {"type": "string"}}, "required": ["channel"], "additionalProperties": False},
        fn=telegram_public_channel,
    ),
    ToolSpec(
        name="github_osint",
        group="social",
        title_he="GitHub",
        title_en="GitHub",
        description="Search public GitHub users and repositories. Metadata only.",
        parameters={"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"], "additionalProperties": False},
        fn=github_osint,
    ),
    ToolSpec(
        name="reddit_search",
        group="social",
        title_he="Reddit",
        title_en="Reddit",
        description="Search public Reddit posts. Uses a descriptive User-Agent and falls back to the RSS search feed.",
        parameters={"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"], "additionalProperties": False},
        fn=reddit_search,
    ),
    ToolSpec(
        name="hackernews_search",
        group="social",
        title_he="Hacker News",
        title_en="Hacker News",
        description="Search Hacker News stories through the public Algolia API.",
        parameters={"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"], "additionalProperties": False},
        fn=hackernews_search,
    ),
]
