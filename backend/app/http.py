"""HTTP client with caching, per-host rate limits, and size caps.

Public pages are fetched here. User uploads never leave the machine through this client
unless the analyst explicitly runs a tool that sends a query string (a name or domain),
never the file bytes.
"""

from __future__ import annotations

import asyncio
import hashlib
import re
import time
from urllib.parse import urlencode, urlparse

import httpx

from backend.app.db import DB
from backend.app.types import HttpResponse
from backend.app.util import redact

_CHARSET = re.compile(r"charset=([\w.-]+)", re.IGNORECASE)


class HttpClient:
    def __init__(self, db: DB | None, user_agent: str, transport=None):
        self.db = db
        self.user_agent = user_agent
        self.transport = transport
        self._next: dict[str, float] = {}
        self._lock = asyncio.Lock()

    async def aclose(self) -> None:
        return None

    async def request(
        self,
        method: str,
        url: str,
        *,
        params: dict | None = None,
        json_body=None,
        data=None,
        headers: dict | None = None,
        timeout: float = 20.0,
        cache_ttl: float = 0,
        min_interval: float = 0.0,
        proxy: str | None = None,
        max_bytes: int = 2_000_000,
        follow_redirects: bool = True,
    ) -> HttpResponse:
        method = method.upper()
        cache_key = _cache_key(method, url, params, json_body, data)
        if method == "GET" and cache_ttl and self.db is not None and not proxy:
            cached = self.db.cache_get(cache_key)
            if cached is not None:
                body = cached["body"] or b""
                return _decode(cached["status"], cached["final_url"] or url, body, {"content-type": cached["content_type"] or ""})

        await self._throttle(url, proxy, min_interval)
        try:
            content, status, final_url, resp_headers, truncated = await self._read(
                method,
                url,
                params=params,
                json_body=json_body,
                data=data,
                headers=headers,
                timeout=timeout,
                proxy=proxy,
                max_bytes=max_bytes,
                follow_redirects=follow_redirects,
            )
        except httpx.TimeoutException:
            return HttpResponse(status=0, url=url, error="timeout")
        except httpx.HTTPError as exc:
            return HttpResponse(status=0, url=url, error=type(exc).__name__)

        response = _decode(status, final_url, content, resp_headers, truncated=truncated)
        if (
            self.db is not None
            and cache_ttl
            and method in {"GET", "POST"}
            and response.status == 200
            and not truncated
            and not proxy
            and len(content) <= 2_000_000
        ):
            self.db.cache_set(cache_key, status, final_url, resp_headers.get("content-type", ""), content, cache_ttl)
        return response

    async def _throttle(self, url: str, proxy: str | None, min_interval: float) -> None:
        if min_interval <= 0:
            return
        host = urlparse(url).netloc or url
        key = f"{proxy or ''}|{host}"
        async with self._lock:
            now = time.monotonic()
            wait = self._next.get(key, 0.0) - now
            scheduled = max(now, self._next.get(key, 0.0))
            self._next[key] = scheduled + min_interval
        if wait > 0:
            await asyncio.sleep(wait)

    async def _read(
        self,
        method: str,
        url: str,
        *,
        params,
        json_body,
        data,
        headers,
        timeout: float,
        proxy: str | None,
        max_bytes: int,
        follow_redirects: bool,
    ):
        request_headers = {"User-Agent": self.user_agent, "Accept": "*/*"}
        if headers:
            request_headers.update(headers)
        kwargs = {
            "timeout": httpx.Timeout(timeout, connect=min(8.0, timeout)),
            "follow_redirects": follow_redirects,
            "max_redirects": 5,
            "headers": request_headers,
        }
        if proxy:
            kwargs["proxy"] = proxy
        elif self.transport is not None:
            kwargs["transport"] = self.transport
        async with httpx.AsyncClient(**kwargs) as client:
            async with client.stream(method, url, params=params, json=json_body, data=data) as response:
                chunks = []
                total = 0
                truncated = False
                async for chunk in response.aiter_bytes():
                    if not chunk:
                        continue
                    if total + len(chunk) > max_bytes:
                        chunks.append(chunk[: max_bytes - total])
                        truncated = True
                        break
                    chunks.append(chunk)
                    total += len(chunk)
                content = b"".join(chunks)
                resp_headers = {k.lower(): v for k, v in response.headers.items()}
                return content, response.status_code, str(response.url), resp_headers, truncated


def _cache_key(method: str, url: str, params, json_body, data) -> str:
    raw = repr((method, url, params, json_body, data if isinstance(data, (str, bytes)) else repr(data)))
    return hashlib.sha256(raw.encode("utf-8", "replace")).hexdigest()


def _decode(status: int, url: str, content: bytes, headers: dict, truncated: bool = False) -> HttpResponse:
    ctype = headers.get("content-type", "") or ""
    charset = "utf-8"
    match = _CHARSET.search(ctype)
    if match:
        charset = match.group(1)
    try:
        text = content.decode(charset, "replace")
    except LookupError:
        text = content.decode("utf-8", "replace")
    return HttpResponse(status=status, url=url, text=text, content=content, headers=headers, truncated=truncated)


def safe_error(exc: Exception, secret: str | None = None) -> str:
    return redact(f"{type(exc).__name__}: {exc}", secret)
