"""Shared fakes for offline tests."""

from __future__ import annotations

import os
from pathlib import Path

# Keep the test suite off the live DuckDuckGo client. The cascade still runs.
os.environ.setdefault("VANTAGE_DISABLE_DDGS", "1")

import pytest

from backend.app.types import HttpResponse, ToolContext


class FakeHTTP:
    def __init__(self, routes: dict | None = None, default: HttpResponse | None = None):
        self.routes = routes or {}
        self.default = default
        self.calls: list[dict] = []

    async def request(self, method: str, url: str, **kwargs):
        self.calls.append(
            {
                "method": method,
                "url": url,
                "params": kwargs.get("params"),
                "json_body": kwargs.get("json_body"),
                "data": kwargs.get("data"),
                "proxy": kwargs.get("proxy"),
                "headers": kwargs.get("headers"),
            }
        )
        matches = [key for key in self.routes if key in url]
        if matches:
            key = max(matches, key=len)
            value = self.routes[key]
            if callable(value):
                value = value(method, url, kwargs)
            if isinstance(value, HttpResponse):
                return value
            if isinstance(value, tuple):
                status, body, headers = value if len(value) == 3 else (*value, {})
                if isinstance(body, (dict, list)):
                    import json

                    text = json.dumps(body)
                    return HttpResponse(status=status, url=url, text=text, headers=headers or {"content-type": "application/json"})
                if isinstance(body, bytes):
                    return HttpResponse(status=status, url=url, content=body, headers=headers or {})
                return HttpResponse(status=status, url=url, text=str(body), headers=headers or {})
        if self.default is not None:
            return self.default
        return HttpResponse(status=404, url=url, text="not mocked")


def html(url: str, body: str, status: int = 200) -> HttpResponse:
    return HttpResponse(status=status, url=url, text=body, headers={"content-type": "text/html"})


def json_resp(url: str, payload, status: int = 200) -> HttpResponse:
    import json

    return HttpResponse(status=status, url=url, text=json.dumps(payload), headers={"content-type": "application/json"})


@pytest.fixture
def data_dir(tmp_path: Path) -> Path:
    folder = tmp_path / "data"
    (folder / "media").mkdir(parents=True)
    (folder / "cache").mkdir(parents=True)
    return folder


def make_ctx(http, data_dir: Path, settings: dict | None = None, resolver=None) -> ToolContext:
    return ToolContext(
        http=http,
        settings=settings or {},
        data_dir=data_dir,
        resolver=resolver or (lambda name: {"A": ["93.184.216.34"], "AAAA": [], "MX": [], "TXT": [], "NS": []}),
        locale="en",
    )
