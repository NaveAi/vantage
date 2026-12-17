import asyncio
from io import BytesIO
from pathlib import Path

from PIL import Image

from backend.app.forensics import error_level, hamming, phash, read_exif
from backend.app.tools.dark import ahmia_search, onion_fetch, ransomware_intel
from backend.app.tools.geo import overpass_search
from backend.app.tools.infra import shodan_internetdb
from backend.app.tools.registries import crtsh_search, openalex_search, sec_edgar_search
from backend.app.tools.social import telegram_public_channel
from tests.conftest import FakeHTTP, html, json_resp, make_ctx


def _jpeg(path: Path) -> None:
    image = Image.new("RGB", (48, 32), (30, 80, 120))
    image.save(path, format="JPEG", quality=90)


def test_exif_ela_and_phash(tmp_path: Path):
    path = tmp_path / "sample.jpg"
    _jpeg(path)
    exif = read_exif(path)
    assert exif["width"] == 48
    assert exif["height"] == 32
    ela = error_level(path)
    assert ela.size == (48, 32)
    with Image.open(path) as image:
        first = phash(image)
        second = phash(image)
    assert first == second
    assert hamming(first, second) == 0
    other = Image.new("RGB", (48, 32), (200, 10, 10))
    assert hamming(first, phash(other)) >= 0


def test_ahmia_and_ransomware_tools(data_dir):
    http = FakeHTTP(
        {
            "ahmia.fi": html("https://ahmia.fi/search/", '<a href="http://abcdefghijklmnop.onion/">Lib</a>'),
            "ransomware.live": json_resp(
                "https://api.ransomware.live/v2/searchvictims/example",
                [{"victim": "Example Org", "group": "demo", "domain": "example.org", "claim_url": "http://abcdefghijklmnop.onion/x"}],
            ),
        }
    )
    ctx = make_ctx(http, data_dir)
    ahmia = asyncio.run(ahmia_search({"query": "library"}, ctx))
    assert ahmia.ok
    assert ahmia.pivots and ahmia.pivots[0]["kind"] == "onion"
    leak = asyncio.run(ransomware_intel({"query": "example"}, ctx))
    assert leak.ok
    assert leak.blocked_onions
    assert all(pivot["kind"] != "onion" for pivot in leak.pivots)
    assert not any(".onion" in call["url"] for call in http.calls)


def test_onion_fetch_requires_tor_and_routes_socks(data_dir):
    onion = "http://abcdefghijklmnop.onion/"
    http = FakeHTTP({onion: html(onion, "<html><body><script>alert(1)</script><p>Visible text</p></body></html>")})
    bare = asyncio.run(onion_fetch({"url": onion}, make_ctx(http, data_dir, settings={})))
    assert bare.ok is False
    assert http.calls == []

    proxied = FakeHTTP({onion: html(onion, "<html><body><script>alert(1)</script><p>Visible text</p></body></html>")})
    ctx = make_ctx(proxied, data_dir, settings={"tor_socks_proxy": "socks5://127.0.0.1:9050"})
    result = asyncio.run(onion_fetch({"url": onion}, ctx))
    assert result.ok
    assert "Visible text" in result.text
    assert "alert" not in result.text
    assert result.pivots == []
    assert proxied.calls[0]["proxy"] == "socks5h://127.0.0.1:9050"

    binary = FakeHTTP({onion: (200, b"\x89PNG\r\n\x1a\n" + b"0" * 20, {"content-type": "image/png"})})
    refused = asyncio.run(onion_fetch({"url": onion}, make_ctx(binary, data_dir, settings={"tor_socks_proxy": "socks5h://127.0.0.1:9"})))
    assert refused.ok is False
    assert "binary" in (refused.error or "")


def test_registry_and_channel_tools(data_dir):
    http = FakeHTTP(
        {
            "crt.sh": json_resp("https://crt.sh/", [{"name_value": "api.example.com", "common_name": "api.example.com"}]),
            "internetdb.shodan.io": json_resp("https://internetdb.shodan.io/1.1.1.1", {"ip": "1.1.1.1", "ports": [53], "hostnames": [], "cpes": [], "tags": [], "vulns": []}),
            "t.me/s/examplechan": html("https://t.me/s/examplechan", '<div class="tgme_widget_message" data-post="examplechan/1"><div class="tgme_widget_message_text">hello channel</div><time datetime="2024-01-01T00:00:00+00:00"></time></div>'),
            "api.openalex.org": json_resp("https://api.openalex.org/works", {"results": [{"display_name": "Work", "publication_year": 2021, "authorships": [], "doi": "", "id": "W2"}]}),
            "efts.sec.gov": json_resp(
                "https://efts.sec.gov/LATEST/search-index",
                {"hits": {"total": {"value": 1}, "hits": [{"_id": "1:a.htm", "_source": {"display_names": ["Acme"], "ciks": ["1"], "adsh": "1-2-3", "form": "8-K", "file_date": "2024-02-02"}}]}},
            ),
        }
    )
    ctx = make_ctx(http, data_dir)
    assert asyncio.run(crtsh_search({"domain": "example.com"}, ctx)).ok
    assert asyncio.run(shodan_internetdb({"ip": "1.1.1.1"}, ctx)).facts["ports"] == [53]
    channel = asyncio.run(telegram_public_channel({"channel": "https://t.me/s/examplechan"}, ctx))
    assert channel.ok and "hello channel" in channel.text
    assert asyncio.run(openalex_search({"query": "climate"}, ctx)).ok
    edgar = asyncio.run(sec_edgar_search({"query": "Acme"}, ctx))
    assert edgar.ok and edgar.rows[0]["company"] == "Acme"
    assert any((call.get("headers") or {}).get("User-Agent", "").startswith("VantageOSINT") for call in http.calls if "efts.sec.gov" in call["url"])


def test_overpass_skips_non_json_mirror(data_dir):
    http = FakeHTTP(
        {
            "overpass-api.de": html("https://overpass-api.de/api/interpreter", "<html>busy</html>"),
            "lz4.overpass-api.de": json_resp(
                "https://lz4.overpass-api.de/api/interpreter",
                {"elements": [{"type": "node", "id": 1, "lat": 31.77, "lon": 35.2, "tags": {"amenity": "library", "name": "Library"}}]},
            ),
        }
    )
    result = asyncio.run(overpass_search({"query": "library", "lat": 31.77, "lon": 35.2, "radius": 400}, make_ctx(http, data_dir)))
    assert result.ok
    assert result.rows[0]["name"] == "Library"
    assert any("lz4.overpass-api.de" in call["url"] for call in http.calls)
