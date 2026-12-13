"""Pass 2 deterministic guard tests (item 11 / 14A).

Each test names the manual call, failure mode (F1-F12), or deck rule it guards.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import time
import wave
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import numpy as np
import pytest
from livekit import rtc
from livekit.agents import llm
from livekit.agents.llm import StopResponse

from core.metrics import MetricsLogger, validate_metrics_rows
from core.state import DATA_DIR, CivicRouter, DraftState, detect_consent_detail, is_pure_confirmation, load_locale
from core.talker import NammaKuralAgent
from core.verifier import SidecarVerifier
from primitives.dedup_store import DedupStore
from primitives.draft_store import DraftLifecycle, SQLiteDraftStore
from primitives.emergency import EmergencyAudio
from primitives.filing_guard import FilingGuard
from primitives.privacy_firewall import PrivacyConfig, PrivacyFirewall
from primitives.safety_guard import SafetyConfig, SafetyGuard


class _FakeSpeechHandle:
    _seq = 0

    def __init__(self, *, interrupted: bool = False, hang: bool = False) -> None:
        type(self)._seq += 1
        self.id = f"fake-handle-{type(self)._seq}"
        self.interrupted = interrupted
        self._hang = hang
        self._done = False

    def done(self) -> bool:
        return self._done

    async def wait_for_playout(self) -> None:
        if self._hang:
            await asyncio.Future()
        self._done = True
        return None


class _FakeSession:
    """Minimal session stub for deterministic unit guards (no LLM calls)."""

    def __init__(self) -> None:
        self.said: list[str] = []
        self.generated: list[dict[str, Any]] = []
        self.interrupted = 0
        self.away_resets = 0
        self.next_interrupted = False
        self.hang_next_say = False
        self.current_speech: _FakeSpeechHandle | None = None

    def say(self, text: str, **kwargs: Any) -> _FakeSpeechHandle:
        self.said.append(text)
        interrupted, self.next_interrupted = self.next_interrupted, False
        hang, self.hang_next_say = self.hang_next_say, False
        h = _FakeSpeechHandle(interrupted=interrupted, hang=hang)
        self.current_speech = h
        return h

    def generate_reply(self, **kwargs: Any) -> _FakeSpeechHandle:
        self.generated.append(kwargs)
        h = _FakeSpeechHandle()
        self.current_speech = h
        return h

    def interrupt(self, *, force: bool = False) -> None:
        self.interrupted += 1
        if self.current_speech is not None:
            self.current_speech.interrupted = True
            self.current_speech._done = True

    def reset_away_timer(self) -> None:
        self.away_resets += 1


class _RecordingVerifier(SidecarVerifier):
    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.enqueued: list[str] = []

    def enqueue(self, scrubbed_text: str) -> None:
        if scrubbed_text.strip():
            self.enqueued.append(scrubbed_text.strip())
            self.state.last_turn_extraction_pending = True


def _make_agent(tmp_path: Path, *, stage: str = "consent", consent: bool = False, recorder: Any = None, runtime: dict[str, Any] | None = None) -> tuple[NammaKuralAgent, _FakeSession, _RecordingVerifier, SQLiteDraftStore, list[dict[str, Any]], list[bool]]:
    locale = load_locale()
    router = CivicRouter()
    fw = PrivacyFirewall(PrivacyConfig.from_locale(locale))
    safety = SafetyGuard(SafetyConfig.from_locale(locale))
    fg = FilingGuard.from_data(DATA_DIR / "filing_claims.yaml")
    ea = EmergencyAudio.from_manifest(DATA_DIR / "emergency_clips" / "manifest.json", strict=False)
    store = SQLiteDraftStore(":memory:")
    dedup = DedupStore(":memory:")
    lifecycle = DraftLifecycle(store)
    state = DraftState(call_id="guard-test-1", consent=consent, stage=stage)
    metrics = MetricsLogger(tmp_path / "metrics.jsonl", fw, state)
    cards: list[dict[str, Any]] = []
    disconnected: list[bool] = []

    async def publish_card(c: dict[str, Any]) -> None:
        cards.append(c)

    async def disconnect_room() -> None:
        disconnected.append(True)

    verifier = _RecordingVerifier(state=state, router=router, store=store, dedup=dedup, publish_card=publish_card, api_key="")
    kwargs: dict[str, Any] = dict(
        state=state, locale=locale, firewall=fw, safety=safety, filing_guard=fg,
        verifier=verifier, lifecycle=lifecycle, dedup=dedup, metrics=metrics,
        audio_cache={}, emergency_audio=ea, publish_card=publish_card, disconnect_room=disconnect_room,
    )
    if recorder is not None:
        kwargs["recorder"] = recorder
    if runtime is not None:
        kwargs["runtime"] = runtime
    agent = NammaKuralAgent(**kwargs)
    fake_session = _FakeSession()
    agent._activity = SimpleNamespace(session=fake_session)  # type: ignore[assignment]
    return agent, fake_session, verifier, store, cards, disconnected


# Guard: manual call nk-1952fe6350, nk-24e76bdf09, item 1 & item 3
def test_consent_matching_edge_fillers_and_3word_no_rule() -> None:
    locale = load_locale()
    assert detect_consent_detail("ஆ ஆமாம்", locale)[0] == "yes"
    assert detect_consent_detail("ஆமா ம்ம்", locale)[:2] == ("yes", "")
    assert detect_consent_detail("இல்ல புரியல. Hello.", locale)[0] == "unclear"
    # Long complaint containing இல்ல (>3 words after stripping fillers) must NEVER be "no"
    assert detect_consent_detail("இல்ல அண்ணா நகர்ல தெருவிளக்கு நாலு நாளா எரியல", locale)[0] == "unclear"
    assert detect_consent_detail("எங்க தெருவுல தண்ணியும் இல்ல தெருவிளக்கும் எரியல", locale)[0] == "unclear"
    assert detect_consent_detail("வேண்டாம், புகார் கொடுக்க விரும்பவில்லை.", locale)[0] == "unclear"
    # Short explicit refusal (<=3 words) still counts as "no"
    assert detect_consent_detail("வேண்டாம் ம்ம்", locale)[0] == "no"
    assert detect_consent_detail("இல்ல", locale)[0] == "no"


# Guard: manual call nk-24e76bdf09, Deck rule 05 (Privacy I4), C1 (no pre-consent text ever reaches verifier)
@pytest.mark.asyncio
async def test_pre_consent_complaint_held_enqueued_once_and_wiped_on_decline(tmp_path: Path) -> None:
    # Path A: complaint before consent -> NEVER held or enqueued on consent (brief line 5, C1)
    agent, _sess, verifier, store, _cards, _disc = _make_agent(tmp_path, stage="consent", consent=False)
    ctx = llm.ChatContext()
    complaint = "அண்ணா நகர் டவர் பார்க் பக்கத்துல நாலு நாளா தெருவிளக்கு எரியல"
    await agent.on_user_turn_completed(ctx, llm.ChatMessage(role="user", content=[complaint]))
    assert store.count_drafts(agent.state.call_id) == 0
    assert verifier.enqueued == []
    assert agent.state.stage == "consent"
    # Consent granted on next turn -> pre-consent text is NOT enqueued
    with pytest.raises(StopResponse):
        await agent.on_user_turn_completed(ctx, llm.ChatMessage(role="user", content=["ஆமா"]))
    assert agent.state.consent is True
    assert agent.state.stage == "collecting"
    assert verifier.enqueued == []

    # Path B: complaint before consent -> decline wipes held text and persists nothing
    agent2, _sess2, verifier2, store2, _cards2, _disc2 = _make_agent(tmp_path / "b", stage="consent", consent=False)
    await agent2.on_user_turn_completed(ctx, llm.ChatMessage(role="user", content=[complaint]))
    with pytest.raises(StopResponse):
        await agent2.on_user_turn_completed(ctx, llm.ChatMessage(role="user", content=["வேண்டாம்"]))
    await asyncio.sleep(0.05)
    assert store2.count_drafts(agent2.state.call_id) == 0
    assert verifier2.enqueued == []
    assert getattr(agent2.state, "held_pre_consent", []) == []


# Guard: manual call nk-6cfb4576b0, F9 (dead air after screen consent), item 2
@pytest.mark.asyncio
async def test_screen_consent_tap_produces_exactly_one_spoken_reply(tmp_path: Path) -> None:
    # Without held complaint -> plays fixed after_consent line
    agent, sess, _v, _s, _c, _d = _make_agent(tmp_path, stage="consent", consent=False)
    res = await agent.handle_control_rpc({"action": "consent"})
    assert res["ok"] is True
    assert agent.state.consent is True
    assert len(sess.said) + len(sess.generated) == 1
    assert len(sess.said) == 1

    # Pre-consent speech + screen consent tap -> nothing pre-consent enqueued; plays fixed after_consent (C1)
    agent2, sess2, verifier2, _s2, _c2, _d2 = _make_agent(tmp_path / "held", stage="consent", consent=False)
    ctx = llm.ChatContext()
    await agent2.on_user_turn_completed(ctx, llm.ChatMessage(role="user", content=["டவர் பார்க் பக்கத்துல குப்பை அள்ளல"]))
    res2 = await agent2.handle_control_rpc({"action": "consent"})
    assert res2["ok"] is True
    assert verifier2.enqueued == []
    assert len(sess2.said) + len(sess2.generated) == 1
    assert len(sess2.said) == 1


# Guard: F4 (fillers never change state), Deck rule 01 (double seal), item 3
@pytest.mark.asyncio
async def test_confirming_fillers_keep_state_and_trailing_filler_confirms(tmp_path: Path) -> None:
    locale = load_locale()
    assert is_pure_confirmation("உறுதி ம்ம்", locale) is True
    assert is_pure_confirmation("ஆமா ம்ம்", locale) is True

    agent, _sess, verifier, _s, _c, _d = _make_agent(tmp_path, stage="confirming", consent=True)
    agent.state.rev = 1
    agent.state.readback_rev = 1
    agent.state.confirmations = 1
    ctx = llm.ChatContext()

    for _ in range(2):
        with pytest.raises(StopResponse):
            await agent.on_user_turn_completed(ctx, llm.ChatMessage(role="user", content=["ம்ம்"]))
        assert agent.state.stage == "confirming"
        assert agent.state.confirmations == 1
        assert verifier.enqueued == []

    # "உறுதி ம்ம்" counts as the 2nd confirmation and seals
    with pytest.raises(StopResponse):
        await agent.on_user_turn_completed(ctx, llm.ChatMessage(role="user", content=["உறுதி ம்ம்"]))
    assert agent.state.confirmations == 2
    assert agent.state.stage == "sealed"


# Guard: F4 (split turns on trailing hesitation), item 3
@pytest.mark.asyncio
async def test_trailing_hesitation_short_holds_and_falls_back_long_replies_normally(tmp_path: Path) -> None:
    fast_hes = {"hesitation": {"max_words": 4, "wait_s": 0.1}}
    agent, sess, _v, _s, _c, _d = _make_agent(tmp_path, stage="collecting", consent=True, runtime=fast_hes)
    ctx = llm.ChatContext()

    # Short trailing hesitation -> StopResponse first, then fallback fires once when wait_s elapses
    with pytest.raises(StopResponse):
        await agent.on_user_turn_completed(ctx, llm.ChatMessage(role="user", content=["அது வந்து"]))
    assert sess.generated == []
    assert agent._hesitation_task is not None
    await agent._hesitation_task
    assert len(sess.generated) == 1
    assert sess.generated[0].get("user_input") == "அது வந்து"

    # Short hesitation followed immediately by next segment -> merged, no extra fallback
    agent2, sess2, verifier2, _s2, _c2, _d2 = _make_agent(tmp_path / "m", stage="collecting", consent=True, runtime=fast_hes)
    with pytest.raises(StopResponse):
        await agent2.on_user_turn_completed(ctx, llm.ChatMessage(role="user", content=["அது வந்து"]))
    msg2 = llm.ChatMessage(role="user", content=["டவர் பார்க் பக்கத்துல தெருவிளக்கு எரியல"])
    await agent2.on_user_turn_completed(ctx, msg2)
    assert "அது வந்து" in (msg2.text_content or "")
    assert "தெருவிளக்கு" in (msg2.text_content or "")
    assert len(verifier2.enqueued) == 1
    assert sess2.generated == []

    # Long complaint ending in அப்புறம் (>4 words) -> normal reply immediately (no StopResponse)
    long_msg = llm.ChatMessage(role="user", content=["அண்ணா நகர் டவர் பார்க் பக்கத்துல மூணு நாளா தெருவிளக்கு எரியல அப்புறம்"])
    await agent2.on_user_turn_completed(ctx, long_msg)
    assert len(verifier2.enqueued) == 2


# Guard: F4 (backchannel over agent reply), item 3
@pytest.mark.asyncio
async def test_backchannel_during_agent_reply_in_collecting_suppresses_and_never_interrupts(tmp_path: Path) -> None:
    agent, sess, verifier, _s, _c, _d = _make_agent(tmp_path, stage="collecting", consent=True)
    agent.agent_speaking = True
    ctx = llm.ChatContext()

    for bc in ("ம்ம்", "ok"):
        with pytest.raises(StopResponse):
            await agent.on_user_turn_completed(ctx, llm.ChatMessage(role="user", content=[bc]))
    assert sess.interrupted == 0
    assert sess.generated == []
    assert verifier.enqueued == []


# Guard: manual call nk-6cfb4576b0, F9 (silent caller dead air), item 6
@pytest.mark.asyncio
async def test_silent_caller_two_nudges_then_end(tmp_path: Path) -> None:
    agent, sess, _v, _s, _c, disc = _make_agent(tmp_path, stage="consent", consent=False)
    assert hasattr(agent, "on_user_state_changed"), "Agent must handle user_state_changed for away nudges"
    agent._heard = True  # N1 (r3): only a caller we have heard gets the old 3rd-away close
    ev_away = SimpleNamespace(old_state="listening", new_state="away")

    agent.on_user_state_changed(ev_away)
    await asyncio.sleep(0.05)
    assert len(sess.said) == 1
    assert not agent._closing

    agent.on_user_state_changed(ev_away)
    await asyncio.sleep(0.05)
    assert len(sess.said) == 2
    assert not agent._closing

    # 3rd away ends the call
    agent.on_user_state_changed(ev_away)
    await asyncio.sleep(0.05)
    assert agent._closing is True
    assert agent.state.stage == "closed"
    assert len(disc) == 1
    rows = [json.loads(l) for l in (tmp_path / "metrics.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()]
    summary = [r for r in rows if r["type"] == "call_summary"][-1]
    assert summary["outcome"] == "dropped"
    assert summary["nudges"] == 2
    close_evs = [r for r in rows if r["type"] == "event" and r["name"] == "close"]
    assert len(close_evs) == 1 and close_evs[0]["path"] == "away"


# Guard: Privacy invariant I4 (Deck rule 05), item 8
@pytest.mark.asyncio
async def test_no_log_record_contains_caller_text_before_consent(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    agent, _sess, _v, _s, _c, _d = _make_agent(tmp_path, stage="consent", consent=False)
    secret_complaint = "ரகசிய புகார் அண்ணா நகர் 9840123456"
    ctx = llm.ChatContext()
    with caplog.at_level(logging.DEBUG):
        await agent.on_user_turn_completed(ctx, llm.ChatMessage(role="user", content=[secret_complaint]))
    all_logs = "\n".join(r.getMessage() for r in caplog.records)
    assert "ரகசிய" not in all_logs
    assert "அண்ணா நகர்" not in all_logs
    assert "9840123456" not in all_logs


# Guard: F12 (cost telemetry from data/pricing.yaml), item 10
def test_pricing_yaml_loaded_and_cost_inr_computed(tmp_path: Path) -> None:
    import yaml

    pricing_path = DATA_DIR / "pricing.yaml"
    assert pricing_path.is_file(), "data/pricing.yaml must exist"
    rates = (yaml.safe_load(pricing_path.read_text(encoding="utf-8")) or {})["rates"]

    st = DraftState(call_id="cost-1", consent=True, stage="sealed", draft_id="DRAFT-1", rev=2)
    ml = MetricsLogger(tmp_path / "metrics.jsonl", PrivacyFirewall(), st)
    from livekit.agents.metrics import LLMMetrics, STTMetrics, TTSMetrics

    ml.on_metrics_collected(SimpleNamespace(metrics=TTSMetrics(request_id="t1", timestamp=1.0, ttfb=0.1, duration=1.0, audio_duration=2.0, cancelled=False, characters_count=500, label="tts", speech_id="s1", streamed=True)))
    ml.on_metrics_collected(SimpleNamespace(metrics=STTMetrics(request_id="s1", timestamp=1.0, duration=0.5, audio_duration=120.0, label="stt", streamed=True)))
    ml.on_metrics_collected(SimpleNamespace(metrics=LLMMetrics(request_id="l1", timestamp=1.0, duration=0.5, ttft=0.1, cancelled=False, label="llm", completion_tokens=100, prompt_tokens=400, prompt_cached_tokens=0, total_tokens=500, tokens_per_second=20.0)))
    summary = ml.write_call_summary(outcome="sealed")
    assert summary is not None
    expected_cost = round(
        (500 / 1000.0) * float(rates["bulbul_v4_flash_per_1k_chars"])
        + (120.0 / 60.0) * float(rates["saaras_v4_per_min"])
        + (400 / 1_000_000.0) * float(rates["llm_input_per_1m_tokens"])
        + (100 / 1_000_000.0) * float(rates["llm_output_per_1m_tokens"]),
        6,
    )
    assert summary["tts_chars"] == 500
    assert summary["stt_audio_s"] == pytest.approx(120.0)
    assert summary["llm_prompt_tokens"] == 400
    assert summary["llm_completion_tokens"] == 100
    assert summary["cost_inr"] == pytest.approx(expected_cost, rel=1e-4)
    assert summary["draft_id"] == "DRAFT-1"
    assert summary["final_rev"] == 2
    assert summary["schema_version"] == 2


# Guard: F2 & Deck rule 06 (consent-gated call recording + retention + consent clause), item 13
def test_recording_consent_gate_disabled_clause_and_retention(tmp_path: Path) -> None:
    from core.metrics import CallRecorder, prune_old_recordings
    from core.state import select_consent_line

    locale = load_locale()
    line_on = select_consent_line(locale, recording_enabled=True)
    line_off = select_consent_line(locale, recording_enabled=False)
    assert line_on != line_off
    assert line_off == locale["fixed_lines"]["consent"]
    assert "பதிவ" in line_on

    frame_16k = rtc.AudioFrame(
        (np.ones(320, dtype=np.int16) * 500).tobytes(), sample_rate=16000, num_channels=1, samples_per_channel=320
    )
    frame_22k = rtc.AudioFrame(
        (np.ones(441, dtype=np.int16) * 500).tobytes(), sample_rate=22050, num_channels=1, samples_per_channel=441
    )

    # 1. Declined call writes NO file even if audio frames arrive
    rec_declined = CallRecorder(tmp_path / "rec", "call-declined", enabled=True)
    rec_declined.write_caller(frame_16k)
    rec_declined.write_agent(frame_22k)
    path_d, dur_d = rec_declined.close()
    assert path_d is None and dur_d == 0.0
    assert not (tmp_path / "rec" / "call-declined").exists()

    # 2. Consented call writes BOTH tracks and starts ONLY after consent
    rec_ok = CallRecorder(tmp_path / "rec", "call-ok", enabled=True)
    rec_ok.write_caller(frame_16k)  # pre-consent: must be ignored, NOT buffered!
    rec_ok.write_agent(frame_22k)
    assert not (tmp_path / "rec" / "call-ok").exists()
    rec_ok.start()
    rec_ok.write_caller(frame_16k)
    rec_ok.write_caller(frame_16k)
    rec_ok.write_agent(frame_22k)
    path_ok, dur_ok = rec_ok.close()
    assert path_ok is not None and dur_ok > 0.0
    caller_wav = Path(path_ok) / "caller.wav"
    agent_wav = Path(path_ok) / "agent.wav"
    assert caller_wav.is_file() and agent_wav.is_file()
    with wave.open(str(caller_wav), "rb") as wf:
        assert wf.getnchannels() == 1 and wf.getsampwidth() == 2 and wf.getframerate() == 16000
        assert wf.getnframes() == 640  # only the 2 post-consent frames, NOT the pre-consent frame!
    with wave.open(str(agent_wav), "rb") as wf:
        assert wf.getnchannels() == 1 and wf.getsampwidth() == 2 and wf.getframerate() == 22050
        assert wf.getnframes() == 441  # only the 1 post-consent frame!

    # 3. recording.enabled: false writes NO file even after start()
    rec_off = CallRecorder(tmp_path / "rec", "call-off", enabled=False)
    rec_off.start()
    rec_off.write_caller(frame_16k)
    rec_off.write_agent(frame_22k)
    path_off, dur_off = rec_off.close()
    assert path_off is None and dur_off == 0.0
    assert not (tmp_path / "rec" / "call-off").exists()

    # 4. Retention deletes folders older than retention_days
    old_dir = tmp_path / "rec" / "old-session"
    old_dir.mkdir(parents=True)
    (old_dir / "caller.wav").write_bytes(b"old")
    old_ts = time.time() - 35 * 86400
    os.utime(old_dir, (old_ts, old_ts))
    deleted = prune_old_recordings(tmp_path / "rec", retention_days=30)
    assert deleted == 1
    assert not old_dir.exists()
    assert (tmp_path / "rec" / "call-ok").exists()


# Guard: F12 & manual call nk-24e76bdf09 row 589 null-field check + conditional nulls, item 9 & 13
def test_v2_conditional_null_validation_and_row589_stt_fallback(tmp_path: Path) -> None:
    st = DraftState(call_id="row589-fix", consent=True, stage="collecting", draft_id="DRAFT-99", rev=1)
    ml = MetricsLogger(tmp_path / "metrics.jsonl", PrivacyFirewall(), st)
    # Simulate LiveKit dropping user end-of-turn metrics on a split turn (row 589 root cause)
    # while stt_node observed the real STT wall timestamps
    assert hasattr(ml, "note_stt_turn_timing"), "MetricsLogger must capture STT wall timing fallback"
    ml.note_stt_turn_timing(speech_end_at=100.0, final_at=100.25)
    ml.on_conversation_item_added(SimpleNamespace(
        item=SimpleNamespace(
            id="u1", type="message", role="user", text_content="தெருவிளக்கு எரியல",
            metrics={"on_user_turn_completed_delay": 0.001},  # missing stopped_speaking_at/transcription_delay/end_of_turn_delay!
        )
    ))
    ml.on_conversation_item_added(SimpleNamespace(
        item=SimpleNamespace(
            id="a1", type="message", role="assistant", text_content="எந்த இடத்தில்?", interrupted=False,
            metrics={
                "started_speaking_at": 100.9, "stopped_speaking_at": 102.1,
                "llm_node_ttft": 0.2, "llm_node_ttfs": 0.3, "llm_node_tps": 42.0,
                "tts_node_ttfb": 0.14, "playback_latency": 0.001,
            },
        )
    ))
    ml.write_call_summary(outcome="incomplete")
    rows = [json.loads(l) for l in (tmp_path / "metrics.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()]
    assert validate_metrics_rows(rows) == []
    assert rows[0]["words"] == 2
    assert rows[1]["e2e_latency"] is not None
    assert rows[1]["transcription_delay"] is not None
    assert rows[1]["end_of_turn_delay"] is not None
    assert rows[1]["started_speaking_at"] == pytest.approx(100.9)
    assert rows[1]["stopped_speaking_at"] == pytest.approx(102.1)
    assert rows[1]["llm_node_tps"] == pytest.approx(42.0)
    assert rows[1]["chars"] > 0 and rows[1]["words"] == 2

    # Conditional-null rules: sealed call with null draft_id MUST fail; declined call with null draft_id passes
    bad_summary = dict(rows[2], outcome="sealed", draft_id=None)
    assert validate_metrics_rows([bad_summary]) != []
    bad_rec = dict(rows[2], recording_s=12.5, recording_path=None)
    assert validate_metrics_rows([bad_rec]) != []
    good_declined = dict(rows[2], outcome="declined", draft_id=None, final_rev=None, recording_s=0.0, recording_path=None)
    assert validate_metrics_rows([good_declined]) == []


# Guard: Pass 2 harness double-turn bug (Deck rule 01 double seal, Deck rule 02 P0, F5 duplicate reply)
@pytest.mark.asyncio
async def test_preemptive_llm_node_then_commit_runs_turn_logic_once(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from livekit.agents.voice import Agent, ModelSettings

    async def _noop_default_llm_node(_self: Any, _ctx: Any, _tools: Any, _ms: Any):
        yield "ok"

    monkeypatch.setattr(Agent.default, "llm_node", _noop_default_llm_node)

    # 1. Confirming: one "உறுதி." with preemptive llm_node + committed on_user_turn_completed must NOT seal
    agent, _sess, _v, _s, _c, _d = _make_agent(tmp_path / "conf", stage="confirming", consent=True)
    agent.state.rev, agent.state.readback_rev, agent.state.confirmations = 1, 1, 0
    ctx_pre = llm.ChatContext([llm.ChatMessage(id="pre-conf-1", role="user", content=["உறுதி."])])
    async for _ in agent.llm_node(ctx_pre, [], ModelSettings()):
        pass
    ctx_com = llm.ChatContext()
    with pytest.raises(StopResponse):
        await agent.on_user_turn_completed(ctx_com, llm.ChatMessage(id="com-conf-1", role="user", content=["உறுதி."]))
    assert agent.state.confirmations == 1
    assert agent.state.stage == "confirming"

    # 2. P0: fires ONCE, never twice
    agent2, sess2, _v2, _s2, _c2, _d2 = _make_agent(tmp_path / "p0", stage="collecting", consent=True)
    p0_txt = "அண்ணா நகர் டவர் பார்க் பக்கத்துல தீ பிடிச்சிருக்கு!"
    ctx_pre2 = llm.ChatContext([llm.ChatMessage(id="pre-p0-1", role="user", content=[p0_txt])])
    async for _ in agent2.llm_node(ctx_pre2, [], ModelSettings()):
        pass
    with pytest.raises(StopResponse):
        await agent2.on_user_turn_completed(llm.ChatContext(), llm.ChatMessage(id="com-p0-1", role="user", content=[p0_txt]))
    assert len(sess2.said) == 1
    rows2 = [json.loads(l) for l in (tmp_path / "p0" / "metrics.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()]
    assert sum(1 for r in rows2 if r.get("type") == "event" and r.get("name") == "p0_trigger") == 1

    # 3. Collecting: verifier enqueues ONCE, never twice
    agent3, _sess3, verifier3, _s3, _c3, _d3 = _make_agent(tmp_path / "ver", stage="collecting", consent=True)
    issue_txt = "எங்க தெருவுல குடிநீர் சப்ளை வரல."
    ctx_pre3 = llm.ChatContext([llm.ChatMessage(id="pre-v-1", role="user", content=[issue_txt])])
    async for _ in agent3.llm_node(ctx_pre3, [], ModelSettings()):
        pass
    await agent3.on_user_turn_completed(llm.ChatContext(), llm.ChatMessage(id="com-v-1", role="user", content=[issue_txt]))
    assert len(verifier3.enqueued) == 1


# Guard: Pass 2b item 1 + Pass 3 c6 (outside-GCC Chromepet -> Tambaram 252319, never GCC; unmatched place stays unresolved)
def test_unmatched_place_chromepet_never_routes_to_gcc() -> None:
    router = CivicRouter()
    locale = load_locale()
    route = router.route("streetlight_out", "நாலுவர் ஸ்ட்ரீட், ஹஸ்தினாபுரம், குரோம்பேட்டை")
    assert route.portal_id != "gcc_pgrs"
    assert route.place is not None and route.place.lgd_code == "252319"
    assert route.ward is None and route.resolved is True
    assert route.how_to_submit

    unmatched = router.route("streetlight_out", "KTC Nagar")
    assert unmatched.portal_id != "gcc_pgrs"
    assert unmatched.district is None and unmatched.ward is None and unmatched.resolved is False

    st = DraftState(call_id="chromepet-1", consent=True, stage="sealed", draft_id="DRAFT-CH1", rev=1)
    st.apply_extraction(issue="தெருவிளக்கு எரியல", landmark_spoken="KTC Nagar", route=unmatched)
    block = st.to_talker_state_block()
    assert "place: unresolved (KTC Nagar)" in block
    assert "office=" in block and "portal_name=" not in block
    assert f"helpline={unmatched.helpline}" in block
    assert "how_to_submit=" not in block and "http" not in block
    card = st.to_card_payload(locale)
    assert card["draft_route"]["resolved"] is False
    assert "KTC Nagar" in card["copy"]["details"]
    assert any("இடம் சரிபார்க்க வேண்டும்" in f["value"] for f in card["facts"])


# Guard: Pass 2b item 3 (read-back ends with சரியா?, backchannel during playout leaves confirmations=0, double உறுதி in one turn)
@pytest.mark.asyncio
async def test_readback_sariya_backchannel_during_playout_and_double_uruthi_single_turn(tmp_path: Path) -> None:
    locale = load_locale()
    agent, _sess, _v, _s, _c, _d = _make_agent(tmp_path, stage="confirming", consent=True)
    agent.state.issue_spoken = "தெருவிளக்கு எரியல"
    agent.state.landmark_spoken = "அண்ணா நகர் டவர் பார்க்"
    agent.state.rev = 1
    agent.state.readback_rev = 1

    rb_text = agent.state.build_readback_text(locale)
    assert rb_text.endswith("சரியா?")
    assert "இரண்டு முறை" not in rb_text
    assert is_pure_confirmation("yes", locale) is True
    assert is_pure_confirmation("ஆமாம்", locale) is True

    # (b) "சரி" spoken while read-back is playing must NOT count as confirmation 1
    agent._readback_playing = True
    for bc in ("சரி", "ok", "ம்ம்"):
        with pytest.raises(StopResponse):
            await agent.on_user_turn_completed(llm.ChatContext(), llm.ChatMessage(role="user", content=[bc]))
        assert agent.state.confirmations == 0

    # After read-back finishes, "உறுதி, உறுதி" in ONE turn counts as 1 and does NOT seal
    agent._readback_playing = False
    with pytest.raises(StopResponse):
        await agent.on_user_turn_completed(llm.ChatContext(), llm.ChatMessage(role="user", content=["உறுதி, உறுதி"]))
    assert agent.state.confirmations == 1
    assert agent.state.stage == "confirming"


# Guard: Pass 2b item 4 (manual call nk-3fc590ef08 near-duplicate issue sentences)
def test_verifier_merges_near_duplicate_issues_into_one_sentence() -> None:
    st = DraftState(call_id="merge-1", consent=True, stage="collecting")
    st.apply_extraction(issue="road-ல பள்ளம்")
    assert st.issue_spoken == "road-ல பள்ளம்"
    # Merged issue replaces instead of appending with ';'
    st.apply_extraction(issue="road-ல பெரிய பள்ளம்")
    assert st.issue_spoken == "road-ல பெரிய பள்ளம்"
    assert ";" not in st.issue_spoken


@pytest.mark.integration
@pytest.mark.skipif(os.environ.get("NK_RUN_INTEGRATION") != "1", reason="set NK_RUN_INTEGRATION=1 to run live Sarvam verifier integration test")
@pytest.mark.asyncio
async def test_verifier_merges_near_duplicate_issues_live_integration() -> None:
    from dotenv import load_dotenv

    load_dotenv(Path(__file__).resolve().parent.parent / ".env")
    api_key = os.environ.get("SARVAM_API_KEY", "").strip()
    if not api_key:
        pytest.skip("SARVAM_API_KEY missing in .env")

    router = CivicRouter()
    st2 = DraftState(call_id="merge-live", consent=True, stage="collecting")
    store, dedup = SQLiteDraftStore(":memory:"), DedupStore(":memory:")

    async def _noop_card(_c: dict[str, Any]) -> None:
        return None

    ver = SidecarVerifier(state=st2, router=router, store=store, dedup=dedup, publish_card=_noop_card, api_key=api_key)
    try:
        await ver.process_one("road-ல பள்ளம்")
        await ver.process_one("பெரிய பள்ளம் road-ல")
    finally:
        await ver.flush_and_close()
    assert st2.issue_spoken
    assert ";" not in st2.issue_spoken, f"Expected one merged issue sentence, got: {st2.issue_spoken!r}"
    assert "பள்ளம்" in st2.issue_spoken


# Guard: Pass 2b item 5 (manual call nk-3fc590ef08 row 14 FIFO desync on interrupted fixed line)
def test_interrupted_fixed_handle_does_not_desync_next_llm_reply_kind(tmp_path: Path) -> None:
    class _StubHandle:
        def __init__(self, hid: str) -> None:
            self.id = hid
            self.chat_items: list[Any] = []
            self._item_cbs: list[Any] = []
            self._done_cbs: list[Any] = []
            self._done = False

        def done(self) -> bool:
            return self._done

        def _add_item_added_callback(self, cb: Any) -> None:
            self._item_cbs.append(cb)

        def add_done_callback(self, cb: Any) -> None:
            self._done_cbs.append(cb)

        def emit_item(self, item: Any) -> None:
            self.chat_items.append(item)
            for cb in list(self._item_cbs):
                cb(item)

        def finish(self) -> None:
            self._done = True
            for cb in list(self._done_cbs):
                cb(self)

    st = DraftState(call_id="handle-desync-1", consent=True, stage="collecting")
    ml = MetricsLogger(tmp_path / "metrics.jsonl", PrivacyFirewall(), st)
    ml.on_conversation_item_added(SimpleNamespace(
        item=SimpleNamespace(id="u1", type="message", role="user", text_content="ஆமா", metrics={"stopped_speaking_at": 10.0, "transcription_delay": 0.1, "end_of_turn_delay": 0.1, "on_user_turn_completed_delay": 0.01})
    ))

    # Fixed line interrupted BEFORE emitting a ChatMessage (exact Call 3 after_consent failure)
    h1 = _StubHandle("speech-fixed-1")
    ml.expect_fixed_reply("fixed", cached_audio=True, cached_chars=40, handle=h1)
    h1.finish()  # interrupted before item_added!

    # Next turn is an LLM reply -> MUST be classified as "llm", not "fixed"
    ml.on_conversation_item_added(SimpleNamespace(
        item=SimpleNamespace(
            id="m-llm-1", type="message", role="assistant", text_content="எந்த இடத்தில்?", interrupted=False,
            metrics={"e2e_latency": 0.9, "llm_node_ttft": 0.2, "llm_node_ttfs": 0.3, "tts_node_ttfb": 0.15, "playback_latency": 0.02},
        )
    ))

    # Subsequent uncached fixed reply (e.g. read-back) -> gets its own handle, cached_audio=False
    h2 = _StubHandle("speech-fixed-2")
    ml.expect_fixed_reply("fixed", cached_audio=False, handle=h2)
    m2 = SimpleNamespace(
        id="m-fixed-2", type="message", role="assistant", text_content="சரிபார்க்கிறேன் — சரியா?", interrupted=False,
        metrics={"e2e_latency": 1.1, "tts_node_ttfb": 0.14, "playback_latency": 0.02},
    )
    h2.emit_item(m2)
    ml.on_conversation_item_added(SimpleNamespace(item=m2))
    h2.finish()

    rows = [json.loads(l) for l in (tmp_path / "metrics.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()]
    asst = [r for r in rows if r["type"] == "assistant_message"]
    assert [r["reply_kind"] for r in asst] == ["llm", "fixed"]
    assert asst[1]["tts_node_ttfb"] == pytest.approx(0.14)
    assert validate_metrics_rows(rows) == []


# Guard: Pass 2b item 6 & 7 (short greeting product limits; privacy-safe consent_decision matched & n_tokens)
@pytest.mark.asyncio
async def test_short_greeting_aec_warmup_and_privacy_safe_consent_reason(tmp_path: Path) -> None:
    locale = load_locale()
    assert len(locale["fixed_lines"]["consent"]) <= 80
    assert len(locale["fixed_lines"]["consent_with_recording"]) <= 100
    assert "?" in locale["fixed_lines"]["consent"].split("—")[0]
    assert "பதிவ" in locale["fixed_lines"]["consent_with_recording"]

    agent, _sess, _v, _s, _c, _d = _make_agent(tmp_path, stage="consent", consent=False)
    await agent.on_user_turn_completed(llm.ChatContext(), llm.ChatMessage(role="user", content=["இல்ல புரியல. Hello."]))
    with pytest.raises(StopResponse):
        await agent.on_user_turn_completed(llm.ChatContext(), llm.ChatMessage(role="user", content=["அண்ணா நகர்ல தெருவிளக்கு எரியல"]))
    with pytest.raises(StopResponse):
        await agent.on_user_turn_completed(llm.ChatContext(), llm.ChatMessage(role="user", content=["ஆமா"]))

    rows = [json.loads(l) for l in (tmp_path / "metrics.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()]
    evs = [r for r in rows if r.get("type") == "event" and r.get("name") == "consent_decision"]
    assert len(evs) == 3
    assert evs[0]["result"] == "unclear" and evs[0]["matched"] == "clarification_guard" and evs[0]["n_tokens"] == 3
    assert evs[1]["result"] == "unclear" and evs[1]["matched"] == "no_list_hit" and evs[1]["n_tokens"] == 4
    assert evs[2]["result"] == "yes" and evs[2]["matched"] == "yes_phrase" and evs[2]["n_tokens"] == 1
    for ev in evs:
        assert "text" not in ev
        assert "புரியல" not in json.dumps(ev, ensure_ascii=False)
        assert "தெருவிளக்கு" not in json.dumps(ev, ensure_ascii=False)


# Guard: Pass 2c Commit A (Deck rule 01 — end_call cannot fake a seal; declined/incomplete allowed)
@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("stage", "consent", "confirmations", "req_conf", "reason", "should_close", "expected_outcome"),
    [
        ("collecting", True, 0, 2, "sealed", False, None),
        ("confirming", True, 0, 2, "sealed", False, None),
        ("confirming", True, 1, 2, "sealed", False, None),
        ("confirming", True, 2, 3, "sealed", False, None),
        ("consent", False, 0, 2, "declined", True, "declined"),
        ("collecting", True, 0, 2, "declined", True, "declined"),
        ("confirming", True, 1, 2, "declined", False, None),
        ("collecting", True, 0, 2, "incomplete", True, "incomplete"),
        ("confirming", True, 1, 2, "incomplete", False, None),
    ],
)
async def test_end_call_cannot_fake_a_seal(
    tmp_path: Path,
    stage: str,
    consent: bool,
    confirmations: int,
    req_conf: int,
    reason: str,
    should_close: bool,
    expected_outcome: str | None,
) -> None:
    agent, sess, _v, store, _c, disc = _make_agent(
        tmp_path, stage=stage, consent=consent, runtime={"seal": {"required_confirmations": req_conf}}
    )
    agent.state.issue_spoken = "தெருவிளக்கு எரியல"
    agent.state.landmark_spoken = "டவர் பார்க்"
    agent.state.rev = 1
    if stage == "confirming":
        agent.state.readback_rev = 1
    agent.state.confirmations = confirmations

    res = await agent.end_call(reason=reason)
    if not should_close:
        assert res.reply_required is (stage != "confirming")
        assert agent._closing is False
        assert agent.state.stage == stage
        assert agent.fixed["goodbye_sealed"] not in sess.said
        assert disc == []
    else:
        assert agent._closing is True
        assert agent.state.stage == "closed"
        assert disc == [True]
        rows = [json.loads(l) for l in (tmp_path / "metrics.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()]
        summary = [r for r in rows if r["type"] == "call_summary"][-1]
        assert summary["outcome"] == expected_outcome
        if expected_outcome == "incomplete":
            assert store.count_drafts(agent.state.call_id) == 1
            rec = store.get(agent.state.call_id)
            assert rec is not None and rec.sealed is False


# Safety-net tests (Pass 2c Commit B — zero core/ edits)

# 1. read_back tool state transitions and interrupt tracking
@pytest.mark.asyncio
async def test_read_back_tool_sets_confirming_and_tracks_interrupt(tmp_path: Path) -> None:
    agent, sess, _v, _s, _c, _d = _make_agent(tmp_path, stage="collecting", consent=True)

    # Nothing captured -> returns "Still missing", stage unchanged
    res_empty = await agent.read_back()
    assert "Still missing" in str(res_empty.output) and res_empty.reply_required is True
    assert agent.state.stage == "collecting"

    # Captured -> stage confirming, readback_rev == rev, confirmations reset to 0, _readback_playing False afterwards
    agent.state.issue_spoken = "தெருவிளக்கு எரியல"
    agent.state.landmark_spoken = "டவர் பார்க்"
    agent.state.rev = 2
    agent.state.confirmations = 1
    res_ok = await agent.read_back()
    assert res_ok.reply_required is False
    assert agent.state.stage == "confirming"
    assert agent.state.readback_rev == 2
    assert agent.state.confirmations == 0
    assert agent._readback_playing is False
    assert agent._readback_interrupted is False

    # Interrupted handle -> _readback_interrupted True; next "சரி" ignored; next "உறுதி" counts
    agent.state.stage = "collecting"
    sess.next_interrupted = True
    await agent.read_back()
    assert agent._readback_playing is False
    assert agent._readback_interrupted is True
    with pytest.raises(StopResponse):
        await agent.on_user_turn_completed(llm.ChatContext(), llm.ChatMessage(role="user", content=["சரி"]))
    assert agent.state.confirmations == 0
    with pytest.raises(StopResponse):
        await agent.on_user_turn_completed(llm.ChatContext(), llm.ChatMessage(role="user", content=["உறுதி"]))
    assert agent.state.confirmations == 1


# 2. Screen confirm once per rev, screen + voice seals, stale rev refused
@pytest.mark.asyncio
async def test_screen_confirm_once_per_rev_and_screen_plus_voice_seals(tmp_path: Path) -> None:
    agent, _sess, _v, _s, _c, disc = _make_agent(tmp_path, stage="confirming", consent=True)
    agent.state.rev = 2
    agent.state.readback_rev = 1  # stale readback_rev != rev

    res_stale = await agent.handle_control_rpc({"action": "confirm"})
    assert res_stale["ok"] is False
    assert agent.state.confirmations == 0

    # Sync readback_rev == rev -> 1st screen confirm succeeds; screen + voice seals (O-52a: any mix seals)
    agent.state.readback_rev = 2
    res1 = await agent.handle_control_rpc({"action": "confirm"})
    assert res1["ok"] is True
    assert agent.state.confirmations == 1
    assert agent.state.screen_confirm_used is True

    # Screen + voice "உறுதி" -> sealed
    with pytest.raises(StopResponse):
        await agent.on_user_turn_completed(llm.ChatContext(), llm.ChatMessage(role="user", content=["உறுதி"]))
    await asyncio.sleep(0.05)
    assert agent.state.stage == "sealed"
    assert agent.state.confirmations == 2
    assert disc == [True]


# 3. Correction during confirming resets confirmations and re-enqueues
@pytest.mark.asyncio
async def test_correction_during_confirming_resets_and_reenqueues(tmp_path: Path) -> None:
    agent, _sess, verifier, _s, _c, _d = _make_agent(tmp_path, stage="confirming", consent=True)
    agent.state.rev = 1
    agent.state.readback_rev = 1
    agent.state.confirmations = 1

    await agent.on_user_turn_completed(
        llm.ChatContext(),
        llm.ChatMessage(role="user", content=["இல்ல, அது Anna Arch பக்கம்"]),
    )
    assert agent.state.confirmations == 0
    assert agent.state.stage == "collecting"
    assert len(verifier.enqueued) == 1
    assert "Anna Arch" in verifier.enqueued[0]


# 4. llm_node retry: fail once -> llm_filler + llm_fallback + reply; fail twice -> llm_apology, no crash
@pytest.mark.asyncio
async def test_llm_node_retry_filler_then_apology(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from livekit.agents.voice import Agent, ModelSettings

    # Case 1: fail once, succeed on retry
    calls = {"n": 0}

    async def _fail_once(_self: Any, _ctx: Any, _tools: Any, _ms: Any):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("transient llm error")
        yield "சரி, சொல்லுங்க."

    monkeypatch.setattr(Agent.default, "llm_node", _fail_once)
    agent, sess, _v, _s, _c, _d = _make_agent(tmp_path / "once", stage="collecting", consent=True)
    chunks = [c async for c in agent.llm_node(llm.ChatContext(), [], ModelSettings())]
    assert chunks == ["சரி, சொல்லுங்க."]
    assert agent.fixed["llm_filler"] in sess.said
    rows = [json.loads(l) for l in (tmp_path / "once" / "metrics.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()]
    fb_evs = [r for r in rows if r.get("type") == "event" and r.get("name") == "llm_fallback"]
    assert len(fb_evs) == 1 and fb_evs[0]["attempt"] == 1

    # Case 2: fail twice -> llm_apology, no crash
    async def _fail_always(_self: Any, _ctx: Any, _tools: Any, _ms: Any):
        raise RuntimeError("hard llm error")
        yield ""  # pragma: no cover

    monkeypatch.setattr(Agent.default, "llm_node", _fail_always)
    agent2, sess2, _v2, _s2, _c2, _d2 = _make_agent(tmp_path / "twice", stage="collecting", consent=True)
    chunks2 = [c async for c in agent2.llm_node(llm.ChatContext(), [], ModelSettings())]
    assert chunks2 == []
    assert agent2.fixed["llm_filler"] in sess2.said
    assert agent2.fixed["llm_apology"] in sess2.said


# 5. tts _push_safe replaces filing claims, passes normal text, drops punctuation-only
def test_tts_push_safe_replaces_filing_claims(tmp_path: Path) -> None:
    agent, _sess, _v, _s, _c, _d = _make_agent(tmp_path, stage="collecting", consent=True)
    pushed: list[str] = []
    fake_stream = SimpleNamespace(push_text=lambda s: pushed.append(s))

    agent._push_safe(fake_stream, "உங்க புகார் பதிவு செய்யப்பட்டது")
    agent._push_safe(fake_stream, "எந்த இடத்தில் பிரச்சனை?")
    agent._push_safe(fake_stream, " ... — ! ? ")

    assert len(pushed) == 2
    assert pushed[0].strip() == agent.fixed["filing_safe"]
    assert pushed[1].strip() == "எந்த இடத்தில் பிரச்சனை?"


# 6. Timers: consent backstop before/after consent and max_duration after consent
@pytest.mark.asyncio
async def test_timers_consent_backstop_and_max_duration(tmp_path: Path) -> None:
    fast_rt = {"consent": {"backstop_s": 0.05}, "silence": {"max_call_duration_s": 0.1}}

    # (a) Backstop before consent -> declined, exactly 1 close event
    a1, _s1, _v1, st1, _c1, d1 = _make_agent(tmp_path / "a", stage="consent", consent=False, runtime=fast_rt)
    a1.start_timers()
    assert a1._consent_timer is not None
    await asyncio.wait_for(a1._consent_timer, timeout=1.0)
    a1.cancel_timers()
    assert a1._closing is True and d1 == [True]
    assert st1.count_drafts(a1.state.call_id) == 0
    r1 = [json.loads(l) for l in (tmp_path / "a" / "metrics.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()]
    assert len([r for r in r1 if r.get("type") == "event" and r.get("name") == "close"]) == 1
    assert [r for r in r1 if r.get("type") == "call_summary"][-1]["outcome"] == "declined"

    # (b) Backstop after consent -> no close
    rt_no_max = {"consent": {"backstop_s": 0.05}, "silence": {"max_call_duration_s": 5.0}}
    a2, _s2, _v2, _st2, _c2, d2 = _make_agent(tmp_path / "b", stage="consent", consent=False, runtime=rt_no_max)
    a2.start_timers()
    await a2._grant_consent(source="yes", matched="yes_phrase", n_tokens=1)
    await asyncio.sleep(0.08)
    assert a2._closing is False and d2 == []
    a2.cancel_timers()

    # (c) Max duration after consent -> incomplete, draft persisted unsealed, exactly 1 close event
    a3, _s3, _v3, st3, _c3, d3 = _make_agent(tmp_path / "c", stage="collecting", consent=True, runtime=fast_rt)
    a3.state.issue_spoken = "குப்பை அள்ளல"
    a3.state.rev = 1
    a3.start_timers()
    assert a3._max_dur_timer is not None
    await asyncio.wait_for(a3._max_dur_timer, timeout=1.0)
    a3.cancel_timers()
    assert a3._closing is True and d3 == [True]
    rec3 = st3.get(a3.state.call_id)
    assert rec3 is not None and rec3.sealed is False
    r3 = [json.loads(l) for l in (tmp_path / "c" / "metrics.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()]
    assert len([r for r in r3 if r.get("type") == "event" and r.get("name") == "close"]) == 1
    assert [r for r in r3 if r.get("type") == "call_summary"][-1]["outcome"] == "incomplete"


# 7. stt_node scrubs PII, flags P0 from raw text, and interrupts on interim stop cue
@pytest.mark.asyncio
async def test_stt_node_scrubs_flags_p0_and_stop_cue(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from livekit.agents import stt
    from livekit.agents.voice import Agent, ModelSettings

    events = [
        stt.SpeechEvent(
            type=stt.SpeechEventType.INTERIM_TRANSCRIPT,
            alternatives=[stt.SpeechData(language="ta-IN", text="நிறுத்துங்க")],
        ),
        stt.SpeechEvent(
            type=stt.SpeechEventType.FINAL_TRANSCRIPT,
            alternatives=[stt.SpeechData(language="ta-IN", text="என் நம்பர் 9840123456, தெருவிளக்கு எரியல")],
        ),
        stt.SpeechEvent(
            type=stt.SpeechEventType.FINAL_TRANSCRIPT,
            alternatives=[stt.SpeechData(language="ta-IN", text="அண்ணா நகர்ல தீ பிடிச்சிருக்கு, 9840123456")],
        ),
    ]

    async def _fake_stt_node(_self: Any, _audio: Any, _ms: Any):
        for ev in events:
            yield ev

    monkeypatch.setattr(Agent.default, "stt_node", _fake_stt_node)
    agent, sess, _v, _s, _c, _d = _make_agent(tmp_path, stage="collecting", consent=True)
    agent.agent_speaking = True

    async def _empty_audio():
        if False:
            yield rtc.AudioFrame(b"\x00\x00", sample_rate=16000, num_channels=1, samples_per_channel=1)

    out = [ev async for ev in agent.stt_node(_empty_audio(), ModelSettings())]
    assert len(out) == 3
    assert sess.interrupted == 1
    assert "9840123456" not in out[1].alternatives[0].text
    assert "9840123456" not in out[2].alternatives[0].text
    assert agent._pending_p0 is not None
    assert agent._pending_p0.rule_code == "P0_FIRE_EXPLOSION"


# 8. Fixed-say paths (nudge, close, P0, seal) all pass a SpeechHandle to expect_fixed_reply
@pytest.mark.asyncio
async def test_say_paths_record_fixed_kind(tmp_path: Path) -> None:
    from primitives.safety_guard import SafetyVerdict

    def _spy(agent: NammaKuralAgent) -> list[dict[str, Any]]:
        calls: list[dict[str, Any]] = []
        orig = agent.metrics.expect_fixed_reply

        def _wrapped(kind: str = "fixed", *, cached_audio: bool = False, cached_chars: int = 0, handle: Any = None) -> None:
            calls.append({"kind": kind, "handle": handle})
            orig(kind, cached_audio=cached_audio, cached_chars=cached_chars, handle=handle)

        agent.metrics.expect_fixed_reply = _wrapped  # type: ignore[method-assign]
        return calls

    # Nudge
    a_nudge, *_ = _make_agent(tmp_path / "nudge", stage="collecting", consent=True)
    c_nudge = _spy(a_nudge)
    await a_nudge._handle_user_away()
    assert len(c_nudge) == 1 and c_nudge[0]["kind"] == "fixed" and getattr(c_nudge[0]["handle"], "id", None)

    # Close
    a_close, *_ = _make_agent(tmp_path / "close", stage="consent", consent=False)
    c_close = _spy(a_close)
    await a_close._close_call("goodbye_declined", "declined", "declined_word")
    assert len(c_close) == 1 and c_close[0]["kind"] == "fixed" and getattr(c_close[0]["handle"], "id", None)

    # P0
    a_p0, *_ = _make_agent(tmp_path / "p0", stage="collecting", consent=True)
    c_p0 = _spy(a_p0)
    verdict = SafetyVerdict(
        triggered=True, priority="P0", rule_code="P0_FIRE_EXPLOSION",
        guidance_id="guidance/P0_FIRE_EXPLOSION", emergency_number="101 / 112",
        spoken_response="அவசர தீ விபத்து! உடனே 101 அழைக்கவும்.",
    )
    await a_p0._play_p0_emergency(verdict)
    assert len(c_p0) == 1 and c_p0[0]["kind"] == "fixed" and getattr(c_p0[0]["handle"], "id", None)

    # Seal
    a_seal, *_ = _make_agent(tmp_path / "seal", stage="confirming", consent=True)
    a_seal.state.draft_id = "DRAFT-ABCD1234"
    a_seal.state.rev = 1
    c_seal = _spy(a_seal)
    await a_seal._fast_seal_and_finish()
    await asyncio.sleep(0.05)
    assert len(c_seal) == 1 and c_seal[0]["kind"] == "fixed" and getattr(c_seal[0]["handle"], "id", None)


# Guard: Pass 2c Commit C / updated Pass 2d (prompt loaded from data/talker_prompt.md)
def test_talker_prompt_unchanged_after_move() -> None:
    import hashlib
    from core.talker import TALKER_INSTRUCTIONS

    expected_sha256 = "044da19bbf167d56b2dc9678cfb48e3bdf743a0702e3558ea9ef4820e3c691b5"
    loaded = (DATA_DIR / "talker_prompt.md").read_text(encoding="utf-8")
    assert TALKER_INSTRUCTIONS == loaded
    assert hashlib.sha256(loaded.encode("utf-8")).hexdigest() == expected_sha256


# Pass 2d guards (Commit 1: items 1–6)

# Item 1: No turns after sealed or closed
@pytest.mark.asyncio
@pytest.mark.parametrize("stage", ["sealed", "closed"])
async def test_no_turns_after_sealed_or_closed(tmp_path: Path, stage: str) -> None:
    agent, sess, verifier, _s, _c, _d = _make_agent(tmp_path, stage=stage, consent=True)
    res = await agent.submit_text_turn("அது வந்து தெருவிளக்கு எரியல")
    assert res is None
    assert sess.generated == []
    assert verifier.enqueued == []
    assert agent._held_hesitation == ""
    assert agent._hesitation_task is None


# Item 2: Close interrupts active speech, respects playout timeout, writes 1 summary & disconnects
@pytest.mark.asyncio
async def test_close_interrupts_active_speech_and_disconnects_on_playout_timeout(tmp_path: Path) -> None:
    # (a) Consent backstop fires while an active speech handle is playing
    rt = {"consent": {"backstop_s": 0.05}, "silence": {"max_call_duration_s": 5.0, "close_playout_timeout_s": 0.1}}
    agent, sess, _v, _s, _c, disc = _make_agent(tmp_path / "a", stage="consent", consent=False, runtime=rt)
    active = _FakeSpeechHandle()
    sess.current_speech = active
    agent.agent_speaking = True
    agent.start_timers()
    await asyncio.sleep(0.1)
    agent.cancel_timers()
    # Shutdown callback calling write_call_summary() again must not write a second summary
    agent.metrics.write_call_summary()
    assert active.interrupted is True
    assert sess.interrupted == 1
    assert agent.fixed["goodbye_declined"] in sess.said
    assert disc == [True]
    rows = [json.loads(l) for l in (tmp_path / "a" / "metrics.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()]
    summaries = [r for r in rows if r["type"] == "call_summary"]
    assert len(summaries) == 1 and summaries[0]["outcome"] == "declined"

    # (b) Goodbye handle that never finishes playing still disconnects after timeout
    rt2 = {"silence": {"close_playout_timeout_s": 0.08}}
    agent2, sess2, _v2, _s2, _c2, disc2 = _make_agent(tmp_path / "b", stage="consent", consent=False, runtime=rt2)
    sess2.hang_next_say = True
    await agent2._close_call("goodbye_declined", "declined", "consent_backstop")
    assert disc2 == [True]
    rows2 = [json.loads(l) for l in (tmp_path / "b" / "metrics.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()]
    assert len([r for r in rows2 if r["type"] == "call_summary"]) == 1


# Item 3: Consent re-ask once after 2 consecutive unclear turns, then yes grants consent
@pytest.mark.asyncio
async def test_consent_reask_after_two_unclear_turns_once_then_yes_grants(tmp_path: Path) -> None:
    agent, sess, verifier, _s, _c, _d = _make_agent(tmp_path, stage="consent", consent=False)
    ctx = llm.ChatContext()

    # 1st unclear -> LLM handles, no consent_reask yet
    await agent.on_user_turn_completed(ctx, llm.ChatMessage(role="user", content=["எங்க தெருவுல தெருவிளக்கு எரியல"]))
    assert agent.fixed["consent_reask"] not in sess.said

    # 2nd consecutive unclear -> plays fixed consent_reask once and raises StopResponse
    with pytest.raises(StopResponse):
        await agent.on_user_turn_completed(ctx, llm.ChatMessage(role="user", content=["நாலு நாளா இருட்டா இருக்கு"]))
    assert sess.said.count(agent.fixed["consent_reask"]) == 1

    # 3rd unclear -> NOT said again (LLM continues)
    await agent.on_user_turn_completed(ctx, llm.ChatMessage(role="user", content=["அண்ணா நகர் பக்கத்துல இருக்கு"]))
    assert sess.said.count(agent.fixed["consent_reask"]) == 1

    # "ஆமா" after it -> consent granted and NO pre-consent text enqueued (C1)
    with pytest.raises(StopResponse):
        await agent.on_user_turn_completed(ctx, llm.ChatMessage(role="user", content=["ஆமா"]))
    assert agent.state.consent is True and agent.state.stage == "collecting"
    assert verifier.enqueued == []


# Item 4 (D6 / F16): Any Tamil confirmation word seals on second confirmation (or screen tap)
@pytest.mark.asyncio
async def test_second_confirmation_any_word_seals(tmp_path: Path) -> None:
    def _conf_agent(sub: str) -> tuple[NammaKuralAgent, _FakeSession, _RecordingVerifier, list[bool]]:
        ag, s, v, _st, _c, d = _make_agent(tmp_path / sub, stage="confirming", consent=True)
        ag.state.rev, ag.state.readback_rev, ag.state.confirmations = 1, 1, 0
        ag.state.issue_spoken, ag.state.landmark_spoken = "தெருவிளக்கு எரியல", "டவர் பார்க்"
        return ag, s, v, d

    # 1. "சரி" + "சரி" -> sealed (D6: any confirmation word counts on second turn)
    a1, _, v1, d1 = _conf_agent("sari_sari")
    with pytest.raises(StopResponse):
        await a1.on_user_turn_completed(llm.ChatContext(), llm.ChatMessage(role="user", content=["சரி"]))
    assert a1.state.confirmations == 1 and a1.state.stage == "confirming"
    assert "awaiting_final_confirmation=True" in a1.state.to_talker_state_block(2)
    with pytest.raises(StopResponse):
        await a1.on_user_turn_completed(llm.ChatContext(), llm.ChatMessage(role="user", content=["சரி"]))
    await asyncio.sleep(0.05)
    assert a1.state.stage == "sealed" and a1.state.confirmations == 2
    assert v1.enqueued == [] and d1 == [True]

    # 2. "சரி" + "உறுதி" -> sealed
    a2, _, _, d2 = _conf_agent("sari_uruthi")
    with pytest.raises(StopResponse):
        await a2.on_user_turn_completed(llm.ChatContext(), llm.ChatMessage(role="user", content=["சரி"]))
    with pytest.raises(StopResponse):
        await a2.on_user_turn_completed(llm.ChatContext(), llm.ChatMessage(role="user", content=["உறுதி"]))
    await asyncio.sleep(0.05)
    assert a2.state.stage == "sealed" and a2.state.confirmations == 2 and d2 == [True]

    # 3. "உறுதி" + "ஒழி" -> sealed
    a3, _, _, d3 = _conf_agent("uruthi_ozhi")
    with pytest.raises(StopResponse):
        await a3.on_user_turn_completed(llm.ChatContext(), llm.ChatMessage(role="user", content=["உறுதி"]))
    with pytest.raises(StopResponse):
        await a3.on_user_turn_completed(llm.ChatContext(), llm.ChatMessage(role="user", content=["ஒழி"]))
    await asyncio.sleep(0.05)
    assert a3.state.stage == "sealed" and a3.state.confirmations == 2 and d3 == [True]

    # 4. "சரி" + screen tap -> sealed
    a4, _, _, d4 = _conf_agent("sari_screen")
    with pytest.raises(StopResponse):
        await a4.on_user_turn_completed(llm.ChatContext(), llm.ChatMessage(role="user", content=["சரி"]))
    res = await a4.handle_control_rpc({"action": "confirm"})
    await asyncio.sleep(0.05)
    assert res["ok"] is True and a4.state.stage == "sealed" and a4.state.confirmations == 2 and d4 == [True]

    # 5. "சரி" + correction -> reset to collecting & enqueued
    a5, _, v5, _ = _conf_agent("sari_corr")
    with pytest.raises(StopResponse):
        await a5.on_user_turn_completed(llm.ChatContext(), llm.ChatMessage(role="user", content=["சரி"]))
    await a5.on_user_turn_completed(llm.ChatContext(), llm.ChatMessage(role="user", content=["இல்ல, அது Anna Arch"]))
    assert a5.state.confirmations == 0 and a5.state.stage == "collecting" and len(v5.enqueued) == 1


# Item 5: Hold text when ready_for_readback; drop if read_back tool arrives, release otherwise
@pytest.mark.asyncio
async def test_llm_node_drops_text_before_read_back_and_releases_without_tool(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from livekit.agents.voice import Agent, ModelSettings

    agent, *_ = _make_agent(tmp_path, stage="collecting", consent=True)
    agent.state.issue_spoken = "தெருவிளக்கு எரியல"
    agent.state.landmark_spoken = "டவர் பார்க்"

    # (a) Text followed by read_back tool call -> held text dropped, only tool call yielded
    tc = llm.FunctionToolCall(call_id="c1", name="read_back", arguments="{}")
    stream_with_tool = [
        llm.ChatChunk(id="1", delta=llm.ChoiceDelta(role="assistant", content="சரி, சுருக்கமா சொல்றேன். ")),
        llm.ChatChunk(id="2", delta=llm.ChoiceDelta(role="assistant", tool_calls=[tc])),
    ]

    async def _stream_tool(_self: Any, _ctx: Any, _tools: Any, _ms: Any):
        for ch in stream_with_tool:
            yield ch

    monkeypatch.setattr(Agent.default, "llm_node", _stream_tool)
    out_tool = [ch async for ch in agent.llm_node(llm.ChatContext(), [], ModelSettings())]
    emitted_text = "".join((c if isinstance(c, str) else ((c.delta.content or "") if c.delta else "")) for c in out_tool)
    emitted_calls = [t.name for c in out_tool if getattr(c, "delta", None) and c.delta.tool_calls for t in c.delta.tool_calls]
    assert emitted_text == ""
    assert emitted_calls == ["read_back"]

    # (b) Text only (no tool call) -> held text released at end of stream
    stream_text_only = [
        llm.ChatChunk(id="3", delta=llm.ChoiceDelta(role="assistant", content="GCC PGRS போர்டலில் ")),
        llm.ChatChunk(id="4", delta=llm.ChoiceDelta(role="assistant", content="சமர்ப்பிக்கலாம்.")),
    ]

    async def _stream_only_text(_self: Any, _ctx: Any, _tools: Any, _ms: Any):
        for ch in stream_text_only:
            yield ch

    monkeypatch.setattr(Agent.default, "llm_node", _stream_only_text)
    out_text = [ch async for ch in agent.llm_node(llm.ChatContext(), [], ModelSettings())]
    emitted_text2 = "".join((c if isinstance(c, str) else ((c.delta.content or "") if c.delta else "")) for c in out_text)
    assert emitted_text2 == "GCC PGRS போர்டலில் சமர்ப்பிக்கலாம்."


# Item 6: read_back() only allowed in collecting or confirming
@pytest.mark.asyncio
@pytest.mark.parametrize("stage", ["consent", "sealed", "closed"])
async def test_read_back_refused_outside_collecting_or_confirming(tmp_path: Path, stage: str) -> None:
    agent, sess, _v, _s, _c, _d = _make_agent(tmp_path, stage=stage, consent=(stage != "consent"))
    agent.state.issue_spoken = "தெருவிளக்கு எரியல"
    agent.state.landmark_spoken = "டவர் பார்க்"
    res = await agent.read_back()
    assert res.reply_required is True
    assert agent.state.stage == stage
    assert sess.said == []


# Guard: Pass 2d Commit 2 (NK_DEV_TRACE=1 local transcript dump — off by default, privacy unchanged)
@pytest.mark.asyncio
async def test_dev_trace_off_by_default_and_pre_consent_isolated_when_on(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from livekit.agents import stt
    from livekit.agents.voice import Agent, ModelSettings

    async def _empty_audio():
        if False:
            yield rtc.AudioFrame(b"\x00\x00", sample_rate=16000, num_channels=1, samples_per_channel=1)

    raw_user = "ரகசிய புகார் 9840123456"
    agent_line = "உங்கள் புகாரை வரைவாக குறித்துக்கொள்ளலாமா?"

    async def _fake_stt(_self: Any, _audio: Any, _ms: Any):
        yield stt.SpeechEvent(
            type=stt.SpeechEventType.FINAL_TRANSCRIPT,
            alternatives=[stt.SpeechData(language="ta-IN", text=raw_user)],
        )

    monkeypatch.setattr(Agent.default, "stt_node", _fake_stt)

    # 1. Off by default -> nothing written under dev_off
    monkeypatch.delenv("NK_DEV_TRACE", raising=False)
    dev_off = tmp_path / "dev_off"
    monkeypatch.setenv("NK_DEV_TRACE_DIR", str(dev_off))
    a_off, *_ = _make_agent(tmp_path / "off", stage="consent", consent=False)
    _ = [ev async for ev in a_off.stt_node(_empty_audio(), ModelSettings())]
    a_off.metrics.on_conversation_item_added(
        SimpleNamespace(item=SimpleNamespace(id="a0", type="message", role="assistant", text_content=agent_line, interrupted=False, metrics={}))
    )
    assert not dev_off.exists()

    # 2. NK_DEV_TRACE=1 -> pre-consent writes no dev trace file, and never metrics.jsonl or SQLite
    monkeypatch.setenv("NK_DEV_TRACE", "1")
    dev_on = tmp_path / "dev_on"
    monkeypatch.setenv("NK_DEV_TRACE_DIR", str(dev_on))
    a_on, _sess, _v, store, _c, _d = _make_agent(tmp_path / "on", stage="consent", consent=False)
    stt_out = [ev async for ev in a_on.stt_node(_empty_audio(), ModelSettings())]
    await a_on.on_user_turn_completed(llm.ChatContext(), llm.ChatMessage(role="user", content=[stt_out[0].alternatives[0].text]))
    a_on.metrics.on_conversation_item_added(
        SimpleNamespace(item=SimpleNamespace(id="u1", type="message", role="user", text_content=stt_out[0].alternatives[0].text, metrics={}))
    )
    a_on.metrics.on_conversation_item_added(
        SimpleNamespace(item=SimpleNamespace(id="a1", type="message", role="assistant", text_content=agent_line, interrupted=False, metrics={}))
    )

    trace_file = dev_on / f"{a_on.state.call_id}.log"
    assert not trace_file.exists()

    metrics_txt = (tmp_path / "on" / "metrics.jsonl").read_text(encoding="utf-8")
    assert "ரகசிய" not in metrics_txt
    assert "9840123456" not in metrics_txt
    assert "குறித்துக்கொள்ளலாமா" not in metrics_txt
    assert store.count_drafts(a_on.state.call_id) == 0







