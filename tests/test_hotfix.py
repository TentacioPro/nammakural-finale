"""Regression coverage for the four finale hotfixes."""
import asyncio
import json

import pytest
from livekit.agents import llm
from livekit.agents.voice import Agent, ModelSettings

from core.state import load_locale
from primitives.forms import missing
from primitives.geo import validate
from primitives.routing import DATA_DIR, CivicRouter, norm_text
from tests.test_pass2_guards import _make_agent


def test_saaras_keyterms_are_issue_terms_without_place_aliases():
    index = json.loads((DATA_DIR / "place_index.json").read_text(encoding="utf-8"))
    place_names = {norm_text(name) for key in ("aliases", "districts") for name in index[key]}
    terms = {norm_text(term) for term in load_locale()["keyterms"]}

    assert not terms & (place_names | {"tower park", "anna arch", "phoenix marketcity"})
    assert {"தெருவிளக்கு", "குடிநீர்", "மின் கம்பி"} <= terms

@pytest.mark.asyncio
@pytest.mark.parametrize("blocked_reply", [
    ("Let me check: ", "LI", "VE STATE: stage=collecting"),
    ("awaiting_final_", "confirmation"),
    ("Please use Zone ", "08."),
])
async def test_llm_filters_internal_reply_before_speech(tmp_path, monkeypatch, blocked_reply):
    agent, session, *_ = _make_agent(tmp_path, stage="collecting", consent=True)
    attempts = 0

    async def model(*_args):
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            for text in blocked_reply:
                yield llm.ChatChunk(id="bad", delta=llm.ChoiceDelta(role="assistant", content=text))
        else:
            yield "Where is the streetlight?"

    monkeypatch.setattr(Agent.default, "llm_node", model)
    output = [chunk async for chunk in agent.llm_node(llm.ChatContext(), [], ModelSettings())]

    assert output == ["Where is the streetlight?"]
    assert attempts == 2
    assert session.said == [agent.fixed["llm_filler"]]
    assert agent.state.previous_agent_replies == ["Where is the streetlight?"]


@pytest.mark.asyncio
async def test_llm_stops_retrying_after_two_internal_replies(tmp_path, monkeypatch):
    agent, session, *_ = _make_agent(tmp_path, stage="collecting", consent=True)
    attempts = 0

    async def model(*_args):
        nonlocal attempts
        attempts += 1
        yield "landmark_spoken"

    monkeypatch.setattr(Agent.default, "llm_node", model)
    output = [chunk async for chunk in agent.llm_node(llm.ChatContext(), [], ModelSettings())]

    assert output == []
    assert attempts == 2
    assert session.said == [agent.fixed["llm_filler"], agent.fixed["llm_apology"]]
    assert agent.state.previous_agent_replies == []

@pytest.mark.asyncio
@pytest.mark.parametrize("correction, replacement", [
    ("Not Tower Park, it's Guindy.", "Guindy"),
    ("not Tower Park it’s Guindy", "Guindy"),
    ("Tower Park இல்ல, Guindy", "Guindy"),
    ("Tower Park கிடையாது", ""),
    ("not Tower Park", ""),
])
async def test_negated_landmark_replaces_or_clears_current_place(tmp_path, correction, replacement):
    agent, session, verifier, *_ = _make_agent(tmp_path, stage="collecting", consent=True)
    router = CivicRouter()
    agent.state.apply_extraction(
        issue="Streetlight out",
        landmark_spoken="Tower Park",
        route=router.route("streetlight_out", "Tower Park"),
        extra={"street": "Old Street"},
    )
    await agent.read_back()
    agent.state.confirmations = 1
    original_rev = agent.state.rev

    async def caller_says(text):
        await agent.on_user_turn_completed(llm.ChatContext(), llm.ChatMessage(role="user", content=[text]))

    await caller_says(correction)

    assert agent.state.landmark_spoken == replacement
    assert agent.state.rev == original_rev + 1
    assert agent.state.confirmations == 0
    assert "Old Street" not in agent.state.form.values.values()
    assert "Tower Park" not in (agent.state.route.canonical_landmark or "")
    assert "Tower Park" not in agent.state.build_readback_text(agent.locale)
    assert verifier.enqueued == []
    if not replacement:
        assert "landmark" in {slot["key"] for slot in agent.state.missing_slots(agent.locale)}
        with pytest.raises(llm.StopResponse):
            await caller_says("not Tower Park")
        assert agent.state.rev == original_rev + 1
        assert verifier.enqueued == []
        assert len(session.said) == 1


@pytest.mark.parametrize("portal", [
    "gcc_pgrs", "cmwssb_gms", "tnpdcl_minnagam", "tnpdcl_ccms", "twad_punal", "cm_helpline_1100", "fallback",
])
@pytest.mark.parametrize("source, accuracy, ready", [
    ("device", 50, True), ("device", 51, False), ("pin", None, True),
])
def test_pin_satisfies_every_portal_place_group(portal, source, accuracy, ready):
    payload = {"lat": 13.04, "lon": 80.25, "lat3": 13.04, "lon3": 80.25, "source": source, "acc_m": accuracy}
    pin, *_ = validate(payload, [8.0, 13.7, 76.2, 80.4])
    values = {"issue": "There is no water", "duration": "Two days"}

    assert (missing(values, pin, portal, set()) == []) is ready


@pytest.mark.asyncio
@pytest.mark.parametrize("spoken_place", ["", "Saidapet"])
async def test_pin_readback_and_seal_ignore_stale_landmark(tmp_path, spoken_place):
    agent, session, *_ = _make_agent(tmp_path, stage="collecting", consent=True)
    agent.state.apply_extraction(
        issue="Streetlight out",
        landmark_spoken="Tower Park",
        route=CivicRouter().route("streetlight_out", "Tower Park"),
        extra={"street": "Old Street", "area": spoken_place},
    )
    agent.state.turns.append({"text": f"Streetlight out {spoken_place}", "rev": agent.state.rev})
    result = await agent.handle_control_rpc({"action": "gps", "source": "pin",
        "lat": 13.026, "lon": 80.224, "lat3": 13.026, "lon3": 80.224})
    assert result["ok"]
    assert agent.state.missing_slots(agent.locale) == []

    await agent.read_back()
    assert agent.state.stage == "confirming"
    readback = session.said[-1]
    assert agent.locale["card_text"]["pin_readback_ta"] in readback
    assert "Tower Park" not in readback and "Old Street" not in readback
    assert ("Saidapet" in readback) is bool(spoken_place)

    for stage in ("confirming", "sealed"):
        with pytest.raises(llm.StopResponse):
            await agent.on_user_turn_completed(
                llm.ChatContext(), llm.ChatMessage(role="user", content=["ஆமா"]),
            )
        assert agent.state.stage == stage


def _say(text):
    return llm.ChatChunk(id="s", delta=llm.ChoiceDelta(role="assistant", content=text))


@pytest.mark.asyncio
async def test_llm_releases_first_clean_sentence_before_stream_ends(tmp_path, monkeypatch):
    agent, session, *_ = _make_agent(tmp_path, stage="collecting", consent=True)
    gate = asyncio.Event()

    async def model(*_args):
        yield _say("Which street is it? ")
        await gate.wait()
        yield _say("Any landmark nearby?")

    monkeypatch.setattr(Agent.default, "llm_node", model)
    stream = agent.llm_node(llm.ChatContext(), [], ModelSettings())
    first = await asyncio.wait_for(stream.__anext__(), timeout=1.0)
    gate.set()
    rest = [chunk async for chunk in stream]

    assert first.delta.content == "Which street is it? "
    assert [chunk.delta.content for chunk in rest] == ["Any landmark nearby?"]
    assert session.said == []


@pytest.mark.asyncio
async def test_llm_drops_internal_later_sentence_without_retry(tmp_path, monkeypatch):
    agent, session, *_ = _make_agent(tmp_path, stage="collecting", consent=True)
    attempts = 0

    async def model(*_args):
        nonlocal attempts
        attempts += 1
        for text in ("Let me check. ", "LI", "VE STATE: stage=collecting. ", "Which street?"):
            yield _say(text)

    monkeypatch.setattr(Agent.default, "llm_node", model)
    output = [chunk.delta.content async for chunk in agent.llm_node(llm.ChatContext(), [], ModelSettings())]

    assert output == ["Let me check. ", "Which street?"]
    assert attempts == 1
    assert session.said == []
