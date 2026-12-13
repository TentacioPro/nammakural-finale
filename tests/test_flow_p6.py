"""Pass 6 fail-first tests for P6-3 (waived detail -> same-turn read_back; confirm-ask code guard)."""
from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from livekit.agents import llm
from livekit.agents.llm import StopResponse
from livekit.agents.voice import Agent, ModelSettings

from primitives.routing import CivicRouter
from tests.test_pass2_guards import _make_agent


@pytest.mark.asyncio
async def test_p6_3a_waived_street_calls_read_back_in_same_turn(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """C1 turn shape: issue+landmark+duration -> street ask -> 'தெரியலையே' -> fixed read_back in same turn."""
    agent, sess, _v, _s, _c, _d = _make_agent(tmp_path, stage="collecting", consent=True)
    router = CivicRouter()

    # Turn 1 extracted: GCC streetlight with landmark + duration, street still missing
    agent.state.apply_extraction(
        issue="தெருவுல தெரியல",
        landmark_spoken="அடையார் Bus Stand",
        duration="2 நாளா",
        route=router.route("streetlight_out", "Adyar"),
    )
    assert [m["key"] for m in agent.state.missing_slots(agent.locale)] == ["street"]

    # Agent asks for the street (populates _missing_at_last_reply = {"street"})
    async def _ask_street(_self: Any, _ctx: Any, _tools: Any, _ms: Any):
        yield llm.ChatChunk(id="a1", delta=llm.ChoiceDelta(role="assistant", content="பக்கத்து தெரு பெயர் தெரியுமா?"))

    monkeypatch.setattr(Agent.default, "llm_node", _ask_street)
    out_ask = [ch async for ch in agent.llm_node(llm.ChatContext(), [], ModelSettings())]
    assert out_ask and agent._missing_at_last_reply == {"street"}

    # Turn 2: caller waives street with "தெரியலையே" -> must play fixed read_back in the same turn & raise StopResponse
    with pytest.raises(StopResponse):
        await agent.on_user_turn_completed(
            llm.ChatContext(),
            llm.ChatMessage(role="user", content=["தெரியலையே"]),
        )
    assert "street" in agent.state.needs_review
    assert agent.state.stage == "confirming"
    assert len(sess.said) == 1
    assert "சரிபார்க்கிறேன்" in sess.said[0]


@pytest.mark.asyncio
async def test_p6_3b_collecting_llm_confirm_ask_is_dropped_and_runs_read_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Code guard: in stage=='collecting', LLM confirm-ask reply is dropped and fixed read_back plays instead."""
    agent, sess, _v, _s, _c, _d = _make_agent(tmp_path, stage="collecting", consent=True)
    router = CivicRouter()
    agent.state.apply_extraction(
        issue="தெருவுல தெரியல",
        landmark_spoken="அடையார் Bus Stand",
        duration="2 நாளா",
        route=router.route("streetlight_out", "Adyar"),
    )

    async def _bad_confirm_llm(_self: Any, _ctx: Any, _tools: Any, _ms: Any):
        yield llm.ChatChunk(
            id="b1",
            delta=llm.ChoiceDelta(role="assistant", content="அந்த பேரையே அடையாளமா வெச்சுக்கலாம். "),
        )
        yield llm.ChatChunk(
            id="b2",
            delta=llm.ChoiceDelta(role="assistant", content="வரைவு சரியா இருக்கா?"),
        )

    monkeypatch.setattr(Agent.default, "llm_node", _bad_confirm_llm)
    out = [ch async for ch in agent.llm_node(llm.ChatContext(), [], ModelSettings())]
    emitted = "".join(
        (c if isinstance(c, str) else ((c.delta.content or "") if getattr(c, "delta", None) else ""))
        for c in out
    )
    assert emitted == "", f"LLM confirm-ask should be dropped, got: {emitted!r}"
    assert agent.state.stage == "confirming"
    assert len(sess.said) == 1
    assert "சரிபார்க்கிறேன்" in sess.said[0]


@pytest.mark.asyncio
async def test_p6_13_landmark_addition_appends_bumps_rev_and_replays_readback(
    tmp_path: Path,
) -> None:
    """P6-13 / F60: C3 turns 76.8 -> 88.6 shape + post-readback addition appends to filled landmark (<=80 chars, scrubbed)."""
    router = CivicRouter()

    # 1. C3 76.8 -> 88.6 shape: collecting with filled landmark, street asked, caller waives street AND adds landmark detail
    agent, sess, _v, _s, _c, _d = _make_agent(tmp_path, stage="collecting", consent=True)
    agent.state.apply_extraction(
        issue="வீட்டுக்குள்ள மழை தண்ணி வருது",
        landmark_spoken="திருவான்மியூர் bus stand back side street",
        route=router.route("water_logging_flood", "திருவான்மியூர்"),
    )
    rev_before = agent.state.rev
    agent._missing_at_last_reply = {"street"}

    turn_88_6 = "எனக்கு தெரு பேரு தெரியல. ஆனா exactly Saravana Bakery கடைக்கு left-ல திரும்புற turn."
    with pytest.raises(StopResponse):
        await agent.on_user_turn_completed(
            llm.ChatContext(),
            llm.ChatMessage(role="user", content=[turn_88_6]),
        )
    assert agent.state.rev == rev_before + 1
    assert len(agent.state.landmark_spoken) <= 80
    assert "திருவான்மியூர்" in agent.state.landmark_spoken
    assert "Saravana Bakery" in agent.state.landmark_spoken
    assert agent.state.stage == "confirming"
    assert len(sess.said) == 1
    assert "திருவான்மியூர்" in sess.said[0] and "Saravana Bakery" in sess.said[0]

    # 2. Confirming stage: verifier repeats old landmark, caller adds another detail -> appended, rev+1, read_back replays
    agent2, sess2, v2, _s2, _c2, _d2 = _make_agent(tmp_path / "c2", stage="collecting", consent=True)
    agent2.state.apply_extraction(
        issue="தெருவிளக்கு எரியல",
        landmark_spoken="மயிலாப்பூர் tank west side",
        route=router.route("streetlight_out", "மயிலாப்பூர்"),
    )
    agent2.state.needs_review.add("street")
    await agent2.read_back()
    sess2.said.clear()
    rev2 = agent2.state.rev

    async def _repeat_old(_t: str) -> dict[str, Any]:
        return {"landmark_spoken": "மயிலாப்பூர் tank west side"}

    v2._extract = _repeat_old  # type: ignore[method-assign]
    with pytest.raises(StopResponse):
        await agent2.on_user_turn_completed(
            llm.ChatContext(),
            llm.ChatMessage(role="user", content=["இல்ல, Kamatchi Pharmacy கடைக்கு opposite-ல 9840012345"]),
        )
    assert agent2.state.rev == rev2 + 1
    assert len(agent2.state.landmark_spoken) <= 80
    assert "மயிலாப்பூர்" in agent2.state.landmark_spoken
    assert "Kamatchi Pharmacy" in agent2.state.landmark_spoken
    assert "9840012345" not in agent2.state.landmark_spoken
    assert len(sess2.said) == 1
    assert "மயிலாப்பூர்" in sess2.said[0] and "Kamatchi Pharmacy" in sess2.said[0]

    # 3. Meta-complaint without a new landmark phrase must not pollute landmark_spoken
    from primitives.post_readback import extract_landmark_addition

    assert extract_landmark_addition(
        agent2.state, "ம் சரி, ஆனா நான் சொன்ன landmark இதுல இல்லையே", agent2.locale
    ) is None


@pytest.mark.asyncio
async def test_p6_14_single_readback_refusal_per_turn_speaks_fixed_ack_and_stops_tools(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """P6-14 / F62: max 1 read_back refusal per turn, tools cleared that turn, speaks 'சரி, திருத்தறேன்', then P6-13."""
    import json

    router = CivicRouter()
    agent, sess, _v, _s, _c, _d = _make_agent(tmp_path, stage="collecting", consent=True)
    agent.state.apply_extraction(
        issue="வீட்டுக்குள்ள மழை தண்ணி வருது",
        landmark_spoken="திருவான்மியூர் bus stand",
        route=router.route("water_logging_flood", "திருவான்மியூர்"),
    )
    agent.state.needs_review.add("street")
    await agent.read_back()
    sess.said.clear()

    # C3 117.7s shape: caller rejects after read-back without an extractable addition; LLM loops read_back 4x
    agent.state.stage = "collecting"
    agent.state.turns.append({"turn_id": 1, "text": "இல்ல, நான் சொன்ன landmark இதுல இல்லையே", "rev": agent.state.rev})

    results = [await agent.read_back() for _ in range(4)]
    assert all(r.reply_required is False for r in results)

    rows = [json.loads(line) for line in (tmp_path / "metrics.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()]
    refusals = [r for r in rows if r.get("type") == "event" and r.get("name") == "tool_call" and str(r.get("result", "")).startswith("refused:")]
    assert len(refusals) == 1, f"Expected exactly 1 read_back refusal in the turn, got {len(refusals)}"
    assert any("சரி, திருத்தறேன்" in s for s in sess.said), f"Expected fixed correction ack, got {sess.said!r}"

    # Follow-up llm_node in the same turn receives empty tools list (no more tool calls allowed this turn)
    seen_tools: list[Any] = []

    async def _capture_tools(_self: Any, _ctx: Any, tools: Any, _ms: Any):
        seen_tools.append(list(tools))
        yield llm.ChatChunk(id="x1", delta=llm.ChoiceDelta(role="assistant", content="எந்த அடையாளம் சேர்க்கணும்?"))

    monkeypatch.setattr(Agent.default, "llm_node", _capture_tools)
    _ = [ch async for ch in agent.llm_node(llm.ChatContext(), [object()], ModelSettings())]
    assert seen_tools == [[]], f"Expected tools stripped after refusal in same turn, got {seen_tools!r}"

    # P6-14 -> P6-13 chain: refusal on a turn with an unapplied landmark addition speaks ack, applies P6-13, replays read_back
    agent2, sess2, _v2, _s2, _c2, _d2 = _make_agent(tmp_path / "p14b", stage="collecting", consent=True)
    agent2.state.apply_extraction(
        issue="தெருவிளக்கு எரியல",
        landmark_spoken="மயிலாப்பூர் bus stop",
        route=router.route("streetlight_out", "மயிலாப்பூர்"),
    )
    agent2.state.needs_review.add("street")
    await agent2.read_back()
    sess2.said.clear()
    agent2.state.stage = "collecting"
    rev_before = agent2.state.rev
    agent2.state.turns.append(
        {"turn_id": 1, "text": "இல்ல, Murugan Medicals கடைக்கு left-ல திரும்புற turn", "rev": rev_before}
    )
    res2 = await agent2.read_back()
    assert res2.reply_required is False
    assert agent2.state.rev == rev_before + 1
    assert "Murugan Medicals" in agent2.state.landmark_spoken
    assert any("சரி, திருத்தறேன்" in s for s in sess2.said)
    assert any("சரிபார்க்கிறேன்" in s and "Murugan Medicals" in s for s in sess2.said)


