"""Carry-over 2g guard tests (C1-C6 from 2026-12-08_2157_tue-pm-pass2f review)."""
from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from livekit.agents import llm
from livekit.agents.llm import StopResponse
from livekit.agents.voice import Agent, ModelSettings

from tests.test_pass2_guards import _make_agent


# ---------------------------------------------------------------------------
# C1 (PRIVACY, brief line 5): Pre-consent speech must never reach verifier or LLM context
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("grant_mode", ["voice", "screen"])
async def test_c1_pre_consent_speech_never_enqueued_or_kept_in_llm_context(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, grant_mode: str
) -> None:
    agent, sess, verifier, _store, _cards, _disc = _make_agent(tmp_path, stage="consent", consent=False)

    seen_contexts: list[list[str]] = []

    async def _capture_llm(_self: Any, chat_ctx: llm.ChatContext, _tools: Any, _ms: Any):
        texts = [
            (getattr(it, "text_content", None) or "")
            for it in chat_ctx.items
            if getattr(it, "role", None) != "system"
        ]
        seen_contexts.append(texts)
        yield "சரி, உங்க பிரச்சனையை சொல்லுங்க."

    monkeypatch.setattr(Agent.default, "llm_node", _capture_llm)

    ctx = llm.ChatContext()
    m1 = llm.ChatMessage(role="user", content=["Arch பக்கத்துல பெரிய குழி இருக்கு"])
    await agent.on_user_turn_completed(ctx, m1)
    ctx.items.append(m1)
    ctx.items.append(llm.ChatMessage(role="assistant", content=["சம்மதம் சொல்லுங்க."]))

    m2 = llm.ChatMessage(role="user", content=["அண்ணா நகர்ல தெருவிளக்கு எரியல"])
    with pytest.raises(StopResponse):
        await agent.on_user_turn_completed(ctx, m2)
    ctx.items.append(m2)

    assert verifier.enqueued == []
    assert agent.state.held_pre_consent == []

    if grant_mode == "voice":
        m_yes = llm.ChatMessage(role="user", content=["ஆமா"])
        with pytest.raises(StopResponse):
            await agent.on_user_turn_completed(ctx, m_yes)
        ctx.items.append(m_yes)
    else:
        res = await agent.handle_control_rpc({"action": "consent"})
        assert res["ok"] is True
        assert len(sess.said) >= 1 and agent.fixed["after_consent"] in sess.said

    assert agent.state.consent is True
    assert agent.state.stage == "collecting"
    assert verifier.enqueued == []
    assert agent.state.issue_spoken == ""
    assert agent.state.landmark_spoken == ""
    assert agent.state.duration == ""

    # Run llm_node after consent with the full chat history containing pre-consent turns
    post_msg = llm.ChatMessage(role="user", content=["வணக்கம்"])
    ctx.items.append(post_msg)
    _ = [ch async for ch in agent.llm_node(ctx, [], ModelSettings())]

    assert seen_contexts, "llm_node must have been called"
    joined = " ".join(seen_contexts[-1])
    assert "Arch" not in joined
    assert "குழி" not in joined
    assert "தெருவிளக்கு" not in joined
    assert "வணக்கம்" in joined


@pytest.mark.asyncio
async def test_c1_pre_consent_speech_fact_has_no_caller_words_or_missing_slots(tmp_path: Path) -> None:
    agent, _sess, verifier, _st, _c, _d = _make_agent(tmp_path, stage="consent", consent=False)
    ctx = llm.ChatContext()
    m1 = llm.ChatMessage(role="user", content=["அண்ணா நகர் டவர் பார்க் பக்கத்துல தெருவிளக்கு எரியல"])
    await agent.on_user_turn_completed(ctx, m1)
    ctx.items.append(m1)
    agent._inject_live_state(ctx)

    sys_txt = " ".join(
        (getattr(it, "text_content", None) or "")
        for it in ctx.items
        if getattr(it, "role", None) == "system"
    )
    assert "pre_consent_speech=True" in sys_txt
    assert "awaiting_consent=True" in sys_txt
    assert "missing=" not in sys_txt
    assert "route=" not in sys_txt
    assert "டவர் பார்க்" not in sys_txt
    assert "தெருவிளக்கு" not in sys_txt
    assert verifier.enqueued == []



# ---------------------------------------------------------------------------
# C2 (F9/F10): Refuse end_call from LLM while confirming; code closes on seal/defer
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("reason", ["incomplete", "declined", "sealed"])
async def test_c2_refuses_llm_end_call_while_confirming(tmp_path: Path, reason: str) -> None:
    agent, sess, _v, _st, _c, disc = _make_agent(tmp_path, stage="confirming", consent=True)
    agent.state.rev = agent.state.readback_rev = 1
    agent.state.confirmations = 1
    agent.state.issue_spoken = "தெருவிளக்கு எரியல"
    agent.state.landmark_spoken = "டவர் பார்க்"

    res = await agent.end_call(reason=reason)
    assert res.reply_required is False
    assert "ask" in str(res.output).lower()
    assert agent._closing is False
    assert agent.state.stage == "confirming"
    assert sess.said == []
    assert disc == []


@pytest.mark.asyncio
async def test_c2_defer_word_in_confirming_closes_via_code(tmp_path: Path) -> None:
    import asyncio

    agent, sess, _v, _st, _c, disc = _make_agent(tmp_path, stage="confirming", consent=True)
    agent.state.rev = agent.state.readback_rev = 1
    agent.state.confirmations = 1
    agent.state.issue_spoken = "தெருவிளக்கு எரியல"
    agent.state.landmark_spoken = "டவர் பார்க்"

    with pytest.raises(StopResponse):
        await agent.on_user_turn_completed(llm.ChatContext(), llm.ChatMessage(role="user", content=["இப்ப வேண்டாம், அப்புறம் சொல்றேன்"]))
    await asyncio.sleep(0.05)
    assert agent._closing is True
    assert agent.state.stage == "closed"
    assert disc == [True]
    assert agent.fixed["goodbye_incomplete"] in sess.said


@pytest.mark.asyncio
async def test_c2_mid_sentence_defer_word_does_not_end_call(tmp_path: Path) -> None:
    agent, sess, verifier, _st, _c, disc = _make_agent(tmp_path, stage="confirming", consent=True)
    agent.state.rev = agent.state.readback_rev = 1
    agent.state.confirmations = 1
    agent.state.issue_spoken = "தெருவிளக்கு எரியல"
    agent.state.landmark_spoken = "டவர் பார்க்"

    await agent.on_user_turn_completed(
        llm.ChatContext(),
        llm.ChatMessage(role="user", content=["பிறகு தான் லைட் போச்சு"]),
    )
    assert agent._closing is False
    assert agent.state.stage == "confirming"
    assert disc == []
    assert verifier.enqueued == ["பிறகு தான் லைட் போச்சு"]
    assert sess.said == []


# ---------------------------------------------------------------------------
# C3 (fix 1 gap, PM-4 t=24.1): Question or verifier rewording at confirming must not bump rev
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_c3_question_or_rewording_at_confirming_does_not_bump_rev(tmp_path: Path) -> None:
    agent, _sess, verifier, _st, _c, _d = _make_agent(tmp_path, stage="confirming", consent=True)
    agent.state.rev = agent.state.readback_rev = 1
    agent.state.confirmations = 1
    agent.state.issue_spoken = "road-ல பெரிய பள்ளம்"
    agent.state.landmark_spoken = "அடையார் signal பக்கத்துல"
    agent.state.duration = "ஒரு வாரமா"

    # Simulate verifier rewording the same issue ("road-ல" -> "சாலை-ல") on a question turn
    async def _reword_extract(_text: str) -> dict[str, Any]:
        return {
            "issue": "சாலை-ல பெரிய பள்ளம்",
            "landmark_spoken": "அடையார் signal பக்கத்துல",
            "duration": "ஒரு வாரமா",
            "intent_id": "road_damage_pothole",
            "district_hint": None,
        }

    verifier._extract = _reword_extract  # type: ignore[method-assign]
    await verifier.process_one("இது எங்க submit பண்றது?", enqueued_stage="confirming")

    assert agent.state.rev == 1
    assert agent.state.stage == "confirming"
    assert agent.state.confirmations == 1
    assert agent.state.issue_spoken == "road-ல பெரிய பள்ளம்"

    # Real new detail at confirming (present in caller's turn) MUST still bump rev and reset approval
    async def _new_place_extract(_text: str) -> dict[str, Any]:
        return {
            "issue": "road-ல பெரிய பள்ளம்",
            "landmark_spoken": "Tower Park",
            "duration": "ஒரு வாரமா",
            "intent_id": "road_damage_pothole",
            "district_hint": None,
        }

    verifier._extract = _new_place_extract  # type: ignore[method-assign]
    await verifier.process_one("Tower Park பக்கத்துல", enqueued_stage="confirming")

    assert agent.state.rev == 2
    assert agent.state.stage == "collecting"
    assert agent.state.confirmations == 0
    assert agent.state.landmark_spoken == "Tower Park"


# ---------------------------------------------------------------------------
# C4 (fix 6): Clean read-back text (PM-1, PM-2, PM-4, PM-X1)
# ---------------------------------------------------------------------------


def test_c4_readback_clean_slots_four_cases() -> None:
    from core.state import DraftState, load_locale

    loc = load_locale()

    # 1. PM-1: no doubled place ("டவர் பார்க் பகுதியில் டவர் பார்க் பின்னாடி...")
    s1 = DraftState(call_id="c4-pm1", consent=True, stage="confirming", rev=1)
    s1.landmark_spoken = "டவர் பார்க்"
    s1.issue_spoken = "டவர் பார்க் பின்னாடி தெருவிளக்கு எரியல"
    s1.duration = "3 நாளா"
    rb1 = s1.build_readback_text(loc)
    assert rb1.count("டவர் பார்க்") == 1
    assert "தெருவிளக்கு எரியல" in rb1
    assert "3 நாளா" in rb1

    # 2. PM-2: no stale fragment of a corrected place ("Tower Park பகுதியில் ஆர்க் பக்கத்துல குப்பை...")
    s2 = DraftState(call_id="c4-pm2", consent=True, stage="confirming", rev=2)
    s2.landmark_spoken = "Tower Park"
    s2.issue_spoken = "ஆர்க் பக்கத்துல குப்பை அள்ளல"
    rb2 = s2.build_readback_text(loc)
    assert "Tower Park" in rb2
    assert "ஆர்க்" not in rb2
    assert "பக்கத்துல" not in rb2
    assert "குப்பை அள்ளல" in rb2

    # 3. PM-4: no "பக்கத்துல பகுதியில்"
    s4 = DraftState(call_id="c4-pm4", consent=True, stage="confirming", rev=1)
    s4.landmark_spoken = "அடையார் signal பக்கத்துல"
    s4.issue_spoken = "road-ல பெரிய பள்ளம்"
    s4.duration = "ஒரு வாரமா"
    rb4 = s4.build_readback_text(loc)
    assert "பக்கத்துல பகுதியில்" not in rb4
    assert "அடையார் signal பகுதியில்" in rb4
    assert "road-ல பெரிய பள்ளம்" in rb4

    # 4. PM-X1: cap a run-on issue
    sx = DraftState(call_id="c4-pmx1", consent=True, stage="confirming", rev=1)
    sx.landmark_spoken = "மாத்தூர் Junction"
    sx.issue_spoken = (
        "என் வீட்டாண்ட ஒரு பெரிய குழி இருக்கு இதை பத்தி ஒரு complaint போடணும்னு சொல்றேன் "
        "1 truck-ஏ உள்ள விழுந்துருச்சு ரொம்ப நாளா இத யாரும் பாக்கல உடனே சரி பண்ணுங்க"
    )
    rbx = sx.build_readback_text(loc)
    assert len(rbx) <= 130
    assert "மாத்தூர் Junction பகுதியில்" in rbx
    assert rbx.endswith("சரியா?")


# ---------------------------------------------------------------------------
# C5 (B16, PM-2 t=37.0): Data only — add "ஏ ஆமா" to readback_accept_phrases
# ---------------------------------------------------------------------------


def test_c5_ye_aama_is_pure_confirmation() -> None:
    from core.state import is_pure_confirmation, load_locale

    assert is_pure_confirmation("ஏ ஆமா", load_locale()) is True


# ---------------------------------------------------------------------------
# C6 (fix 4, audit fix 1): ready_for_readback state fact & no summary text before read_back
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_c6_read_back_called_with_no_summary_text_first(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from core.state import DraftState

    # 1. State block makes read_back the next step when both slots are ready
    st_ready = DraftState(call_id="c6-ready", consent=True, stage="collecting")
    st_ready.issue_spoken = "குப்பை அள்ளல"
    st_ready.landmark_spoken = "Tower Park"
    blk_ready = st_ready.to_talker_state_block()
    assert "ready_for_readback=True (MUST call read_back()" in blk_ready

    st_pend = DraftState(call_id="c6-pend", consent=True, stage="collecting", last_turn_extraction_pending=True)
    blk_pend = st_pend.to_talker_state_block()
    assert "ready_for_readback=pending_extraction" in blk_pend

    # 2. Behaviour assertion: when LLM attempts a text summary before read_back(),
    #    llm_node suppresses the summary text and yields the read_back tool call.
    agent, _sess, _v, _st, _c, _d = _make_agent(tmp_path, stage="collecting", consent=True)
    agent.state.issue_spoken = "தெருவிளக்கு எரியல"
    agent.state.landmark_spoken = "அண்ணா நகர் டவர் பார்க்"
    agent.state.rev = 1

    async def _fake_llm_stream(_self: Any, chat_ctx: llm.ChatContext, _tools: Any, _ms: Any):
        sys_txt = " ".join(
            (getattr(it, "text_content", None) or "")
            for it in chat_ctx.items
            if getattr(it, "role", None) == "system"
        )
        assert "ready_for_readback=True (MUST call read_back()" in sys_txt
        yield llm.ChatChunk(id="c1", delta=llm.ChoiceDelta(role="assistant", content="மூணு நாளா தெருவிளக்கு எரியலன்னு சொன்னீங்க. "))
        yield llm.ChatChunk(
            id="c2",
            delta=llm.ChoiceDelta(
                role="assistant",
                tool_calls=[llm.FunctionToolCall(call_id="tc1", name="read_back", arguments="{}")],
            ),
        )

    monkeypatch.setattr(Agent.default, "llm_node", _fake_llm_stream)
    ctx = llm.ChatContext()
    ctx.add_message(role="user", content="மூணு நாளா எரியல, போதும்")
    chunks = [ch async for ch in agent.llm_node(ctx, [], ModelSettings())]

    tool_names = [
        tc.name
        for ch in chunks
        if isinstance(ch, llm.ChatChunk) and ch.delta and ch.delta.tool_calls
        for tc in ch.delta.tool_calls
    ]
    text_before_tool = [
        ch.delta.content
        for ch in chunks
        if isinstance(ch, llm.ChatChunk) and ch.delta and ch.delta.content
    ]
    assert "read_back" in tool_names
    assert text_before_tool == []






