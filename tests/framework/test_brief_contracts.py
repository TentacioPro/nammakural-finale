"""Phase 1B brief-rule contract tests (26-DRIFT-GUARDRAILS.md §5 1B, §9).

Black-box contracts exercised offline (no Sarvam credits):
  1. test_code_speaks_only_allowed_lines (guards F8 — no scripted flow)
  2. test_nothing_persisted_before_consent (brief rule 5 — privacy before consent)
  3. test_call_always_ends (guards F9 — every path disconnects with 1 valid summary)
"""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import numpy as np
import pytest
from livekit import rtc
from livekit.agents import llm, stt
from livekit.agents.voice import Agent, ModelSettings

from core.metrics import CallRecorder, MetricsLogger, validate_metrics_rows
from core.state import DATA_DIR, CivicRouter, DraftState, load_locale
from core.talker import NammaKuralAgent
from primitives.dedup_store import DedupStore
from primitives.draft_store import DraftLifecycle, SQLiteDraftStore
from primitives.emergency import EmergencyAudio
from primitives.filing_guard import FilingGuard
from primitives.privacy_firewall import PrivacyConfig, PrivacyFirewall
from primitives.safety_guard import SafetyConfig, SafetyGuard
from tests.test_pass2_guards import _FakeSession, _RecordingVerifier, _make_agent


def _is_allowed_spoken_line(text: str, locale: dict[str, Any], readback_texts: set[str]) -> bool:
    fixed = locale.get("fixed_lines") or {}
    if text in set(fixed.values()):
        return True
    if text in readback_texts:
        return True
    p0_lines = {str(r.get("spoken_response", "")) for r in locale.get("emergency_rules", []) if r.get("priority") == "P0"}
    if text in p0_lines:
        return True
    return False


# ---------------------------------------------------------------------------
# 1B-1: code_speaks_only_allowed_lines (guards F8: LLM unused / scripted flow)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_code_speaks_only_allowed_lines(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    locale = load_locale()
    all_said: list[str] = []
    readback_texts: set[str] = set()

    # Path A: consent re-ask after 2 unclear turns
    a_reask, s_reask, *_ = _make_agent(tmp_path / "reask", stage="consent", consent=False)
    await a_reask.submit_text_turn("எங்க தெருவுல விளக்கு எரியல")
    await a_reask.submit_text_turn("நாலு நாளா இருட்டா இருக்கு")
    assert len(s_reask.said) == 1
    all_said.extend(s_reask.said)

    # Path B: screen consent tap -> fixed after_consent
    a_tap, s_tap, *_ = _make_agent(tmp_path / "tap", stage="consent", consent=False)
    await a_tap.handle_control_rpc({"action": "consent"})
    assert len(s_tap.said) == 1
    all_said.extend(s_tap.said)

    # Path C: normal collecting turns -> LLM only (session.generate_reply), NEVER session.say
    a_col, s_col, *_ = _make_agent(tmp_path / "col", stage="collecting", consent=True)
    await a_col.submit_text_turn("தெருவிளக்கு எரியல")
    await a_col.submit_text_turn("அண்ணா நகர் டவர் பார்க்")
    assert s_col.said == [], f"Code spoke directly during collecting: {s_col.said}"
    assert len(s_col.generated) == 2

    # Path D: read_back tool
    a_rb, s_rb, *_ = _make_agent(tmp_path / "rb", stage="collecting", consent=True)
    a_rb.state.issue_spoken = "தெருவிளக்கு எரியல"
    a_rb.state.landmark_spoken = "டவர் பார்க்"
    a_rb.state.rev = 1
    readback_texts.add(a_rb.state.build_readback_text(locale))
    await a_rb.read_back()
    assert len(s_rb.said) == 1
    all_said.extend(s_rb.said)

    # Path E: P0 live hazard
    a_p0, s_p0, *_ = _make_agent(tmp_path / "p0", stage="collecting", consent=True)
    await a_p0.submit_text_turn("தீ பிடிச்சிருக்கு உடனே உதவி")
    assert len(s_p0.said) == 1 and s_p0.generated == []
    all_said.extend(s_p0.said)

    # Path F: silence nudge
    a_nudge, s_nudge, *_ = _make_agent(tmp_path / "nudge", stage="collecting", consent=True)
    await a_nudge._handle_user_away()
    assert len(s_nudge.said) == 1
    all_said.extend(s_nudge.said)

    # Path G: LLM error fallback (llm_filler + llm_apology)
    a_err, s_err, *_ = _make_agent(tmp_path / "err", stage="collecting", consent=True)

    async def _boom_llm(_self: Any, _ctx: Any, _tools: Any, _ms: Any):
        raise RuntimeError("synthetic llm error")
        yield ""  # pragma: no cover

    monkeypatch.setattr(Agent.default, "llm_node", _boom_llm)
    _ = [c async for c in a_err.llm_node(llm.ChatContext(), [], ModelSettings())]
    assert len(s_err.said) == 2
    all_said.extend(s_err.said)

    # Path H: seal receipt + goodbye_sealed
    a_seal, s_seal, *_ = _make_agent(tmp_path / "seal", stage="confirming", consent=True)
    a_seal.state.rev = a_seal.state.readback_rev = 1
    a_seal.state.draft_id = "DRAFT-123456"
    await a_seal.submit_text_turn("ஆமா")
    await a_seal.submit_text_turn("சரி")
    await asyncio.sleep(0.05)
    assert len(s_seal.said) == 2
    all_said.extend(s_seal.said)

    # Path I: declined and incomplete goodbyes
    a_dec, s_dec, *_ = _make_agent(tmp_path / "dec", stage="consent", consent=False)
    await a_dec.submit_text_turn("வேண்டாம்")
    await asyncio.sleep(0.05)
    assert len(s_dec.said) == 1
    all_said.extend(s_dec.said)

    a_inc, s_inc, *_ = _make_agent(tmp_path / "inc", stage="collecting", consent=True)
    await a_inc.end_call("incomplete")
    assert len(s_inc.said) == 1
    all_said.extend(s_inc.said)

    disallowed = [line for line in all_said if not _is_allowed_spoken_line(line, locale, readback_texts)]
    assert not disallowed, f"Code spoke disallowed line(s) outside allowed fixed/readback/P0 set: {disallowed}"


# ---------------------------------------------------------------------------
# 1B-2: nothing_persisted_before_consent (brief rule 5)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("end_mode", ["voice_decline", "backstop_timer", "pre_consent_shutdown"])
async def test_nothing_persisted_before_consent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, end_mode: str
) -> None:
    locale = load_locale()
    router = CivicRouter()
    fw = PrivacyFirewall(PrivacyConfig.from_locale(locale))
    safety = SafetyGuard(SafetyConfig.from_locale(locale))
    fg = FilingGuard.from_data(DATA_DIR / "filing_claims.yaml")
    ea = EmergencyAudio.from_manifest(DATA_DIR / "emergency_clips" / "manifest.json", strict=False)

    db_path = tmp_path / "drafts.db"
    rec_dir = tmp_path / "recordings"
    dev_dir = tmp_path / "dev_trace"
    metrics_path = tmp_path / "metrics.jsonl"
    monkeypatch.setenv("NK_DEV_TRACE", "1")
    monkeypatch.setenv("NK_DEV_TRACE_DIR", str(dev_dir))

    store = SQLiteDraftStore(str(db_path))
    dedup = DedupStore(str(db_path))
    lifecycle = DraftLifecycle(store)
    state = DraftState(call_id=f"priv-{end_mode}", consent=False, stage="consent")
    recorder = CallRecorder(rec_dir, state.call_id, enabled=True)
    metrics = MetricsLogger(metrics_path, fw, state, recorder=recorder)

    async def _noop_card(_c: dict[str, Any]) -> None:
        return None

    async def _noop_disc() -> None:
        return None

    verifier = _RecordingVerifier(state=state, router=router, store=store, dedup=dedup, publish_card=_noop_card, api_key="")
    rt = {"consent": {"backstop_s": 0.04, "max_no_words": 3}, "silence": {"max_call_duration_s": 10.0, "close_playout_timeout_s": 0.2}}
    agent = NammaKuralAgent(
        state=state, locale=locale, firewall=fw, safety=safety, filing_guard=fg,
        verifier=verifier, lifecycle=lifecycle, dedup=dedup, metrics=metrics,
        audio_cache={}, emergency_audio=ea, publish_card=_noop_card, disconnect_room=_noop_disc,
        runtime=rt, recorder=recorder,
    )
    fake_session = _FakeSession()
    agent._activity = SimpleNamespace(session=fake_session)  # type: ignore[assignment]

    secret_phone = "9840123456"
    secret_complaint = f"அண்ணா நகர் {secret_phone} தெருவிளக்கு எரியல"
    frame = rtc.AudioFrame((np.ones(320, dtype=np.int16) * 500).tobytes(), sample_rate=16000, num_channels=1, samples_per_channel=320)

    async def _one_frame():
        yield frame

    async def _fake_stt(_self: Any, audio_iter: Any, _ms: Any):
        async for _ in audio_iter:
            pass
        yield stt.SpeechEvent(
            type=stt.SpeechEventType.FINAL_TRANSCRIPT,
            alternatives=[stt.SpeechData(language="ta-IN", text=secret_complaint)],
        )

    monkeypatch.setattr(Agent.default, "stt_node", _fake_stt)
    stt_events = [ev async for ev in agent.stt_node(_one_frame(), ModelSettings())]
    recorder.write_agent(frame)
    await agent.submit_text_turn(stt_events[0].alternatives[0].text)
    metrics.on_conversation_item_added(
        SimpleNamespace(item=SimpleNamespace(id="u1", type="message", role="user", text_content=stt_events[0].alternatives[0].text, metrics={}))
    )

    if end_mode == "voice_decline":
        await agent.submit_text_turn("வேண்டாம்")
        await asyncio.sleep(0.05)
    elif end_mode == "backstop_timer":
        agent.start_timers()
        await asyncio.sleep(0.1)
        agent.cancel_timers()
    else:
        state.clear_pre_consent()
        metrics.write_call_summary()

    assert store.count_drafts(state.call_id) == 0
    assert not (rec_dir / state.call_id).exists()
    assert not (dev_dir / f"{state.call_id}.log").exists()
    assert state.held_pre_consent == []
    assert state.turns == []

    raw_metrics = metrics_path.read_text(encoding="utf-8")
    for forbidden in ("அண்ணா", "தெருவிளக்கு", secret_phone):
        assert forbidden not in raw_metrics
    rows = [json.loads(line) for line in raw_metrics.splitlines() if line.strip()]
    for row in rows:
        assert "text" not in row, f"Pre-consent row leaked text field: {row}"
    summaries = [r for r in rows if r.get("type") == "call_summary"]
    assert len(summaries) == 1
    assert summaries[0]["draft_id"] is None
    assert summaries[0]["final_rev"] is None
    assert summaries[0]["recording_path"] is None
    assert summaries[0]["recording_s"] == 0.0


# ---------------------------------------------------------------------------
# 1B-3: call_always_ends (guards F9: calls that don't end)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "path_name",
    [
        "voice_decline",
        "llm_end_declined",
        "llm_end_incomplete",
        "voice_double_seal",
        "screen_plus_voice_seal",
        "consent_backstop_timer",
        "max_duration_timer",
        "away_exceeded",
        "hung_goodbye_playout",
    ],
)
async def test_call_always_ends(tmp_path: Path, path_name: str) -> None:
    fast_rt = {
        "consent": {"backstop_s": 0.04, "max_no_words": 3},
        "seal": {"required_confirmations": 2},
        "silence": {"max_nudges": 1, "max_call_duration_s": 0.04 if path_name == "max_duration_timer" else 5.0, "close_playout_timeout_s": 0.06},
    }
    if path_name in ("voice_decline", "llm_end_declined", "consent_backstop_timer", "hung_goodbye_playout"):
        stage, consent = "consent", False
    elif path_name in ("voice_double_seal", "screen_plus_voice_seal"):
        stage, consent = "confirming", True
    else:
        stage, consent = "collecting", True

    agent, sess, _v, _s, _c, disc = _make_agent(tmp_path, stage=stage, consent=consent, runtime=fast_rt)
    if stage == "confirming":
        agent.state.rev = agent.state.readback_rev = 1
        agent.state.issue_spoken = "தெருவிளக்கு எரியல"
        agent.state.landmark_spoken = "டவர் பார்க்"
        agent.verifier.persist_if_consented()
    elif consent:
        agent.state.rev = 1
        agent.verifier.persist_if_consented()

    if path_name == "voice_decline":
        await agent.submit_text_turn("வேண்டாம்")
        await asyncio.sleep(0.05)
    elif path_name == "llm_end_declined":
        await agent.end_call("declined")
    elif path_name == "llm_end_incomplete":
        await agent.end_call("incomplete")
    elif path_name == "voice_double_seal":
        await agent.submit_text_turn("ஆமா")
        await agent.submit_text_turn("சரிங்க")
        await asyncio.sleep(0.05)
    elif path_name == "screen_plus_voice_seal":
        await agent.submit_text_turn("ஆமா")
        await agent.handle_control_rpc({"action": "confirm"})
        await asyncio.sleep(0.05)
    elif path_name in ("consent_backstop_timer", "max_duration_timer"):
        agent.start_timers()
        await asyncio.sleep(0.1)
        agent.cancel_timers()
    elif path_name == "away_exceeded":
        await agent._handle_user_away()
        await agent._handle_user_away()
    elif path_name == "hung_goodbye_playout":
        sess.hang_next_say = True
        await agent._close_call("goodbye_declined", "declined", "declined_word")

    # Simulate shutdown callback racing after close
    agent.metrics.write_call_summary()

    assert disc == [True], f"{path_name}: room did not disconnect cleanly ({disc})"
    assert agent.state.stage in ("sealed", "closed"), f"{path_name}: unexpected stage {agent.state.stage}"
    rows = [json.loads(line) for line in (tmp_path / "metrics.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()]
    summaries = [r for r in rows if r.get("type") == "call_summary"]
    assert len(summaries) == 1, f"{path_name}: expected 1 call_summary, got {len(summaries)}"
    assert validate_metrics_rows(rows) == [], f"{path_name}: metrics validation failed"
    assert await agent.submit_text_turn("இன்னொரு புகார்") is None
