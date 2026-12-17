"""In-app geo tools: geocoding, Overpass, solar rays, measure, satellite."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from backend.app.netutil import valid_lat_lon
from backend.app.parsers import (
    build_overpass,
    gibs_descriptor,
    overpass_layers,
    pair_nearby,
    parse_earth_search,
    parse_nominatim,
    parse_overpass,
    parse_photon,
)
from backend.app.solar import measure, shadow_endpoints
from backend.app.tools.util import readable, require
from backend.app.types import ToolSpec, fail_result, ok_result

_NOMINATIM = "https://nominatim.openstreetmap.org"
_PHOTON = "https://photon.komoot.io"
_OVERPASS_HOSTS = (
    "https://overpass-api.de/api/interpreter",
    "https://lz4.overpass-api.de/api/interpreter",
    "https://overpass.kumi.systems/api/interpreter",
)


def _float(args: dict, key: str):
    try:
        return float(args.get(key))
    except (TypeError, ValueError):
        return None


def _place_payload(tool: str, title: str, rows: list[dict], source_url: str, provider: str, query: str = ""):
    entities = []
    relations = []
    for row in rows[:3]:
        place = row["display_name"]
        coord = f"{row['lat']:.5f},{row['lon']:.5f}"
        entities.append({"type": "place", "value": place})
        entities.append({"type": "coordinate", "value": coord})
        relations.append({"src_type": "place", "src": place, "dst_type": "coordinate", "dst": coord, "rel": "located_at"})
    summary = rows[0]["display_name"] if len(rows) == 1 else f"{len(rows)} places"
    return ok_result(
        tool,
        title,
        summary,
        text=readable(rows, intro=f"{provider} results"),
        source_url=source_url,
        facts={"count": len(rows), "query": query, "geocoder": provider, "lat": rows[0]["lat"] if rows else None, "lon": rows[0]["lon"] if rows else None},
        rows=rows,
        entities=entities,
        relations=relations,
    )


async def _nominatim(ctx, path: str, params: dict, lang: str):
    return await ctx.http.request(
        "GET",
        _NOMINATIM + path,
        params=params,
        timeout=12,
        cache_ttl=7 * 86400,
        min_interval=1.1,
        headers={"Accept": "application/json", "Accept-Language": lang},
    )


async def _photon(ctx, path: str, params: dict):
    return await ctx.http.request(
        "GET",
        _PHOTON + path,
        params=params,
        timeout=12,
        cache_ttl=7 * 86400,
        min_interval=0.2,
        headers={"Accept": "application/json"},
    )


async def geocode(args: dict, ctx):
    query = require(args, "query")
    if not query:
        return fail_result("geocode", "missing query")
    lang = "he,en" if ctx.locale == "he" else "en,he"
    resp = await _nominatim(ctx, "/search", {"q": query, "format": "json", "addressdetails": 1, "limit": 5}, lang)
    rows = []
    provider = "nominatim"
    source = resp.url
    if resp.ok:
        try:
            rows = parse_nominatim(resp.json())
        except ValueError:
            rows = []
    if not rows:
        photon = await _photon(ctx, "/api/", {"q": query, "limit": 5, "lang": "en"})
        source = photon.url
        provider = "photon"
        if not photon.ok:
            detail = resp.error or (f"HTTP {resp.status}" if resp.status >= 400 else "no places")
            return fail_result("geocode", photon.error or f"HTTP {photon.status}" if photon.status >= 400 else detail, source_url=photon.url or resp.url)
        try:
            rows = parse_photon(photon.json())
        except ValueError:
            return fail_result("geocode", "Photon returned non-JSON", source_url=photon.url)
    if not rows:
        return ok_result(
            "geocode",
            f"גיאוקוד: {query}",
            "0 places",
            text=f"No places for {query}.",
            source_url=source,
            facts={"count": 0, "query": query, "geocoder": provider},
            rows=[],
        )
    return _place_payload("geocode", f"גיאוקוד: {query}", rows, source, provider, query)


async def reverse_geocode(args: dict, ctx):
    lat, lon = _float(args, "lat"), _float(args, "lon")
    if lat is None or lon is None or not valid_lat_lon(lat, lon):
        return fail_result("reverse_geocode", "lat/lon out of range")
    lang = "he,en" if ctx.locale == "he" else "en,he"
    resp = await _nominatim(ctx, "/reverse", {"lat": lat, "lon": lon, "format": "json", "addressdetails": 1}, lang)
    rows = []
    provider = "nominatim"
    if resp.ok:
        try:
            rows = parse_nominatim(resp.json())
        except ValueError:
            rows = []
    if not rows:
        photon = await _photon(ctx, "/reverse", {"lat": lat, "lon": lon, "lang": "en"})
        provider = "photon"
        if not photon.ok:
            return fail_result(
                "reverse_geocode",
                photon.error or f"HTTP {photon.status}",
                source_url=photon.url or resp.url,
            )
        try:
            rows = parse_photon(photon.json())
        except ValueError:
            return fail_result("reverse_geocode", "Photon returned non-JSON", source_url=photon.url)
        resp = photon
    if not rows:
        return ok_result(
            "reverse_geocode",
            f"{lat:.5f}, {lon:.5f}",
            "no address",
            text=f"No address for {lat}, {lon}",
            source_url=resp.url,
            facts={"lat": lat, "lon": lon},
            rows=[],
        )
    row = rows[0]
    coord = f"{lat:.5f},{lon:.5f}"
    return ok_result(
        "reverse_geocode",
        row["display_name"][:240],
        row["display_name"],
        text=row["display_name"],
        source_url=resp.url,
        facts={"lat": lat, "lon": lon, "type": row.get("type"), "geocoder": provider},
        rows=rows,
        entities=[
            {"type": "place", "value": row["display_name"]},
            {"type": "coordinate", "value": coord},
        ],
        relations=[
            {
                "src_type": "place",
                "src": row["display_name"],
                "dst_type": "coordinate",
                "dst": coord,
                "rel": "located_at",
            }
        ],
    )


async def overpass_search(args: dict, ctx):
    query = require(args, "query")
    lat, lon = _float(args, "lat"), _float(args, "lon")
    try:
        radius = int(args.get("radius") or 800)
    except (TypeError, ValueError):
        radius = 800
    bbox = args.get("bbox")
    try:
        layers = overpass_layers(query)
        ql = build_overpass(query, lat, lon, radius, bbox if isinstance(bbox, list) else None)
    except ValueError as exc:
        return fail_result("overpass_search", str(exc))
    resp = None
    rows = None
    last_error = "overpass failed"
    for host in _OVERPASS_HOSTS:
        for attempt in range(2):
            resp = await ctx.http.request(
                "POST",
                host,
                data={"data": ql},
                timeout=12,
                cache_ttl=0,
                min_interval=0.3,
                max_bytes=4_000_000,
                headers={"Accept": "application/json"},
            )
            if not resp.ok:
                last_error = resp.error or f"HTTP {resp.status}"
                if attempt == 0 and (resp.error or resp.status >= 500):
                    continue
                break
            try:
                parsed = parse_overpass(resp.json())
            except ValueError:
                last_error = "Overpass returned non-JSON"
                break
            if rows is None or parsed:
                rows = parsed
            if parsed:
                break
        if rows:
            break
    if rows is None:
        return fail_result("overpass_search", last_error, source_url=resp.url if resp else "")
    labeled = []
    for row in rows:
        tags = row.get("tags") or {}
        layer = ""
        for index, wanted in enumerate(layers):
            if all(tags.get(key) == value for key, value in wanted.items()):
                layer = ",".join(f"{k}={v}" for k, v in wanted.items())
                break
        labeled.append({**row, "layer": layer or f"layer-{index}"})
    pairs = pair_nearby(labeled) if len(layers) > 1 else []
    entities = []
    for row in labeled[:20]:
        if row.get("name"):
            entities.append({"type": "place", "value": row["name"]})
        entities.append({"type": "coordinate", "value": f"{row['lat']:.5f},{row['lon']:.5f}"})
    return ok_result(
        "overpass_search",
        f"Overpass: {query}",
        f"{len(labeled)} features",
        text=readable(
            [{"name": r.get("name"), "lat": r["lat"], "lon": r["lon"], "layer": r.get("layer")} for r in labeled],
            intro=ql,
        ),
        source_url=resp.url,
        facts={"count": len(labeled), "query": ql, "pairs": pairs, "layers": [",".join(f"{k}={v}" for k, v in layer.items()) for layer in layers]},
        rows=labeled,
        entities=entities,
    )


async def solar_position_tool(args: dict, ctx):
    lat, lon = _float(args, "lat"), _float(args, "lon")
    if lat is None or lon is None or not valid_lat_lon(lat, lon):
        return fail_result("solar_position", "lat/lon out of range")
    day = require(args, "date") or date.today().isoformat()
    clock = require(args, "time") or "12:00"
    tz_name = require(args, "timezone") or "UTC"
    try:
        height = float(args.get("height_m") or 10)
    except (TypeError, ValueError):
        height = 10.0
    try:
        naive = datetime.fromisoformat(f"{day}T{clock}")
        zone = ZoneInfo(tz_name)
    except (ValueError, ZoneInfoNotFoundError):
        return fail_result("solar_position", "invalid date, time, or timezone")
    when = naive.replace(tzinfo=zone)
    facts = shadow_endpoints(lat, lon, when, height_m=height)
    facts["timezone"] = tz_name
    facts["local"] = when.isoformat()
    summary = (
        "sun below horizon"
        if facts["sun_below_horizon"]
        else f"azimuth {facts['azimuth_deg']:.1f}°, elevation {facts['elevation_deg']:.1f}°"
    )
    return ok_result(
        "solar_position",
        f"שמש {day} {clock}",
        summary,
        text=readable([], {k: facts[k] for k in facts if k not in {"sun_endpoint", "shadow_endpoint"}}, intro=summary),
        source_url="",
        facts=facts,
        entities=[{"type": "coordinate", "value": f"{lat:.5f},{lon:.5f}"}],
    )


async def measure_tool(args: dict, ctx):
    lat1, lon1 = _float(args, "lat1"), _float(args, "lon1")
    lat2, lon2 = _float(args, "lat2"), _float(args, "lon2")
    if None in (lat1, lon1, lat2, lon2) or not valid_lat_lon(lat1, lon1) or not valid_lat_lon(lat2, lon2):
        return fail_result("measure", "two valid points are required")
    facts = measure(lat1, lon1, lat2, lon2)
    summary = f"{facts['distance_km']:.3f} km, bearing {facts['bearing_deg']:.1f}°"
    return ok_result(
        "measure",
        "מרחק וכיוון",
        summary,
        text=summary,
        facts=facts,
    )


async def gibs_layer(args: dict, ctx):
    day = require(args, "date")
    if not day:
        day = (date.today() - timedelta(days=20)).isoformat()
    try:
        date.fromisoformat(day)
    except ValueError:
        return fail_result("gibs_layer", "date must be YYYY-MM-DD")
    facts = gibs_descriptor(day)
    return ok_result(
        "gibs_layer",
        f"NASA GIBS {day}",
        facts["layer"],
        text=f"NASA GIBS true color for {day}. Tiles load inside the map.",
        source_url=facts["template"],
        facts=facts,
    )


def _image_mime(content: bytes, header: str) -> str:
    if content.startswith(b"\x89PNG"):
        return "image/png"
    if content.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if content.startswith(b"RIFF") and content[8:12] == b"WEBP":
        return "image/webp"
    if header.startswith("image/"):
        return header.split(";")[0]
    return ""


async def earth_search(args: dict, ctx):
    lat, lon = _float(args, "lat"), _float(args, "lon")
    if lat is None or lon is None or not valid_lat_lon(lat, lon):
        return fail_result("earth_search", "lat/lon out of range")
    day = require(args, "date") or (date.today() - timedelta(days=5)).isoformat()
    try:
        center = date.fromisoformat(day)
    except ValueError:
        return fail_result("earth_search", "date must be YYYY-MM-DD")
    start = (center - timedelta(days=20)).isoformat()
    end = (center + timedelta(days=5)).isoformat()
    body = {
        "collections": ["sentinel-2-l2a"],
        "intersects": {"type": "Point", "coordinates": [lon, lat]},
        "datetime": f"{start}T00:00:00Z/{end}T23:59:59Z",
        "limit": 5,
    }
    resp = await ctx.http.request(
        "POST",
        "https://earth-search.aws.element84.com/v1/search",
        json_body=body,
        timeout=30,
        cache_ttl=3600,
        min_interval=0.5,
        headers={"Accept": "application/geo+json, application/json"},
    )
    if resp.error or resp.status >= 400:
        return fail_result("earth_search", resp.error or f"HTTP {resp.status}", source_url=resp.url)
    try:
        rows = parse_earth_search(resp.json())
    except ValueError:
        return fail_result("earth_search", "Earth Search returned non-JSON", source_url=resp.url)
    media = None
    stored_note = "no preview downloaded"
    for row in rows:
        remote = row.get("preview_remote") or ""
        row.pop("preview_remote", None)
        if media or not remote.startswith("https://"):
            continue
        preview = await ctx.http.request("GET", remote, timeout=25, max_bytes=2_000_000, cache_ttl=86400)
        mime = _image_mime(preview.content, preview.headers.get("content-type") or "")
        if preview.ok and mime:
            media = (preview.content, mime)
            stored_note = "preview stored locally"
            row["preview"] = "stored"
            break
    return ok_result(
        "earth_search",
        f"Sentinel-2 {day}",
        f"{len(rows)} scenes",
        text=readable(rows, intro=f"Element84 Earth Search around {lat}, {lon}. {stored_note}."),
        source_url=resp.url,
        facts={"count": len(rows), "date": day, "preview": stored_note},
        rows=rows,
        media=media,
        entities=[{"type": "coordinate", "value": f"{lat:.5f},{lon:.5f}"}],
    )


TOOLS = [
    ToolSpec(
        name="geocode",
        group="lab",
        title_he="גיאוקוד",
        title_en="Geocode",
        description="Resolve a place name to coordinates with Nominatim.",
        parameters={"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"]},
        fn=geocode,
    ),
    ToolSpec(
        name="reverse_geocode",
        group="lab",
        title_he="גיאוקוד הפוך",
        title_en="Reverse geocode",
        description="Resolve coordinates to an address with Nominatim.",
        parameters={
            "type": "object",
            "properties": {"lat": {"type": "number"}, "lon": {"type": "number"}},
            "required": ["lat", "lon"],
        },
        fn=reverse_geocode,
    ),
    ToolSpec(
        name="overpass_search",
        group="lab",
        title_he="חיפוש מרחבי Overpass",
        title_en="Overpass spatial search",
        description="Search OSM features for a visual clue such as mosque near bridge, or custom key=value tags.",
        parameters={
            "type": "object",
            "properties": {
                "query": {"type": "string"},
                "lat": {"type": "number"},
                "lon": {"type": "number"},
                "radius": {"type": "integer"},
            },
            "required": ["query", "lat", "lon"],
        },
        fn=overpass_search,
    ),
    ToolSpec(
        name="solar_position",
        group="lab",
        title_he="שמש וצל",
        title_en="Sun and shadow",
        description="Compute sun azimuth, elevation, and shadow direction for a point and time.",
        parameters={
            "type": "object",
            "properties": {
                "lat": {"type": "number"},
                "lon": {"type": "number"},
                "date": {"type": "string"},
                "time": {"type": "string"},
                "timezone": {"type": "string"},
                "height_m": {"type": "number"},
            },
            "required": ["lat", "lon"],
        },
        fn=solar_position_tool,
    ),
    ToolSpec(
        name="measure",
        group="lab",
        title_he="מרחק וכיוון",
        title_en="Distance and bearing",
        description="Measure distance and initial bearing between two coordinates.",
        parameters={
            "type": "object",
            "properties": {
                "lat1": {"type": "number"},
                "lon1": {"type": "number"},
                "lat2": {"type": "number"},
                "lon2": {"type": "number"},
            },
            "required": ["lat1", "lon1", "lat2", "lon2"],
        },
        fn=measure_tool,
    ),
    ToolSpec(
        name="gibs_layer",
        group="lab",
        title_he="NASA GIBS",
        title_en="NASA GIBS",
        description="Return the NASA GIBS daily true-color tile template for a date.",
        parameters={"type": "object", "properties": {"date": {"type": "string"}}},
        fn=gibs_layer,
    ),
    ToolSpec(
        name="earth_search",
        group="lab",
        title_he="Sentinel-2",
        title_en="Sentinel-2 preview",
        description="Search Element84 Earth Search for Sentinel-2 scenes and store a preview image locally.",
        parameters={
            "type": "object",
            "properties": {"lat": {"type": "number"}, "lon": {"type": "number"}, "date": {"type": "string"}},
            "required": ["lat", "lon"],
        },
        fn=earth_search,
    ),
]
