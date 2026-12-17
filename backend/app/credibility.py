"""Credibility and corroboration scores. The machine never sets manual verification."""

from __future__ import annotations

from urllib.parse import urlparse

_BASE = {
    "deep": 0.62,
    "infra": 0.66,
    "surface": 0.48,
    "social": 0.34,
    "dark": 0.40,
    "manual": 0.50,
}
_PRIMARY_TOOLS = {
    "crtsh_search",
    "rdap_lookup",
    "dns_lookup",
    "gleif_search",
    "sec_edgar_search",
    "sanctions_search",
    "wayback_search",
    "wikipedia_search",
    "ripestat",
}
_SOCIAL_TOOLS = {"reddit_search", "hackernews_search", "telegram_public_channel", "github_osint"}


def host_of(url: str) -> str:
    try:
        return (urlparse(url or "").hostname or "").lower()
    except ValueError:
        return ""


def label_for(score: float, status: str = "") -> str:
    if status == "manual":
        return "manual"
    if score >= 0.7:
        return "high"
    if score >= 0.45:
        return "medium"
    return "low"


def score_indication(ind: dict, layer: str, independent: int) -> dict:
    score = _BASE.get(layer, 0.4)
    tool = ind.get("source_tool") or ind.get("kind") or ""
    if tool in _PRIMARY_TOOLS:
        score += 0.08
    if tool in _SOCIAL_TOOLS:
        score -= 0.06
    facts = ((ind.get("meta") or {}).get("facts") or {}) if isinstance(ind.get("meta"), dict) else {}
    if facts.get("recovered_via") == "wayback":
        score += 0.04
    score += min(0.18, 0.06 * max(0, independent))
    if ind.get("origin") == "manual" and layer == "manual":
        score += 0.04
    score = max(0.15, min(0.92, score))
    return {
        "score": round(score, 2),
        "label": label_for(score),
        "independent_domains": independent,
        "basis": layer,
    }


def score_evidence(item: dict, indications: dict[str, dict]) -> dict:
    status = item.get("status") or "hypothesis"
    hosts = []
    layers = []
    for source in item.get("sources") or []:
        ind = indications.get(source.get("indication_id"))
        if not ind:
            continue
        host = host_of(ind.get("source_url") or "")
        if host:
            hosts.append(host)
        card = ind.get("card") or {}
        if card.get("layer"):
            layers.append(card["layer"])
    unique = len(set(hosts))
    if status == "manual":
        return {"score": 1.0, "label": "manual", "independent_domains": unique, "basis": "human"}
    base = {"supported": 0.7, "hypothesis": 0.42, "contradicted": 0.22}.get(status, 0.4)
    if unique >= 2:
        base += 0.1
    elif unique == 1 and layers and all(layer == "social" for layer in layers):
        base -= 0.06
    if any(layer in {"deep", "infra"} for layer in layers):
        base += 0.05
    base = max(0.1, min(0.9, base))
    return {
        "score": round(base, 2),
        "label": label_for(base, status),
        "independent_domains": unique,
        "basis": status,
    }
