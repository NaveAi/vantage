"""Shared result objects for tools and the collector."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable


@dataclass
class HttpResponse:
    status: int
    url: str
    text: str = ""
    content: bytes = b""
    headers: dict = field(default_factory=dict)
    error: str | None = None
    truncated: bool = False

    def __post_init__(self) -> None:
        self.headers = {str(k).lower(): v for k, v in (self.headers or {}).items()}
        if self.content and not self.text:
            self.text = self.content.decode("utf-8", "replace")
        if self.text and not self.content:
            self.content = self.text.encode("utf-8")

    def json(self) -> Any:
        import json

        return json.loads(self.text or "null")

    @property
    def ok(self) -> bool:
        return self.error is None and 200 <= self.status < 300


@dataclass
class ToolContext:
    http: Any
    settings: dict
    data_dir: Any
    resolver: Callable
    locale: str = "he"


@dataclass
class ToolResult:
    tool: str
    ok: bool
    title: str
    summary: str
    text: str = ""
    source_url: str = ""
    facts: dict = field(default_factory=dict)
    rows: list = field(default_factory=list)
    entities: list = field(default_factory=list)
    relations: list = field(default_factory=list)
    pivots: list = field(default_factory=list)
    attributes: dict = field(default_factory=dict)
    blocked_onions: list = field(default_factory=list)
    error: str | None = None
    media: tuple | None = None  # (bytes, mime)

    def as_public(self) -> dict:
        return {
            "tool": self.tool,
            "ok": self.ok,
            "title": self.title,
            "summary": self.summary,
            "text": self.text,
            "source_url": self.source_url,
            "facts": self.facts,
            "rows": self.rows,
            "error": self.error,
        }


def ok_result(tool: str, title: str, summary: str, **kwargs: Any) -> ToolResult:
    return ToolResult(tool=tool, ok=True, title=title, summary=summary, **kwargs)


def fail_result(tool: str, error: str, **kwargs: Any) -> ToolResult:
    return ToolResult(tool=tool, ok=False, title=kwargs.pop("title", tool), summary=error, error=error, **kwargs)


@dataclass
class ToolSpec:
    name: str
    group: str
    title_he: str
    title_en: str
    description: str
    parameters: dict
    fn: Callable

    def public(self) -> dict:
        required = list((self.parameters or {}).get("required") or [])
        return {
            "name": self.name,
            "title_he": self.title_he,
            "title_en": self.title_en,
            "description": self.description,
            "param": required[0] if required else "query",
        }

    def schema(self) -> dict:
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.parameters,
            },
        }
