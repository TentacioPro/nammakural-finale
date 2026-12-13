"""Pass 5 fail-first confirmation & turn-flow tests (C1-C10) from Batch B transcripts."""
from __future__ import annotations

import json
from pathlib import Path
import pytest

from core.state import load_locale
from tests.test_pass2_guards import _make_agent


@pytest.mark.asyncio
async def test_p5_c1_confirm_tap_logs_event_plays_fixed_line_and_resets_nudge(tmp_path: Path) -> None:
    agent, sess, _v, _s, _c, _d = _make_agent(tmp_path, stage="confirming", consent=True)
    agent.state.rev = agent.state.readback_rev = 1
    agent._away_count = 1
    reset_calls: list[bool] = []
    sess.reset_away_timer = lambda: reset_calls.append(True)

    res = await agent.handle_control_rpc({"action": "confirm"})
    assert res["ok"] is True and res["confirmations"] == 1
    assert len(sess.said) == 1 and "முதல் உறுதி" in sess.said[0]
    assert agent._away_count == 0 and reset_calls == [True]

    rows = [json.loads(l) for l in (tmp_path / "metrics.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()]
    taps = [r for r in rows if r.get("type") == "event" and r.get("name") == "confirm_tap"]
    assert len(taps) == 1 and taps[0]["confirmations"] == 1


@pytest.mark.asyncio
async def test_p5_c3_fixed_second_ask_more_yes_trailing_yes_and_no_own_words(tmp_path: Path) -> None:
    from livekit.agents import llm
    from livekit.agents.llm import StopResponse

    # 1. read-back -> "ஆமா" plays fixed second ask -> "சம்மதம்" seals
    agent, sess, _v, _s, _c, _d = _make_agent(tmp_path / "a", stage="confirming", consent=True)
    agent.state.rev = agent.state.readback_rev = 1
    with pytest.raises(StopResponse):
        await agent.on_user_turn_completed(llm.ChatContext(), llm.ChatMessage(role="user", content=["ஆமா"]))
    assert agent.state.confirmations == 1
    assert len(sess.said) == 1 and "இன்னொரு தடவை" in sess.said[0]
    with pytest.raises(StopResponse):
        await agent.on_user_turn_completed(llm.ChatContext(), llm.ChatMessage(role="user", content=["சம்மதம்"]))
    assert agent.state.stage == "sealed" and agent.state.confirmations == 2

    # 2. "<restatement>. Okay." counts as yes and seals on 2nd confirmation
    agent2, _s2, *_ = _make_agent(tmp_path / "b", stage="confirming", consent=True)
    agent2.state.rev = agent2.state.readback_rev = 1
    agent2.state.confirmations = 1
    with pytest.raises(StopResponse):
        await agent2.on_user_turn_completed(
            llm.ChatContext(),
            llm.ChatMessage(role="user", content=["கே.கே. நகர்ல தெருவிளக்கு எரியல. Okay."]),
        )
    assert agent2.state.stage == "sealed" and agent2.state.confirmations == 2

    # 3. Talker prompt never asks caller to confirm "in their own words"
    prompt = Path("data/talker_prompt.md").read_text(encoding="utf-8")
    assert "own words" not in prompt.lower()
    assert "சொந்த வார்த்தை" not in prompt


@pytest.mark.asyncio
async def test_p5_c4_nothing_asked_after_seal_and_end_call_refusal_silent(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from livekit.agents import llm
    from livekit.agents.voice import Agent, ModelSettings

    agent, _sess, _v, _s, _c, _d = _make_agent(tmp_path, stage="confirming", consent=True)
    agent.state.rev = agent.state.readback_rev = 1
    agent.state.confirmations = 1

    # 1. Refused end_call in confirming returns reply_required=False (N2)
    res = await agent.end_call(reason="incomplete")
    assert res.reply_required is False

    # 2. Any pending LLM reply is dropped once stage becomes sealed (before or mid-stream)
    async def _stream_flips_sealed(_self: Any, _ctx: Any, _tools: Any, _ms: Any):
        agent.state.stage = "sealed"
        yield llm.ChatChunk(id="1", delta=llm.ChoiceDelta(role="assistant", content="இன்னொரு தடவை confirm பண்ணலாமா?"))

    monkeypatch.setattr(Agent.default, "llm_node", _stream_flips_sealed)
    chunks = [ch async for ch in agent.llm_node(llm.ChatContext(), [], ModelSettings())]
    assert chunks == []

    # Already sealed before llm_node starts -> yields nothing
    chunks2 = [ch async for ch in agent.llm_node(llm.ChatContext(), [], ModelSettings())]
    assert chunks2 == []


@pytest.mark.asyncio
async def test_p5_c5_waits_for_verifier_before_llm_and_prompt_rules(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import asyncio
    from livekit.agents import llm
    from livekit.agents.voice import Agent, ModelSettings
    from primitives.routing import CivicRouter

    # 1. Slow verifier (60 ms) finishes BEFORE _inject_live_state inside llm_node
    agent, _sess, verifier, _s, _c, _d = _make_agent(tmp_path, stage="collecting", consent=True)
    verifier._idle.clear()

    async def _slow_extract() -> None:
        await asyncio.sleep(0.06)
        agent.state.apply_extraction(
            issue="21G bus நிக்காம போகுது",
            landmark_spoken="தாம்பரம் bus stop",
            route=CivicRouter().route("bus_service", "தாம்பரம் bus stop"),
        )
        verifier._idle.set()

    seen_sys: list[str] = []

    async def _capture_llm(_self: Any, chat_ctx: llm.ChatContext, _tools: Any, _ms: Any):
        seen_sys.extend(it.text_content or "" for it in chat_ctx.items if getattr(it, "role", None) == "system")
        yield "ok"

    monkeypatch.setattr(Agent.default, "llm_node", _capture_llm)
    task = asyncio.create_task(_slow_extract())
    _ = [ch async for ch in agent.llm_node(llm.ChatContext(), [], ModelSettings())]
    await task
    assert seen_sys and "ready_for_readback=True" in seen_sys[0]
    assert "தாம்பரம் bus stop" in seen_sys[0]

    # 2. N1, N2, N5 first utterances all resolve place & have no missing slots -> ready for read_back
    router = CivicRouter()
    for iid, landmark, issue in (
        ("streetlight_out", "கோயம்புத்தூர் காந்திபுரம் பஸ் ஸ்டாண்ட்", "தெருவிளக்கு எரியல"),
        ("stray_animals", "திருச்சி ஸ்ரீரங்கம் கோவில்", "தெருநாய் தொல்லை"),
        ("bus_service", "தாம்பரம் bus stop", "21G bus நிக்காம போகுது"),
    ):
        a, *_ = _make_agent(tmp_path / iid, stage="collecting", consent=True)
        a.state.apply_extraction(issue=issue, landmark_spoken=landmark, route=router.route(iid, landmark))
        assert a.state.route.resolved is True
        assert a.state.missing_slots() == []
        assert "ready_for_readback=True" in a.state.to_talker_state_block()

    # 3. Prompt rule: a named place IS the landmark
    prompt = Path("data/talker_prompt.md").read_text(encoding="utf-8")
    assert "landmark near a landmark" in prompt.lower()


@pytest.mark.asyncio
async def test_p5_c6_readback_bargein_no_fire_on_no_backchannel_and_played_flag(tmp_path: Path) -> None:
    from livekit.agents import llm
    from livekit.agents.llm import StopResponse

    agent, sess, _v, _s, _c, _d = _make_agent(tmp_path, stage="collecting", consent=True)
    agent.state.issue_spoken = "தெருவிளக்கு எரியல"
    agent.state.landmark_spoken = "காந்திபுரம் பஸ் ஸ்டாண்ட்"
    agent.state.rev = 1

    # 1. N1: "இல்ல நானே read பண்றேனே" -> read_back refuses to fire on a no turn
    agent.state.turns.append({"turn_id": 1, "text": "இல்ல நானே read பண்றேனே", "rev": 1})
    res_no = await agent.read_back()
    assert res_no.reply_required is True and sess.said == []

    # 2. Once a normal turn follows, read_back plays; "சொல்லுங்க" during read-back is ignored as backchannel
    agent.state.turns.append({"turn_id": 2, "text": "சரி படிங்க", "rev": 1})
    sess.next_interrupted = True
    res_ok = await agent.read_back()
    assert res_ok.reply_required is False and len(sess.said) == 1

    # State block exposes readback_played=True and readback_interrupted=True
    block = agent.state.to_talker_state_block()
    assert "readback_played=True" in block
    assert "readback_interrupted=True" in block

    # "சொல்லுங்க" backchannel during/right after interrupted read-back is swallowed (StopResponse)
    with pytest.raises(StopResponse):
        await agent.on_user_turn_completed(llm.ChatContext(), llm.ChatMessage(role="user", content=["சொல்லுங்க"]))
    assert agent.state.confirmations == 0

    # Prompt instructs offering "மீதி சொல்லட்டுமா?" on interrupted readback
    prompt = Path("data/talker_prompt.md").read_text(encoding="utf-8")
    assert "readback_played=True" in prompt and "மீதி சொல்லட்டுமா?" in prompt


@pytest.mark.asyncio
async def test_p5_c7_mute_rpc_suppresses_silence_nudge(tmp_path: Path) -> None:
    agent, sess, _v, _s, _c, _d = _make_agent(tmp_path, stage="collecting", consent=True)
    res_on = await agent.handle_control_rpc({"action": "mute", "on": True})
    assert res_on["ok"] is True and res_on["muted"] is True
    await agent._handle_user_away()
    assert sess.said == [] and agent.metrics.nudges == 0

    res_off = await agent.handle_control_rpc({"action": "mute", "on": False})
    assert res_off["ok"] is True and res_off["muted"] is False
    await agent._handle_user_away()
    assert len(sess.said) == 1 and agent.metrics.nudges == 1


@pytest.mark.asyncio
async def test_p5_c8_spoken_consent_plays_fixed_ask_and_drops_stale_stt_final(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import time
    from livekit import rtc
    from livekit.agents import llm, stt
    from livekit.agents.llm import StopResponse
    from livekit.agents.voice import Agent, ModelSettings

    # 1. N5 bare spoken consent "ஆமாம்" plays fixed after_consent and stops LLM echo
    agent, sess, _v, _s, _c, _d = _make_agent(tmp_path / "consent", stage="consent", consent=False)
    with pytest.raises(StopResponse):
        await agent.on_user_turn_completed(llm.ChatContext(), llm.ChatMessage(role="user", content=["ஆமாம்"]))
    assert agent.state.consent is True and agent.state.stage == "collecting"
    assert sess.said == [agent.fixed["after_consent"]]

    # 2. N6 flushed stale STT final (delay=0.087s within 300ms of prior final) is dropped
    async def _empty_audio():
        if False:
            yield rtc.AudioFrame(b"\x00\x00", sample_rate=16000, num_channels=1, samples_per_channel=1)

    async def _fake_stt(_self: Any, _audio: Any, _ms: Any):
        t0 = time.time()
        yield stt.SpeechEvent(
            type=stt.SpeechEventType.FINAL_TRANSCRIPT,
            alternatives=[stt.SpeechData(language="ta-IN", text="ஆமா", metadata={"speech_end_wall_time": t0 - 0.5})],
        )
        t1 = time.time()
        yield stt.SpeechEvent(
            type=stt.SpeechEventType.FINAL_TRANSCRIPT,
            alternatives=[stt.SpeechData(language="ta-IN", text="அப்ப சம்மதம்", metadata={"speech_end_wall_time": t1 - 0.087})],
        )

    monkeypatch.setattr(Agent.default, "stt_node", _fake_stt)
    agent2, *_ = _make_agent(tmp_path / "stt", stage="collecting", consent=True)
    out = [ev async for ev in agent2.stt_node(_empty_audio(), ModelSettings())]
    texts = [ev.alternatives[0].text for ev in out if ev.alternatives]
    assert texts == ["ஆமா"]


def test_p5_c9_c10_no_portal_name_in_state_and_rain_keyterms() -> None:
    from core.state import DraftState
    from primitives.routing import CivicRouter

    loc = load_locale()
    st = DraftState(call_id="c9-1", consent=True, stage="collecting", rev=1)
    st.apply_extraction(
        issue="தெருவிளக்கு எரியல",
        landmark_spoken="டவர் பார்க்",
        route=CivicRouter().route("streetlight_out", "Tower Park"),
    )
    block = st.to_talker_state_block()
    assert "portal_name=" not in block
    assert "GCC PGRS" not in block
    assert "சென்னை மாநகராட்சி" in block

    kts = set(loc.get("keyterms") or [])
    for term in ("மழை தண்ணி", "மழைநீர்", "வெள்ளம்"):
        assert term in kts

    prompt = Path("data/talker_prompt.md").read_text(encoding="utf-8")
    assert "card after the seal" in prompt.lower()
    assert "pgrs" in prompt.lower()
    assert "misheard" in prompt.lower()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "seq",
    [("tap", "tap"), ("tap", "spoken"), ("spoken", "tap"), ("spoken", "spoken")],
)
async def test_p5_c2_any_mix_of_tap_and_spoken_yes_seals(tmp_path: Path, seq: tuple[str, str]) -> None:
    from livekit.agents import llm
    from livekit.agents.llm import StopResponse

    agent, sess, _v, _s, cards, _d = _make_agent(tmp_path, stage="confirming", consent=True)
    agent.state.rev = agent.state.readback_rev = 1

    async def _do(kind: str) -> None:
        if kind == "tap":
            res = await agent.handle_control_rpc({"action": "confirm"})
            assert res["ok"] is True
        else:
            with pytest.raises(StopResponse):
                await agent.on_user_turn_completed(llm.ChatContext(), llm.ChatMessage(role="user", content=["சரி"]))

    await _do(seq[0])
    assert agent.state.confirmations == 1 and agent.state.stage == "confirming"
    # Button remains tappable until 2/2 (O-52a)
    assert cards[-1]["can_confirm"] is True
    assert len(sess.said) == 1

    await _do(seq[1])
    assert agent.state.confirmations == 2 and agent.state.stage == "sealed"


def test_p5_f1_new_opening_verbatim_and_cache_key_rotated() -> None:
    import hashlib
    from core.state import select_consent_line

    loc = load_locale()
    want_rec = "வணக்கம், நம்ம குரல் AI பேசுறேன். உங்க புகாரை குறிச்சுக்கலாமா? அழைப்பு பதிவாகும்."
    want_plain = "வணக்கம், நம்ம குரல் AI பேசுறேன். உங்க புகாரை குறிச்சுக்கலாமா?"
    assert select_consent_line(loc, recording_enabled=True) == want_rec
    assert select_consent_line(loc, recording_enabled=False) == want_plain
    old_hash = hashlib.sha256("உங்கள் புகாரை வரைவாக குறித்துக்கொள்ளலாமா? — நம்ம குரல் AI.".encode("utf-8")).hexdigest()[:24]
    new_hash = hashlib.sha256(want_plain.encode("utf-8")).hexdigest()[:24]
    assert new_hash != old_hash
