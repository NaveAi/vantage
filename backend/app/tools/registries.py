"""Registries and non-indexed public databases."""

from __future__ import annotations

import re
import time
from datetime import date, timedelta
from pathlib import Path
from urllib.parse import quote

from backend.app.config import SEC_USER_AGENT
from backend.app.parsers import (
    parse_crtsh,
    parse_edgar,
    parse_eu_sanctions,
    parse_gleif,
    parse_ofac_csv,
    parse_openalex,
    parse_opensanctions,
    search_ofac,
)
from backend.app.tools.util import http_failure, pivot, readable, require
from backend.app.types import ToolSpec, fail_result, ok_result

_OFAC_URLS = (
    "https://sanctionslistservice.ofac.treas.gov/api/PublicationPreview/exports/SDN.CSV",
    "https://www.treasury.gov/ofac/downloads/sdn.csv",
)
_EU_URL = "https://webgate.ec.europa.eu/fsd/fsf/public/files/csvFullSanctionsList/content?token=dG9rZW4tMjAxNw"
_EU_BUNDLE = Path(__file__).resolve().parents[1] / "eu_fsf_cache.csv"


async def crtsh_search(args: dict, ctx):
    domain = require(args, "domain").lower().rstrip(".")
    if not domain or "." not in domain:
        return fail_result("crtsh_search", "missing domain")
    url = "https://crt.sh/"
    resp = await ctx.http.request(
        "GET",
        url,
        params={"q": f"%.{domain}", "output": "json"},
        timeout=30,
        cache_ttl=21600,
        min_interval=1.0,
        max_bytes=4_000_000,
        headers={"Accept": "application/json"},
    )
    failed = http_failure("crtsh_search", resp, url)
    if failed:
        return failed
    try:
        parsed = parse_crtsh(resp.json())
    except ValueError:
        return fail_result("crtsh_search", "crt.sh returned non-JSON", source_url=resp.url)
    names = [name for name in parsed["names"] if name == domain or name.endswith("." + domain)]
    pivots = []
    for name in sorted(names, key=len):
        if name != domain and "*" not in name:
            pivots.append(pivot("domain", name))
        if len(pivots) >= 3:
            break
    entities = [{"type": "domain", "value": name} for name in names[:20]]
    return ok_result(
        "crtsh_search",
        f"crt.sh {domain}",
        f"{len(names)} names",
        text=readable(parsed["rows"], intro=f"Certificate transparency names for {domain}: " + ", ".join(names[:40])),
        source_url=resp.url,
        facts={"count": parsed["count"], "names": names[:80]},
        rows=parsed["rows"],
        entities=entities,
        pivots=pivots,
    )


async def gleif_search(args: dict, ctx):
    query = require(args, "query")
    if not query:
        return fail_result("gleif_search", "missing query")
    url = "https://api.gleif.org/api/v1/lei-records"
    resp = await ctx.http.request(
        "GET",
        url,
        params={"filter[fulltext]": query, "page[size]": 8},
        timeout=20,
        cache_ttl=86400,
        min_interval=0.4,
        headers={"Accept": "application/vnd.api+json"},
    )
    rows = []
    if resp.ok:
        try:
            rows = parse_gleif(resp.json())
        except ValueError:
            rows = []
    if not rows:
        fuzzy = await ctx.http.request(
            "GET",
            "https://api.gleif.org/api/v1/fuzzycompletions",
            params={"field": "entity.legalName", "q": query},
            timeout=20,
            cache_ttl=86400,
            min_interval=0.4,
            headers={"Accept": "application/vnd.api+json"},
        )
        failed = http_failure("gleif_search", fuzzy, fuzzy.url)
        if failed and not resp.ok:
            return failed
        if fuzzy.ok:
            try:
                rows = parse_gleif(fuzzy.json())
            except ValueError:
                rows = []
            resp = fuzzy
    entities = []
    relations = []
    for row in rows:
        if row.get("name"):
            entities.append({"type": "organization", "value": row["name"]})
        if row.get("lei"):
            entities.append({"type": "lei", "value": row["lei"]})
            if row.get("name"):
                relations.append(
                    {"src_type": "organization", "src": row["name"], "dst_type": "lei", "dst": row["lei"], "rel": "has_lei"}
                )
    return ok_result(
        "gleif_search",
        f"GLEIF {query}",
        f"{len(rows)} LEI records",
        text=readable(rows, intro=f"GLEIF results for {query}"),
        source_url=resp.url,
        facts={"count": len(rows)},
        rows=rows,
        entities=entities,
        relations=relations,
    )


async def sec_edgar_search(args: dict, ctx):
    query = require(args, "query")
    if not query:
        return fail_result("sec_edgar_search", "missing query")
    end = date.today()
    start = end - timedelta(days=365 * 10)
    url = "https://efts.sec.gov/LATEST/search-index"
    resp = await ctx.http.request(
        "GET",
        url,
        params={"q": query, "from": "0", "startdt": start.isoformat(), "enddt": end.isoformat()},
        timeout=25,
        cache_ttl=21600,
        min_interval=0.3,
        headers={"Accept": "application/json", "User-Agent": SEC_USER_AGENT},
    )
    failed = http_failure("sec_edgar_search", resp, url)
    if failed:
        return failed
    try:
        parsed = parse_edgar(resp.json())
    except ValueError:
        return fail_result("sec_edgar_search", "EDGAR returned non-JSON", source_url=resp.url)
    rows = parsed["rows"]
    entities = []
    for row in rows:
        if row.get("company"):
            entities.append({"type": "organization", "value": row["company"]})
    return ok_result(
        "sec_edgar_search",
        f"EDGAR {query}",
        f"{len(rows)} filings",
        text=readable(rows, intro=f"SEC EDGAR full-text hits for {query}"),
        source_url=resp.url,
        facts={"count": len(rows), "total": parsed.get("total")},
        rows=rows,
        entities=entities,
    )


async def openalex_search(args: dict, ctx):
    query = require(args, "query")
    if not query:
        return fail_result("openalex_search", "missing query")
    url = "https://api.openalex.org/works"
    resp = await ctx.http.request(
        "GET",
        url,
        params={"search": query, "per-page": 8, "mailto": "vantage-osint@localhost"},
        timeout=20,
        cache_ttl=86400,
        min_interval=0.3,
        headers={"Accept": "application/json"},
    )
    failed = http_failure("openalex_search", resp, url)
    if failed:
        return failed
    try:
        rows = parse_openalex(resp.json())
    except ValueError:
        return fail_result("openalex_search", "OpenAlex returned non-JSON", source_url=resp.url)
    entities = []
    relations = []
    for row in rows:
        for author in row.get("authors") or []:
            entities.append({"type": "person", "value": author})
        for inst in row.get("institutions") or []:
            entities.append({"type": "organization", "value": inst})
            if row.get("authors"):
                relations.append(
                    {
                        "src_type": "person",
                        "src": row["authors"][0],
                        "dst_type": "organization",
                        "dst": inst,
                        "rel": "affiliated_with",
                    }
                )
    return ok_result(
        "openalex_search",
        f"OpenAlex {query}",
        f"{len(rows)} works",
        text=readable(
            [
                {
                    "title": row["title"],
                    "year": row["year"],
                    "authors": ", ".join(row["authors"]),
                    "institutions": ", ".join(row["institutions"]),
                    "doi": row["doi"],
                }
                for row in rows
            ],
            intro=f"OpenAlex works for {query}",
        ),
        source_url=resp.url,
        facts={"count": len(rows)},
        rows=rows,
        entities=entities,
        relations=relations,
    )


def _decode_csv(content: bytes) -> str:
    for encoding in ("utf-8-sig", "utf-8", "cp1252", "latin-1"):
        try:
            return content.decode(encoding)
        except UnicodeDecodeError:
            continue
    return content.decode("utf-8", "replace")


async def _load_ofac(ctx) -> tuple[list[dict], str]:
    cache_file = Path(ctx.data_dir) / "cache" / "ofac-sdn.csv"
    stamp = cache_file.with_suffix(".stamp")
    fresh = cache_file.exists() and stamp.exists() and (time.time() - stamp.stat().st_mtime) < 86400
    note = "cache"
    if not fresh:
        last_error = "OFAC download failed"
        for url in _OFAC_URLS:
            resp = await ctx.http.request("GET", url, timeout=40, max_bytes=40_000_000, cache_ttl=0, min_interval=0.5)
            if resp.ok and resp.content:
                cache_file.write_bytes(resp.content)
                stamp.write_text(str(time.time()), encoding="utf-8")
                note = url
                break
            last_error = resp.error or f"HTTP {resp.status}"
        else:
            if cache_file.exists():
                note = "stale-cache"
            else:
                raise RuntimeError(last_error)
    text = _decode_csv(cache_file.read_bytes())
    return parse_ofac_csv(text), note


async def _load_eu(ctx) -> tuple[list[dict], str]:
    cache_file = Path(ctx.data_dir) / "cache" / "eu-fsf.csv"
    stamp = cache_file.with_suffix(".stamp")
    fresh = cache_file.exists() and stamp.exists() and (time.time() - stamp.stat().st_mtime) < 86400
    note = "cache"
    if not fresh:
        resp = await ctx.http.request("GET", _EU_URL, timeout=40, max_bytes=40_000_000, cache_ttl=0, min_interval=0.4)
        if resp.ok and resp.content and b"," in resp.content[:4000] or (resp.ok and resp.content and b";" in resp.content[:4000]):
            cache_file.write_bytes(resp.content)
            stamp.write_text(str(time.time()), encoding="utf-8")
            note = "eu-fsf"
        elif cache_file.exists():
            note = "stale-cache"
        elif _EU_BUNDLE.exists():
            cache_file.write_bytes(_EU_BUNDLE.read_bytes())
            note = "local-cache"
        else:
            raise RuntimeError(resp.error or f"HTTP {resp.status}")
    text = _decode_csv(cache_file.read_bytes())
    return parse_eu_sanctions(text), note


async def sanctions_search(args: dict, ctx):
    query = require(args, "query")
    if not query:
        return fail_result("sanctions_search", "missing query")
    rows = []
    notes = []
    try:
        ofac_rows, source = await _load_ofac(ctx)
        hits = search_ofac(ofac_rows, query)
        for hit in hits:
            rows.append({**hit, "source": "OFAC SDN"})
        notes.append(f"OFAC SDN via {source}: {len(hits)} hits")
        if not hits and re.search(r"[\u0590-\u05FF]", query):
            notes.append("OFAC names are published in Latin script; a Hebrew query may not match a Latin alias.")
    except Exception as exc:  # noqa: BLE001
        notes.append(f"OFAC: {exc}")
    try:
        eu_rows, eu_source = await _load_eu(ctx)
        hits = search_ofac(eu_rows, query)
        for hit in hits:
            rows.append({**hit, "source": "EU FSF", "sdn_type": hit.get("subject_type") or ""})
        notes.append(f"EU FSF via {eu_source}: {len(hits)} hits")
    except Exception as exc:  # noqa: BLE001
        notes.append(f"EU FSF: {exc}")
    key = (ctx.settings.get("opensanctions_key") or "").strip()
    if key:
        resp = await ctx.http.request(
            "GET",
            "https://api.opensanctions.org/search/default",
            params={"q": query, "limit": 12},
            timeout=20,
            cache_ttl=3600,
            min_interval=0.4,
            headers={"Accept": "application/json", "Authorization": f"ApiKey {key}"},
        )
        if resp.ok:
            try:
                for item in parse_opensanctions(resp.json()):
                    rows.append({**item, "source": "OpenSanctions"})
                notes.append("OpenSanctions queried")
            except ValueError:
                notes.append("OpenSanctions returned non-JSON")
        else:
            notes.append(f"OpenSanctions HTTP {resp.status or resp.error}")
    else:
        notes.append("OpenSanctions skipped: no API key in Settings. OFAC SDN and the EU list are the keyless sources.")
    if not rows and all(note.split(":", 1)[0] in {"OFAC", "EU FSF", "OpenSanctions"} and "hits" not in note for note in notes):
        return fail_result("sanctions_search", "; ".join(notes))
    entities = []
    for row in rows:
        label = row.get("name") or row.get("caption") or ""
        if not label:
            continue
        kind = "person" if str(row.get("sdn_type") or row.get("schema") or "").lower() in {"individual", "person"} else "organization"
        entities.append({"type": kind, "value": label})
    return ok_result(
        "sanctions_search",
        f"סנקציות: {query}",
        f"{len(rows)} matches",
        text=readable(rows, intro="; ".join(notes)),
        source_url=_OFAC_URLS[0],
        facts={"count": len(rows), "notes": notes},
        rows=rows,
        entities=entities,
    )


TOOLS = [
    ToolSpec(
        name="crtsh_search",
        group="deep",
        title_he="שקיפות תעודות",
        title_en="Certificate transparency",
        description="Search crt.sh for certificate names and subdomains of a domain.",
        parameters={"type": "object", "properties": {"domain": {"type": "string"}}, "required": ["domain"], "additionalProperties": False},
        fn=crtsh_search,
    ),
    ToolSpec(
        name="gleif_search",
        group="deep",
        title_he="GLEIF",
        title_en="GLEIF",
        description="Search the GLEIF LEI registry for an organization name.",
        parameters={"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"], "additionalProperties": False},
        fn=gleif_search,
    ),
    ToolSpec(
        name="sec_edgar_search",
        group="deep",
        title_he="SEC EDGAR",
        title_en="SEC EDGAR",
        description="Full-text search of SEC EDGAR filings.",
        parameters={"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"], "additionalProperties": False},
        fn=sec_edgar_search,
    ),
    ToolSpec(
        name="openalex_search",
        group="deep",
        title_he="OpenAlex",
        title_en="OpenAlex",
        description="Search OpenAlex for papers, authors and institutions.",
        parameters={"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"], "additionalProperties": False},
        fn=openalex_search,
    ),
    ToolSpec(
        name="sanctions_search",
        group="deep",
        title_he="סנקציות ורשימות מעקב",
        title_en="Sanctions and watchlists",
        description="Search the keyless OFAC SDN list and the EU financial sanctions list, plus OpenSanctions when an API key is configured.",
        parameters={"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"], "additionalProperties": False},
        fn=sanctions_search,
    ),
]
