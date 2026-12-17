"""Host and IP safety checks for fetches."""

from __future__ import annotations

import ipaddress
import re
from urllib.parse import urlparse

_DOCUMENTATION = (
    ipaddress.ip_network("192.0.2.0/24"),
    ipaddress.ip_network("198.51.100.0/24"),
    ipaddress.ip_network("203.0.113.0/24"),
    ipaddress.ip_network("2001:db8::/32"),
)

_BLOCKED_HOSTS = {
    "localhost",
    "localhost.localdomain",
    "metadata.google.internal",
    "metadata.google",
}


def is_ip(value: str) -> bool:
    try:
        ipaddress.ip_address(value)
        return True
    except ValueError:
        return False


def is_blocked_ip(value: str) -> bool:
    try:
        ip = ipaddress.ip_address(value)
    except ValueError:
        return False
    documented = bool(getattr(ip, "is_documentation", False))
    if not documented:
        documented = any(ip in network for network in _DOCUMENTATION)
    return bool(
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_reserved
        or ip.is_multicast
        or ip.is_unspecified
        or documented
    )


def is_public_ip(value: str) -> bool:
    return is_ip(value) and not is_blocked_ip(value)


def host_of(url: str) -> str:
    try:
        return (urlparse(url).hostname or "").lower().rstrip(".")
    except ValueError:
        return ""


def is_onion_host(host: str) -> bool:
    host = (host or "").lower().rstrip(".")
    return host.endswith(".onion") and host != ".onion"


def is_blocked_host(host: str) -> bool:
    host = (host or "").lower().rstrip(".")
    if not host or host in _BLOCKED_HOSTS or host.endswith(".local") or host.endswith(".localhost"):
        return True
    if is_ip(host):
        return is_blocked_ip(host)
    return False


def valid_lat_lon(lat: float, lon: float) -> bool:
    return -90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0


_SAFE_TAG = re.compile(r"^[A-Za-z0-9:_\-\.]{1,48}$")


def safe_osm_token(value: str) -> bool:
    return bool(_SAFE_TAG.match(value or ""))
