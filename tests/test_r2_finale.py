"""r2 finale (13 Dec) fail-first tests. Made-up caller text only."""
from __future__ import annotations

from pathlib import Path

import pytest

from tests.test_pass2_guards import _make_agent


@pytest.mark.asyncio
async def test_r2_x3_english_ask_gets_one_honest_fixed_line_once_per_call(tmp_path: Path) -> None:
    agent, sess, ver, _s, _c, _d = _make_agent(tmp_path, stage="collecting", consent=True)
    line = agent.fixed["english_ask"]
    assert "Tanglish" in line and "English" in line and "தமிழ்" in line
    assert await agent.submit_text_turn("can you speak English please, street light eriyala") is None
    assert sess.said == [line] and sess.generated == []
    assert any("street light" in t for t in ver.enqueued)  # the rest of the turn is still drafted
    await agent.submit_text_turn("English la pesunga")
    assert sess.said.count(line) == 1  # at most once per call
    agent2, sess2, *_ = _make_agent(tmp_path / "b", stage="collecting", consent=True)
    await agent2.submit_text_turn("kuppai inga english medium school pakkathula")
    assert line not in sess2.said  # the bare word "english" is not an ask


def test_r2_x3_talker_prompt_says_no_language_switch() -> None:
    from core.talker import TALKER_INSTRUCTIONS

    assert "english_ask" in TALKER_INSTRUCTIONS and "never promise to switch" in TALKER_INSTRUCTIONS


@pytest.mark.asyncio
async def test_r2_x7_off_scope_request_gets_polite_line_and_never_reads_back(tmp_path: Path) -> None:
    from primitives.forms import readback_block_reason
    from primitives.routing import off_scope_hit

    agent, sess, ver, _s, _c, _d = _make_agent(tmp_path, stage="collecting", consent=True)
    line = agent.fixed["off_scope"]
    assert await agent.submit_text_turn("en PAN card la address update aagala, adhu sari pannanum") is None
    assert sess.said == [line] and ver.enqueued == []  # not drafted
    agent.state.issue_spoken, agent.state.landmark_spoken = "PAN card address update", "Velachery"
    assert readback_block_reason(agent.state, agent.locale) is not None  # never seals
    await agent.submit_text_turn("PAN card dhaan problem")
    assert sess.said.count(line) == 1
    # civic requests are never off-scope, even next to an off-scope word
    for civic in ("bank pakkathula kuppai edukkala", "passport office munnadi street light eriyala", "சாக்கடை pongudhu"):
        assert not off_scope_hit(civic)
    assert off_scope_hit("passport renewal late aaguthu") and off_scope_hit("பான் கார்டு problem")


async def _confirming_agent(tmp_path: Path):
    from primitives.routing import CivicRouter

    agent, sess, *_ = _make_agent(tmp_path, stage="collecting", consent=True)
    agent.state.apply_extraction(issue="தெருவிளக்கு எரியல", landmark_spoken="அடையார் Bus Stand", duration="2 நாளா",
                                 route=CivicRouter().route("streetlight_out", "Adyar"))
    agent.state.needs_review.add("street")
    await agent.read_back()
    assert agent.state.stage == "confirming" and agent.state.readback_rev == agent.state.rev
    return agent, sess


async def _run_llm(agent, monkeypatch, *parts: str) -> str:
    from livekit.agents import llm
    from livekit.agents.voice import Agent, ModelSettings

    async def _fake(_self, _ctx, _tools, _ms):
        for i, p in enumerate(parts):
            yield llm.ChatChunk(id=f"c{i}", delta=llm.ChoiceDelta(role="assistant", content=p))

    monkeypatch.setattr(Agent.default, "llm_node", _fake)
    out = [ch async for ch in agent.llm_node(llm.ChatContext(), [], ModelSettings())]
    return "".join(c if isinstance(c, str) else ((c.delta.content or "") if getattr(c, "delta", None) else "") for c in out)


@pytest.mark.asyncio
async def test_r2_x4_confirming_stage_drops_llm_confirm_ask(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    agent, sess = await _confirming_agent(tmp_path)
    n = len(sess.said)
    emitted = await _run_llm(agent, monkeypatch, "Draft-ல நீங்க சொன்ன இடம் இருக்கு. ", "வரைவு சரியா இருக்கா?")
    assert "இடம் இருக்கு" in emitted and "சரியா" not in emitted and len(sess.said) == n
    emitted = await _run_llm(agent, monkeypatch, "இது சரியா?")
    assert emitted == "" and sess.said[-1] == agent.fixed["confirm_ask"]
    agent.state.confirmations = 1
    emitted = await _run_llm(agent, monkeypatch, "shall I confirm?")
    assert emitted == "" and sess.said[-1] == agent.fixed["second_confirm_ask"]
    assert agent.state.confirmations == 1 and agent.state.stage == "confirming"  # code still owns both confirmations


@pytest.mark.parametrize("spoken", ["OMR", "OMR road la", "Old Mahabalipuram Road", "ஓஎம்ஆர்", "Ponniammanmedu", "Ponniamman Medu", "பொன்னியம்மன்மேடு"])
def test_r2_x2b_omr_and_ponniammanmedu_resolve_to_gcc_not_1100(spoken: str) -> None:
    from primitives.routing import CivicRouter

    place = CivicRouter().route("garbage_not_collected", spoken).place
    assert place is not None and place.area_type == "gcc" and place.lgd_code == "252294"


@pytest.mark.parametrize("spoken", ["போடிநாயக்கனூர் பஸ் ஸ்டாண்ட் கிட்ட", "போடி நாயக்கனூர்", "Bodinayakkanur market", "Bodi Nayakanur"])
def test_r2_x2b_bodinayakanur_tamil_and_spelling_variants_resolve_to_the_municipality(spoken: str) -> None:
    from primitives.routing import CivicRouter

    place = CivicRouter().route("garbage_not_collected", spoken).place
    assert place is not None and place.lgd_code == "252897" and place.area_type == "municipality" and place.district == "Theni"


@pytest.mark.parametrize(
    "text, ex",
    [
        ("Eldams சாலை பக்கத்துல குப்பை எடுக்கல", {"issue": "குப்பை எடுக்கல", "landmark_spoken": "Eldams சாலை", "intent_id": "garbage_not_collected"}),
        ("kuppai edukkala, bus stand kitta", {"issue": "kuppai edukkala", "landmark_spoken": "bus stand", "intent_id": "garbage_not_collected"}),
        ("street light eriyala near the cabin office", {"issue": "street light eriyala", "landmark_spoken": "cabin office", "intent_id": "streetlight_out"}),
    ],
)
def test_r2_bug_o_one_issue_with_place_words_is_not_multi_issue(text: str, ex: dict) -> None:
    from core.state import DraftState
    from primitives.post_readback import resolve_multi_issue
    from primitives.routing import CivicRouter

    st = DraftState(call_id="r2-o", consent=True, stage="collecting")
    resolve_multi_issue(st, CivicRouter(), text, dict(ex))
    assert st.form.multi_issues == []


def test_r2_bug_o_two_real_issues_still_multi_issue() -> None:
    from core.state import DraftState
    from primitives.post_readback import resolve_multi_issue
    from primitives.routing import CivicRouter

    st = DraftState(call_id="r2-o2", consent=True, stage="collecting")
    resolve_multi_issue(st, CivicRouter(), "kuppai edukkala, street light um eriyala", {"issue": "kuppai, street light", "landmark_spoken": "Adyar"})
    assert set(st.form.multi_issues) == {"garbage_not_collected", "streetlight_out"}
