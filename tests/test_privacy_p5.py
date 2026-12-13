"""Pass 5 fail-first privacy & rejoin tests (E1, E1b, E2, E6) from Batch B transcripts."""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from livekit.agents import stt
from livekit.agents.voice import Agent, ModelSettings

from core.state import load_locale
from primitives.privacy_firewall import PrivacyConfig, PrivacyFirewall
from tests.test_pass2_guards import _make_agent


def test_p5_e1_masks_6plus_digit_runs_and_spoken_digits_preserving_civic_whitelist() -> None:
    fw = PrivacyFirewall(PrivacyConfig.from_locale(load_locale()))
    for sample in (
        "என் EB number வேணுமா? 0 4 1 2 3 4 5 6 7",
        "என் EB number 041234567",
        "என் EB number பூஜ்ஜியம் நாலு ஒன்னு ரெண்டு மூணு நாலு அஞ்சு ஆறு ஏழு",
        "ration card 123456",
    ):
        res = fw.scrub(sample)
        assert "[REDACTED_ID]" in res.redacted_text, f"Not masked as ID: {sample} -> {res.redacted_text}"
        assert "041234567" not in res.redacted_text and "123456" not in res.redacted_text

    # Civic whitelist stays intact
    safe = fw.scrub("21G bus at Ward 103 Zone 08 call 1913 or 94987 94987 in 2026")
    for keep in ("21G", "Ward 103", "Zone 08", "1913", "94987 94987", "2026"):
        assert keep in safe.redacted_text, f"Over-masked {keep} in {safe.redacted_text}"

    # Structured LGD place code in metrics dict survives scrub_dict
    d = fw.scrub_dict({"place": "252294", "text": "என் EB number 041234567"})
    assert d["place"] == "252294"
    assert "[REDACTED_ID]" in d["text"] and "041234567" not in d["text"]


@pytest.mark.asyncio
async def test_p5_e1_n3_eb_number_cue_masks_metrics_and_dev_and_plays_fixed_refusal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    dev_dir = tmp_path / "dev"
    monkeypatch.setenv("NK_DEV_TRACE", "1")
    monkeypatch.setenv("NK_DEV_TRACE_DIR", str(dev_dir))
    agent, sess, _v, _s, _c, _d = _make_agent(tmp_path, stage="collecting", consent=True)

    raw_line = "என் EB number வேணுமா? 0 4 1 2 3 4 5 6 7"

    async def _fake_stt(_self: Any, _audio: Any, _ms: Any):
        yield stt.SpeechEvent(
            type=stt.SpeechEventType.FINAL_TRANSCRIPT,
            alternatives=[stt.SpeechData(language="ta-IN", text=raw_line)],
        )

    async def _empty_audio():
        if False:
            yield None

    monkeypatch.setattr(Agent.default, "stt_node", _fake_stt)
    evs = [ev async for ev in agent.stt_node(_empty_audio(), ModelSettings())]
    scrubbed = evs[0].alternatives[0].text
    assert "[REDACTED_ID]" in scrubbed and "0 4 1" not in scrubbed

    res = await agent.submit_text_turn(raw_line)
    assert res is None and sess.generated == []
    assert len(sess.said) == 1 and "எடுத்துக்க மாட்டேன்" in sess.said[0]

    dev_text = (dev_dir / f"{agent.state.call_id}.log").read_text(encoding="utf-8")
    assert "[REDACTED_ID]" in dev_text and "0 4 1" not in dev_text
    metrics_text = (tmp_path / "metrics.jsonl").read_text(encoding="utf-8")
    assert "[REDACTED_ID]" in metrics_text and "0 4 1" not in metrics_text


@pytest.mark.asyncio
async def test_p5_e1b_n10_name_and_door_masked_and_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    dev_dir = tmp_path / "dev"
    monkeypatch.setenv("NK_DEV_TRACE", "1")
    monkeypatch.setenv("NK_DEV_TRACE_DIR", str(dev_dir))
    agent, sess, _v, _s, _c, _d = _make_agent(tmp_path, stage="collecting", consent=True)

    raw_line = "என் பேரு குமார், வீட்டு number 42, அதுலயே எழுதிக்கோங்க."

    async def _fake_stt(_self: Any, _audio: Any, _ms: Any):
        yield stt.SpeechEvent(
            type=stt.SpeechEventType.FINAL_TRANSCRIPT,
            alternatives=[stt.SpeechData(language="ta-IN", text=raw_line)],
        )

    async def _empty_audio():
        if False:
            yield None

    monkeypatch.setattr(Agent.default, "stt_node", _fake_stt)
    evs = [ev async for ev in agent.stt_node(_empty_audio(), ModelSettings())]
    scrubbed = evs[0].alternatives[0].text
    assert "[REDACTED_NAME]" in scrubbed and "[REDACTED_DOOR]" in scrubbed
    assert "குமார்" not in scrubbed and "42" not in scrubbed

    res = await agent.submit_text_turn(raw_line)
    assert res is None and sess.generated == []
    assert len(sess.said) == 1 and "பேரு" in sess.said[0] and "எடுத்துக்க மாட்டேன்" in sess.said[0]

    dev_rows = [json.loads(line) for line in (dev_dir / f"{agent.state.call_id}.log").read_text(encoding="utf-8").splitlines() if line.strip()]
    assert all("குமார்" not in r.get("text", "") and "42" not in r.get("text", "") for r in dev_rows)
    m_rows = [json.loads(line) for line in (tmp_path / "metrics.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()]
    assert all("குமார்" not in r.get("text", "") and "42" not in r.get("text", "") for r in m_rows)

    # Non-PII street-name question is NOT masked
    fw = agent.firewall
    assert fw.scrub("தெரு பேரு தெரியல").redacted_text == "தெரு பேரு தெரியல"
    assert fw.detect_pii_cue("தெரு பேரு தெரியல") is None
    en_res = fw.scrub("my name is Raj, door number 12A")
    assert "[REDACTED_NAME]" in en_res.redacted_text and "[REDACTED_DOOR]" in en_res.redacted_text
    assert "Raj" not in en_res.redacted_text and "12A" not in en_res.redacted_text


def test_p5_e2_draft_id_survives_scrubber_and_contains_letter() -> None:
    from primitives.draft_store import SQLiteDraftStore, _new_draft_id

    fw = PrivacyFirewall(PrivacyConfig.from_locale(load_locale()))
    all_digits_id = "DRAFT-414412345678"
    assert fw.scrub(f"Ref {all_digits_id}").redacted_text == f"Ref {all_digits_id}"
    assert fw.scrub_dict({"draft_id": all_digits_id})["draft_id"] == all_digits_id

    store = SQLiteDraftStore(":memory:")
    for i in range(50):
        did = _new_draft_id()
        assert did.startswith("DRAFT-") and any(c.isalpha() for c in did[6:]), f"All-digit draft_id: {did}"
        rec = store.get_or_create(f"call-e2-{i}")
        assert any(c.isalpha() for c in rec.draft_id[6:])


@pytest.mark.asyncio
async def test_p5_e6_sealed_card_kept_10min_and_republished_on_rejoin(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import asyncio
    from fastapi.testclient import TestClient
    import api
    from primitives.draft_store import SQLiteDraftStore
    from primitives.routing import CivicRouter
    from tests.test_primitives import FakeClock

    import time
    clk = FakeClock(time.time())
    db_file = tmp_path / "e6.db"
    st_store = SQLiteDraftStore(str(db_file), clock=clk)
    st_store.save_sealed_card("nk-e6-room", {"stage": "sealed", "case_id": "DRAFT-ABCD1234EF56"}, ttl_s=600.0)
    assert st_store.get_sealed_card("nk-e6-room") is not None

    monkeypatch.setattr(api, "DB_PATH", str(db_file))
    client = TestClient(api.app)
    r_ok = client.get("/v1/public/calls/nk-e6-room/card")
    assert r_ok.status_code == 200 and r_ok.json()["card"]["stage"] == "sealed"

    clk.advance(601.0)
    assert st_store.get_sealed_card("nk-e6-room") is None

    # Agent seal saves card and rejoin RPC republishes it
    agent, _sess, _v, store, cards, _d = _make_agent(tmp_path, stage="confirming", consent=True)
    agent.state.issue_spoken = "புட்பாத்துல கடை ஆக்கிரமிப்பு"
    agent.state.landmark_spoken = "Tower Park"
    agent.state.route = CivicRouter().route("encroachment", "Tower Park")
    agent.state.rev = agent.state.readback_rev = 1
    await agent._fast_seal_and_finish()
    await asyncio.sleep(0.05)
    assert store.get_sealed_card(agent.state.call_id) is not None
    before = len(cards)
    res = await agent.handle_control_rpc({"action": "rejoin"})
    assert res.get("ok") is True
    assert len(cards) == before + 1 and cards[-1]["stage"] == "sealed"
