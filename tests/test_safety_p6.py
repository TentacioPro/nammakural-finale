"""Pass 6 fail-first safety/P0 tests (P6-9, P6-10, P6-11, P6-12)."""
from __future__ import annotations

from pathlib import Path

import pytest

from tests.test_pass2_guards import _make_agent


@pytest.mark.asyncio
async def test_p6_9_p0_utterance_enqueued_to_verifier_and_routed_off_1100(tmp_path: Path) -> None:
    """P6-9 / F53: P0 electrical hazard line plays 1912 guidance AND enqueues to verifier, routing off 1100."""
    agent, sess, verifier, _s, _c, _d = _make_agent(tmp_path, stage="collecting", consent=True)

    # Synthetic line with same structure as C2 (place + fallen tree + live current wire + road block)
    p0_line = "அடையார்ல மரம் விழுந்து current கம்பி மேல கிடக்கு. Road block."

    async def _fake_extract(_text: str) -> dict[str, object]:
        return {
            "issue": "மரம் விழுந்து current கம்பி மேல கிடக்கு",
            "landmark_spoken": "அடையார்",
            "intent_id": None,  # even if LLM omits intent_id, P0_ELECTRICAL_HAZARD maps to live_wire_fallen_pole
        }

    verifier._extract = _fake_extract  # type: ignore[method-assign]
    try:
        await agent.submit_text_turn(p0_line)
        assert len(sess.said) == 1 and "1912" in sess.said[0]
        assert agent.state.hazard_type == "P0_ELECTRICAL_HAZARD"

        # Verifier must have received the triggering P0 utterance!
        assert verifier.enqueued == [p0_line]
        await verifier.process_one(verifier.enqueued[-1])

        assert agent.state.issue_spoken != ""
        assert agent.state.landmark_spoken == "அடையார்"
        assert agent.state.route.portal_id != "cm_helpline_1100"
        assert agent.state.route.portal_id in ("tnpdcl_minnagam", "gcc_pgrs")
        assert agent.state.form.multi_issues == []
    finally:
        await verifier.flush_and_close()


@pytest.mark.asyncio
async def test_p6_10_no_readback_or_seal_with_zero_details_even_under_p0(tmp_path: Path) -> None:
    """P6-10 / F54: C2 flow with zero extracted details must block read_back/seal and ask once with fixed line."""
    from primitives.forms import readback_block_reason
    from primitives.routing import CivicRouter

    agent, sess, _v, _s, _c, _d = _make_agent(tmp_path, stage="collecting", consent=True)
    agent.state.hazard_type = "P0_ELECTRICAL_HAZARD"

    # 1. With zero issue & zero place under p0_active, readback_block_reason refuses and read_back never speaks blanks
    assert readback_block_reason(agent.state, agent.locale) is not None
    res_empty = await agent.read_back()
    assert res_empty.reply_required is True
    assert sess.said == []
    assert agent.state.stage == "collecting"

    # 2. Even with issue only (no landmark/pin), read_back is still refused under p0_active
    agent.state.issue_spoken = "மின் கம்பி அறுந்து கிடக்கு"
    assert readback_block_reason(agent.state, agent.locale) is not None
    res_no_place = await agent.read_back()
    assert res_no_place.reply_required is True
    assert sess.said == []

    # 3. Caller replies after P0 while details are missing -> asks once with fixed p0_ask_details line
    agent.state.issue_spoken = ""
    await agent.submit_text_turn("நான் பாதுகாப்பா தான் இருக்கேன்")
    assert len(sess.said) == 1
    assert "எந்த இடம்" in sess.said[0] and "என்ன ஆச்சு" in sess.said[0]
    assert agent.state.stage == "collecting"

    # 4. Once both issue and place arrive, read_back plays with no blank slots
    agent.state.apply_extraction(
        issue="மின் கம்பி அறுந்து கிடக்கு",
        landmark_spoken="அடையார்",
        route=CivicRouter().route("live_wire_fallen_pole", "அடையார்"),
    )
    assert readback_block_reason(agent.state, agent.locale) is None
    res_ok = await agent.read_back()
    assert res_ok.reply_required is False
    assert agent.state.stage == "confirming"
    rb = sess.said[-1]
    assert "அடையார்" in rb and "மின் கம்பி" in rb
    assert ":  பகுதியில்" not in rb and "பகுதியில் ." not in rb


@pytest.mark.asyncio
async def test_p6_11_safe_turn_goes_to_readback_when_complete_and_drops_consent_reask(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """P6-11 / F55: after 'I'm safe' with complete P0 details, play fixed read_back; drop LLM consent re-asks."""
    from livekit.agents import llm
    from livekit.agents.voice import Agent, ModelSettings
    from primitives.routing import CivicRouter

    # 1. P0 active with issue + landmark already extracted -> caller says "I'm safe" -> plays read_back directly
    agent, sess, _v, _s, _c, _d = _make_agent(tmp_path / "complete", stage="collecting", consent=True)
    agent.state.hazard_type = "P0_ELECTRICAL_HAZARD"
    agent.state.apply_extraction(
        issue="மரம் விழுந்து current கம்பி மேல கிடக்கு",
        landmark_spoken="அடையார்",
        route=CivicRouter().route("live_wire_fallen_pole", "அடையார்"),
    )
    res = await agent.submit_text_turn("நான் பாதுகாப்பா தான் இருக்கேன்")
    assert res is None and sess.generated == []
    assert agent.state.stage == "confirming"
    assert len(sess.said) == 1 and "சரிபார்க்கிறேன்" in sess.said[0]

    # 2. Code guard: if LLM tries to re-ask consent after consent (e.g. under p0_active), drop it and play fixed line
    agent2, sess2, _v2, _s2, _c2, _d2 = _make_agent(tmp_path / "guard", stage="collecting", consent=True)
    agent2.state.hazard_type = "P0_ELECTRICAL_HAZARD"

    async def _consent_reask_llm(_self: object, _ctx: object, _tools: object, _ms: object):
        yield llm.ChatChunk(
            id="c1",
            delta=llm.ChoiceDelta(role="assistant", content="சரி, பாதுகாப்பு முக்கியம். இப்போது புகாரை பதிவு செய்ய சம்மதமா?"),
        )

    monkeypatch.setattr(Agent.default, "llm_node", _consent_reask_llm)
    out = [ch async for ch in agent2.llm_node(llm.ChatContext(), [], ModelSettings())]
    emitted = "".join(
        (c if isinstance(c, str) else ((c.delta.content or "") if getattr(c, "delta", None) else ""))
        for c in out
    )
    assert emitted == "", f"Consent re-ask after consent must be dropped, got: {emitted!r}"
    assert len(sess2.said) == 1 and "எந்த இடம்" in sess2.said[0]


@pytest.mark.asyncio
async def test_p6_12_spoken_safe_or_continue_sets_hazard_safe_ack_on_card(tmp_path: Path) -> None:
    """P6-12 / F56: spoken safe/continue phrase sets hazard.safe_ack=True and republishes card."""
    agent, _sess, _v, _s, cards, _d = _make_agent(tmp_path / "safe", stage="collecting", consent=True)

    # Trigger P0 live wire
    await agent.submit_text_turn("அடையார்ல மரம் விழுந்து current கம்பி மேல கிடக்கு")
    assert agent.state.hazard_type == "P0_ELECTRICAL_HAZARD"
    assert cards and cards[-1]["hazard"]["code"] == "P0_ELECTRICAL_HAZARD"
    assert not cards[-1]["hazard"].get("safe_ack")

    # Non-safe turn does NOT set safe_ack
    await agent.submit_text_turn("அடையார் பஸ் ஸ்டாண்ட் பக்கம்")
    assert not (agent.state.hazard_info or {}).get("safe_ack")

    # Spoken safe phrase sets hazard.safe_ack=True and publishes updated card
    await agent.submit_text_turn("நான் பாதுகாப்பா தான் இருக்கேன்")
    assert (agent.state.hazard_info or {}).get("safe_ack") is True
    assert cards[-1]["hazard"]["safe_ack"] is True
    assert cards[-1]["hazard"]["emergency_number"] == "1912 / 108 / 112"

    # Continue phrase in English also sets safe_ack
    agent2, _s2, _v2, _st2, cards2, _d2 = _make_agent(tmp_path / "cont", stage="collecting", consent=True)
    await agent2.submit_text_turn("live wire fallen near Adyar")
    assert not cards2[-1]["hazard"].get("safe_ack")
    await agent2.submit_text_turn("I'm safe, continue")
    assert cards2[-1]["hazard"]["safe_ack"] is True


def test_p6_16_name_scrubber_ignores_street_and_road_possessives() -> None:
    """P6-16 / F59: street/road possessive forms must not be masked; caller name is still masked."""
    from core.state import load_locale
    from primitives.privacy_firewall import PrivacyConfig, PrivacyFirewall

    fw = PrivacyFirewall(PrivacyConfig.from_locale(load_locale()))

    # Possessive street/road forms must NEVER be redacted or trigger PII cue
    safe_samples = [
        "தெருவோட பேரு காந்தி ரோடு",
        "தெருவின் பேரு நேரு தெரு",
        "ரோட்டோட பேரு பாரதி சாலை",
        "ரோடோட பேர் அண்ணா சாலை",
        "அந்த தெருவோட பேரு உங்களுக்கு சொல்ல முடியுமா?",
        "street's பேரு Gandhi Road",
        "road's பேரு Mount Road",
        "street's name is Gandhi Road",
        "road's name is Mount Road",
    ]
    for sample in safe_samples:
        res = fw.scrub(sample)
        assert res.redacted_text == sample, f"False positive name redaction on {sample!r} -> {res.redacted_text!r}"
        assert fw.detect_pii_cue(sample) is None, f"False positive PII cue on {sample!r}"

    # Caller's own name must still be masked and detected as PII cue
    res_name = fw.scrub("என் பேரு ராஜம்")
    assert "[REDACTED_NAME]" in res_name.redacted_text and "ராஜம்" not in res_name.redacted_text
    assert fw.detect_pii_cue("என் பேரு ராஜம்") == "pii_refusal_name_door"

    res_bare = fw.scrub("பேரு ராஜம்")
    assert "[REDACTED_NAME]" in res_bare.redacted_text and "ராஜம்" not in res_bare.redacted_text
    assert fw.detect_pii_cue("பேரு ராஜம்") == "pii_refusal_name_door"




