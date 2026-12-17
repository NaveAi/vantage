"""OpenAI-compatible LLM providers. Keys come from SQLite, never from the repo."""

from __future__ import annotations

from dataclasses import dataclass, field

import httpx

from backend.app.config import PRESETS, llm_configured
from backend.app.util import clip, redact


@dataclass
class Decision:
    kind: str  # tool | stop | error
    tool: str | None = None
    args: dict = field(default_factory=dict)
    reasoning: str = ""
    error: str = ""


class LLMClient:
    def __init__(self, settings: dict):
        self.settings = settings

    def configured(self) -> bool:
        return llm_configured(self.settings)

    def _base(self) -> str:
        return (self.settings.get("llm_base_url") or "").strip().rstrip("/")

    def _model(self) -> str:
        return (self.settings.get("llm_model") or "").strip()

    def _key(self) -> str:
        return (self.settings.get("llm_api_key") or "").strip()

    def _headers(self) -> dict:
        headers = {"Content-Type": "application/json"}
        key = self._key()
        if key:
            headers["Authorization"] = f"Bearer {key}"
        base = self._base()
        if "openrouter.ai" in base:
            headers["HTTP-Referer"] = "http://localhost:8080"
            headers["X-Title"] = "Vantage"
        return headers

    async def chat(
        self,
        messages: list[dict],
        tools: list[dict] | None = None,
        *,
        temperature: float = 0.2,
        max_tokens: int = 900,
    ) -> dict:
        if not self._base():
            raise RuntimeError("LLM base URL is empty")
        payload: dict = {
            "model": self._model(),
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
        }
        if tools:
            payload["tools"] = tools
            payload["tool_choice"] = "auto"
        url = self._base() + "/chat/completions"
        try:
            async with httpx.AsyncClient(timeout=httpx.Timeout(60.0, connect=10.0)) as client:
                response = await client.post(url, json=payload, headers=self._headers())
        except httpx.HTTPError as exc:
            raise RuntimeError(redact(f"{type(exc).__name__}: {exc}", self._key())) from exc
        body = response.text[:4000]
        if response.status_code >= 400:
            raise RuntimeError(redact(f"HTTP {response.status_code}: {body}", self._key()))
        try:
            data = response.json()
        except ValueError as exc:
            raise RuntimeError("LLM returned a non-JSON body") from exc
        if isinstance(data, dict) and data.get("error"):
            err = data["error"]
            message = err.get("message") if isinstance(err, dict) else str(err)
            raise RuntimeError(redact(str(message), self._key()))
        return _parse_completion(data)

    async def decide(self, messages: list[dict], schemas: list[dict]) -> Decision:
        data = await self.chat(messages, tools=schemas or None, max_tokens=700)
        if data["tool_calls"]:
            call = data["tool_calls"][0]
            return Decision(kind="tool", tool=call["name"], args=call["arguments"], reasoning=data["content"])
        return Decision(kind="stop", reasoning=data["content"])

    async def test_connection(self) -> dict:
        model = self._model()
        models: list[str] = []
        if not model:
            models = await self.list_models()
            if not models:
                return {"ok": False, "error": "no model selected and none were discovered", "models": []}
            model = models[0]
            self.settings = dict(self.settings)
            self.settings["llm_model"] = model
        try:
            data = await self.chat(
                [{"role": "user", "content": "Reply with the single word ok."}],
                temperature=0,
                max_tokens=16,
            )
        except Exception as exc:  # noqa: BLE001 — surface the provider error to the analyst
            return {"ok": False, "error": str(exc), "model": model, "models": models}
        return {"ok": True, "model": model, "preview": clip(data.get("content") or "", 200), "models": models}

    async def list_models(self) -> list[str]:
        base = self._base()
        if not base:
            return []
        headers = self._headers()
        urls = [base + "/models"]
        if "11434" in base:
            urls.append(base.rsplit("/v1", 1)[0] + "/api/tags")
        async with httpx.AsyncClient(timeout=httpx.Timeout(15.0, connect=5.0)) as client:
            for url in urls:
                try:
                    response = await client.get(url, headers=headers)
                except httpx.HTTPError:
                    continue
                if response.status_code >= 400:
                    continue
                try:
                    payload = response.json()
                except ValueError:
                    continue
                names = _model_ids(payload)
                if names:
                    return names
        return []


def _model_ids(payload: dict) -> list[str]:
    names: list[str] = []
    if isinstance(payload, dict):
        for item in payload.get("data") or []:
            if isinstance(item, dict) and item.get("id"):
                names.append(str(item["id"]))
        for item in payload.get("models") or []:
            if isinstance(item, dict):
                name = item.get("name") or item.get("model")
                if name:
                    names.append(str(name))
    return names


def _content_text(content) -> str:
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for part in content:
            if isinstance(part, dict):
                parts.append(str(part.get("text") or ""))
            else:
                parts.append(str(part))
        return "\n".join(p for p in parts if p)
    return str(content)


def _parse_completion(data: dict) -> dict:
    choices = data.get("choices") or []
    if not choices:
        return {"content": "", "tool_calls": []}
    message = (choices[0] or {}).get("message") or {}
    calls = []
    for call in message.get("tool_calls") or []:
        fn = call.get("function") or {}
        raw_args = fn.get("arguments") or "{}"
        if isinstance(raw_args, str):
            import json

            try:
                parsed = json.loads(raw_args) if raw_args.strip() else {}
            except json.JSONDecodeError:
                parsed = {}
        elif isinstance(raw_args, dict):
            parsed = raw_args
        else:
            parsed = {}
        if not isinstance(parsed, dict):
            parsed = {}
        calls.append({"id": call.get("id"), "name": fn.get("name") or "", "arguments": parsed})
    return {"content": _content_text(message.get("content")).strip(), "tool_calls": calls}


def public_presets() -> list[dict]:
    return [
        {
            "id": key,
            "label": value["label"],
            "base_url": value["base_url"],
            "model": value["model"],
            "needs_key": value["needs_key"],
        }
        for key, value in PRESETS.items()
    ]


def apply_preset(preset: str, base_url: str, model: str) -> tuple[str, str]:
    spec = PRESETS.get(preset or "")
    if not spec or preset == "custom":
        return base_url.strip(), model.strip()
    return (base_url.strip() or spec["base_url"]), (model.strip() or spec["model"])
