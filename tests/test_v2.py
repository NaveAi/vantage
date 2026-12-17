"""Vantage v2: search cascade, recovery, controls, geo, scoring, and the brief."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from io import BytesIO
from pathlib import Path

from PIL import Image
from starlette.testclient import TestClient

from backend.app.agent import execute_run
from backend.app.controls import RunControl, guard
from backend.app.credibility import score_indication
from backend.app.db import DB
from backend.app.forensics import embedded_strings, enhance_image
from backend.app.gates import detect_gate
from backend.app.ingest import store_tool_result
from backend.app.main import create_app
from backend.app.parsers import (
    overpass_layers,
    parse_eu_sanctions,
    parse_gdelt_articles,
    parse_google_news_rss,
    parse_photon,
    parse_reddit_rss,
    search_ofac,
)
from backend.app.present import clean_excerpt
from backend.app.solar import shadow_endpoints
from backend.app.tools.archives import wayback_recover
from backend.app.tools.fetch import page_fetch
from backend.app.tools.geo import geocode, overpass_search, reverse_geocode
from backend.app.tools.registries import sanctions_search
from backend.app.tools.search import web_search
from backend.app.tools.social import reddit_search
from backend.app.types import HttpResponse, ok_result
from tests.conftest import FakeHTTP, html, json_resp, make_ctx
from tests.test_agent import _state


NEWS = """<?xml version="1.0"?>
<rss><channel>
<item><title>Example library</title><link>https://news.example/library</link><description>A public note</description></item>
</channel></rss>
"""
REDDIT = """<?xml version="1.0"?>
<rss><channel>
<item><title>Thread</title><link>https://www.reddit.com/r/osint/comments/abc</link><description>hello reddit</description></item>
</channel></rss>
"""
GDELT = {"articles": [{"title": "GDELT hit", "url": "https://wires.example/story", "domain": "wires.example", "seendate": "20240621"}]}
PHOTON = {"features": [{"geometry": {"coordinates": [35.21, 31.77]}, "properties": {"name": "Library", "city": "Jerusalem", "country": "Israel"}}]}
WIKI = {"query": {"search": [{"title": "Library", "snippet": "A library"}]}}


def test_parsers_for_news_gdelt_photon_reddit_and_eu():
    news = parse_google_news_rss(NEWS)
    assert news[0]["url"] == "https://news.example/library"
    assert parse_gdelt_articles(GDELT)[0]["domain"] == "wires.example"
    place = parse_photon(PHOTON)[0]
    assert abs(place["lat"] - 31.77) < 0.001
    assert parse_reddit_rss(REDDIT)[0]["title"] == "Thread"
    rows = parse_eu_sanctions("whole_name,subject_type,programme\nISLAMIC STATE,enterprise,EU-FSF\n")
    assert search_ofac(rows, "islamic state")


def test_overpass_hebrew_presets():
    layers = overpass_layers("מסגד/כנסייה ליד גשר")
    assert len(layers) == 3
    assert {"office": "government"} in overpass_layers("בניין ממשלתי ליד כיכר")
    assert overpass_layers("amenity=library") == [{"amenity": "library"}]


def test_gate_detects_paywall_but_not_a_long_article():
    assert detect_gate(403, "<html>captcha</html>") == "HTTP 403"
    assert detect_gate(200, "<html><title>Subscribe to continue</title></html>") == "paywall"
    article = "word " * 2000
    assert detect_gate(200, article + " captcha mentioned later") is None


def test_web_search_merges_engines_and_isolates_errors(data_dir):
    def boom(method, url, kwargs):
        raise RuntimeError("gdelt down")

    http = FakeHTTP(
        {
            "news.google.com": HttpResponse(status=200, url="https://news.google.com/rss/search", text=NEWS, headers={"content-type": "application/xml"}),
            "gdeltproject.org": boom,
            "wikipedia.org": json_resp("https://en.wikipedia.org/w/api.php", WIKI),
        }
    )
    result = asyncio.run(web_search({"query": "library"}, make_ctx(http, data_dir)))
    assert result.ok
    urls = {row["url"] for row in result.rows}
    assert "https://news.example/library" in urls
    assert any(row.get("engine") == "wikipedia" for row in result.rows)
    assert "google_news" in result.facts["engines"] or "google-news" in str(result.facts["engines"]) or "google_news" in str(result.facts)


def test_page_fetch_recovers_paywall_via_wayback(data_dir):
    target = "https://paywalled.example/story"
    snapshot = "https://web.archive.org/web/20240621120000id_/https://paywalled.example/story"
    cdx = [["timestamp", "original", "statuscode", "mimetype"], ["20240621120000", target, "200", "text/html"]]

    def paywall(_method, url, _kwargs):
        if "web.archive.org" in url:
            return html(snapshot, "<html><body><p>Archived public text about the library.</p></body></html>")
        return html(url, "<html><title>Subscribe to continue</title><p>captcha</p></html>", status=403)

    http = FakeHTTP(
        {
            "paywalled.example": paywall,
            "web.archive.org/cdx": json_resp("https://web.archive.org/cdx/search/cdx", cdx),
            "web.archive.org/web/": html(snapshot, "<html><body><p>Archived public text about the library.</p></body></html>"),
        }
    )
    result = asyncio.run(page_fetch({"url": target}, make_ctx(http, data_dir)))
    assert result.ok
    assert result.facts["recovered_via"] == "wayback"
    assert "Archived public text" in result.text
    recovered = asyncio.run(wayback_recover(make_ctx(http, data_dir), target))
    assert recovered["ok"]


def test_reddit_rss_fallback_and_eu_cache(data_dir):
    http = FakeHTTP(
        {
            "search.json": HttpResponse(status=403, url="https://www.reddit.com/search.json", text="blocked"),
            "search.rss": HttpResponse(status=200, url="https://www.reddit.com/search.rss", text=REDDIT, headers={"content-type": "application/rss+xml"}),
            "webgate.ec.europa.eu": HttpResponse(status=503, url="https://webgate.ec.europa.eu/fsd", text="down"),
            "sanctionslistservice.ofac.treas.gov": HttpResponse(status=503, url="https://sanctionslistservice.ofac.treas.gov/sdn.csv", text="down"),
            "www.treasury.gov": HttpResponse(status=503, url="https://www.treasury.gov/ofac/downloads/sdn.csv", text="down"),
        }
    )
    ctx = make_ctx(http, data_dir)
    reddit = asyncio.run(reddit_search({"query": "library"}, ctx))
    assert reddit.ok and reddit.facts["engine"] == "reddit_rss"
    sanctions = asyncio.run(sanctions_search({"query": "islamic state"}, ctx))
    assert sanctions.ok
    assert any(row.get("source") == "EU FSF" for row in sanctions.rows)


def test_geocode_photon_fallback_and_overpass_retry(data_dir):
    http = FakeHTTP(
        {
            "nominatim.openstreetmap.org": HttpResponse(status=429, url="https://nominatim.openstreetmap.org/search", text="slow"),
            "photon.komoot.io/api": json_resp("https://photon.komoot.io/api/", PHOTON),
            "photon.komoot.io/reverse": json_resp("https://photon.komoot.io/reverse", PHOTON),
            "overpass-api.de": HttpResponse(status=502, url="https://overpass-api.de/api/interpreter", text="bad gateway"),
            "lz4.overpass-api.de": json_resp(
                "https://lz4.overpass-api.de/api/interpreter",
                {"elements": [{"type": "node", "id": 9, "lat": 31.77, "lon": 35.21, "tags": {"amenity": "school", "name": "School"}}]},
            ),
        }
    )
    ctx = make_ctx(http, data_dir)
    geo = asyncio.run(geocode({"query": "Jerusalem library"}, ctx))
    assert geo.ok and geo.facts["geocoder"] == "photon"
    assert abs(geo.rows[0]["lat"] - 31.77) < 0.01
    rev = asyncio.run(reverse_geocode({"lat": 31.77, "lon": 35.21}, ctx))
    assert rev.ok and rev.facts["geocoder"] == "photon"
    over = asyncio.run(overpass_search({"query": "school", "lat": 31.77, "lon": 35.21, "radius": 400}, ctx))
    assert over.ok and over.rows[0]["name"] == "School"
    assert sum(1 for call in http.calls if "overpass-api.de" in call["url"] and "lz4" not in call["url"]) == 2


def test_solar_scales_a_short_noon_shadow():
    when = datetime(2024, 6, 21, 9, 0, tzinfo=timezone.utc)
    facts = shadow_endpoints(31.78, 35.22, when, height_m=10)
    assert facts["elevation_deg"] > 60
    assert facts["shadow_scale"] > 1
    assert facts["shadow_display_m"] >= 70
    assert "m" in facts["shadow_label"]
    assert facts["shadow_display_endpoint"] != facts["shadow_endpoint"]


def test_luminance_edges_and_strings(tmp_path: Path):
    path = tmp_path / "sample.jpg"
    Image.new("RGB", (24, 16), (10, 20, 30)).save(path, format="JPEG")
    luma = enhance_image(path, "luma")
    edge = enhance_image(path, "edge")
    assert luma.size == (24, 16)
    assert edge.size == (24, 16)
    blob = path.read_bytes() + b"\nVantageNote12345\n"
    assert any("VantageNote12345" in line or "JFIF" in line for line in embedded_strings(blob))


def test_homonym_places_are_not_a_distance_conflict(data_dir):
    db = DB(data_dir / "vantage.db")
    case = db.ensure_case()

    def add(title, place, coord):
        result = ok_result(
            "field",
            title,
            title,
            text=title,
            source_url=f"https://example.test/{title}",
            entities=[{"type": "place", "value": place}, {"type": "coordinate", "value": coord}],
        )
        return store_tool_result(db, case["id"], result, run_id=None, origin="manual", data_dir=data_dir)["indication"]

    add("illinois", "Springfield", "39.80000,-89.64000")
    add("massachusetts", "Springfield", "42.10000,-72.58000")
    from backend.app.evidence import find_contradictions

    kinds = {item["kind"] for item in find_contradictions(db, case["id"], "en")}
    assert "geo_conflict" not in kinds


def test_explicit_located_at_still_flags_a_far_pair(data_dir):
    db = DB(data_dir / "vantage.db")
    case = db.ensure_case()

    def add(title, coord):
        result = ok_result(
            "field",
            title,
            title,
            text=title,
            source_url=f"https://example.test/{title}",
            entities=[{"type": "place", "value": "Shared Hall"}, {"type": "coordinate", "value": coord}],
        )
        return store_tool_result(db, case["id"], result, run_id=None, origin="manual", data_dir=data_dir)["indication"]

    left = add("hall-a", "31.77000,35.21000")
    right = add("hall-b", "48.85000,2.35000")
    entities = {(row["etype"], row["value"]): row["id"] for row in db.list_entities(case["id"])}
    place_id = entities[("place", "Shared Hall")]
    for ind, coord in ((left, "31.77000,35.21000"), (right, "48.85000,2.35000")):
        db.add_relation(case["id"], place_id, entities[("coordinate", coord)], "located_at", ind["id"])
    from backend.app.evidence import find_contradictions

    assert any(item["kind"] == "geo_conflict" for item in find_contradictions(db, case["id"], "en"))


def test_clean_excerpt_hides_hashes_and_raw_dicts():
    text = "A readable sentence about the library.\n" + "a" * 64 + "\n{'raw': 1.234567890123}\n"
    excerpt = clean_excerpt({"preview": text, "meta": {"summary": "3 pages", "rows": [{"title": "Library", "snippet": "Open shelves"}]}})
    assert "Library" in excerpt
    assert "a" * 64 not in excerpt
    assert "raw" not in excerpt


def test_credibility_prefers_a_registry_over_a_social_post():
    registry = score_indication({"source_tool": "crtsh_search", "meta": {}}, "deep", 2)
    social = score_indication({"source_tool": "reddit_search", "meta": {}}, "social", 0)
    assert registry["score"] > social["score"]
    assert registry["label"] in {"high", "medium"}


def test_pause_resume_and_stop(data_dir):
    class SlowHTTP(FakeHTTP):
        def __init__(self):
            super().__init__()
            self.started = asyncio.Event()
            self.release = asyncio.Event()

        async def request(self, method, url, **kwargs):
            self.started.set()
            await self.release.wait()
            return HttpResponse(status=404, url=url, text="no")

    http = SlowHTTP()
    state, case = _state(data_dir, http)
    run = state.db.create_run(case["id"], "public library", 6, ["surface"])
    control = RunControl(180)
    state.controls = {run["id"]: control}

    async def scenario():
        task = asyncio.create_task(execute_run(state, run["id"]))
        await asyncio.wait_for(http.started.wait(), 2)
        control.request_pause()
        http.release.set()
        for _ in range(40):
            if state.db.get_run(run["id"])["status"] == "paused":
                break
            await asyncio.sleep(0.05)
        assert state.db.get_run(run["id"])["status"] == "paused"
        control.request_resume()
        await task
        finished = state.db.get_run(run["id"])
        assert finished["status"] == "completed"
        assert any(event["kind"] == "paused" for event in finished["events"])
        assert finished["stop_reason"]

    asyncio.run(scenario())

    stopped_dir = data_dir / "stop"
    stopped_dir.mkdir()
    (stopped_dir / "media").mkdir()
    (stopped_dir / "cache").mkdir()
    state2, case2 = _state(stopped_dir, FakeHTTP())
    run2 = state2.db.create_run(case2["id"], "example.com", 4, ["infra"])
    ctrl = RunControl(30)
    ctrl.request_stop()
    state2.controls = {run2["id"]: ctrl}
    asyncio.run(execute_run(state2, run2["id"]))
    finished2 = state2.db.get_run(run2["id"])
    assert finished2["status"] == "stopped"
    assert [event["tool"] for event in finished2["events"] if event["kind"] == "tool_call"] == []


def test_guard_reports_time_limit():
    control = RunControl(15)
    control.time_limit_sec = 0
    assert asyncio.run(guard(control)) == "time"


def test_brief_promote_stream_and_diagnostics(data_dir):
    http = FakeHTTP(
        {
            "en.wikipedia.org": json_resp("https://en.wikipedia.org/w/api.php", {"query": {"meta": {"siteinfo": {}}}}),
            "news.google.com": HttpResponse(status=200, url="https://news.google.com/rss/search", text=NEWS),
            "photon.komoot.io": json_resp("https://photon.komoot.io/api/", PHOTON),
        }
    )
    client = TestClient(create_app(data_dir=data_dir, http=http))
    case_id = client.get("/api/bootstrap").json()["case"]["id"]
    note = client.post(
        f"/api/cases/{case_id}/indications/text",
        json={"title": "Field", "text": "The library at example.com opened in 2020."},
    ).json()
    indication_id = note["indication"]["id"]
    refused = client.post(
        f"/api/cases/{case_id}/evidence/promote",
        json={"indication_id": indication_id, "status": "manual"},
    )
    assert refused.status_code == 403
    promoted = client.post(
        f"/api/cases/{case_id}/evidence/promote",
        json={"indication_id": indication_id, "statement": "The library opened in 2020."},
    )
    assert promoted.status_code == 200
    assert promoted.json()["evidence"]["status"] == "hypothesis"
    workspace = client.get(f"/api/cases/{case_id}/workspace").json()
    assert workspace["counts"]["indications"] >= 1
    assert workspace["indications"][0]["card"]["excerpt"]
    assert "sha256" not in workspace["indications"][0]["card"]["excerpt"].lower()
    page = client.get(f"/api/cases/{case_id}/brief?format=html")
    assert page.status_code == 200
    assert note["indication"]["sha256"] in page.text
    assert "2020" in page.text
    markdown = client.get(f"/api/cases/{case_id}/brief?format=md")
    assert note["indication"]["sha256"] in markdown.text
    report = client.post("/api/diagnostics").json()
    assert {row["id"] for row in report["checks"]} >= {"wikipedia", "google_news", "photon", "llm", "tor"}
    assert any(row["id"] == "wikipedia" and row["ok"] for row in report["checks"])
    run = client.post(
        f"/api/cases/{case_id}/collect",
        json={"lead": "example.com", "budget": 1, "groups": ["infra"], "wait": True},
    ).json()
    with client.stream("GET", f"/api/runs/{run['id']}/stream") as response:
        body = "".join(response.iter_text())
    assert "data:" in body
    assert "נעצר" in body or "stopped" in body


def test_enhance_route_and_strings_route(data_dir):
    client = TestClient(create_app(data_dir=data_dir, http=FakeHTTP()))
    case_id = client.get("/api/bootstrap").json()["case"]["id"]
    image = BytesIO()
    Image.new("RGB", (20, 12), (80, 20, 20)).save(image, format="JPEG")
    uploaded = client.post(
        f"/api/cases/{case_id}/indications/file",
        files={"file": ("note.jpg", image.getvalue(), "image/jpeg")},
    ).json()
    indication_id = uploaded["indication"]["id"]
    png = client.get(f"/api/indications/{indication_id}/enhance.png?mode=edge")
    assert png.status_code == 200
    assert png.content[:8] == b"\x89PNG\r\n\x1a\n"
    strings = client.get(f"/api/indications/{indication_id}/strings").json()
    assert "strings" in strings
