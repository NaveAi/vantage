"""Pure parsers for public OSINT payloads. Network I/O stays in the tools."""

from __future__ import annotations

import csv
import io
import json
import re
from collections import defaultdict
from urllib.parse import parse_qs, unquote, urljoin, urlparse

from bs4 import BeautifulSoup, Comment

from backend.app.netutil import is_public_ip, safe_osm_token, valid_lat_lon
from backend.app.sanitize import sanitize_text

_OVERPASS_PRESETS = {
    "mosque": {"amenity": "place_of_worship", "religion": "muslim"},
    "church": {"amenity": "place_of_worship", "religion": "christian"},
    "synagogue": {"amenity": "place_of_worship", "religion": "jewish"},
    "bridge": {"man_made": "bridge"},
    "hospital": {"amenity": "hospital"},
    "school": {"amenity": "school"},
    "fuel": {"amenity": "fuel"},
    "station": {"railway": "station"},
    "library": {"amenity": "library"},
    "tower": {"man_made": "tower"},
    "airport": {"aeroway": "aerodrome"},
    "cafe": {"amenity": "cafe"},
    "water": {"natural": "water"},
    "park": {"leisure": "park"},
    "government": {"office": "government"},
    "square": {"place": "square"},
}

_OVERPASS_HEBREW = {
    "מסגד": "mosque",
    "כנסייה": "church",
    "כנסיה": "church",
    "בית כנסת": "synagogue",
    "גשר": "bridge",
    "בית חולים": "hospital",
    "בית ספר": "school",
    "תחנת דלק": "fuel",
    "תחנת רכבת": "station",
    "ספרייה": "library",
    "ספריה": "library",
    "מגדל": "tower",
    "שדה תעופה": "airport",
    "פארק": "park",
    "בניין ממשלתי": "government",
    "בנין ממשלתי": "government",
    "כיכר": "square",
}

_NEAR_SPLIT = re.compile(r"\bnear\b|ליד|בסמוך ל|קרוב ל", re.IGNORECASE)
_CUSTOM_TAG = re.compile(r"([A-Za-z0-9:_\-\.]+)\s*=\s*([A-Za-z0-9:_\-\.]+)")


def clean_html(html: str, base_url: str = "") -> dict:
    soup = BeautifulSoup(html or "", "html.parser")
    for comment in soup.find_all(string=lambda t: isinstance(t, Comment)):
        comment.extract()
    for tag in soup.find_all(["script", "style", "noscript", "svg", "iframe", "form", "template"]):
        tag.decompose()
    for tag in soup.find_all(style=True):
        style = (tag.get("style") or "").replace(" ", "").lower()
        if "display:none" in style or "visibility:hidden" in style or "font-size:0" in style:
            tag.decompose()
    title = ""
    if soup.title and soup.title.string:
        title = soup.title.get_text(" ", strip=True)
    text = sanitize_text(soup.get_text("\n", strip=True))
    links = []
    seen = set()
    for anchor in soup.find_all("a", href=True):
        href = urljoin(base_url, anchor["href"].strip()) if base_url else anchor["href"].strip()
        if not href.startswith("http"):
            continue
        if href in seen:
            continue
        seen.add(href)
        links.append({"url": href, "text": anchor.get_text(" ", strip=True)[:160]})
        if len(links) >= 30:
            break
    images = []
    for image in soup.find_all("img", src=True):
        src = urljoin(base_url, image["src"].strip()) if base_url else image["src"].strip()
        if src.startswith("http"):
            images.append(src)
        if len(images) >= 15:
            break
    return {"title": sanitize_text(title, 300), "text": text, "links": links, "images": images}


def parse_ddg(html: str) -> list[dict]:
    soup = BeautifulSoup(html or "", "html.parser")
    rows = []
    seen = set()
    anchors = soup.find_all("a", href=True)
    for anchor in anchors:
        href = anchor["href"]
        url = _ddg_target(href)
        if not url or url in seen:
            continue
        host = (urlparse(url).hostname or "").lower()
        if not host or "duckduckgo.com" in host:
            continue
        seen.add(url)
        snippet = ""
        parent = anchor.find_parent("tr")
        if parent is not None:
            nxt = parent.find_next_sibling("tr")
            if nxt is not None:
                cell = nxt.find(class_=re.compile("snippet", re.I)) or nxt
                snippet = cell.get_text(" ", strip=True)
        if not snippet:
            snippet = anchor.find_parent().get_text(" ", strip=True) if anchor.parent else ""
        rows.append(
            {
                "title": anchor.get_text(" ", strip=True)[:180] or url,
                "url": url,
                "snippet": sanitize_text(snippet, 400),
            }
        )
        if len(rows) >= 8:
            break
    return rows


def _ddg_target(href: str) -> str:
    if "uddg=" in href:
        parsed = urlparse(href if "://" in href else "https:" + href)
        values = parse_qs(parsed.query).get("uddg") or []
        if values:
            return unquote(values[0])
    if href.startswith("http") and "duckduckgo.com" not in href:
        return href
    return ""


def parse_searxng(payload: dict) -> list[dict]:
    rows = []
    for item in (payload or {}).get("results") or []:
        url = item.get("url") or ""
        if not url.startswith("http"):
            continue
        rows.append(
            {
                "title": sanitize_text(item.get("title") or url, 180),
                "url": url,
                "snippet": sanitize_text(item.get("content") or "", 400),
            }
        )
        if len(rows) >= 8:
            break
    return rows


def parse_wikipedia_search(payload: dict) -> list[dict]:
    hits = (((payload or {}).get("query") or {}).get("search")) or []
    rows = []
    for hit in hits[:5]:
        rows.append(
            {
                "title": hit.get("title") or "",
                "snippet": sanitize_text(re.sub("<[^>]+>", "", hit.get("snippet") or ""), 300),
                "pageid": hit.get("pageid"),
            }
        )
    return rows


def parse_wikipedia_summary(payload: dict) -> dict:
    payload = payload or {}
    coords = payload.get("coordinates") or {}
    content = (payload.get("content_urls") or {}).get("desktop") or {}
    lat = coords.get("lat")
    lon = coords.get("lon")
    coordinate = None
    if isinstance(lat, (int, float)) and isinstance(lon, (int, float)) and valid_lat_lon(float(lat), float(lon)):
        coordinate = [float(lat), float(lon)]
    return {
        "title": payload.get("title") or "",
        "description": payload.get("description") or "",
        "extract": sanitize_text(payload.get("extract") or "", 2000),
        "url": content.get("page") or "",
        "wikibase": payload.get("wikibase_item") or "",
        "lang": payload.get("lang") or "",
        "coordinate": coordinate,
    }


def parse_wikidata_coord(payload: dict, qid: str) -> list[float] | None:
    entity = ((payload or {}).get("entities") or {}).get(qid) or {}
    claims = (entity.get("claims") or {}).get("P625") or []
    if not claims:
        return None
    value = (((claims[0] or {}).get("mainsnak") or {}).get("datavalue") or {}).get("value") or {}
    lat, lon = value.get("latitude"), value.get("longitude")
    if isinstance(lat, (int, float)) and isinstance(lon, (int, float)) and valid_lat_lon(float(lat), float(lon)):
        return [float(lat), float(lon)]
    return None


def parse_dns(resolved: dict, name: str) -> dict:
    facts = {key: list(resolved.get(key) or []) for key in ("A", "AAAA", "MX", "TXT", "NS")}
    facts["errors"] = dict(resolved.get("errors") or {})
    facts["name"] = name
    return facts


def parse_rdap(payload: dict) -> dict:
    payload = payload or {}
    nameservers = []
    for ns in payload.get("nameservers") or []:
        name = ns.get("ldhName") or ns.get("unicodeName")
        if name:
            nameservers.append(str(name).rstrip("."))
    events = []
    for event in payload.get("events") or []:
        events.append({"action": event.get("eventAction"), "date": event.get("eventDate")})
    emails, names, registrar = _rdap_entities(payload.get("entities") or [])
    country = ""
    for remark in payload.get("remarks") or []:
        if not country and remark.get("title") == "country":
            country = " ".join(remark.get("description") or [])
    status = payload.get("status") or []
    facts = {
        "ldhName": payload.get("ldhName") or payload.get("handle") or "",
        "handle": payload.get("handle") or "",
        "status": status,
        "nameservers": nameservers,
        "events": events[:8],
        "emails": emails[:8],
        "names": names[:8],
        "registrar": registrar,
        "country": country,
        "type": payload.get("objectClassName") or "",
    }
    cidrs = []
    for block in payload.get("cidr0_cidrs") or []:
        if block.get("v4prefix"):
            cidrs.append(f"{block['v4prefix']}/{block.get('length')}")
        if block.get("v6prefix"):
            cidrs.append(f"{block['v6prefix']}/{block.get('length')}")
    facts["cidrs"] = cidrs
    return facts


def _rdap_entities(entities: list, depth: int = 0) -> tuple[list[str], list[str], str]:
    emails, names = [], []
    registrar = ""
    if depth > 4:
        return emails, names, registrar
    for entity in entities:
        roles = [str(r).lower() for r in entity.get("roles") or []]
        vcard = entity.get("vcardArray") or []
        cards = vcard[1] if len(vcard) > 1 and isinstance(vcard[1], list) else []
        fn = ""
        for card in cards:
            if not isinstance(card, list) or len(card) < 4:
                continue
            if card[0] == "fn":
                fn = str(card[3])
                names.append(fn)
            elif card[0] == "email":
                emails.append(str(card[3]).replace("mailto:", ""))
            elif card[0] == "adr" and isinstance(card[3], list) and len(card[3]) >= 7:
                country = str(card[3][6] or "")
                if country:
                    names.append(country)
        if "registrar" in roles and fn and not registrar:
            registrar = fn
        nested_e, nested_n, nested_r = _rdap_entities(entity.get("entities") or [], depth + 1)
        emails.extend(nested_e)
        names.extend(nested_n)
        if not registrar:
            registrar = nested_r
    return emails, names, registrar


def parse_ripe(network: dict | None, prefix: dict | None, overview: dict | None = None) -> dict:
    net = ((network or {}).get("data") or {}) if isinstance(network, dict) else {}
    pre = ((prefix or {}).get("data") or {}) if isinstance(prefix, dict) else {}
    asn_data = ((overview or {}).get("data") or {}) if isinstance(overview, dict) else {}
    asns = []
    for item in net.get("asns") or pre.get("asns") or []:
        if isinstance(item, dict):
            asns.append({"asn": item.get("asn"), "holder": item.get("holder") or item.get("name")})
        else:
            asns.append({"asn": item, "holder": ""})
    return {
        "prefix": net.get("prefix") or pre.get("resource") or "",
        "asns": asns[:6],
        "holder": asn_data.get("holder") or (asns[0]["holder"] if asns else ""),
        "block": pre.get("block") or {},
        "announced": pre.get("announced"),
        "resource": asn_data.get("resource") or net.get("resource") or "",
    }


def parse_internetdb(payload: dict) -> dict:
    payload = payload or {}
    return {
        "ip": payload.get("ip") or "",
        "ports": list(payload.get("ports") or []),
        "hostnames": list(payload.get("hostnames") or []),
        "cpes": list(payload.get("cpes") or [])[:20],
        "tags": list(payload.get("tags") or []),
        "vulns": list(payload.get("vulns") or [])[:30],
    }


def parse_crtsh(payload) -> dict:
    if isinstance(payload, dict):
        payload = payload.get("certificates") or payload.get("results") or []
    if not isinstance(payload, list):
        return {"names": [], "rows": [], "count": 0}
    names: list[str] = []
    seen = set()
    rows = []
    for item in payload:
        if not isinstance(item, dict):
            continue
        raw_names = str(item.get("name_value") or "")
        for part in raw_names.splitlines():
            name = part.strip().lower().lstrip("*.")
            if name and name not in seen and " " not in name:
                seen.add(name)
                names.append(name)
        if len(rows) < 40:
            rows.append(
                {
                    "common_name": item.get("common_name") or "",
                    "name_value": raw_names[:300],
                    "issuer": item.get("issuer_name") or "",
                    "not_before": item.get("not_before") or "",
                    "not_after": item.get("not_after") or "",
                }
            )
    return {"names": names[:200], "rows": rows, "count": len(payload)}


def parse_cdx(payload) -> list[dict]:
    if not isinstance(payload, list) or len(payload) < 2:
        return []
    header = payload[0]
    if not isinstance(header, list):
        return []
    rows = []
    for raw in payload[1:]:
        if isinstance(raw, list):
            rows.append({header[i]: raw[i] for i in range(min(len(header), len(raw)))})
        if len(rows) >= 15:
            break
    return rows


def parse_commoncrawl_index(text: str) -> list[dict]:
    rows = []
    for line in (text or "").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            item = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(item, dict):
            rows.append(
                {
                    "url": item.get("url") or "",
                    "timestamp": item.get("timestamp") or "",
                    "status": item.get("status") or "",
                    "mime": item.get("mime") or "",
                    "digest": item.get("digest") or "",
                }
            )
        if len(rows) >= 12:
            break
    return rows


def latest_commoncrawl(collinfo) -> str:
    if not isinstance(collinfo, list) or not collinfo:
        return ""
    def key(item):
        return str(item.get("to") or item.get("id") or "")

    best = max((item for item in collinfo if isinstance(item, dict)), key=key, default=None)
    if not best:
        return ""
    return best.get("cdx-api") or ""


def parse_gleif(payload: dict) -> list[dict]:
    rows = []
    for item in (payload or {}).get("data") or []:
        if not isinstance(item, dict):
            continue
        attr = item.get("attributes") or {}
        entity = attr.get("entity") or {}
        legal = (entity.get("legalName") or {}).get("name") or attr.get("value") or ""
        address = entity.get("legalAddress") or {}
        registration = attr.get("registration") or {}
        lei = attr.get("lei") or ""
        if not lei and isinstance(item.get("relationships"), dict):
            lei = ""
        rows.append(
            {
                "lei": lei or item.get("id") or "",
                "name": legal,
                "country": address.get("country") or "",
                "status": registration.get("status") or "",
                "city": (address.get("city") or ""),
            }
        )
        if len(rows) >= 8:
            break
    return rows


def parse_edgar(payload: dict) -> list[dict]:
    hits = (((payload or {}).get("hits") or {}).get("hits")) or []
    total = (((payload or {}).get("hits") or {}).get("total") or {})
    rows = []
    for hit in hits[:12]:
        src = hit.get("_source") or {}
        names = src.get("display_names") or []
        if isinstance(names, str):
            names = [names]
        ciks = src.get("ciks") or []
        cik = str(ciks[0]).lstrip("0") if ciks else ""
        adsh = src.get("adsh") or ""
        file_name = str(hit.get("_id") or "").split(":")[-1]
        url = ""
        if cik and adsh and file_name:
            url = f"https://www.sec.gov/Archives/edgar/data/{cik}/{adsh.replace('-', '')}/{file_name}"
        rows.append(
            {
                "company": names[0] if names else "",
                "form": src.get("form") or src.get("root_forms") or "",
                "file_date": src.get("file_date") or "",
                "period": src.get("period_ending") or "",
                "url": url,
            }
        )
    return {"rows": rows, "total": total.get("value") if isinstance(total, dict) else total}


def parse_openalex(payload: dict) -> list[dict]:
    rows = []
    for work in (payload or {}).get("results") or []:
        authors = []
        institutions = []
        for authorship in work.get("authorships") or []:
            name = ((authorship.get("author") or {}).get("display_name")) or ""
            if name:
                authors.append(name)
            for inst in authorship.get("institutions") or []:
                if inst.get("display_name"):
                    institutions.append(inst["display_name"])
        rows.append(
            {
                "title": work.get("display_name") or "",
                "year": work.get("publication_year"),
                "authors": authors[:6],
                "institutions": institutions[:6],
                "doi": work.get("doi") or "",
                "id": work.get("id") or "",
            }
        )
        if len(rows) >= 8:
            break
    return rows


def parse_ofac_csv(text: str) -> list[dict]:
    rows = []
    sample = text[:200]
    # The SDN file is often Windows-1252; the caller passes decoded text.
    reader = csv.reader(io.StringIO(text))
    for raw in reader:
        if len(raw) < 2:
            continue
        name = raw[1].strip()
        if not name or name.lower() in {"sdn_name", "name"}:
            continue
        rows.append(
            {
                "ent_num": raw[0].strip(),
                "name": name,
                "sdn_type": raw[2].strip() if len(raw) > 2 else "",
                "program": raw[3].strip() if len(raw) > 3 else "",
                "remarks": raw[-1].strip()[:300] if len(raw) > 4 else "",
            }
        )
    return rows


def fold_name(value: str) -> str:
    value = (value or "").casefold()
    value = re.sub(r"[^\w\s]", " ", value, flags=re.UNICODE)
    return re.sub(r"\s+", " ", value).strip()


def search_ofac(rows: list[dict], query: str, limit: int = 20) -> list[dict]:
    folded = fold_name(query)
    tokens = [tok for tok in folded.split() if len(tok) >= 3]
    if not folded:
        return []
    hits = []
    for row in rows:
        name = fold_name(row.get("name") or "")
        if folded in name or (tokens and all(tok in name for tok in tokens)):
            hits.append(row)
        if len(hits) >= limit:
            break
    return hits


def parse_opensanctions(payload: dict) -> list[dict]:
    rows = []
    for item in (payload or {}).get("results") or []:
        props = item.get("properties") or {}
        countries = props.get("country") or props.get("nationality") or []
        topics = props.get("topics") or item.get("topics") or []
        rows.append(
            {
                "id": item.get("id") or "",
                "caption": item.get("caption") or "",
                "schema": item.get("schema") or "",
                "datasets": (item.get("datasets") or [])[:8],
                "countries": countries[:6] if isinstance(countries, list) else [str(countries)],
                "topics": topics[:8] if isinstance(topics, list) else [str(topics)],
            }
        )
        if len(rows) >= 12:
            break
    return rows


def parse_ahmia(html: str) -> list[dict]:
    soup = BeautifulSoup(html or "", "html.parser")
    rows = []
    seen = set()
    for anchor in soup.find_all("a", href=True):
        onion = _onion_from_href(anchor["href"])
        if not onion or onion in seen:
            continue
        seen.add(onion)
        snippet = ""
        parent = anchor.find_parent(["div", "li", "article"])
        if parent is not None:
            snippet = parent.get_text(" ", strip=True)
        rows.append(
            {
                "title": anchor.get_text(" ", strip=True)[:180] or onion,
                "url": onion if onion.startswith("http") else f"http://{onion}",
                "snippet": sanitize_text(snippet, 300),
            }
        )
        if len(rows) >= 8:
            break
    if not rows:
        for match in re.finditer(r"https?://[a-z2-7]{16,56}\.onion[^\s\"'<>]*", html or "", re.I):
            url = match.group(0).rstrip(".,);")
            if url not in seen:
                seen.add(url)
                rows.append({"title": url, "url": url, "snippet": ""})
            if len(rows) >= 8:
                break
    return rows


def _onion_from_href(href: str) -> str:
    if "redirect_url=" in href:
        parsed = urlparse(href)
        values = parse_qs(parsed.query).get("redirect_url") or []
        if values:
            href = unquote(values[0])
    match = re.search(r"https?://[a-z2-7]{16,56}\.onion[^\s\"'<>]*", href, re.I)
    if match:
        return match.group(0).rstrip(".,);")
    match = re.search(r"\b[a-z2-7]{16,56}\.onion\b", href, re.I)
    if match:
        return "http://" + match.group(0).lower()
    return ""


def parse_ransomware(payload, query: str) -> list[dict]:
    if isinstance(payload, dict):
        rows = payload.get("victims") or payload.get("data") or []
        if not rows and payload.get("victim"):
            rows = [payload]
    elif isinstance(payload, list):
        rows = payload
    else:
        rows = []
    folded = fold_name(query)
    tokens = [tok for tok in folded.split() if len(tok) >= 3]
    matched = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        blob = fold_name(" ".join(str(row.get(key) or "") for key in ("victim", "domain", "group", "country", "activity")))
        if folded and folded not in blob and tokens and not all(tok in blob for tok in tokens):
            # The search endpoint already filtered; still drop obvious non-matches when we were given a dump.
            if tokens and not any(tok in blob for tok in tokens):
                continue
        claim = row.get("claim_url") or ""
        matched.append(
            {
                "victim": row.get("victim") or "",
                "group": row.get("group") or "",
                "attackdate": row.get("attackdate") or row.get("discovered") or "",
                "country": row.get("country") or "",
                "domain": row.get("domain") or "",
                "activity": row.get("activity") or "",
                "description": sanitize_text(str(row.get("description") or ""), 400),
                "monitor_url": row.get("url") or "",
                "claim_url_not_fetched": claim,
                "note": "Unverified allegation recorded by a leak-site monitor. The onion claim page was not fetched.",
            }
        )
        if len(matched) >= 20:
            break
    return matched


def parse_abuse_urlhaus(payload: dict) -> list[dict]:
    payload = payload or {}
    urls = payload.get("urls") or []
    rows = []
    for item in urls[:15]:
        if not isinstance(item, dict):
            continue
        rows.append(
            {
                "url": item.get("url") or "",
                "threat": item.get("threat") or "",
                "tags": item.get("tags") or [],
                "date_added": item.get("date_added") or "",
                "url_status": item.get("url_status") or "",
            }
        )
    return {
        "query_status": payload.get("query_status") or "",
        "rows": rows,
    }


def parse_abuse_threatfox(payload: dict) -> list[dict]:
    data = (payload or {}).get("data") or []
    if isinstance(data, dict):
        data = [data]
    rows = []
    for item in data[:15]:
        if not isinstance(item, dict):
            continue
        rows.append(
            {
                "ioc": item.get("ioc") or "",
                "threat_type": item.get("threat_type") or "",
                "malware": item.get("malware_printable") or item.get("malware") or "",
                "confidence": item.get("confidence_level"),
                "first_seen": item.get("first_seen") or "",
                "tags": item.get("tags") or [],
            }
        )
    return {"query_status": (payload or {}).get("query_status") or "", "rows": rows}


def parse_telegram(html: str, channel: str) -> list[dict]:
    soup = BeautifulSoup(html or "", "html.parser")
    rows = []
    for node in soup.select(".tgme_widget_message"):
        text_node = node.select_one(".tgme_widget_message_text")
        time_node = node.select_one("time")
        text = text_node.get_text("\n", strip=True) if text_node else ""
        if not text and not time_node:
            continue
        rows.append(
            {
                "post": node.get("data-post") or "",
                "text": sanitize_text(text, 800),
                "datetime": time_node.get("datetime") if time_node else "",
                "url": f"https://t.me/{node.get('data-post')}" if node.get("data-post") else f"https://t.me/s/{channel}",
            }
        )
        if len(rows) >= 12:
            break
    return rows


def parse_github_repos(payload: dict) -> list[dict]:
    rows = []
    for item in (payload or {}).get("items") or []:
        rows.append(
            {
                "kind": "repository",
                "name": item.get("full_name") or "",
                "description": sanitize_text(item.get("description") or "", 240),
                "url": item.get("html_url") or "",
                "stars": item.get("stargazers_count"),
                "language": item.get("language") or "",
            }
        )
        if len(rows) >= 5:
            break
    return rows


def parse_github_users(payload: dict) -> list[dict]:
    rows = []
    items = payload.get("items") if isinstance(payload, dict) and "items" in payload else None
    if items is None and isinstance(payload, dict) and payload.get("login"):
        items = [payload]
    for item in items or []:
        rows.append(
            {
                "kind": "user",
                "login": item.get("login") or "",
                "url": item.get("html_url") or "",
                "type": item.get("type") or "",
                "name": item.get("name") or "",
                "blog": item.get("blog") or "",
                "company": item.get("company") or "",
                "location": item.get("location") or "",
            }
        )
        if len(rows) >= 5:
            break
    return rows


def parse_reddit(payload: dict) -> list[dict]:
    children = (((payload or {}).get("data") or {}).get("children")) or []
    rows = []
    for child in children[:8]:
        data = child.get("data") or {}
        rows.append(
            {
                "title": sanitize_text(data.get("title") or "", 180),
                "url": "https://www.reddit.com" + data["permalink"] if data.get("permalink") else data.get("url") or "",
                "external_url": data.get("url") or "",
                "subreddit": data.get("subreddit") or "",
                "author": data.get("author") or "",
                "created_utc": data.get("created_utc"),
                "excerpt": sanitize_text(data.get("selftext") or "", 300),
            }
        )
    return rows


def parse_hn(payload: dict) -> list[dict]:
    rows = []
    for hit in (payload or {}).get("hits") or []:
        rows.append(
            {
                "title": hit.get("title") or hit.get("story_title") or "",
                "url": hit.get("url") or "",
                "author": hit.get("author") or "",
                "points": hit.get("points"),
                "created_at": hit.get("created_at") or "",
                "objectID": hit.get("objectID") or "",
                "hn_url": f"https://news.ycombinator.com/item?id={hit.get('objectID')}" if hit.get("objectID") else "",
            }
        )
        if len(rows) >= 8:
            break
    return rows


def parse_nominatim(payload) -> list[dict]:
    if isinstance(payload, dict):
        payload = [payload]
    rows = []
    for item in payload or []:
        if not isinstance(item, dict) or "lat" not in item or "lon" not in item:
            continue
        try:
            lat, lon = float(item["lat"]), float(item["lon"])
        except (TypeError, ValueError):
            continue
        if not valid_lat_lon(lat, lon):
            continue
        rows.append(
            {
                "lat": lat,
                "lon": lon,
                "display_name": item.get("display_name") or "",
                "type": item.get("type") or item.get("addresstype") or "",
                "importance": item.get("importance"),
            }
        )
        if len(rows) >= 6:
            break
    return rows


def parse_overpass(payload: dict) -> list[dict]:
    rows = []
    for element in (payload or {}).get("elements") or []:
        lat, lon = element.get("lat"), element.get("lon")
        if lat is None or lon is None:
            center = element.get("center") or {}
            lat, lon = center.get("lat"), center.get("lon")
        if lat is None or lon is None:
            continue
        tags = element.get("tags") or {}
        name = tags.get("name") or tags.get("name:en") or tags.get("name:he") or ""
        rows.append(
            {
                "id": element.get("id"),
                "osm_type": element.get("type"),
                "lat": lat,
                "lon": lon,
                "name": name,
                "tags": {k: tags[k] for k in list(tags)[:12]},
            }
        )
        if len(rows) >= 50:
            break
    return rows


def overpass_layers(query: str) -> list[dict]:
    text = (query or "").strip()
    if not text:
        raise ValueError("empty overpass query")
    if "=" not in text:
        text = text.replace("/", " ליד ")
        text = re.sub(r"\s+או\s+", " ליד ", text)
    parts = [part.strip() for part in _NEAR_SPLIT.split(text) if part.strip()]
    layers = []
    for part in parts:
        custom = {}
        for match in _CUSTOM_TAG.finditer(part):
            key, value = match.group(1), match.group(2)
            if not (safe_osm_token(key) and safe_osm_token(value)):
                raise ValueError(f"unsupported OSM tag: {key}={value}")
            custom[key] = value
        if custom:
            layers.append(custom)
            continue
        token = part.lower()
        for hebrew, preset in sorted(_OVERPASS_HEBREW.items(), key=lambda kv: len(kv[0]), reverse=True):
            if hebrew in part:
                token = preset
                break
        token = token.split()[0] if token else ""
        if token not in _OVERPASS_PRESETS:
            known = ", ".join(sorted(_OVERPASS_PRESETS))
            raise ValueError(f"unknown visual clue '{part}'. Presets: {known}. Or pass key=value tags.")
        layers.append(dict(_OVERPASS_PRESETS[token]))
    if not layers:
        raise ValueError("no OSM tags in query")
    return layers


def build_overpass(query: str, lat: float | None, lon: float | None, radius: int | None, bbox: list | None = None) -> str:
    layers = overpass_layers(query)
    if bbox and len(bbox) == 4:
        south, west, north, east = bbox
        area = f"({south},{west},{north},{east})"
    else:
        if lat is None or lon is None:
            raise ValueError("overpass needs a center or a bbox")
        if not valid_lat_lon(lat, lon):
            raise ValueError("coordinates out of range")
        radius = max(50, min(int(radius or 800), 5000))
        area = f"(around:{radius},{lat},{lon})"
    clauses = []
    for tags in layers:
        pred = "".join(f'["{key}"="{value}"]' for key, value in tags.items())
        clauses.append(f"  node{pred}{area};")
        clauses.append(f"  way{pred}{area};")
    body = "\n".join(clauses)
    return f"[out:json][timeout:25];\n(\n{body}\n);\nout center 50;"


def pair_nearby(rows: list[dict], max_meters: float = 250.0) -> list[dict]:
    from backend.app.solar import haversine_m

    by_layer: dict[str, list] = defaultdict(list)
    for row in rows:
        by_layer[row.get("layer") or ""].append(row)
    layers = [key for key in by_layer if key]
    pairs = []
    if len(layers) < 2:
        return pairs
    for i, left_name in enumerate(layers):
        for right_name in layers[i + 1 :]:
            for left in by_layer[left_name][:20]:
                for right in by_layer[right_name][:20]:
                    dist = haversine_m(left["lat"], left["lon"], right["lat"], right["lon"])
                    if dist <= max_meters:
                        pairs.append(
                            {
                                "a": left.get("name") or left_name,
                                "b": right.get("name") or right_name,
                                "layers": [left_name, right_name],
                                "distance_m": round(dist, 1),
                            }
                        )
                    if len(pairs) >= 15:
                        return pairs
    return pairs


def parse_earth_search(payload: dict) -> list[dict]:
    rows = []
    for feature in (payload or {}).get("features") or []:
        props = feature.get("properties") or {}
        assets = feature.get("assets") or {}
        preview = ""
        for key in ("thumbnail", "rendered_preview", "visual", "preview"):
            href = (assets.get(key) or {}).get("href")
            if href:
                preview = href
                break
        rows.append(
            {
                "datetime": props.get("datetime") or "",
                "collection": feature.get("collection") or "",
                "cloud_cover": props.get("eo:cloud_cover"),
                "platform": props.get("platform") or "",
                "preview_remote": preview,
            }
        )
        if len(rows) >= 5:
            break
    return rows


def gibs_descriptor(day: str) -> dict:
    return {
        "date": day,
        "layer": "MODIS_Terra_CorrectedReflectance_TrueColor",
        "template": (
            "https://gibs.earthdata.nasa.gov/wmts/epsg3857/best/"
            "MODIS_Terra_CorrectedReflectance_TrueColor/default/"
            f"{day}/GoogleMapsCompatible_Level9/{{z}}/{{y}}/{{x}}.jpg"
        ),
        "max_zoom": 9,
        "attribution": "NASA GIBS / MODIS Terra",
    }


def parse_google_news_rss(xml_text: str) -> list[dict]:
    import xml.etree.ElementTree as ET

    rows = []
    try:
        root = ET.fromstring(xml_text or "")
    except ET.ParseError:
        return []
    for item in root.iter("item"):
        title = (item.findtext("title") or "").strip()
        link = (item.findtext("link") or "").strip()
        snippet = (item.findtext("description") or "").strip()
        if snippet:
            snippet = BeautifulSoup(snippet, "html.parser").get_text(" ", strip=True)
        published = (item.findtext("pubDate") or "").strip()
        if not link.startswith("http"):
            continue
        rows.append(
            {
                "title": sanitize_text(title, 180) or link,
                "url": link,
                "snippet": sanitize_text(snippet, 400),
                "published": published,
                "engine": "google_news",
            }
        )
        if len(rows) >= 8:
            break
    return rows


def parse_gdelt_articles(payload: dict) -> list[dict]:
    rows = []
    for item in (payload or {}).get("articles") or []:
        if not isinstance(item, dict):
            continue
        url = item.get("url") or ""
        if not str(url).startswith("http"):
            continue
        rows.append(
            {
                "title": sanitize_text(item.get("title") or url, 180),
                "url": url,
                "snippet": sanitize_text(item.get("seendate") or item.get("domain") or "", 240),
                "domain": item.get("domain") or "",
                "published": item.get("seendate") or "",
                "engine": "gdelt",
            }
        )
        if len(rows) >= 8:
            break
    return rows


def parse_photon(payload: dict) -> list[dict]:
    rows = []
    for feature in (payload or {}).get("features") or []:
        if not isinstance(feature, dict):
            continue
        coords = (feature.get("geometry") or {}).get("coordinates") or []
        if not isinstance(coords, (list, tuple)) or len(coords) < 2:
            continue
        try:
            lon, lat = float(coords[0]), float(coords[1])
        except (TypeError, ValueError):
            continue
        if not valid_lat_lon(lat, lon):
            continue
        props = feature.get("properties") or {}
        parts = [props.get("name"), props.get("street"), props.get("city"), props.get("state"), props.get("country")]
        display = ", ".join(str(part) for part in parts if part)
        rows.append(
            {
                "lat": lat,
                "lon": lon,
                "display_name": display or props.get("name") or f"{lat:.5f}, {lon:.5f}",
                "type": props.get("osm_value") or props.get("type") or "",
            }
        )
        if len(rows) >= 6:
            break
    return rows


def parse_reddit_rss(xml_text: str) -> list[dict]:
    import xml.etree.ElementTree as ET

    rows = []
    try:
        root = ET.fromstring(xml_text or "")
    except ET.ParseError:
        return []
    for item in root.iter("item"):
        title = (item.findtext("title") or "").strip()
        link = (item.findtext("link") or "").strip()
        author = (item.findtext("author") or item.findtext("{http://purl.org/dc/elements/1.1/}creator") or "").strip()
        snippet = (item.findtext("description") or "").strip()
        if snippet:
            snippet = BeautifulSoup(snippet, "html.parser").get_text(" ", strip=True)
        if not title and not link:
            continue
        rows.append(
            {
                "title": sanitize_text(title, 180) or link,
                "url": link,
                "author": author.replace("/u/", "").strip(),
                "excerpt": sanitize_text(snippet, 300),
                "engine": "reddit_rss",
            }
        )
        if len(rows) >= 8:
            break
    return rows


def parse_eu_sanctions(text: str) -> list[dict]:
    sample = (text or "")[:2000]
    delimiter = ";" if sample.count(";") > sample.count(",") else ","
    reader = csv.DictReader(io.StringIO(text or ""), delimiter=delimiter)
    rows = []
    seen = set()
    for raw in reader:
        if not raw:
            continue
        lowered = {(key or "").strip(): (value or "").strip() for key, value in raw.items()}
        name = (
            lowered.get("NameAlias_WholeName")
            or lowered.get("whole_name")
            or lowered.get("name")
            or lowered.get("Naal_wholename")
            or ""
        ).strip()
        if not name:
            continue
        key = name.casefold()
        if key in seen:
            continue
        seen.add(key)
        rows.append(
            {
                "name": name,
                "subject_type": lowered.get("Entity_SubjectType") or lowered.get("subject_type") or "",
                "programme": lowered.get("Entity_Regulation_Programme") or lowered.get("programme") or "EU-FSF",
            }
        )
    return rows


def looks_binary(content: bytes) -> bool:
    if not content:
        return False
    signatures = (b"\x89PNG", b"\xff\xd8\xff", b"GIF8", b"%PDF", b"PK\x03\x04", b"\x7fELF", b"MZ", b"RIFF")
    return any(content.startswith(sig) for sig in signatures)
