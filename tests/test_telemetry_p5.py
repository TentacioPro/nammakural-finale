"""Pass 5 fail-first telemetry, pricing, and F-3/F-4 data tests."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest

from core.metrics import VALID_EVENTS, compute_cost_inr, load_pricing
from primitives import revgeo
from tests.test_pass2_guards import _make_agent


@pytest.mark.asyncio
async def test_p5_e3_tool_call_logs_played_and_refused_results(tmp_path: Path) -> None:
    agent, _sess, _v, _s, _c, _d = _make_agent(tmp_path, stage="collecting", consent=True)
    # 1. Refused read_back (missing place) logs result=refused:...
    res_ref = await agent.read_back()
    assert res_ref.reply_required is True
    # 2. Played read_back logs result=played
    agent.state.issue_spoken = "தெருவிளக்கு எரியல"
    agent.state.landmark_spoken = "டவர் பார்க்"
    agent.state.rev = 1
    res_ok = await agent.read_back()
    assert res_ok.reply_required is False
    # 3. Refused end_call in confirming logs result=refused:...
    res_ec = await agent.end_call(reason="incomplete")
    assert res_ec.reply_required is False

    rows = [json.loads(l) for l in (tmp_path / "metrics.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()]
    tcs = [r for r in rows if r.get("type") == "event" and r.get("name") == "tool_call"]
    assert len(tcs) >= 3
    assert any(r["name"] == "tool_call" and r.get("tool", r.get("name")) and str(r.get("result", "")).startswith("refused:") for r in tcs)
    assert any(r.get("result") == "played" for r in tcs)
    assert all("result" in r for r in tcs)


@pytest.mark.asyncio
async def test_p5_e4_geocode_metrics_event_has_result_and_place_no_coords(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert "geocode" in VALID_EVENTS

    class _Resp:
        status_code = 200

        def __init__(self, payload: dict[str, Any]) -> None:
            self._p = payload

        def json(self) -> dict[str, Any]:
            return self._p

    class _Cli:
        async def get(self, _url: str, *, params: dict[str, Any], timeout: float) -> _Resp:
            name = "தேனாம்பேட்டை" if params["language"] == "ta" else "Teynampet"
            return _Resp({"status": "OK", "results": [{"address_components": [{"long_name": name, "types": ["sublocality_level_1"]}]}]})

    monkeypatch.setenv("GOOGLE_MAPS_API_KEY", "fake-key-for-unit-test")
    revgeo.set_client(_Cli())
    try:
        agent, *_ = _make_agent(tmp_path, stage="collecting", consent=True)
        res = await agent.handle_control_rpc({"action": "gps", "lat": 13.04012, "lon": 80.25034, "lat3": 13.040, "lon3": 80.250, "acc_m": 15, "source": "gps"})
        assert res["ok"] is True
        await asyncio.sleep(0.05)
    finally:
        revgeo.set_client(None)

    raw = (tmp_path / "metrics.jsonl").read_text(encoding="utf-8")
    rows = [json.loads(l) for l in raw.splitlines() if l.strip()]
    geos = [r for r in rows if r.get("type") == "event" and r.get("name") == "geocode"]
    assert len(geos) == 1
    assert geos[0]["result"] == "ok"
    assert geos[0]["place"] == "தேனாம்பேட்டை"
    for bad in ("13.04012", "80.25034", "lat", "lon", "13.04"):
        assert bad not in json.dumps(geos[0], ensure_ascii=False)


def test_p5_e5_pricing_has_nonzero_llm_rates_and_computes_cost() -> None:
    doc = load_pricing()
    rates = doc["rates"]
    assert rates, "pricing rates missing"
    assert all(float(v) > 0.0 for v in rates.values()), f"zero rate found: {rates}"
    assert float(rates["llm_input_per_1m_tokens"]) == pytest.approx(10.0)
    assert float(rates["llm_output_per_1m_tokens"]) == pytest.approx(25.0)
    # 10,000 prompt tokens (₹0.10) + 200 completion tokens (₹0.005) = ₹0.105
    assert compute_cost_inr(0, 0.0, 10_000, 200, doc) == pytest.approx(0.105, rel=1e-4)


def test_p5_f2_capabilities_block_in_talker_prompt() -> None:
    prompt = Path("data/talker_prompt.md").read_text(encoding="utf-8")
    low = prompt.lower()
    assert "capabilities" in low
    assert "one civic complaint per call" in low or "one problem per call" in low
    assert "location button" in low
    assert "never file" in low


def test_p5_f3_pin_null_latency_skip_and_stamp_version(tmp_path: Path) -> None:
    from types import SimpleNamespace
    from fastapi.testclient import TestClient
    import api
    from core.metrics import MetricsLogger, validate_metrics_rows
    from core.state import DraftState
    from primitives.privacy_firewall import PrivacyFirewall
    from scripts.stamp_version import stamp_version

    # 1. After a pin event, pin-triggered LLM reply (without user e2e/transcription_delay) validates cleanly
    st = DraftState(call_id="pin-lat-1", consent=True, stage="collecting", draft_id="DRAFT-PIN1", rev=1)
    ml = MetricsLogger(tmp_path / "metrics.jsonl", PrivacyFirewall(), st)
    ml.event("pin", source="gps", acc_bucket="<=20", snapped=True)
    ml.on_conversation_item_added(
        SimpleNamespace(
            item=SimpleNamespace(
                id="a-pin", type="message", role="assistant", text_content="இடம் குறிச்சிட்டேன்.", interrupted=False,
                metrics={"llm_node_ttft": 0.2, "llm_node_ttfs": 0.3, "tts_node_ttfb": 0.14, "playback_latency": 0.01},
            )
        )
    )
    rows = [json.loads(l) for l in (tmp_path / "metrics.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()]
    assert validate_metrics_rows(rows) == []
    asst = [r for r in rows if r["type"] == "assistant_message"]
    assert len(asst) == 1 and asst[0]["reply_kind"] == "llm_after_tool"

    # 2. stamp_version.py writes build_version.json and /healthz exposes build
    out = stamp_version(tmp_path / "build_version.json")
    assert out["sha"] and len(out["sha"]) >= 7
    assert (tmp_path / "build_version.json").is_file()
    hz = TestClient(api.app).get("/healthz").json()
    assert hz["status"] == "ok" and "build" in hz and "sha" in hz["build"]


def test_p5_f4_service_time_limits_hub_checked_sources_only() -> None:
    import yaml

    p = Path("data/service_time_limits.yaml")
    assert p.is_file()
    doc = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    sources = doc.get("sources") or {}
    assert set(sources.keys()) == {"tnerc", "cmwssb", "cm_helpline"}
    assert sources["cm_helpline"]["disposal_days"] == 30
    assert sources["tnerc"]["compensation_cap_inr"] == 2000
    assert sources["cmwssb"]["sewer_mains_block_days"] == 4
    for s in sources.values():
        assert s.get("verified_by_hub") is True and s.get("citation")
