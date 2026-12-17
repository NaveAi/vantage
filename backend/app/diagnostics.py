"""Live connectivity checks for OSINT sources, the configured LLM, and Tor."""

from __future__ import annotations

import socket
from urllib.parse import urlparse

import httpx

from backend.app.llm import LLMClient


def _check(name: str, ok: bool, detail: str, skipped: bool = False) -> dict:
    return {"id": name, "ok": ok, "detail": detail, "skipped": skipped}


async def _probe(http, name: str, url: str, params: dict | None = None) -> dict:
    try:
        resp = await http.request(
            "GET",
            url,
            params=params or {},
            timeout=8,
            cache_ttl=0,
            min_interval=0.1,
            max_bytes=200_000,
            headers={"Accept": "*/*"},
        )
    except Exception as exc:  # noqa: BLE001
        return _check(name, False, f"{type(exc).__name__}: {exc}")
    if resp.error:
        return _check(name, False, resp.error)
    if resp.status >= 400:
        return _check(name, False, f"HTTP {resp.status}")
    sample = (resp.text or "")[:80].replace("\n", " ")
    return _check(name, True, f"HTTP {resp.status} {sample}")


async def tor_circuit(proxy: str) -> dict:
    """Confirm a Tor circuit, not merely that a TCP port accepts connections."""
    if not proxy:
        return _check("tor", True, "no proxy configured", skipped=True)
    parsed = urlparse(proxy)
    host = parsed.hostname or "127.0.0.1"
    port = parsed.port or 9050
    try:
        with socket.create_connection((host, port), 0.6):
            pass
    except OSError as exc:
        return _check("tor", False, f"SOCKS port closed ({type(exc).__name__})")
    try:
        async with httpx.AsyncClient(proxy=proxy, timeout=httpx.Timeout(12.0, connect=5.0)) as client:
            response = await client.get("https://check.torproject.org/api/ip")
        data = response.json()
    except Exception as exc:  # noqa: BLE001
        return _check("tor", False, f"circuit check failed ({type(exc).__name__})")
    is_tor = bool(data.get("IsTor")) if isinstance(data, dict) else False
    ip = data.get("IP") if isinstance(data, dict) else ""
    detail = f"IsTor={is_tor}" + (f" exit={ip}" if ip else "")
    return _check("tor", is_tor, detail)


async def run_diagnostics(http, settings: dict) -> dict:
    wiki, news, photon, llm_row, tor = await _gather(http, settings)
    checks = [wiki, news, photon, llm_row, tor]
    required = [row for row in checks if not row.get("skipped")]
    return {"ok": all(row["ok"] for row in required) if required else True, "checks": checks}


async def _gather(http, settings: dict):
    import asyncio

    wiki = _probe(
        http,
        "wikipedia",
        "https://en.wikipedia.org/w/api.php",
        {"action": "query", "meta": "siteinfo", "format": "json"},
    )
    news = _probe(
        http,
        "google_news",
        "https://news.google.com/rss/search",
        {"q": "osint", "hl": "en", "gl": "US", "ceid": "US:en"},
    )
    photon = _probe(http, "photon", "https://photon.komoot.io/api/", {"q": "jerusalem", "limit": 1})
    llm_task = _llm(settings)
    tor_task = tor_circuit((settings.get("effective_tor_proxy") or settings.get("tor_socks_proxy") or ""))
    return await asyncio.gather(wiki, news, photon, llm_task, tor_task)


async def _llm(settings: dict) -> dict:
    client = LLMClient(settings)
    if not client.configured() and (settings.get("llm_preset") or "") != "ollama":
        return _check("llm", True, "not configured", skipped=True)
    try:
        result = await client.test_connection()
    except Exception as exc:  # noqa: BLE001
        return _check("llm", False, type(exc).__name__)
    if result.get("ok"):
        return _check("llm", True, result.get("preview") or result.get("model") or "ok")
    return _check("llm", False, result.get("error") or "failed")
