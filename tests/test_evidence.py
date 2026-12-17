import pytest

from backend.app.db import DB
from backend.app.evidence import find_contradictions, refresh_contradictions
from backend.app.ingest import store_manual_text, store_tool_result
from backend.app.types import ok_result


def _indication(db, case_id, title, text, attributes=None, entities=None):
    result = ok_result(
        "field",
        title,
        title,
        text=text,
        source_url=f"https://example.test/{title}",
        attributes=attributes or {},
        entities=entities or [],
    )
    stored = store_tool_result(db, case_id, result, run_id=None, origin="manual", data_dir=db.path.parent)
    return stored["indication"]


def test_manual_status_guard(data_dir):
    db = DB(data_dir / "vantage.db")
    case = db.ensure_case()
    note = store_manual_text(db, case["id"], "note", "example.com is registered")
    with pytest.raises(PermissionError):
        db.create_evidence(case["id"], "claim", "manual", 0.5, "", [note["indication"]["id"]], {}, actor="machine")
    created = db.create_evidence(case["id"], "claim", "hypothesis", 0.4, "", [note["indication"]["id"]], {}, actor="human")
    with pytest.raises(PermissionError):
        db.update_evidence(created["id"], "analyst", status="manual")
    updated = db.update_evidence(created["id"], "human", status="manual")
    assert updated["status"] == "manual"


def test_status_country_and_geo_conflicts(data_dir):
    db = DB(data_dir / "vantage.db")
    case = db.ensure_case()
    left = _indication(
        db,
        case["id"],
        "left",
        "example.com country US",
        attributes={"country": "US", "registrar": "Alpha"},
        entities=[{"type": "domain", "value": "example.com"}, {"type": "coordinate", "value": "31.77000,35.21000"}],
    )
    right = _indication(
        db,
        case["id"],
        "right",
        "example.com country DE",
        attributes={"country": "DE", "registrar": "Beta"},
        entities=[{"type": "domain", "value": "example.com"}, {"type": "coordinate", "value": "52.52000,13.40000"}],
    )
    # Link parent place so geo conflict can see coordinates on the same parent.
    place_left = _indication(
        db,
        case["id"],
        "place-a",
        "site a",
        entities=[{"type": "place", "value": "Shared Site"}, {"type": "coordinate", "value": "31.77000,35.21000"}],
    )
    place_right = _indication(
        db,
        case["id"],
        "place-b",
        "site b",
        entities=[{"type": "place", "value": "Shared Site"}, {"type": "coordinate", "value": "48.85000,2.35000"}],
    )
    db.create_evidence(case["id"], "maybe", "hypothesis", 0.2, "", [left["id"]], {}, actor="human")
    db.create_evidence(case["id"], "no", "contradicted", 0.2, "", [right["id"]], {}, actor="human")
    kinds = {item["kind"] for item in find_contradictions(db, case["id"], "en")}
    assert "status_conflict" not in kinds
    assert "attribute_conflict" in kinds
    assert "geo_conflict" in kinds

    db.create_evidence(case["id"], "yes", "supported", 0.7, "", [left["id"]], {}, actor="human")
    kinds = {item["kind"] for item in refresh_contradictions(db, case["id"], "en")}
    assert "status_conflict" in kinds

    db.create_evidence(case["id"], "checked", "manual", 0.9, "", [left["id"]], {}, actor="human")
    assert any(item["kind"] == "status_conflict" for item in find_contradictions(db, case["id"], "en"))
    assert place_left and place_right
