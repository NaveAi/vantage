"""Evidence status rules, contradiction scan, and the entity graph.

The machine is not allowed to set status 'manual'. Only actor='human' can.
"""

from __future__ import annotations

from collections import defaultdict
from itertools import combinations

from backend.app.solar import haversine_m

POSITIVE = {"supported", "manual"}
NEGATIVE = {"contradicted"}
_PARENT_TYPES = {"domain", "organization", "place", "person"}
_PRIORITY = [
    "organization",
    "person",
    "domain",
    "ip",
    "place",
    "onion",
    "url",
    "email",
    "telegram",
    "handle",
    "lei",
    "asn",
    "cve",
    "hash",
    "coordinate",
    "topic",
]


def _rank(etype: str) -> int:
    try:
        return _PRIORITY.index(etype)
    except ValueError:
        return 99


def _msg(locale: str, he: str, en: str) -> str:
    return he if locale == "he" else en


def _loose_iso(value: str) -> str:
    raw = str(value or "").strip()
    if not raw:
        return ""
    if len(raw) >= 10 and raw[4] == "-" and raw[7] == "-":
        return raw if "T" in raw else f"{raw[:10]}T00:00:00+00:00"
    digits = "".join(ch for ch in raw if ch.isdigit())
    if len(digits) >= 8:
        year, month, day = digits[:4], digits[4:6], digits[6:8]
        hour = digits[8:10] if len(digits) >= 10 else "00"
        minute = digits[10:12] if len(digits) >= 12 else "00"
        if year.startswith(("19", "20")):
            return f"{year}-{month}-{day}T{hour}:{minute}:00+00:00"
    return ""


def _exif_iso(value: str) -> str:
    raw = str(value or "").strip()
    if len(raw) >= 10 and raw[4] == ":":
        raw = raw[:4] + "-" + raw[5:7] + "-" + raw[8:]
        raw = raw.replace(" ", "T", 1)
        if len(raw) == 16:
            raw += ":00"
        if "T" in raw and "+" not in raw and not raw.endswith("Z"):
            raw += "+00:00"
        return raw
    return _loose_iso(raw)


def find_contradictions(db, case_id: str, locale: str = "he") -> list[dict]:
    evidence = db.list_evidence(case_id)
    indications = {row["id"]: row for row in db.list_indications(case_id)}
    # list_indications is brief and may trim rows, but attributes/facts we need are small.
    # Re-read full indications only for the ids we care about if the brief dropped attributes.
    full = {}
    for iid in indications:
        item = db.get_indication(iid)
        if item:
            full[iid] = item
    entities = {row["id"]: row for row in db.list_entities(case_id)}
    links = db.list_entity_links(case_id)
    by_indication: dict[str, list[str]] = defaultdict(list)
    by_entity: dict[str, list[str]] = defaultdict(list)
    for link in links:
        by_indication[link["indication_id"]].append(link["entity_id"])
        by_entity[link["entity_id"]].append(link["indication_id"])

    found: list[dict] = []
    seen = set()

    def add(kind: str, left: str, right: str, reason: str) -> None:
        pair = tuple(sorted((left, right)) + [kind])
        if left == right or pair in seen:
            return
        seen.add(pair)
        found.append({"kind": kind, "left_id": left, "right_id": right, "reason": reason})

    # Evidence that shares an entity and disagrees in status.
    buckets: dict[str, list[dict]] = defaultdict(list)
    for item in evidence:
        if item["status"] not in POSITIVE and item["status"] not in NEGATIVE:
            continue
        shared = set()
        for source in item["sources"]:
            shared.update(by_indication.get(source["indication_id"], []))
        for eid in shared:
            buckets[eid].append(item)
    for eid, group in buckets.items():
        positives = [item for item in group if item["status"] in POSITIVE]
        negatives = [item for item in group if item["status"] in NEGATIVE]
        if not positives or not negatives:
            continue
        label = entities.get(eid, {}).get("value") or eid
        add(
            "status_conflict",
            positives[0]["id"],
            negatives[0]["id"],
            _msg(
                locale,
                f"ראיות שחולקות את הישות «{label}» סומנו גם כחיוביות וגם כסותרות.",
                f"Evidence sharing «{label}» is marked both affirmed and contradicted.",
            ),
        )

    # Structured country / registrar disagreements on the same domain, from different indications.
    for eid, iids in by_entity.items():
        entity = entities.get(eid)
        if not entity or entity["etype"] != "domain":
            continue
        countries: dict[str, str] = {}
        registrars: dict[str, str] = {}
        for iid in iids:
            attrs = ((full.get(iid) or {}).get("meta") or {}).get("attributes") or {}
            country = str(attrs.get("country") or "").strip()
            registrar = str(attrs.get("registrar") or "").strip()
            if country:
                countries.setdefault(country.upper(), iid)
            if registrar:
                registrars.setdefault(registrar.casefold(), iid)
        if len(countries) >= 2:
            items = list(countries.items())
            add(
                "attribute_conflict",
                items[0][1],
                items[1][1],
                _msg(
                    locale,
                    f"לדומיין {entity['value']} מופיעות מדינות שונות במקורות נפרדים: {items[0][0]} ו-{items[1][0]}.",
                    f"Domain {entity['value']} has conflicting countries across sources: {items[0][0]} and {items[1][0]}.",
                ),
            )
        if len(registrars) >= 2:
            items = list(registrars.items())
            add(
                "attribute_conflict",
                items[0][1],
                items[1][1],
                _msg(
                    locale,
                    f"לדומיין {entity['value']} רשומים רשמים שונים: {items[0][0]} ו-{items[1][0]}.",
                    f"Domain {entity['value']} has conflicting registrars: {items[0][0]} and {items[1][0]}.",
                ),
            )

    # A shared name is not the same place. "Springfield" in two countries must
    # not become a distance contradiction. Coordinates count when the parent is
    # a domain, or when a located_at relation ties that exact entity to them.
    relations = db.list_relations(case_id)
    located: dict[tuple[str, str], set[str]] = defaultdict(set)
    assigned: dict[str, set[str]] = defaultdict(set)
    for rel in relations:
        if rel.get("rel") != "located_at" or not rel.get("indication_id"):
            continue
        located[(rel["indication_id"], rel["src_entity"])].add(rel["dst_entity"])
        assigned[rel["indication_id"]].add(rel["dst_entity"])

    def _coord_values(eid: str, iid: str, etype: str) -> list[str]:
        bound = located.get((iid, eid)) or set()
        values = []
        if bound:
            for other in bound:
                ent = entities.get(other)
                if ent and ent["etype"] == "coordinate":
                    values.append(ent["value"])
            return values
        if etype != "domain":
            return []
        for other in by_indication.get(iid, []):
            if other in assigned.get(iid, set()):
                continue
            ent = entities.get(other)
            if ent and ent["etype"] == "coordinate":
                values.append(ent["value"])
        return values

    # Coordinates tied to the same parent from different indications, far apart.
    for eid, iids in by_entity.items():
        entity = entities.get(eid)
        if not entity or entity["etype"] not in _PARENT_TYPES:
            continue
        coords = []
        for iid in iids:
            for value in _coord_values(eid, iid, entity["etype"]):
                coords.append((value, iid))
        unique = []
        seen_c = set()
        for value, iid in coords:
            if value in seen_c:
                continue
            seen_c.add(value)
            unique.append((value, iid))
        for (left_v, left_i), (right_v, right_i) in combinations(unique, 2):
            if left_i == right_i:
                continue
            try:
                lat1, lon1 = (float(p) for p in left_v.split(","))
                lat2, lon2 = (float(p) for p in right_v.split(","))
            except ValueError:
                continue
            meters = haversine_m(lat1, lon1, lat2, lon2)
            if meters >= 150_000:
                add(
                    "geo_conflict",
                    left_i,
                    right_i,
                    _msg(
                        locale,
                        f"קואורדינטות שמקושרות אל {entity['value']} רחוקות זו מזו בכ-{meters / 1000:.0f} ק״מ.",
                        f"Coordinates linked to {entity['value']} are about {meters / 1000:.0f} km apart.",
                    ),
                )
                break
    return found


def refresh_contradictions(db, case_id: str, locale: str = "he") -> list[dict]:
    return db.replace_contradictions(case_id, find_contradictions(db, case_id, locale))


def build_graph(db, case_id: str) -> dict:
    entities = db.list_entities(case_id)
    links = db.list_entity_links(case_id)
    relations = db.list_relations(case_id)
    indications = db.list_indications(case_id)
    evidence = db.list_evidence(case_id)
    contradictions = db.list_contradictions(case_id)

    mentions: dict[str, int] = defaultdict(int)
    by_indication: dict[str, list[str]] = defaultdict(list)
    indications_for_entity: dict[str, list[str]] = defaultdict(list)
    for link in links:
        mentions[link["entity_id"]] += 1
        by_indication[link["indication_id"]].append(link["entity_id"])
        indications_for_entity[link["entity_id"]].append(link["indication_id"])
    evidence_for_indication: dict[str, list[str]] = defaultdict(list)
    for item in evidence:
        for source in item.get("sources") or []:
            evidence_for_indication[source["indication_id"]].append(item["id"])

    ranked = sorted(entities, key=lambda e: (-mentions[e["id"]], _rank(e["etype"])))
    kept = ranked[:70]
    kept_ids = {e["id"] for e in kept}
    nodes = [
        {
            "id": e["id"],
            "type": e["etype"],
            "label": e["value"],
            "mentions": mentions[e["id"]],
            "indication_ids": indications_for_entity[e["id"]][:12],
            "evidence_ids": list(
                dict.fromkeys(
                    eid
                    for iid in indications_for_entity[e["id"]]
                    for eid in evidence_for_indication.get(iid, [])
                )
            )[:12],
        }
        for e in kept
    ]
    edges = []
    seen = set()

    def add_edge(src, dst, rel, indication_id=None):
        if src not in kept_ids or dst not in kept_ids or src == dst:
            return
        key = (src, dst, rel)
        if key in seen:
            return
        seen.add(key)
        edges.append({"source": src, "target": dst, "rel": rel, "indication_id": indication_id})

    for rel in relations:
        add_edge(rel["src_entity"], rel["dst_entity"], rel["rel"], rel.get("indication_id"))

    for iid, eids in by_indication.items():
        present = [eid for eid in eids if eid in kept_ids]
        if len(present) < 2:
            continue
        types = {n["id"]: n["type"] for n in nodes}
        present.sort(key=lambda eid: _rank(types.get(eid, "")))
        primary = present[0]
        for other in present[1:8]:
            add_edge(primary, other, "mentioned_with", iid)

    flagged = set()
    for item in contradictions:
        flagged.add(item["left_id"])
        flagged.add(item["right_id"])
    for node in nodes:
        node["flagged"] = node["id"] in flagged

    timeline = []
    for ind in indications:
        timeline.append(
            {
                "t": ind["collected_at"],
                "label": ind["title"],
                "kind": "collected",
                "ref": ind["id"],
            }
        )
        for day in ((ind.get("meta") or {}).get("dates") or [])[:3]:
            timeline.append({"t": f"{day}T00:00:00+00:00", "label": ind["title"], "kind": "event_date", "ref": ind["id"]})
        meta = ind.get("meta") or {}
        exif_tags = ((meta.get("exif") or {}).get("tags") or {}) if isinstance(meta.get("exif"), dict) else {}
        taken = exif_tags.get("DateTimeOriginal") or exif_tags.get("DateTime") or ""
        taken_iso = _exif_iso(taken)
        if taken_iso:
            timeline.append({"t": taken_iso, "label": ind["title"], "kind": "exif", "ref": ind["id"]})
        for row in (meta.get("rows") or [])[:8]:
            if not isinstance(row, dict):
                continue
            stamp = row.get("timestamp") or row.get("not_before") or row.get("datetime") or row.get("file_date") or ""
            iso = _loose_iso(stamp)
            if not iso:
                continue
            kind = "certificate" if row.get("not_before") else "wayback" if row.get("timestamp") else "event_date"
            timeline.append({"t": iso, "label": ind["title"], "kind": kind, "ref": ind["id"]})
    for item in evidence:
        timeline.append({"t": item["created_at"], "label": item["statement"][:80], "kind": "evidence", "ref": item["id"]})
    timeline = [row for row in timeline if row.get("t")]
    timeline.sort(key=lambda row: row["t"])
    return {
        "nodes": nodes,
        "edges": edges[:180],
        "timeline": timeline[:80],
        "contradictions": contradictions,
        "omitted_nodes": max(0, len(entities) - len(nodes)),
    }
