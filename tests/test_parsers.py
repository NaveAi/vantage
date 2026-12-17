from backend.app.parsers import (
    build_overpass,
    parse_ahmia,
    parse_crtsh,
    parse_ddg,
    parse_edgar,
    parse_gleif,
    parse_internetdb,
    parse_ofac_csv,
    parse_openalex,
    parse_ransomware,
    parse_telegram,
    search_ofac,
)


AHMIA = """
<html><body>
<div class="result">
  <a href="/search/redirect?search_term=x&amp;redirect_url=http%3A%2F%2Fabcdefghijklmnop.onion%2F">Hidden Library</a>
  <p>index snippet</p>
</div>
</body></html>
"""

TELEGRAM = """
<div class="tgme_widget_message" data-post="examplechan/12">
  <div class="tgme_widget_message_text">Public post about a bridge</div>
  <time datetime="2024-06-21T08:00:00+00:00"></time>
</div>
"""


def test_ahmia_parser_reads_redirect_onion():
    rows = parse_ahmia(AHMIA)
    assert rows
    assert rows[0]["url"].startswith("http://abcdefghijklmnop.onion")
    assert "Hidden Library" in rows[0]["title"]


def test_ransomware_keeps_claim_unfetched():
    rows = parse_ransomware(
        [
            {
                "victim": "Example Org",
                "group": "lockbit",
                "domain": "example.org",
                "claim_url": "http://abcdefghijklmnop.onion/claim",
                "country": "US",
            }
        ],
        "Example",
    )
    assert rows[0]["claim_url_not_fetched"].endswith(".onion/claim")
    assert "not fetched" in rows[0]["note"].lower() or "was not fetched" in rows[0]["note"]


def test_crtsh_internetdb_telegram_openalex_edgar():
    crt = parse_crtsh(
        [{"name_value": "www.example.com\nmail.example.com", "common_name": "www.example.com", "issuer_name": "Test CA", "not_before": "2024-01-01", "not_after": "2025-01-01"}]
    )
    assert "www.example.com" in crt["names"]
    assert "mail.example.com" in crt["names"]
    db = parse_internetdb({"ip": "1.1.1.1", "ports": [443], "hostnames": ["one.one.one.one"], "vulns": ["CVE-2024-0001"], "cpes": [], "tags": []})
    assert db["ports"] == [443]
    posts = parse_telegram(TELEGRAM, "examplechan")
    assert posts[0]["text"].startswith("Public post")
    works = parse_openalex(
        {
            "results": [
                {
                    "display_name": "A paper",
                    "publication_year": 2020,
                    "doi": "https://doi.org/10.0/example",
                    "id": "https://openalex.org/W1",
                    "authorships": [
                        {
                            "author": {"display_name": "Ada Example"},
                            "institutions": [{"display_name": "Example University"}],
                        }
                    ],
                }
            ]
        }
    )
    assert works[0]["authors"] == ["Ada Example"]
    edgar = parse_edgar(
        {
            "hits": {
                "total": {"value": 1},
                "hits": [
                    {
                        "_id": "0001:ex.htm",
                        "_source": {
                            "display_names": ["Example Inc"],
                            "ciks": ["0000320193"],
                            "adsh": "0000320193-24-000001",
                            "form": "10-K",
                            "file_date": "2024-01-01",
                        },
                    }
                ],
            }
        }
    )
    assert edgar["rows"][0]["company"] == "Example Inc"
    assert "sec.gov/Archives" in edgar["rows"][0]["url"]


def test_ddg_gleif_ofac_and_overpass_builder():
    html = '<a href="https://duckduckgo.com/l/?uddg=https%3A%2F%2Fexample.com%2Fdoc">Example Doc</a>'
    rows = parse_ddg(html)
    assert rows[0]["url"] == "https://example.com/doc"
    gleif = parse_gleif(
        {
            "data": [
                {
                    "id": "5493001KJTIIGC8Y1R12",
                    "attributes": {
                        "lei": "5493001KJTIIGC8Y1R12",
                        "entity": {"legalName": {"name": "Example LEI"}, "legalAddress": {"country": "US", "city": "NYC"}},
                        "registration": {"status": "ISSUED"},
                    },
                }
            ]
        }
    )
    assert gleif[0]["name"] == "Example LEI"
    ofac = parse_ofac_csv('123,"EXAMPLE PERSON",individual,SDGT,-0-,"note"\n')
    assert search_ofac(ofac, "example person")
    ql = build_overpass("mosque near bridge", 31.78, 35.22, 800)
    assert "amenity" in ql and "bridge" in ql
    assert "around:800" in ql
