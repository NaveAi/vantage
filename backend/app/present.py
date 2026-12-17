"""Human-readable indication cards. Raw provenance stays behind one click."""

from __future__ import annotations

import re
from collections import defaultdict

from backend.app.credibility import host_of, score_evidence, score_indication
from backend.app.tools import INDEX

_CHIP_TYPES = {"domain", "person", "organization", "place", "ip", "location"}
_FLOAT = re.compile(r"\d+\.\d{6,}")
_SHA = re.compile(r"\b[a-fA-F0-9]{64}\b")

LAYER_LABELS = {
    "surface": ("רשת גלויה", "Surface"),
    "deep": ("רשת עמוקה", "Deep web"),
    "infra": ("תשתית", "Infra"),
    "dark": ("דארק ווב", "Dark web"),
    "social": ("ערוצים", "Social"),
    "manual": ("ידני", "Manual"),
}


def layer_of(kind: str) -> str:
    spec = INDEX.get(kind or "")
    if spec is not None:
        return spec.group
    if kind in {"field_note", "file", "note"}:
        return "manual"
    return "manual"


def scrub(text: str) -> str:
    """Drop hashes, long floats, and dict-shaped lines from a visible excerpt."""
    kept = []
    for line in (text or "").splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        if stripped[0] in "{[":
            continue
        if stripped.count("=") >= 5 and "http" not in stripped:
            continue
        if _SHA.fullmatch(stripped.replace(" ", "")):
            continue
        cleaned = _SHA.sub("", stripped)
        cleaned = _FLOAT.sub(lambda match: f"{float(match.group(0)):.4f}", cleaned)
        cleaned = cleaned.strip(" |")
        if cleaned:
            kept.append(cleaned)
    return "\n".join(kept)


def _fact_line(line: str) -> bool:
    if "://" in line:
        return False
    if line.count(":") == 1 and not line.endswith("."):
        key = line.split(":", 1)[0].strip()
        if key.replace("_", "").isalnum() and " " not in key:
            return True
    return False


def clean_excerpt(ind: dict) -> str:
    meta = ind.get("meta") if isinstance(ind.get("meta"), dict) else {}
    bits: list[str] = []
    summary = str((meta or {}).get("summary") or "").strip()
    if summary and not summary.startswith("{") and "sha256" not in summary.lower():
        bits.append(summary)
    for row in (meta or {}).get("rows") or []:
        if not isinstance(row, dict):
            continue
        title = str(row.get("title") or row.get("name") or row.get("display_name") or row.get("common_name") or "").strip()
        snippet = str(
            row.get("snippet")
            or row.get("extract")
            or row.get("description")
            or row.get("excerpt")
            or ""
        ).strip()
        line = " — ".join(part for part in (title, snippet) if part)
        if line:
            bits.append(line)
        if len(bits) >= 4:
            break
    if not bits:
        fallback = scrub(ind.get("preview") or ind.get("text") or "")
        if fallback:
            bits.append(fallback)
    lines = []
    for chunk in bits:
        for line in scrub(chunk).splitlines():
            if not line or line in lines or _fact_line(line):
                continue
            lines.append(line)
            if len(lines) >= 3:
                break
        if len(lines) >= 3:
            break
    return "\n".join(lines)[:420]


def relevance(ind: dict, entity_count: int) -> int:
    score = 35
    if ind.get("source_url"):
        score += 15
    score += min(25, entity_count * 5)
    if (ind.get("text_len") or 0) > 180:
        score += 10
    if ind.get("origin") == "manual":
        score += 5
    facts = ((ind.get("meta") or {}).get("facts") or {}) if isinstance(ind.get("meta"), dict) else {}
    if facts.get("recovered_via"):
        score += 5
    return max(10, min(95, score))


def decorate(indications: list[dict], entities: list[dict], links: list[dict], evidence: list[dict] | None = None) -> None:
    by_id = {row["id"]: row for row in entities}
    by_ind: dict[str, list[dict]] = defaultdict(list)
    hosts_for_entity: dict[str, set[str]] = defaultdict(set)
    ind_host = {}
    for ind in indications:
        ind_host[ind["id"]] = host_of(ind.get("source_url") or "")
    for link in links:
        ent = by_id.get(link["entity_id"])
        if not ent:
            continue
        by_ind[link["indication_id"]].append(
            {"id": ent["id"], "type": ent["etype"], "value": ent["value"]}
        )
        host = ind_host.get(link["indication_id"]) or ""
        if host:
            hosts_for_entity[ent["id"]].add(host)
    for ind in indications:
        attached = by_ind.get(ind["id"], [])
        chips = [item for item in attached if item["type"] in _CHIP_TYPES][:6]
        own = ind_host.get(ind["id"]) or ""
        shared: set[str] = set()
        for item in attached:
            shared.update(hosts_for_entity.get(item["id"], set()))
        independent = len({host for host in shared if host and host != own})
        layer = layer_of(ind.get("kind") or "")
        cred = score_indication(ind, layer, independent)
        he, en = LAYER_LABELS.get(layer, ("מקור", "Source"))
        ind["entities"] = chips
        ind["card"] = {
            "layer": layer,
            "layer_he": he,
            "layer_en": en,
            "excerpt": clean_excerpt(ind),
            "credibility": cred,
            "relevance": relevance(ind, len(attached)),
            "source_host": own,
            "recovered": bool(((ind.get("meta") or {}).get("facts") or {}).get("recovered_via")),
        }
    if evidence is None:
        return
    indexed = {ind["id"]: ind for ind in indications}
    for item in evidence:
        item["credibility"] = score_evidence(item, indexed)
