"""Shared helpers for collection tools."""

from __future__ import annotations

from backend.app.config import effective_tor_proxy
from backend.app.extract import registrable
from backend.app.netutil import host_of, is_blocked_host, is_onion_host, is_public_ip
from backend.app.types import ToolResult, fail_result


def require(args: dict, key: str) -> str:
    value = str((args or {}).get(key) or "").strip()
    return value


def http_failure(tool: str, resp, url: str) -> ToolResult | None:
    if resp.error:
        return fail_result(tool, resp.error, source_url=url)
    if resp.status >= 400:
        return fail_result(tool, f"HTTP {resp.status}", source_url=url or resp.url)
    return None


def readable(rows: list[dict], facts: dict | None = None, intro: str = "") -> str:
    lines = []
    if intro:
        lines.append(intro)
    if facts:
        for key, value in facts.items():
            lines.append(f"{key}: {value}")
    for row in rows:
        if isinstance(row, dict):
            lines.append(" | ".join(f"{k}={v}" for k, v in row.items() if k not in {"tags", "note"}))
        else:
            lines.append(str(row))
    return "\n".join(lines)


def pivot(kind: str, value: str) -> dict:
    return {"kind": kind, "value": value}


def same_site_links(links: list[dict], base_host: str, limit: int = 2) -> list[str]:
    home = registrable(base_host)
    chosen = []
    for link in links:
        url = link.get("url") or ""
        host = host_of(url)
        if not host or is_onion_host(host) or is_blocked_host(host):
            continue
        if registrable(host) != home:
            continue
        if url not in chosen:
            chosen.append(url)
        if len(chosen) >= limit:
            break
    return chosen


def public_ip_list(values: list[str], limit: int = 2) -> list[str]:
    out = []
    for value in values:
        if is_public_ip(value) and value not in out:
            out.append(value)
        if len(out) >= limit:
            break
    return out


def tor_proxy(settings: dict) -> str:
    return effective_tor_proxy(settings)
