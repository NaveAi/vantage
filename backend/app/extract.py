"""General-purpose clue extraction. No organization or domain is special-cased."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from urllib.parse import urlparse

from backend.app.netutil import is_ip, is_public_ip

URL_RE = re.compile(r"https?://[^\s<>'\"\]\)]+", re.IGNORECASE)
EMAIL_RE = re.compile(r"\b[A-Z0-9._%+\-]+@[A-Z0-9.\-]+\.[A-Z]{2,24}\b", re.IGNORECASE)
IPV4_RE = re.compile(r"\b(?:(?:25[0-5]|2[0-4]\d|[01]?\d\d?)\.){3}(?:25[0-5]|2[0-4]\d|[01]?\d\d?)\b")
IPV6_RE = re.compile(r"\b(?:[A-F0-9]{1,4}:){2,7}[A-F0-9:]{0,40}\b", re.IGNORECASE)
ONION_RE = re.compile(r"\b[a-z2-7]{16,56}\.onion\b", re.IGNORECASE)
DOMAIN_RE = re.compile(r"\b(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,24}\b", re.IGNORECASE)
HANDLE_RE = re.compile(r"(?<![\w@])@([A-Za-z][A-Za-z0-9_]{2,30})")
COORD_RE = re.compile(r"(?<!\d)(-?\d{1,2}\.\d{3,7})\s*[, ]\s*(-?\d{1,3}\.\d{3,7})(?!\d)")
DMS_RE = re.compile(
    r"(\d{1,2})\s*[°]\s*(\d{1,2})\s*[\'′]\s*(\d{1,2}(?:\.\d+)?)?\s*[\"″]?\s*([NSns])"
    r"\s*[, ]?\s*"
    r"(\d{1,3})\s*[°]\s*(\d{1,2})\s*[\'′]\s*(\d{1,2}(?:\.\d+)?)?\s*[\"″]?\s*([EWew])"
)
CVE_RE = re.compile(r"\bCVE-\d{4}-\d{4,7}\b", re.IGNORECASE)
TELEGRAM_RE = re.compile(r"(?:https?://)?t\.me/(?:s/)?([A-Za-z][A-Za-z0-9_]{3,})", re.IGNORECASE)
ISO_DATE_RE = re.compile(r"\b((?:19|20)\d{2})-(\d{2})-(\d{2})\b")
DMY_RE = re.compile(r"\b(\d{1,2})[./](\d{1,2})[./]((?:19|20)\d{2})\b")

_FILE_TLDS = {
    "png", "jpg", "jpeg", "gif", "webp", "svg", "css", "js", "map", "woff", "woff2",
    "ttf", "eot", "mp4", "mp3", "pdf", "zip", "gz", "html", "htm", "php", "asp",
}
_MULTI_SUFFIX = {
    "co.uk", "org.uk", "ac.uk", "gov.uk", "co.il", "org.il", "ac.il", "gov.il",
    "com.au", "net.au", "co.jp", "com.br", "co.za", "com.tr", "co.kr",
}

_CAPS = {
    "url": 15,
    "domain": 25,
    "email": 10,
    "ip": 10,
    "onion": 8,
    "coordinate": 6,
    "handle": 8,
    "cve": 8,
}


@dataclass
class Extract:
    entities: list[dict] = field(default_factory=list)
    dates: list[str] = field(default_factory=list)


def normalize(etype: str, value: str) -> str:
    value = (value or "").strip()
    if etype in {"domain", "email", "handle", "onion", "cve"}:
        return value.lower().rstrip(".")
    if etype == "ip":
        return value.lower()
    if etype == "coordinate":
        lat, lon = _split_coord(value)
        return f"{lat:.5f},{lon:.5f}"
    if etype == "url":
        return value.rstrip(".,);")
    return value.casefold()


def _split_coord(value: str) -> tuple[float, float]:
    lat_s, lon_s = value.split(",", 1)
    return float(lat_s), float(lon_s)


def registrable(host: str) -> str:
    host = (host or "").lower().strip(".")
    parts = [p for p in host.split(".") if p]
    if len(parts) < 2:
        return host
    last2 = ".".join(parts[-2:])
    if last2 in _MULTI_SUFFIX and len(parts) >= 3:
        return ".".join(parts[-3:])
    return last2


def _valid_date(year: int, month: int, day: int) -> str | None:
    if not (1 <= month <= 12 and 1 <= day <= 31 and 1900 <= year <= 2100):
        return None
    try:
        from datetime import date

        return date(year, month, day).isoformat()
    except ValueError:
        return None


def _add(bucket: list[dict], seen: set[tuple[str, str]], etype: str, value: str) -> None:
    value = (value or "").strip().strip(".,);")
    if not value:
        return
    if etype == "domain":
        value = value.lower().rstrip(".")
        if value.endswith(".onion"):
            etype = "onion"
        tld = value.rsplit(".", 1)[-1]
        if tld in _FILE_TLDS or "." not in value:
            return
    if etype == "url":
        value = value.rstrip(".,);")
    if etype == "coordinate":
        try:
            lat, lon = _split_coord(value)
        except ValueError:
            return
        if not (-90 <= lat <= 90 and -180 <= lon <= 180):
            return
        if abs(lat) < 0.01 and abs(lon) < 0.01:
            return
        value = f"{lat:.5f},{lon:.5f}"
    if etype == "ip" and not is_ip(value):
        return
    key = (etype, normalize(etype, value))
    if key in seen:
        return
    if sum(1 for e in bucket if e["type"] == etype) >= _CAPS.get(etype, 20):
        return
    seen.add(key)
    bucket.append({"type": etype, "value": value})


def extract_text(text: str | None) -> Extract:
    if not text:
        return Extract()
    raw = str(text)
    entities: list[dict] = []
    seen: set[tuple[str, str]] = set()

    for match in URL_RE.finditer(raw):
        url = match.group(0).rstrip(".,);")
        host = (urlparse(url).hostname or "").lower()
        if host.endswith(".onion"):
            _add(entities, seen, "onion", host)
            _add(entities, seen, "url", url)
        else:
            _add(entities, seen, "url", url)
            if host:
                _add(entities, seen, "domain", host)

    for match in EMAIL_RE.finditer(raw):
        email = match.group(0)
        _add(entities, seen, "email", email)
        _add(entities, seen, "domain", email.split("@", 1)[1])

    for match in ONION_RE.finditer(raw):
        _add(entities, seen, "onion", match.group(0).lower())

    scratch = URL_RE.sub(" ", raw)
    scratch = EMAIL_RE.sub(" ", scratch)
    for match in DOMAIN_RE.finditer(scratch):
        _add(entities, seen, "domain", match.group(0))

    for match in IPV4_RE.finditer(raw):
        _add(entities, seen, "ip", match.group(0))
    for match in IPV6_RE.finditer(raw):
        token = match.group(0)
        if is_ip(token):
            _add(entities, seen, "ip", token)

    for match in COORD_RE.finditer(raw):
        lat, lon = float(match.group(1)), float(match.group(2))
        _add(entities, seen, "coordinate", f"{lat:.5f},{lon:.5f}")

    for match in DMS_RE.finditer(raw):
        lat = int(match.group(1)) + int(match.group(2)) / 60 + float(match.group(3) or 0) / 3600
        lon = int(match.group(5)) + int(match.group(6)) / 60 + float(match.group(7) or 0) / 3600
        if match.group(4).upper() == "S":
            lat = -lat
        if match.group(8).upper() == "W":
            lon = -lon
        _add(entities, seen, "coordinate", f"{lat:.5f},{lon:.5f}")

    for match in HANDLE_RE.finditer(raw):
        _add(entities, seen, "handle", match.group(1))

    for match in CVE_RE.finditer(raw):
        _add(entities, seen, "cve", match.group(0).upper())

    dates: list[str] = []
    seen_dates: set[str] = set()
    for match in ISO_DATE_RE.finditer(raw):
        iso = _valid_date(int(match.group(1)), int(match.group(2)), int(match.group(3)))
        if iso and iso not in seen_dates:
            seen_dates.add(iso)
            dates.append(iso)
    for match in DMY_RE.finditer(raw):
        iso = _valid_date(int(match.group(3)), int(match.group(2)), int(match.group(1)))
        if iso and iso not in seen_dates:
            seen_dates.add(iso)
            dates.append(iso)

    return Extract(entities=entities, dates=dates[:20])


def classify_lead(text: str) -> list[tuple[str, str]]:
    """Turn a free-text lead into ordered clues. Pattern based, never a fixed target list."""
    text = (text or "").strip()
    if len(text) < 2:
        return []
    found: list[tuple[str, str]] = []
    seen: set[tuple[str, str]] = set()

    def push(kind: str, value: str) -> None:
        value = value.strip()
        key = (kind, value.lower())
        if value and key not in seen:
            seen.add(key)
            found.append((kind, value))

    for match in URL_RE.finditer(text):
        url = match.group(0).rstrip(".,);")
        host = (urlparse(url).hostname or "").lower()
        if host.endswith(".onion"):
            push("onion", url if "://" in url else f"http://{host}")
        else:
            push("url", url)

    for match in TELEGRAM_RE.finditer(text):
        push("telegram", match.group(1))

    for match in EMAIL_RE.finditer(text):
        push("email", match.group(0).lower())

    scratch = URL_RE.sub(" ", text)
    scratch = EMAIL_RE.sub(" ", scratch)
    for match in IPV4_RE.finditer(scratch):
        push("ip", match.group(0))
    for match in ONION_RE.finditer(scratch):
        host = match.group(0).lower()
        push("onion", f"http://{host}")
    for match in DOMAIN_RE.finditer(scratch):
        host = match.group(0).lower().rstrip(".")
        if host.endswith(".onion"):
            push("onion", f"http://{host}")
        elif host.rsplit(".", 1)[-1] not in _FILE_TLDS:
            push("domain", host)

    if text.startswith("@") and " " not in text and len(text) > 2:
        push("handle", text[1:])

    specific = {kind for kind, _ in found}
    words = text.split()
    if not specific:
        push("query", text)
    elif len(words) >= 4 and not text.lower().startswith("http"):
        push("query", text)
    return found


def public_ips(entities: list[dict], limit: int = 2) -> list[str]:
    out = []
    for entity in entities:
        if entity["type"] == "ip" and is_public_ip(entity["value"]):
            out.append(entity["value"])
        if len(out) >= limit:
            break
    return out
