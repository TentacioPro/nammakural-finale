"""Pass 2e deterministic tests (spec 17, one section per item)."""
from __future__ import annotations

import asyncio
import base64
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
from fastapi.testclient import TestClient
from livekit import rtc
from livekit.agents import llm, stt
from livekit.agents.llm import StopResponse
from livekit.agents.voice import Agent, ModelSettings

import api
from core.metrics import CallRecorder, MetricsLogger, prune_old_recordings
from core.state import CivicRouter, DraftState, detect_consent_detail, load_locale, load_runtime, norm_text
from core.verifier import SidecarVerifier
from primitives.dedup_store import DedupStore
from primitives.draft_store import SQLiteDraftStore
from primitives.privacy_firewall import PrivacyConfig, PrivacyFirewall
from tests.test_pass2_guards import _FakeSession, _FakeSpeechHandle, _RecordingVerifier, _make_agent

ROOT = Path(__file__).resolve().parent.parent


# ---------------------------------------------------------------------------
# Item 1 (F4): Dev transcript trace: explicit file, scrubbed, post-consent, retention
# ---------------------------------------------------------------------------


def test_dev_compose_is_explicit_not_override() -> None:
    assert not (ROOT / "docker-compose.override.yml").exists()
    dev_file = ROOT / "docker-compose.dev.yml"
    assert dev_file.is_file()
    assert "NK_DEV_TRACE" in dev_file.read_text(encoding="utf-8")
    assert "NK_DEV_" not in (ROOT / "docker-compose.yml").read_text(encoding="utf-8")


@pytest.mark.asyncio
async def test_dev_trace_scrubbed_and_post_consent_only(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    async def _empty_audio():
        if False:
            yield rtc.AudioFrame(b"\x00\x00", sample_rate=16000, num_channels=1, samples_per_channel=1)

    current_text = "ரகசிய புகார் 9840123456"

    async def _fake_stt(_self: Any, _audio: Any, _ms: Any):
        yield stt.SpeechEvent(
            type=stt.SpeechEventType.FINAL_TRANSCRIPT,
            alternatives=[stt.SpeechData(language="ta-IN", text=current_text)],
        )

    monkeypatch.setattr(Agent.default, "stt_node", _fake_stt)
    dev_dir = tmp_path / "dev"
    monkeypatch.setenv("NK_DEV_TRACE", "1")
    monkeypatch.setenv("NK_DEV_TRACE_DIR", str(dev_dir))

    agent, *_ = _make_agent(tmp_path / "agent", stage="consent", consent=False)
    trace_file = dev_dir / f"{agent.state.call_id}.log"

    _ = [ev async for ev in agent.stt_node(_empty_audio(), ModelSettings())]
    assert not trace_file.exists()

    agent.state.consent = True
    agent.state.stage = "collecting"
    current_text = "என் நம்பர் 9840123456 தெருவிளக்கு எரியல"
    _ = [ev async for ev in agent.stt_node(_empty_audio(), ModelSettings())]

    assert trace_file.is_file()
    rows = [json.loads(line) for line in trace_file.read_text(encoding="utf-8").splitlines() if line.strip()]
    assert len(rows) == 1
    assert rows[0]["who"] == "user"
    assert "9840123456" not in rows[0]["text"]


def test_prune_removes_old_files_and_dirs(tmp_path: Path) -> None:
    now = time.time()
    old_dir = tmp_path / "old-call"
    old_dir.mkdir()
    (old_dir / "caller.wav").write_bytes(b"RIFF")
    old_file = tmp_path / "old-call.log"
    old_file.write_text("old\n", encoding="utf-8")

    fresh_dir = tmp_path / "fresh-call"
    fresh_dir.mkdir()
    fresh_file = tmp_path / "fresh-call.log"
    fresh_file.write_text("fresh\n", encoding="utf-8")

    old_ts = now - 3 * 86400
    os.utime(old_dir, (old_ts, old_ts))
    os.utime(old_file, (old_ts, old_ts))

    deleted = prune_old_recordings(tmp_path, 2, now=now)
    assert deleted == 2
    assert not old_dir.exists()
    assert not old_file.exists()
    assert fresh_dir.exists()
    assert fresh_file.exists()


# ---------------------------------------------------------------------------
# Item 2 (F5): Internal drafts loopback-only; server-chosen room & identity
# ---------------------------------------------------------------------------


def _decode_jwt_payload(token: str) -> dict[str, Any]:
    part = token.split(".")[1]
    padded = part + "=" * (-len(part) % 4)
    return json.loads(base64.urlsafe_b64decode(padded))


def test_internal_drafts_refuses_private_ip_without_dev_flag(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("NK_DEV_HARNESS", raising=False)
    monkeypatch.setattr(api, "DB_PATH", str(tmp_path / "t.db"))
    assert TestClient(api.app, client=("172.18.0.5", 50000)).get("/v1/internal/drafts/nk-x").status_code == 403
    assert TestClient(api.app, client=("127.0.0.1", 50000)).get("/v1/internal/drafts/nk-x").status_code == 200


def test_internal_drafts_private_ip_allowed_with_dev_flag(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NK_DEV_HARNESS", "1")
    monkeypatch.setattr(api, "DB_PATH", str(tmp_path / "t.db"))
    assert TestClient(api.app, client=("172.18.0.5", 50000)).get("/v1/internal/drafts/nk-x").status_code == 200


def test_public_calls_ignores_client_room_identity_agent(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("NK_DEV_HARNESS", raising=False)
    res = TestClient(api.app, client=("127.0.0.1", 50000)).post(
        "/v1/public/calls",
        json={"room_name": "test-x", "identity": "me", "agent_id": "other"},
    )
    assert res.status_code == 200
    body = res.json()
    assert body["room_name"].startswith("nk-")
    assert body["identity"].startswith("citizen-")
    claims = _decode_jwt_payload(body["token"])
    assert claims.get("roomConfig", {}).get("agents", [{}])[0].get("agentName") == api.DEFAULT_AGENT


def test_public_calls_honours_client_room_with_dev_flag(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NK_DEV_HARNESS", "1")
    res = TestClient(api.app, client=("127.0.0.1", 50000)).post(
        "/v1/public/calls",
        json={"room_name": "test-x", "identity": "me", "agent_id": "other"},
    )
    assert res.status_code == 200
    body = res.json()
    assert body["room_name"] == "test-x"
    assert body["identity"] == "me"


# ---------------------------------------------------------------------------
# Item 3 (F6): Hesitation fallback goes through the turn logic
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_hesitation_fallback_grants_held_consent(tmp_path: Path) -> None:
    rt = {"hesitation": {"max_words": 4, "wait_s": 0.05}}
    agent, sess, _v, _s, _c, _d = _make_agent(tmp_path, stage="consent", consent=False, runtime=rt)
    with pytest.raises(StopResponse):
        await agent.on_user_turn_completed(llm.ChatContext(), llm.ChatMessage(role="user", content=["ஆமா அது வந்து"]))
    t = agent._hesitation_task
    assert t is not None
    await t

    assert not t.cancelled()
    assert agent.state.consent is True
    assert agent.state.stage == "collecting"
    rows = [json.loads(line) for line in (tmp_path / "metrics.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()]
    consent_evs = [r for r in rows if r.get("type") == "event" and r.get("name") == "consent_decision"]
    assert len(consent_evs) == 1 and consent_evs[0]["result"] == "yes"
    assert len(sess.generated) == 1


@pytest.mark.asyncio
async def test_hesitation_fallback_enqueues_held_landmark(tmp_path: Path) -> None:
    rt = {"hesitation": {"max_words": 4, "wait_s": 0.05}}
    agent, sess, verifier, _s, _c, _d = _make_agent(tmp_path, stage="collecting", consent=True, runtime=rt)
    agent.metrics.note_stt_turn_timing(speech_end_at=100.0, final_at=100.3)
    with pytest.raises(StopResponse):
        await agent.on_user_turn_completed(llm.ChatContext(), llm.ChatMessage(role="user", content=["டவர் பார்க் அந்த"]))
    t = agent._hesitation_task
    assert t is not None
    await t

    assert verifier.enqueued == ["டவர் பார்க் அந்த"]
    assert len(sess.generated) == 1
    assert agent._from_hesitation_fallback is False
    assert agent.metrics._last_stt_timing == (100.0, 100.3)


# ---------------------------------------------------------------------------
# Item 4 (F16): Second confirmation accepts any Tamil confirmation word (D6)
# ---------------------------------------------------------------------------


def _make_confirming_agent(tmp_path: Path):
    agent, sess, verifier, store, cards, disc = _make_agent(tmp_path, stage="confirming", consent=True)
    agent.state.rev = 1
    agent.state.readback_rev = 1
    agent.state.confirmations = 0
    agent.state.issue_spoken = "தெருவிளக்கு எரியல"
    agent.state.landmark_spoken = "டவர் பார்க்"
    return agent, sess, verifier, store, cards, disc


@pytest.mark.asyncio
@pytest.mark.parametrize("word", ["ஆமாங்க", "ஏய் ஆமா", "சரி", "சரிங்க", "ok"])
async def test_dialect_yes_forms_seal_on_second_confirmation(tmp_path: Path, word: str) -> None:
    agent, _s, _v, _st, _c, disc = _make_confirming_agent(tmp_path)
    with pytest.raises(StopResponse):
        await agent.on_user_turn_completed(llm.ChatContext(), llm.ChatMessage(role="user", content=["ஆமா"]))
    assert agent.state.confirmations == 1 and agent.state.stage == "confirming"
    with pytest.raises(StopResponse):
        await agent.on_user_turn_completed(llm.ChatContext(), llm.ChatMessage(role="user", content=[word]))
    await asyncio.sleep(0.05)
    assert agent.state.stage == "sealed"
    assert agent.state.confirmations == 2
    assert disc == [True]


@pytest.mark.asyncio
@pytest.mark.parametrize("word", ["முறுதி", "முருதி"])
async def test_misheard_uruthi_seals(tmp_path: Path, word: str) -> None:
    agent, _s, _v, _st, _c, disc = _make_confirming_agent(tmp_path)
    with pytest.raises(StopResponse):
        await agent.on_user_turn_completed(llm.ChatContext(), llm.ChatMessage(role="user", content=["சரி"]))
    with pytest.raises(StopResponse):
        await agent.on_user_turn_completed(llm.ChatContext(), llm.ChatMessage(role="user", content=[word]))
    await asyncio.sleep(0.05)
    assert agent.state.stage == "sealed"
    assert agent.state.confirmations == 2
    assert disc == [True]


@pytest.mark.asyncio
@pytest.mark.parametrize("word", ["தப்பு", "இல்ல", "நிறுத்துங்க"])
async def test_correction_or_no_word_never_counts(tmp_path: Path, word: str) -> None:
    agent, _s, _v, _st, _c, disc = _make_confirming_agent(tmp_path)
    with pytest.raises(StopResponse):
        await agent.on_user_turn_completed(llm.ChatContext(), llm.ChatMessage(role="user", content=["ஆமா"]))
    assert agent.state.confirmations == 1
    await agent.on_user_turn_completed(llm.ChatContext(), llm.ChatMessage(role="user", content=[word]))
    assert agent.state.confirmations == 0
    assert agent.state.stage == "collecting"
    assert disc == []


@pytest.mark.asyncio
async def test_one_turn_counts_once(tmp_path: Path) -> None:
    agent, _s, _v, _st, _c, disc = _make_confirming_agent(tmp_path)
    with pytest.raises(StopResponse):
        await agent.on_user_turn_completed(llm.ChatContext(), llm.ChatMessage(role="user", content=["ஆமா ஆமா"]))
    assert agent.state.confirmations == 1
    assert agent.state.stage == "confirming"
    assert disc == []


@pytest.mark.asyncio
async def test_edit_resets_confirmations(tmp_path: Path) -> None:
    agent, _s, _v, _st, _c, _d = _make_confirming_agent(tmp_path)
    with pytest.raises(StopResponse):
        await agent.on_user_turn_completed(llm.ChatContext(), llm.ChatMessage(role="user", content=["ஆமா"]))
    assert agent.state.confirmations == 1
    agent.state.apply_extraction(landmark_spoken="Anna Arch")
    assert agent.state.confirmations == 0
    assert agent.state.stage == "collecting"


def test_confirmation_words_do_not_collide() -> None:
    locale = load_locale()
    cw = locale.get("consent_words") or {}
    no_set = {norm_text(x) for x in (cw.get("no") or cw.get(False) or [])}
    stop_set = {norm_text(x) for x in (locale.get("stop_cues") or [])}
    forbidden_tokens = {"தப்பு", "இல்ல", "இல்லை", "வேண்டாம்"}
    for phrase in locale.get("readback_accept_phrases") or []:
        n = norm_text(phrase)
        assert n not in no_set, f"collides with consent_words.no: {phrase}"
        assert n not in stop_set, f"collides with stop_cues: {phrase}"
        assert not (set(n.split()) & forbidden_tokens), f"contains forbidden token: {phrase}"


# ---------------------------------------------------------------------------
# Item 5 (F10): Verifier loop guard and 4 s timeout from runtime.yaml
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_verifier_loop_survives_exception(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    locale = load_locale()
    router = CivicRouter()
    fw = PrivacyFirewall(PrivacyConfig.from_locale(locale))
    state = DraftState(call_id="ver-guard-1", consent=True, stage="collecting")
    metrics = MetricsLogger(tmp_path / "metrics.jsonl", fw, state)
    store = SQLiteDraftStore(":memory:")
    dedup = DedupStore(":memory:")

    async def _noop_card(_c: dict[str, Any]) -> None:
        return None

    orig_route = router.route
    calls = {"n": 0}

    def _flaky_route(*args: Any, **kwargs: Any):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("caller secret டவர் பார்க்")
        return orig_route(*args, **kwargs)

    monkeypatch.setattr(router, "route", _flaky_route)
    verifier = SidecarVerifier(
        state=state, router=router, store=store, dedup=dedup,
        publish_card=_noop_card, api_key="", metrics=metrics,
    )
    with caplog.at_level(logging.WARNING, logger="nammakural.verifier"):
        verifier.start()
        verifier.enqueue("a")
        verifier.enqueue("b")
        await verifier.wait_idle(1.0)
        idle_after = verifier.is_idle()
        await verifier.flush_and_close()

    assert idle_after is True
    rows = [json.loads(line) for line in (tmp_path / "metrics.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()]
    ver_rows = [r for r in rows if r.get("type") == "event" and r.get("name") == "verifier_result"]
    assert len(ver_rows) == 2
    assert ver_rows[0]["error"] == "loop:RuntimeError"
    assert ver_rows[1]["error"] is None
    assert "டவர் பார்க்" not in caplog.text
    assert "caller secret" not in caplog.text


@pytest.mark.asyncio
async def test_verifier_timeout_from_runtime() -> None:
    rt = load_runtime()
    assert rt["verifier"]["http_timeout_s"] == 4.0
    router = CivicRouter()
    state = DraftState(call_id="ver-timeout-1", consent=True, stage="collecting")

    async def _noop_card(_c: dict[str, Any]) -> None:
        return None

    verifier = SidecarVerifier(
        state=state, router=router, store=SQLiteDraftStore(":memory:"), dedup=DedupStore(":memory:"),
        publish_card=_noop_card, api_key="", timeout_s=4.0,
    )
    try:
        assert verifier._client.timeout.read == 4.0
    finally:
        await verifier._client.aclose()


# ---------------------------------------------------------------------------
# Item 6 (F9): Widen the read-back text hold
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_hold_on_while_verifier_busy_then_read_back_drops_text(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    agent, *_ = _make_agent(tmp_path, stage="collecting", consent=True)
    agent.state.issue_spoken = "தெருவிளக்கு எரியல"
    agent.state.landmark_spoken = ""
    agent.verifier._idle.clear()

    tc = llm.FunctionToolCall(call_id="rb1", name="read_back", arguments="{}")
    stream = [
        llm.ChatChunk(id="1", delta=llm.ChoiceDelta(role="assistant", content="சரி, ")),
        llm.ChatChunk(id="2", delta=llm.ChoiceDelta(role="assistant", content="சுருக்கமா சொல்றேன். ")),
        llm.ChatChunk(id="3", delta=llm.ChoiceDelta(role="assistant", tool_calls=[tc])),
    ]

    async def _fake_llm(_self: Any, _ctx: Any, _tools: Any, _ms: Any):
        for ch in stream:
            yield ch

    monkeypatch.setattr(Agent.default, "llm_node", _fake_llm)
    out = [ch async for ch in agent.llm_node(llm.ChatContext(), [], ModelSettings())]
    emitted_text = "".join((c if isinstance(c, str) else ((c.delta.content or "") if c.delta else "")) for c in out)
    emitted_calls = [t.name for c in out if getattr(c, "delta", None) and c.delta.tool_calls for t in c.delta.tool_calls]
    assert emitted_text == ""
    assert emitted_calls == ["read_back"]


@pytest.mark.asyncio
async def test_hold_released_when_verifier_idles_with_slot_still_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    agent, *_ = _make_agent(tmp_path, stage="collecting", consent=True)
    agent.state.issue_spoken = "தெருவிளக்கு எரியல"
    agent.state.landmark_spoken = ""
    agent.verifier._idle.clear()

    async def _fake_llm(_self: Any, _ctx: Any, _tools: Any, _ms: Any):
        yield llm.ChatChunk(id="1", delta=llm.ChoiceDelta(role="assistant", content="இடம் "))
        agent.verifier._idle.set()
        yield llm.ChatChunk(id="2", delta=llm.ChoiceDelta(role="assistant", content="எது?"))

    monkeypatch.setattr(Agent.default, "llm_node", _fake_llm)
    out = [ch async for ch in agent.llm_node(llm.ChatContext(), [], ModelSettings())]
    emitted_text = "".join((c if isinstance(c, str) else ((c.delta.content or "") if c.delta else "")) for c in out)
    emitted_calls = [t.name for c in out if getattr(c, "delta", None) and c.delta.tool_calls for t in c.delta.tool_calls]
    assert emitted_text == "இடம் எது?"
    assert emitted_calls == []


@pytest.mark.asyncio
async def test_hold_cap_does_not_release_unchecked_model_text(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    rt = {"read_back": {"text_hold_max_s": 0.05}}
    agent, *_ = _make_agent(tmp_path, stage="collecting", consent=True, runtime=rt)
    agent.state.issue_spoken = "தெருவிளக்கு எரியல"
    agent.state.landmark_spoken = ""
    agent.verifier._idle.clear()

    seen: list[str] = []
    held_initially = False
    released_before_end = False

    async def _fake_llm(_self: Any, _ctx: Any, _tools: Any, _ms: Any):
        nonlocal held_initially, released_before_end
        yield llm.ChatChunk(id="1", delta=llm.ChoiceDelta(role="assistant", content="முதல் "))
        held_initially = len(seen) == 0
        await asyncio.sleep(0.1)
        yield llm.ChatChunk(id="2", delta=llm.ChoiceDelta(role="assistant", content="இரண்டாம் "))
        released_before_end = len(seen) >= 2
        yield llm.ChatChunk(id="3", delta=llm.ChoiceDelta(role="assistant", content="மூன்றாம்"))

    monkeypatch.setattr(Agent.default, "llm_node", _fake_llm)
    async for ch in agent.llm_node(llm.ChatContext(), [], ModelSettings()):
        txt = ch if isinstance(ch, str) else ((ch.delta.content or "") if getattr(ch, "delta", None) else "")
        if txt:
            seen.append(txt)
    assert held_initially is True
    assert released_before_end is False
    assert "".join(seen) == "முதல் இரண்டாம் மூன்றாம்"


# ---------------------------------------------------------------------------
# Item 7 (F8): Preemptive generation on; rewrite turn_ctx only on state change
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_preemptive_kept_when_hook_changes_no_state(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def _empty_llm(_self: Any, _ctx: Any, _tools: Any, _ms: Any):
        if False:
            yield ""

    monkeypatch.setattr(Agent.default, "llm_node", _empty_llm)
    agent, _s, verifier, _st, _c, _d = _make_agent(tmp_path, stage="collecting", consent=True)
    agent.state.issue_spoken = "தெருவிளக்கு எரியல"
    agent.state.landmark_spoken = ""
    agent.state.last_turn_extraction_pending = True

    pre_ctx = llm.ChatContext([llm.ChatMessage(id="p1", role="user", content=["டவர் பார்க்"])])
    async for _ in agent.llm_node(pre_ctx, [], ModelSettings()):
        pass

    turn_ctx = llm.ChatContext([llm.ChatMessage(id="u1", role="user", content=["டவர் பார்க்"])])
    snap = turn_ctx.copy()
    await agent.on_user_turn_completed(turn_ctx, llm.ChatMessage(id="u1", role="user", content=["டவர் பார்க்"]))

    assert verifier.enqueued == ["டவர் பார்க்"]
    assert turn_ctx.is_equivalent(snap)


@pytest.mark.asyncio
async def test_preemptive_dropped_when_hook_changes_state(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def _empty_llm(_self: Any, _ctx: Any, _tools: Any, _ms: Any):
        if False:
            yield ""

    monkeypatch.setattr(Agent.default, "llm_node", _empty_llm)
    agent, *_ = _make_agent(tmp_path, stage="consent", consent=False)

    pre_ctx = llm.ChatContext([llm.ChatMessage(id="p1", role="user", content=["ஆமா, தெருவிளக்கு எரியல"])])
    async for _ in agent.llm_node(pre_ctx, [], ModelSettings()):
        pass

    turn_ctx = llm.ChatContext([llm.ChatMessage(id="u1", role="user", content=["ஆமா, தெருவிளக்கு எரியல"])])
    snap = turn_ctx.copy()
    await agent.on_user_turn_completed(turn_ctx, llm.ChatMessage(id="u1", role="user", content=["ஆமா, தெருவிளக்கு எரியல"]))

    assert agent.state.consent is True
    assert not turn_ctx.is_equivalent(snap)
    sys_msgs = [it.text_content or "" for it in turn_ctx.items if getattr(it, "role", None) == "system"]
    assert any("stage=collecting" in m for m in sys_msgs)


def test_preemptive_flag_on_in_runtime() -> None:
    assert load_runtime()["stt"]["preemptive_generation"] is True


# ---------------------------------------------------------------------------
# Item 8 (F17): Pad agent.wav with silence so it has a timeline
# ---------------------------------------------------------------------------


def test_agent_track_padded_to_wall_clock(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    now = [100.0]
    monkeypatch.setattr("core.metrics.time.time", lambda: now[0])
    rec = CallRecorder(tmp_path, "call-pad", enabled=True)
    rec.start()
    frame = rtc.AudioFrame(
        (np.ones(320, dtype=np.int16) * 500).tobytes(), sample_rate=16000, num_channels=1, samples_per_channel=320
    )
    now[0] = 100.02
    rec.write_agent(frame)
    now[0] = 102.02
    rec.write_agent(frame)
    path, _ = rec.close()
    assert path is not None
    with wave.open(str(Path(path) / "agent.wav"), "rb") as wf:
        dur = wf.getnframes() / wf.getframerate()
    assert abs(dur - 2.02) <= 0.03


def test_caller_track_not_padded_when_continuous(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    now = [100.0]
    monkeypatch.setattr("core.metrics.time.time", lambda: now[0])
    rec = CallRecorder(tmp_path, "call-cont", enabled=True)
    rec.start()
    frame = rtc.AudioFrame(
        (np.ones(320, dtype=np.int16) * 500).tobytes(), sample_rate=16000, num_channels=1, samples_per_channel=320
    )
    for i in range(1, 51):
        now[0] = 100.0 + i * 0.02
        rec.write_caller(frame)
    path, _ = rec.close()
    assert path is not None
    with wave.open(str(Path(path) / "caller.wav"), "rb") as wf:
        dur = wf.getnframes() / wf.getframerate()
    assert abs(dur - 1.00) <= 0.03


# ---------------------------------------------------------------------------
# Item 9 (F17): Log the consent matcher's reason, without the words
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_consent_unclear_reason_never_null_and_wordless(tmp_path: Path) -> None:
    agent, *_ = _make_agent(tmp_path, stage="consent", consent=False)
    turns = [
        "வணக்கம் தெருவுல விளக்கு எரியல",
        "அண்ணா நகர்ல ஆமா தெருவிளக்கு எரியல",
        "हा",
    ]
    await agent.on_user_turn_completed(llm.ChatContext(), llm.ChatMessage(role="user", content=[turns[0]]))
    with pytest.raises(StopResponse):
        await agent.on_user_turn_completed(llm.ChatContext(), llm.ChatMessage(role="user", content=[turns[1]]))
    await agent.on_user_turn_completed(llm.ChatContext(), llm.ChatMessage(role="user", content=[turns[2]]))

    raw_metrics = (tmp_path / "metrics.jsonl").read_text(encoding="utf-8")
    rows = [json.loads(line) for line in raw_metrics.splitlines() if line.strip()]
    evs = [r for r in rows if r.get("type") == "event" and r.get("name") == "consent_decision"]
    assert len(evs) == 3
    assert [e["matched"] for e in evs] == ["no_list_hit", "no_list_hit", "no_list_hit"]
    assert [e["hit_inside"] for e in evs] == ["none", "yes", "none"]
    assert [e["script"] for e in evs] == ["ta", "ta", "other"]
    for t in turns:
        for tok in t.split():
            assert tok not in raw_metrics


# ---------------------------------------------------------------------------
# Item 10 (F19): Disable LiveKit Cloud session recording (record=False)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_entrypoint_starts_session_with_record_false(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import core.agent as agent_mod
    from primitives.emergency import EmergencyAudio
    from primitives.filing_guard import FilingGuard
    from primitives.safety_guard import SafetyConfig, SafetyGuard

    captured_start: dict[str, Any] = {}
    shutdown_cbs: list[Any] = []

    class _CaptureSession:
        def __init__(self, **_kwargs: Any) -> None:
            self.output = SimpleNamespace(audio=None)

        def on(self, _event: str):
            def _reg(fn: Any) -> Any:
                return fn
            return _reg

        async def start(self, *args: Any, **kwargs: Any) -> None:
            captured_start["args"] = args
            captured_start["kwargs"] = kwargs

        def say(self, _text: str, **_kwargs: Any) -> _FakeSpeechHandle:
            return _FakeSpeechHandle()

        async def aclose(self) -> None:
            return None

    class _FakeLocalParticipant:
        async def publish_data(self, *_args: Any, **_kwargs: Any) -> None:
            return None

        def register_rpc_method(self, _name: str):
            def _reg(fn: Any) -> Any:
                return fn
            return _reg

    class _FakeRoom:
        name = "nk-f19-test"
        local_participant = _FakeLocalParticipant()

        def on(self, _event: str):
            def _reg(fn: Any) -> Any:
                return fn
            return _reg

        async def disconnect(self) -> None:
            return None

    locale = load_locale()
    runtime = load_runtime()
    runtime["recording"] = {"enabled": False, "retention_days": 30, "store_agent_track": True, "pad_tolerance_ms": 60}
    userdata = {
        "locale": locale,
        "runtime": runtime,
        "router": CivicRouter(),
        "firewall": PrivacyFirewall(PrivacyConfig.from_locale(locale)),
        "safety": SafetyGuard(SafetyConfig.from_locale(locale)),
        "filing_guard": FilingGuard.from_data(agent_mod.DATA_DIR / "filing_claims.yaml"),
        "emergency_audio": EmergencyAudio.from_manifest(agent_mod.DATA_DIR / "emergency_clips" / "manifest.json", strict=False),
        "vad": object(),
        "audio_cache": {"consent": b"\x00\x00" * 160},
        "last_prune_ts": time.time(),
    }

    class _FakeCtx:
        room = _FakeRoom()
        proc = SimpleNamespace(userdata=userdata)

        async def connect(self, **_kwargs: Any) -> None:
            return None

        def add_shutdown_callback(self, cb: Any) -> None:
            shutdown_cbs.append(cb)

    monkeypatch.setenv("SARVAM_API_KEY", "dummy-local-test-key")
    monkeypatch.setattr(agent_mod, "DB_PATH", str(tmp_path / "t.db"))
    monkeypatch.setattr(agent_mod, "METRICS_PATH", tmp_path / "metrics.jsonl")
    monkeypatch.setattr(agent_mod, "RECORDINGS_DIR", tmp_path / "rec")
    monkeypatch.setattr(agent_mod, "AgentSession", _CaptureSession)
    monkeypatch.setattr(agent_mod.sarvam, "STTRealtime", lambda **_kw: object())
    monkeypatch.setattr(agent_mod.sarvam, "LLM", lambda **_kw: object())
    monkeypatch.setattr(agent_mod, "_make_tts", lambda **_kw: object())

    await agent_mod.entrypoint(_FakeCtx())  # type: ignore[arg-type]
    for cb in shutdown_cbs:
        await cb()

    assert captured_start["kwargs"].get("record") is False


# ---------------------------------------------------------------------------
# Item 11: Consent — yes word followed by no word must not count as yes
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "text",
    [
        "சரி இல்ல",
        "ஆமா வேண்டாம்",
        "சரிங்க வேண்டாம்",
        "சம் ஆஃப் தெம் are broken",
    ],
)
def test_consent_yes_then_no_is_unclear(text: str) -> None:
    locale = load_locale()
    dec, _ = detect_consent_detail(text, locale)[:2]
    assert dec == "unclear"


def test_consent_yes_then_no_guards() -> None:
    locale = load_locale()
    assert detect_consent_detail("சரி சொல்லுங்க", locale)[0] == "yes"
    assert detect_consent_detail("சம்மதம் இல்லை", locale)[0] == "no"
    assert detect_consent_detail("சரியில்லை", locale)[0] == "unclear"
    assert detect_consent_detail("ஆமா இல்லாத தெருவிளக்கு", locale)[0] == "yes"
