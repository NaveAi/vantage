"""DNS, RDAP, RIPEstat, InternetDB, and abuse.ch lookups."""

from __future__ import annotations

import asyncio
import re

from backend.app.config import effective_tor_proxy  # noqa: F401 — re-exported usage stays in dark tools
from backend.app.netutil import is_ip, is_public_ip
from backend.app.parsers import parse_abuse_threatfox, parse_abuse_urlhaus, parse_dns, parse_internetdb, parse_rdap, parse_ripe
from backend.app.tools.util import http_failure, pivot, public_ip_list, readable, require
from backend.app.types import ToolSpec, fail_result, ok_result

_HASH = re.compile(r"^[A-Fa-f0-9]{32}$|^[A-Fa-f0-9]{40}$|^[A-Fa-f0-9]{64}$")


def default_resolver(name: str) -> dict:
    import dns.resolver

    resolver = dns.resolver.Resolver()
    resolver.lifetime = 4
    resolver.timeout = 2
    out = {"A": [], "AAAA": [], "MX": [], "TXT": [], "NS": [], "errors": {}}
    for rr in ("A", "AAAA", "MX", "TXT", "NS"):
        try:
            answers = resolver.resolve(name, rr)
            if rr == "MX":
                out[rr] = [f"{item.preference} {str(item.exchange).rstrip('.')}" for item in answers]
            elif rr == "TXT":
                out[rr] = [
                    " ".join(part.decode("utf-8", "replace") if isinstance(part, bytes) else str(part) for part in item.strings)
                    for item in answers
                ]
            else:
                out[rr] = [str(item).rstrip(".") for item in answers]
        except Exception as exc:  # noqa: BLE001 — record the DNS failure class, keep other records
            out["errors"][rr] = type(exc).__name__
    return out


async def dns_lookup(args: dict, ctx):
    name = require(args, "name").lower().rstrip(".")
    if not name or " " in name or "/" in name:
        return fail_result("dns_lookup", "missing domain")
    resolved = await asyncio.to_thread(ctx.resolver, name)
    facts = parse_dns(resolved, name)
    ips = public_ip_list(list(facts["A"]) + list(facts["AAAA"]), 2)
    entities = [{"type": "domain", "value": name}]
    relations = []
    for ip in ips:
        entities.append({"type": "ip", "value": ip})
        relations.append({"src_type": "domain", "src": name, "dst_type": "ip", "dst": ip, "rel": "resolves_to"})
    for ns in facts["NS"][:4]:
        entities.append({"type": "domain", "value": ns})
    pivots = [pivot("ip", ip) for ip in ips]
    text = readable([], facts, intro=f"DNS records for {name}")
    return ok_result(
        "dns_lookup",
        f"DNS {name}",
        f"{len(facts['A'])} A records",
        text=text,
        source_url=f"dns://{name}",
        facts=facts,
        entities=entities,
        relations=relations,
        pivots=pivots,
        attributes={"a_records": facts["A"], "aaaa_records": facts["AAAA"]},
    )


async def rdap_lookup(args: dict, ctx):
    query = require(args, "query").lower().rstrip(".")
    if not query:
        return fail_result("rdap_lookup", "missing query")
    if is_ip(query):
        url = f"https://rdap.org/ip/{query}"
    else:
        url = f"https://rdap.org/domain/{query}"
    resp = await ctx.http.request("GET", url, timeout=20, cache_ttl=43200, min_interval=0.4, headers={"Accept": "application/rdap+json, application/json"})
    failed = http_failure("rdap_lookup", resp, url)
    if failed:
        return failed
    try:
        payload = resp.json()
    except ValueError:
        return fail_result("rdap_lookup", "RDAP response was not JSON", source_url=url)
    facts = parse_rdap(payload if isinstance(payload, dict) else {})
    entities = []
    relations = []
    if is_ip(query):
        entities.append({"type": "ip", "value": query})
    else:
        entities.append({"type": "domain", "value": query})
    if facts.get("registrar"):
        entities.append({"type": "organization", "value": facts["registrar"]})
        if not is_ip(query):
            relations.append(
                {
                    "src_type": "domain",
                    "src": query,
                    "dst_type": "organization",
                    "dst": facts["registrar"],
                    "rel": "registered_via",
                }
            )
    for email in facts.get("emails") or []:
        entities.append({"type": "email", "value": email})
    for ns in facts.get("nameservers") or []:
        entities.append({"type": "domain", "value": ns})
    country = facts.get("country") or ""
    if not country:
        for name in facts.get("names") or []:
            if len(name) == 2 and name.isalpha():
                country = name.upper()
                break
    return ok_result(
        "rdap_lookup",
        f"RDAP {query}",
        facts.get("registrar") or facts.get("ldhName") or query,
        text=readable([], facts, intro=f"RDAP record for {query}"),
        source_url=resp.url or url,
        facts=facts,
        entities=entities,
        relations=relations,
        attributes={"country": country, "registrar": facts.get("registrar") or ""},
    )


async def ripestat(args: dict, ctx):
    resource = require(args, "resource")
    if not resource:
        return fail_result("ripestat", "missing resource")
    base = "https://stat.ripe.net/data"
    headers = {"Accept": "application/json"}
    asn_mode = resource.upper().startswith("AS") or (resource.isdigit() and not is_ip(resource))
    if asn_mode:
        asn = resource.upper() if resource.upper().startswith("AS") else f"AS{resource}"
        overview = await ctx.http.request(
            "GET", f"{base}/as-overview/data.json", params={"resource": asn}, timeout=20, cache_ttl=43200, min_interval=0.4, headers=headers
        )
        failed = http_failure("ripestat", overview, overview.url)
        if failed:
            return failed
        try:
            facts = parse_ripe(None, None, overview.json())
        except ValueError:
            return fail_result("ripestat", "RIPEstat returned non-JSON", source_url=overview.url)
        facts["resource"] = asn
        entities = [{"type": "asn", "value": asn}]
        if facts.get("holder"):
            entities.append({"type": "organization", "value": facts["holder"]})
        return ok_result(
            "ripestat",
            f"RIPEstat {asn}",
            facts.get("holder") or asn,
            text=readable([], facts, intro=f"RIPEstat overview for {asn}"),
            source_url=overview.url,
            facts=facts,
            entities=entities,
        )
    network = await ctx.http.request(
        "GET", f"{base}/network-info/data.json", params={"resource": resource}, timeout=20, cache_ttl=43200, min_interval=0.4, headers=headers
    )
    prefix = await ctx.http.request(
        "GET", f"{base}/prefix-overview/data.json", params={"resource": resource}, timeout=20, cache_ttl=43200, min_interval=0.4, headers=headers
    )
    failed = http_failure("ripestat", network, network.url) or http_failure("ripestat", prefix, prefix.url)
    if failed:
        return failed
    try:
        facts = parse_ripe(network.json(), prefix.json())
    except ValueError:
        return fail_result("ripestat", "RIPEstat returned non-JSON", source_url=network.url)
    entities = []
    relations = []
    if is_ip(resource):
        entities.append({"type": "ip", "value": resource})
    for item in facts.get("asns") or []:
        asn = item.get("asn")
        if asn is None:
            continue
        label = f"AS{asn}" if not str(asn).upper().startswith("AS") else str(asn)
        entities.append({"type": "asn", "value": label})
        if is_ip(resource):
            relations.append({"src_type": "ip", "src": resource, "dst_type": "asn", "dst": label, "rel": "announced_by"})
        if item.get("holder"):
            entities.append({"type": "organization", "value": item["holder"]})
    return ok_result(
        "ripestat",
        f"RIPEstat {resource}",
        facts.get("prefix") or resource,
        text=readable([], facts, intro=f"RIPEstat for {resource}"),
        source_url=network.url,
        facts=facts,
        entities=entities,
        relations=relations,
    )


async def shodan_internetdb(args: dict, ctx):
    ip = require(args, "ip")
    if not is_ip(ip):
        return fail_result("shodan_internetdb", "missing IP")
    url = f"https://internetdb.shodan.io/{ip}"
    resp = await ctx.http.request("GET", url, timeout=20, cache_ttl=21600, min_interval=0.5, headers={"Accept": "application/json"})
    if resp.status == 404:
        return ok_result(
            "shodan_internetdb",
            f"InternetDB {ip}",
            "no record",
            text=f"Shodan InternetDB has no record for {ip}.",
            source_url=url,
            facts={"ip": ip, "ports": [], "hostnames": [], "vulns": []},
            entities=[{"type": "ip", "value": ip}],
        )
    failed = http_failure("shodan_internetdb", resp, url)
    if failed:
        return failed
    try:
        facts = parse_internetdb(resp.json())
    except ValueError:
        return fail_result("shodan_internetdb", "InternetDB returned non-JSON", source_url=url)
    entities = [{"type": "ip", "value": ip}]
    relations = []
    for host in facts.get("hostnames") or []:
        entities.append({"type": "domain", "value": host})
        relations.append({"src_type": "ip", "src": ip, "dst_type": "domain", "dst": host, "rel": "hostname"})
    for cve in facts.get("vulns") or []:
        entities.append({"type": "cve", "value": cve})
    return ok_result(
        "shodan_internetdb",
        f"InternetDB {ip}",
        f"{len(facts.get('ports') or [])} ports",
        text=readable([], facts, intro=f"InternetDB for {ip}"),
        source_url=url,
        facts=facts,
        entities=entities,
        relations=relations,
    )


async def abusech_lookup(args: dict, ctx):
    indicator = require(args, "indicator")
    if not indicator:
        return fail_result("abusech_lookup", "missing indicator")
    key = (ctx.settings.get("abusech_key") or "").strip()
    headers = {"Accept": "application/json", "Content-Type": "application/json"}
    if key:
        headers["Auth-Key"] = key
    rows = []
    notes = []
    # URLhaus host or URL lookup.
    if indicator.startswith("http://") or indicator.startswith("https://"):
        urlhaus = await ctx.http.request(
            "POST",
            "https://urlhaus-api.abuse.ch/v1/url/",
            json_body={"url": indicator},
            timeout=20,
            cache_ttl=1800,
            min_interval=0.6,
            headers=headers,
        )
    else:
        urlhaus = await ctx.http.request(
            "POST",
            "https://urlhaus-api.abuse.ch/v1/host/",
            json_body={"host": indicator},
            timeout=20,
            cache_ttl=1800,
            min_interval=0.6,
            headers=headers,
        )
    if urlhaus.status in {401, 403} or urlhaus.status == 410:
        notes.append("URLhaus requires a free abuse.ch Auth-Key (Settings).")
    elif urlhaus.ok:
        try:
            parsed = parse_abuse_urlhaus(urlhaus.json())
            rows.extend(parsed["rows"])
            notes.append(f"URLhaus status: {parsed['query_status'] or 'ok'}")
        except ValueError:
            notes.append("URLhaus returned non-JSON")
    elif urlhaus.error:
        notes.append(f"URLhaus: {urlhaus.error}")
    else:
        notes.append(f"URLhaus HTTP {urlhaus.status}")

    threat = await ctx.http.request(
        "POST",
        "https://threatfox-api.abuse.ch/api/v1/",
        json_body={"query": "search_ioc", "search_term": indicator},
        timeout=20,
        cache_ttl=1800,
        min_interval=0.6,
        headers=headers,
    )
    if threat.status in {401, 403} or threat.status == 410:
        notes.append("ThreatFox requires a free abuse.ch Auth-Key (Settings).")
    elif threat.ok:
        try:
            parsed = parse_abuse_threatfox(threat.json())
            rows.extend(parsed["rows"])
            notes.append(f"ThreatFox status: {parsed['query_status'] or 'ok'}")
        except ValueError:
            notes.append("ThreatFox returned non-JSON")
    elif threat.error:
        notes.append(f"ThreatFox: {threat.error}")
    else:
        notes.append(f"ThreatFox HTTP {threat.status}")

    if not rows and any("Auth-Key" in note for note in notes):
        return fail_result("abusech_lookup", " ".join(notes), source_url="https://auth.abuse.ch/")
    entities = []
    if is_ip(indicator):
        entities.append({"type": "ip", "value": indicator})
    elif "." in indicator and " " not in indicator and not indicator.startswith("http"):
        entities.append({"type": "domain", "value": indicator})
    for row in rows:
        if row.get("malware"):
            entities.append({"type": "topic", "value": str(row["malware"])})
        if row.get("url"):
            entities.append({"type": "url", "value": row["url"]})
    return ok_result(
        "abusech_lookup",
        f"abuse.ch {indicator}",
        f"{len(rows)} records",
        text=readable(rows, intro="; ".join(notes)),
        source_url="https://urlhaus.abuse.ch/",
        facts={"indicator": indicator, "notes": notes, "count": len(rows)},
        rows=rows,
        entities=entities,
    )


TOOLS = [
    ToolSpec(
        name="dns_lookup",
        group="infra",
        title_he="DNS",
        title_en="DNS",
        description="Resolve A, AAAA, MX, TXT and NS records for a domain.",
        parameters={"type": "object", "properties": {"name": {"type": "string"}}, "required": ["name"], "additionalProperties": False},
        fn=dns_lookup,
    ),
    ToolSpec(
        name="rdap_lookup",
        group="infra",
        title_he="RDAP / WHOIS",
        title_en="RDAP / WHOIS",
        description="Look up registration data for a domain or IP through RDAP.",
        parameters={"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"], "additionalProperties": False},
        fn=rdap_lookup,
    ),
    ToolSpec(
        name="ripestat",
        group="infra",
        title_he="RIPEstat",
        title_en="RIPEstat",
        description="Look up prefix, ASN and holder information for an IP, prefix, or ASN via RIPEstat.",
        parameters={"type": "object", "properties": {"resource": {"type": "string"}}, "required": ["resource"], "additionalProperties": False},
        fn=ripestat,
    ),
    ToolSpec(
        name="shodan_internetdb",
        group="infra",
        title_he="Shodan InternetDB",
        title_en="Shodan InternetDB",
        description="Read the free InternetDB record for an IP: ports, hostnames, CPEs, tags and CVEs.",
        parameters={"type": "object", "properties": {"ip": {"type": "string"}}, "required": ["ip"], "additionalProperties": False},
        fn=shodan_internetdb,
    ),
    ToolSpec(
        name="abusech_lookup",
        group="infra",
        title_he="abuse.ch",
        title_en="abuse.ch",
        description="Check URLhaus and ThreatFox for a URL, domain, IP or hash. A free Auth-Key may be required.",
        parameters={"type": "object", "properties": {"indicator": {"type": "string"}}, "required": ["indicator"], "additionalProperties": False},
        fn=abusech_lookup,
    ),
]
