"""Finale r3 guards: N1 never-heard caller hold, N2 rejoin reply, N3 'nothing' to the issue question."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from core.state import load_runtime
from tests.test_pass2_guards import _make_agent

AWAY = SimpleNamespace(old_state="listening", new_state="away")


def _rt(close_s: float) -> dict:
    rt = load_runtime()
    rt["silence"] = {**rt["silence"], "user_away_timeout_s": 0.0, "zero_turn_close_s": close_s, "close_playout_timeout_s": 0.05}
    return rt


async def _aways(agent, n: int) -> None:
    for _ in range(n):
        agent.on_user_state_changed(AWAY)
        await asyncio.sleep(0.05)


def _closes(tmp_path: Path) -> list[dict]:
    rows = [json.loads(l) for l in (tmp_path / "metrics.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()]
    return [r for r in rows if r.get("type") == "event" and r.get("name") == "close"]


@pytest.mark.asyncio
async def test_n1_zero_turn_caller_hears_cant_hear_line_and_is_not_closed_at_old_point(tmp_path: Path) -> None:
    agent, sess, *_r, disc = _make_agent(tmp_path, stage="collecting", consent=True, runtime=_rt(0.4))
    await _aways(agent, 3)
    assert sess.said[0] == agent.fixed["nudge"]
    assert sess.said[1] == agent.fixed["nudge_cant_hear"] and "type" in sess.said[1]
    assert not agent._closing and disc == []
    await asyncio.sleep(0.5)
    assert agent._closing and disc == [True] and _closes(tmp_path)[-1]["path"] == "away"


@pytest.mark.asyncio
async def test_n1_zero_turn_hold_cancelled_once_caller_types(tmp_path: Path) -> None:
    agent, sess, *_r, disc = _make_agent(tmp_path, stage="collecting", consent=True, runtime=_rt(0.3))
    await _aways(agent, 3)
    agent._heard = True  # a typed/spoken turn arrived during the hold
    await asyncio.sleep(0.4)
    assert not agent._closing and disc == []


@pytest.mark.asyncio
async def test_n1_consent_backstop_deferred_for_zero_turn_caller(tmp_path: Path) -> None:
    rt = _rt(0.3)
    rt["consent"] = {**rt["consent"], "backstop_s": 0.05}
    agent, sess, *_r, disc = _make_agent(tmp_path, stage="consent", consent=False, runtime=rt)
    agent.start_timers()
    await asyncio.sleep(0.15)
    assert not agent._closing
    await asyncio.sleep(0.4)
    assert agent._closing and _closes(tmp_path)[-1]["path"] == "consent_backstop"
    agent.cancel_timers()


@pytest.mark.asyncio
async def test_n1_caller_with_turns_keeps_old_close(tmp_path: Path) -> None:
    agent, sess, *_r, disc = _make_agent(tmp_path, stage="collecting", consent=True, runtime=_rt(5.0))
    await agent.submit_text_turn("தெருவிளக்கு எரியல")
    n0 = len(sess.said)
    await _aways(agent, 3)
    assert agent.fixed["nudge_cant_hear"] not in sess.said[n0:]
    assert agent._closing and disc == [True] and _closes(tmp_path)[-1]["path"] == "away"


class _EvSession:
    """Adds an event registry to the fake session so primitives can hook session events."""

    def __init__(self, base) -> None:
        self._base, self.handlers = base, {}

    def __getattr__(self, name):
        return getattr(self._base, name)

    def on(self, name, cb=None):
        self.handlers.setdefault(name, []).append(cb)
        return cb

    def emit(self, name, ev) -> None:
        for cb in self.handlers.get(name, []):
            cb(ev)


def _rejoin_agent(tmp_path: Path, stage: str = "collecting", consent: bool = True):
    rt = load_runtime()
    rt["reconnect"] = {"reply_watchdog_s": 0.1}
    agent, sess, *_r = _make_agent(tmp_path, stage=stage, consent=consent, runtime=rt)
    ev_sess = _EvSession(sess)
    agent._activity = SimpleNamespace(session=ev_sess)
    return agent, sess, ev_sess


def _item(role: str):
    return SimpleNamespace(item=SimpleNamespace(type="message", role=role))


@pytest.mark.asyncio
async def test_n2_no_reply_after_rejoin_respeaks_last_prompt(tmp_path: Path) -> None:
    agent, sess, ev = _rejoin_agent(tmp_path)
    agent.state.previous_agent_replies.append("எந்த இடம்னு சொல்லுங்க?")
    stuck = sess.say("stuck greeting")
    stuck._hang = True
    assert (await agent.handle_control_rpc({"action": "rejoin"}))["ok"] is True
    ev.emit("conversation_item_added", _item("user"))
    await asyncio.sleep(0.25)
    assert sess.interrupted >= 1 and sess.said[-1] == "எந்த இடம்னு சொல்லுங்க?"


@pytest.mark.asyncio
async def test_n2_consent_stage_rejoin_respeaks_consent_ask(tmp_path: Path) -> None:
    agent, sess, ev = _rejoin_agent(tmp_path, stage="consent", consent=False)
    await agent.handle_control_rpc({"action": "rejoin"})
    await agent.handle_control_rpc({"action": "rejoin"})  # page sends rejoin twice; hook once
    ev.emit("conversation_item_added", _item("user"))
    await asyncio.sleep(0.25)
    assert sess.said == [agent.fixed["consent_reask"]]


@pytest.mark.asyncio
async def test_n2_reply_in_time_after_rejoin_is_left_alone(tmp_path: Path) -> None:
    agent, sess, ev = _rejoin_agent(tmp_path)
    await agent.handle_control_rpc({"action": "rejoin"})
    ev.emit("conversation_item_added", _item("user"))
    ev.emit("agent_state_changed", SimpleNamespace(new_state="speaking"))
    await asyncio.sleep(0.25)
    assert sess.said == [] and sess.interrupted == 0


async def _turn(agent, text: str) -> bool:
    """Run one voice turn; True when the agent stopped the LLM (fixed handling)."""
    from livekit.agents import llm
    from livekit.agents.llm import StopResponse

    try:
        await agent.on_user_turn_completed(llm.ChatContext(), llm.ChatMessage(role="user", content=[text]))
    except StopResponse:
        return True
    return False


@pytest.mark.asyncio
@pytest.mark.parametrize("text", ["Nothing.", "no problem", "No complaint", "ஒண்ணுமில்ல", "பிரச்சனை இல்ல", "ஒன்னும் இல்லை"])
async def test_n3_no_problem_answer_gets_fixed_line_not_landmark_ask(tmp_path: Path, text: str) -> None:
    agent, sess, ver, *_r = _make_agent(tmp_path, stage="collecting", consent=True)
    assert await _turn(agent, text) is True
    assert sess.said == [agent.fixed["no_problem"]] and sess.generated == [] and ver.enqueued == []
    assert not agent._closing


@pytest.mark.asyncio
async def test_n3_confirming_no_problem_closes_politely(tmp_path: Path) -> None:
    agent, sess, _v, _s, _c, disc = _make_agent(tmp_path, stage="collecting", consent=True)
    await _turn(agent, "Nothing")
    assert await _turn(agent, "ஆமா") is True
    await asyncio.sleep(0.05)
    assert agent._closing and disc == [True] and sess.said[-1] == agent.fixed["goodbye_declined"]
    assert _closes(tmp_path)[-1]["path"] == "no_problem"


@pytest.mark.asyncio
@pytest.mark.parametrize("text", ["தண்ணி இல்ல", "no water since 3 days", "குப்பை எடுக்கல வேற பிரச்சனை இல்ல"])
async def test_n3_real_issue_is_not_treated_as_no_problem(tmp_path: Path, text: str) -> None:
    agent, sess, ver, *_r = _make_agent(tmp_path, stage="collecting", consent=True)
    await _turn(agent, text)
    assert agent.fixed["no_problem"] not in sess.said and ver.enqueued and not agent._closing


@pytest.mark.asyncio
async def test_n3_issue_after_no_problem_line_continues_collecting(tmp_path: Path) -> None:
    agent, sess, ver, *_r = _make_agent(tmp_path, stage="collecting", consent=True)
    await _turn(agent, "nothing")
    await _turn(agent, "தெருவிளக்கு எரியல")
    assert not agent._closing and ver.enqueued == ["தெருவிளக்கு எரியல"]
