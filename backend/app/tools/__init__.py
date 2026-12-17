"""Tool registry for the collector, the inspector, and the geo lab."""

from __future__ import annotations

from backend.app.tools import archives, dark, fetch, geo, infra, registries, search, social
from backend.app.types import ToolResult, fail_result

GROUPS = [
    {
        "id": "surface",
        "title_he": "רשת גלויה",
        "title_en": "Surface web",
        "blurb_he": "חיפוש באינטרנט, שליפת דפים, ויקיפדיה",
        "blurb_en": "Web search, page fetch, Wikipedia",
    },
    {
        "id": "deep",
        "title_he": "רשת עמוקה ומרשמים",
        "title_en": "Deep web and registries",
        "blurb_he": "ארכיונים, GLEIF, EDGAR, OpenAlex, סנקציות, crt.sh",
        "blurb_en": "Archives, GLEIF, EDGAR, OpenAlex, sanctions, crt.sh",
    },
    {
        "id": "infra",
        "title_he": "תשתית ומודיעין איומים",
        "title_en": "Infrastructure and threat intel",
        "blurb_he": "DNS, RDAP, RIPEstat, InternetDB, abuse.ch",
        "blurb_en": "DNS, RDAP, RIPEstat, InternetDB, abuse.ch",
    },
    {
        "id": "dark",
        "title_he": "דארק ווב / Tor",
        "title_en": "Dark web / Tor",
        "blurb_he": "Ahmia, מעקב דליפות כופר, ושליפת טקסט מ־onion דרך Tor",
        "blurb_en": "Ahmia, leak-site monitor, and Tor text fetch",
    },
    {
        "id": "social",
        "title_he": "ערוצים ציבוריים",
        "title_en": "Public channels",
        "blurb_he": "טלגרם ציבורי, GitHub, Reddit, Hacker News",
        "blurb_en": "Public Telegram, GitHub, Reddit, Hacker News",
    },
]

COLLECTOR_TOOLS = (
    search.TOOLS
    + fetch.TOOLS
    + archives.TOOLS
    + registries.TOOLS
    + infra.TOOLS
    + dark.TOOLS
    + social.TOOLS
)
LAB_TOOLS = geo.TOOLS
ALL_TOOLS = COLLECTOR_TOOLS + LAB_TOOLS
INDEX = {tool.name: tool for tool in ALL_TOOLS}

STORE_SKIP = {"measure", "gibs_layer"}


def catalog() -> list[dict]:
    out = []
    for group in GROUPS:
        tools = [tool.public() for tool in COLLECTOR_TOOLS if tool.group == group["id"]]
        out.append({**group, "tools": tools})
    return out


def schemas_for(groups: set[str]) -> list[dict]:
    return [tool.schema() for tool in COLLECTOR_TOOLS if tool.group in groups]


def names_for(groups: set[str]) -> set[str]:
    return {tool.name for tool in COLLECTOR_TOOLS if tool.group in groups}


async def run_tool(name: str, args: dict, ctx) -> ToolResult:
    spec = INDEX.get(name)
    if spec is None:
        return fail_result(name or "unknown", "unknown tool")
    try:
        result = await spec.fn(args or {}, ctx)
    except Exception as exc:  # noqa: BLE001 — a tool failure must not crash the collector
        return fail_result(name, f"{type(exc).__name__}: {exc}")
    if not isinstance(result, ToolResult):
        return fail_result(name, "tool returned no result")
    return result
