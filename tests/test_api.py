import asyncio
from io import BytesIO

from PIL import Image
from starlette.testclient import TestClient

from backend.app.config import PRESETS
from backend.app.http import HttpClient
from backend.app.main import create_app, probe_tor
from backend.app.netutil import is_blocked_ip
from backend.app.tools.fetch import host_allowed, page_fetch
from tests.conftest import FakeHTTP, html, make_ctx


def _client(data_dir, http=None, resolver=None, llm=None):
    app = create_app(data_dir=data_dir, http=http or FakeHTTP(), resolver=resolver, llm=llm)
    return TestClient(app)


def test_presets_are_exact():
    assert PRESETS["groq"]["base_url"] == "https://api.groq.com/openai/v1"
    assert PRESETS["groq"]["model"] == "llama-3.3-70b-versatile"
    assert PRESETS["gemini"]["base_url"] == "https://generativelanguage.googleapis.com/v1beta/openai"
    assert PRESETS["gemini"]["model"] == "gemini-2.5-flash"
    assert PRESETS["openrouter"]["base_url"] == "https://openrouter.ai/api/v1"
    assert PRESETS["openrouter"]["model"] == "meta-llama/llama-3.3-70b-instruct:free"
    assert PRESETS["ollama"]["base_url"] == "http://localhost:11434/v1"


def test_api_health_bootstrap_settings_and_static(data_dir):
    client = _client(data_dir)
    health = client.get("/api/health").json()
    assert health["ok"] is True
    boot = client.get("/api/bootstrap").json()
    assert boot["case"]["id"]
    assert {group["id"] for group in boot["groups"]} == {"surface", "deep", "infra", "dark", "social"}
    assert boot["tor"]["mode"] in {"connected", "clearnet"}
    saved = client.put("/api/settings", json={"llm_api_key": "secret-key-1234", "llm_preset": "groq"}).json()
    assert saved["has_api_key"] is True
    assert saved["api_key_last4"] == "1234"
    assert "secret-key" not in str(saved)
    page = client.get("/")
    assert page.status_code == 200
    assert "VANTAGE" in page.text
    assert "target=\"_blank\"" not in page.text


def test_manual_collect_evidence_and_tools(data_dir):
    http = FakeHTTP(
        {
            "rdap.org": (200, {"ldhName": "example.com", "events": [], "entities": []}, {"content-type": "application/json"}),
        }
    )
    client = _client(data_dir, http=http, resolver=lambda name: {"A": ["93.184.216.34"], "AAAA": [], "MX": [], "TXT": [], "NS": []})
    case_id = client.get("/api/bootstrap").json()["case"]["id"]
    note = client.post(f"/api/cases/{case_id}/indications/text", json={"title": "note", "text": "Field note about example.com"}).json()
    assert note["indication"]["sha256"]
    image = BytesIO()
    Image.new("RGB", (32, 24), (12, 40, 80)).save(image, format="JPEG")
    uploaded = client.post(
        f"/api/cases/{case_id}/indications/file",
        files={"file": ("sample.jpg", image.getvalue(), "image/jpeg")},
    )
    assert uploaded.status_code == 200
    bad = client.post(
        f"/api/cases/{case_id}/indications/file",
        files={"file": ("page.html", b"<html><script>x</script></html>", "text/html")},
    )
    assert bad.status_code == 415
    run = client.post(
        f"/api/cases/{case_id}/collect",
        json={"lead": "example.com", "budget": 1, "groups": ["infra"], "wait": True},
    ).json()
    assert run["status"] == "completed"
    assert run["events"]
    indication_id = note["indication"]["id"]
    created = client.post(
        f"/api/cases/{case_id}/evidence",
        json={"statement": "The note mentions the domain.", "status": "hypothesis", "confidence": 0.4, "indication_ids": [indication_id]},
    )
    assert created.status_code == 200
    solar = client.post(
        f"/api/cases/{case_id}/tools/solar_position",
        json={"args": {"lat": 31.78, "lon": 35.22, "date": "2024-06-21", "time": "11:00", "timezone": "Asia/Jerusalem", "height_m": 10}},
    ).json()
    assert solar["ok"] is True
    assert solar["facts"]["sun_endpoint"]
    measured = client.post(
        f"/api/cases/{case_id}/tools/measure",
        json={"args": {"lat1": 31.77, "lon1": 35.21, "lat2": 31.78, "lon2": 35.22}},
    ).json()
    assert measured["ok"] is True
    assert measured["indication"] is None
    analyst = client.post(f"/api/cases/{case_id}/analyst", json={"question": "what overlaps?", "indication_ids": [indication_id]}).json()
    assert analyst["mode"] == "fallback"
    evidence_id = created.json()["evidence"]["id"]
    still = client.get(f"/api/cases/{case_id}/workspace").json()["evidence"]
    assert still[0]["id"] == evidence_id
    assert still[0]["status"] == "hypothesis"


def test_ssrf_robots_and_tor_probe(data_dir):
    assert is_blocked_ip("127.0.0.1")
    allowed, reason = host_allowed("example.com", lambda name: {"A": ["10.0.0.8"], "AAAA": []})
    assert allowed is False
    assert "private" in reason
    http = FakeHTTP(
        {
            "https://example.com/robots.txt": html("https://example.com/robots.txt", "User-agent: *\nDisallow: /\n"),
            "https://example.com/secret": html("https://example.com/secret", "<html><body>nope</body></html>"),
        }
    )
    ctx = make_ctx(http, data_dir, resolver=lambda name: {"A": ["93.184.216.34"]})
    result = asyncio.run(page_fetch({"url": "https://example.com/secret"}, ctx))
    assert result.ok is False
    status = probe_tor("socks5h://127.0.0.1:1", force=True)
    assert status["mode"] == "clearnet"
    assert status["reachable"] is False


def test_http_cache_roundtrip(data_dir):
    import httpx

    hits = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        hits["n"] += 1
        return httpx.Response(200, text="cached-body", headers={"content-type": "text/plain"})

    from backend.app.db import DB

    db = DB(data_dir / "cache.db")
    client = HttpClient(db, "VantageOSINT/1.0", transport=httpx.MockTransport(handler))

    async def once():
        first = await client.request("GET", "https://example.com/cache-me", cache_ttl=60)
        second = await client.request("GET", "https://example.com/cache-me", cache_ttl=60)
        return first, second

    first, second = asyncio.run(once())
    assert first.text == "cached-body"
    assert second.text == "cached-body"
    assert hits["n"] == 1
