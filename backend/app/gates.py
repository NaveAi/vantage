"""Detect paywalls, login walls, and challenge pages in a fetched document."""

from __future__ import annotations

_MARKERS = (
    ("cf-challenge", "challenge"),
    ("just a moment", "challenge"),
    ("attention required", "challenge"),
    ("enable javascript and cookies", "challenge"),
    ("recaptcha", "captcha"),
    ("hcaptcha", "captcha"),
    ("captcha", "captcha"),
    ("subscribe to continue", "paywall"),
    ("subscribe to read", "paywall"),
    ("paywall", "paywall"),
    ("members only", "paywall"),
    ("sign in to continue", "login"),
    ("log in to continue", "login"),
    ("please log in", "login"),
    ("login wall", "login"),
    ("create an account to continue", "login"),
)


def detect_gate(status: int, text: str, headers: dict | None = None) -> str | None:
    """Return a short gate label, or None when the body looks like a real document.

    A long article that merely mentions the word captcha is not a gate.
    HTTP 401, 403, 429, and 451 always are.
    """
    if status in {401, 403, 429, 451}:
        return f"HTTP {status}"
    body = text or ""
    if status == 200 and len(body) > 6000:
        return None
    head = body[:1500].lower()
    header_blob = " ".join(f"{k}:{v}" for k, v in (headers or {}).items()).lower()
    if "cf-mitigated" in header_blob or "cloudflare" in header_blob and len(body) < 2500:
        return "challenge"
    for needle, label in _MARKERS:
        if needle in head and (status >= 400 or len(body) < 3500):
            return label
    return None
