"""Runtime paths and provider presets. No secrets live here."""

from __future__ import annotations

import os
from pathlib import Path

VERSION = "2.0.0"
APP_NAME = "Vantage"
DEFAULT_PORT = 8080

# Identifies this local workstation to public APIs. Nominatim requires a UA.
USER_AGENT = "VantageOSINT/2.0 (local research workstation; +http://localhost:8080)"
SEC_USER_AGENT = "VantageOSINT/1.0 local-research@localhost"
ROBOTS_AGENT = "VantageOSINT"

# Collector groups the analyst can toggle. Lab tools are separate.
COLLECTOR_GROUPS = ("surface", "deep", "infra", "dark", "social")

PRESETS: dict[str, dict] = {
    "groq": {
        "label": "Groq (Free Tier)",
        "base_url": "https://api.groq.com/openai/v1",
        "model": "llama-3.3-70b-versatile",
        "needs_key": True,
    },
    "gemini": {
        "label": "Google Gemini (AI Studio)",
        "base_url": "https://generativelanguage.googleapis.com/v1beta/openai",
        "model": "gemini-2.5-flash",
        "needs_key": True,
    },
    "openrouter": {
        "label": "OpenRouter (Free Models)",
        "base_url": "https://openrouter.ai/api/v1",
        "model": "meta-llama/llama-3.3-70b-instruct:free",
        "needs_key": True,
    },
    "ollama": {
        "label": "Local Ollama",
        "base_url": "http://localhost:11434/v1",
        "model": "",
        "needs_key": False,
    },
    "custom": {
        "label": "Custom OpenAI-compatible",
        "base_url": "",
        "model": "",
        "needs_key": True,
    },
}

DEFAULT_SETTINGS = {
    "llm_preset": "",
    "llm_base_url": "",
    "llm_model": "",
    "llm_api_key": "",
    "tor_socks_proxy": "",
    "searxng_url": "",
    "abusech_key": "",
    "opensanctions_key": "",
    "locale": "he",
}


def repo_root() -> Path:
    return Path(__file__).resolve().parents[2]


def frontend_dir() -> Path:
    return repo_root() / "frontend"


def resolve_data_dir(explicit: Path | None = None) -> Path:
    if explicit is not None:
        path = Path(explicit)
    else:
        env = os.environ.get("VANTAGE_DATA", "").strip()
        path = Path(env) if env else Path.cwd() / "data"
    path.mkdir(parents=True, exist_ok=True)
    (path / "media").mkdir(exist_ok=True)
    (path / "cache").mkdir(exist_ok=True)
    return path


def effective_tor_proxy(settings: dict) -> str:
    chosen = (settings.get("tor_socks_proxy") or "").strip()
    if not chosen:
        chosen = os.environ.get("TOR_SOCKS_PROXY", "").strip()
    if chosen.startswith("socks5://"):
        chosen = "socks5h://" + chosen[len("socks5://") :]
    if chosen.startswith("socks4://"):
        chosen = "socks5h://" + chosen[len("socks4://") :]
    return chosen


def llm_configured(settings: dict) -> bool:
    base = (settings.get("llm_base_url") or "").strip()
    model = (settings.get("llm_model") or "").strip()
    preset = (settings.get("llm_preset") or "").strip()
    if preset == "ollama":
        return bool(base)
    if not base or not model:
        return False
    if preset == "custom" or PRESETS.get(preset, {}).get("needs_key", True):
        return bool((settings.get("llm_api_key") or "").strip())
    return True
