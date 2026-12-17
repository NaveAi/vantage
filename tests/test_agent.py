import asyncio
from pathlib import Path

from backend.app.agent import execute_run
from backend.app.db import DB
from backend.app.llm import Decision
from tests.conftest import FakeHTTP


class ScriptLLM:
    def __init__(self, decisions):
        self.decisions = list(decisions)
        self.calls = 0

    def configured(self):
        return True

    async def decide(self, messages, schemas):
        self.calls += 1
        if not self.decisions:
            return Decision(kind="stop", reasoning="done")
        return self.decisions.pop(0)


class BoomLLM:
    def configured(self):
        return True

    async def decide(self, messages, schemas):
        raise RuntimeError("provider down")


def _state(data_dir: Path, http, llm=None, resolver=None):
    db = DB(data_dir / "vantage.db")
    case = db.ensure_case()

    class State:
        pass

    state = State()
    state.db = db
    state.data_dir = data_dir
    state.http = http
    state.resolver = resolver or (lambda name: {"A": ["93.184.216.34"], "AAAA": [], "MX": [], "TXT": [], "NS": []})
    state.llm = llm
    return state, case


def _tool_names(run):
    return [event["tool"] for event in run["events"] if event["kind"] == "tool_call"]


def test_domain_leads_share_tool_order(data_dir):
    http = FakeHTTP(default=__import__("backend.app.types", fromlist=["HttpResponse"]).HttpResponse(status=404, url="", text="no"))
    state, case = _state(data_dir, http)
    first = state.db.create_run(case["id"], "example.com", 3, ["surface", "deep", "infra", "dark", "social"])
    second = state.db.create_run(case["id"], "iana.org", 3, ["surface", "deep", "infra", "dark", "social"])
    asyncio.run(execute_run(state, first["id"]))
    asyncio.run(execute_run(state, second["id"]))
    assert _tool_names(state.db.get_run(first["id"])) == _tool_names(state.db.get_run(second["id"]))
    assert _tool_names(state.db.get_run(first["id"]))[0] == "dns_lookup"


def test_hebrew_query_and_ip_order(data_dir):
    http = FakeHTTP(default=__import__("backend.app.types", fromlist=["HttpResponse"]).HttpResponse(status=404, url="", text="no"))
    state, case = _state(data_dir, http)
    query = state.db.create_run(case["id"], "הספרייה הלאומית", 1, ["surface", "deep", "infra", "dark", "social"])
    ip = state.db.create_run(case["id"], "1.1.1.1", 1, ["surface", "deep", "infra", "dark", "social"])
    asyncio.run(execute_run(state, query["id"]))
    asyncio.run(execute_run(state, ip["id"]))
    assert _tool_names(state.db.get_run(query["id"])) == ["web_search"]
    assert _tool_names(state.db.get_run(ip["id"])) == ["shodan_internetdb"]


def test_llm_script_then_stop_and_exception_fallback(data_dir):
    http = FakeHTTP(default=__import__("backend.app.types", fromlist=["HttpResponse"]).HttpResponse(status=404, url="", text="no"))
    llm = ScriptLLM(
        [
            Decision(kind="tool", tool="dns_lookup", args={"name": "example.com"}, reasoning="check dns"),
            Decision(kind="stop", reasoning="enough"),
        ]
    )
    state, case = _state(data_dir, http, llm=llm)
    run = state.db.create_run(case["id"], "example.com", 4, ["infra"])
    asyncio.run(execute_run(state, run["id"]))
    finished = state.db.get_run(run["id"])
    assert finished["status"] == "completed"
    assert _tool_names(finished) == ["dns_lookup"]

    boom_dir = data_dir / "boom"
    boom_dir.mkdir()
    (boom_dir / "media").mkdir()
    (boom_dir / "cache").mkdir()
    state2, case2 = _state(boom_dir, http, llm=BoomLLM())
    run2 = state2.db.create_run(case2["id"], "example.com", 1, ["infra"])
    asyncio.run(execute_run(state2, run2["id"]))
    finished2 = state2.db.get_run(run2["id"])
    assert finished2["status"] == "completed"
    assert _tool_names(finished2) == ["dns_lookup"]
    assert any("planner" in (event["reasoning"] or "").lower() or "מתכנן" in (event["reasoning"] or "") for event in finished2["events"])


def test_ransomware_claim_onion_is_not_fetched(data_dir):
    from tests.conftest import json_resp

    claim = "http://abcdefghijklmnop.onion/claim"
    http = FakeHTTP(
        {
            "ransomware.live": json_resp(
                "https://api.ransomware.live/v2/searchvictims/example.org",
                [{"victim": "Example", "group": "demo", "domain": "example.org", "claim_url": claim}],
            )
        },
        default=__import__("backend.app.types", fromlist=["HttpResponse"]).HttpResponse(status=404, url="", text="no"),
    )
    llm = ScriptLLM(
        [
            Decision(kind="tool", tool="ransomware_intel", args={"query": "example.org"}, reasoning="check leaks"),
            Decision(kind="tool", tool="onion_fetch", args={"url": claim}, reasoning="open claim"),
            Decision(kind="stop", reasoning="stop"),
        ]
    )
    state, case = _state(data_dir, http, llm=llm)
    state.db.update_settings({"tor_socks_proxy": "socks5h://127.0.0.1:9050"})
    run = state.db.create_run(case["id"], "example.org", 4, ["dark"])
    asyncio.run(execute_run(state, run["id"]))
    finished = state.db.get_run(run["id"])
    assert any(event["kind"] == "blocked" for event in finished["events"])
    assert "onion_fetch" not in _tool_names(finished)
    assert not any(".onion" in call["url"] for call in http.calls)
