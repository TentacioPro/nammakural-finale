"""Pass 2f deterministic guard tests (D27: morning batch proven failures)."""
from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest
from livekit.agents import llm
from livekit.agents.llm import StopResponse

from core.state import DATA_DIR, DraftState, load_locale
from tests.test_pass2_guards import _FakeSession, _RecordingVerifier, _make_agent


def _make_confirming(tmp_path: Path, *, runtime: dict[str, Any] | None = None):
    agent, sess, verifier, store, cards, disc = _make_agent(
        tmp_path, stage="confirming", consent=True, runtime=runtime
    )
    agent.state.rev = 1
    agent.state.readback_rev = 1
    agent.state.confirmations = 0
    agent.state.issue_spoken = "தெருவிளக்கு எரியல"
    agent.state.landmark_spoken = "டவர் பார்க்"
    agent._readback_playing = False
    agent._readback_interrupted = False
    return agent, sess, verifier, store, cards, disc


# ---------------------------------------------------------------------------
# Fix 1 (B16 / D27): At read-back, only a real correction resets approval
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("text", ["சரி அது வந்து", "நல்லா இருக்கு"])
async def test_unlisted_yes_without_detail_does_not_reset(tmp_path: Path, text: str) -> None:
    rt = {"hesitation": {"max_words": 4, "wait_s": 0.05}}
    agent, _sess, verifier, _st, _c, _d = _make_confirming(tmp_path, runtime=rt)
    with pytest.raises(StopResponse):
        await agent.on_user_turn_completed(llm.ChatContext(), llm.ChatMessage(role="user", content=["ஆமா"]))
    assert agent.state.confirmations == 1 and agent.state.stage == "confirming"

    if text == "சரி அது வந்து":
        with pytest.raises(StopResponse):
            await agent.on_user_turn_completed(llm.ChatContext(), llm.ChatMessage(role="user", content=[text]))
        t = agent._hesitation_task
        assert t is not None
        await t
    else:
        await agent.on_user_turn_completed(llm.ChatContext(), llm.ChatMessage(role="user", content=[text]))

    assert agent.state.confirmations == 1
    assert agent.state.stage == "confirming"
    assert verifier.enqueued == [text]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "phrase",
    ["சரிதான்", "ஏன் ஆமா", "எல்லாம் சரி", "எல்லாம் சரியா இருக்கு", "சரியா இருக்கு", "பண்ணிடலாம்"],
)
async def test_heard_yes_forms_count(tmp_path: Path, phrase: str) -> None:
    agent, _sess, _v, _st, _c, disc = _make_confirming(tmp_path)
    with pytest.raises(StopResponse):
        await agent.on_user_turn_completed(llm.ChatContext(), llm.ChatMessage(role="user", content=["ஆமா"]))
    assert agent.state.confirmations == 1 and agent.state.stage == "confirming"
    with pytest.raises(StopResponse):
        await agent.on_user_turn_completed(llm.ChatContext(), llm.ChatMessage(role="user", content=[phrase]))
    await asyncio.sleep(0.05)
    assert agent.state.stage == "sealed"
    assert agent.state.confirmations == 2
    assert disc == [True]


@pytest.mark.asyncio
@pytest.mark.parametrize("word", ["தப்பு", "இல்ல", "நிறுத்துங்க", "wrong"])
async def test_reject_word_resets(tmp_path: Path, word: str) -> None:
    agent, _sess, verifier, _st, _c, disc = _make_confirming(tmp_path)
    with pytest.raises(StopResponse):
        await agent.on_user_turn_completed(llm.ChatContext(), llm.ChatMessage(role="user", content=["ஆமா"]))
    assert agent.state.confirmations == 1
    await agent.on_user_turn_completed(llm.ChatContext(), llm.ChatMessage(role="user", content=[word]))
    assert agent.state.confirmations == 0
    assert agent.state.stage == "collecting"
    assert verifier.enqueued == [word]
    assert disc == []


@pytest.mark.asyncio
async def test_new_detail_resets_via_verifier(tmp_path: Path) -> None:
    agent, _sess, verifier, _st, _c, _d = _make_confirming(tmp_path)
    with pytest.raises(StopResponse):
        await agent.on_user_turn_completed(llm.ChatContext(), llm.ChatMessage(role="user", content=["ஆமா"]))
    assert agent.state.confirmations == 1
    await agent.on_user_turn_completed(llm.ChatContext(), llm.ChatMessage(role="user", content=["நல்லா இருக்கு"]))
    assert verifier.enqueued == ["நல்லா இருக்கு"]
    agent.state.apply_extraction(landmark_spoken="Anna Arch")
    assert agent.state.confirmations == 0
    assert agent.state.stage == "collecting"


@pytest.mark.asyncio
@pytest.mark.parametrize("playing", [True, False])
async def test_filler_during_and_after_readback_swallowed(tmp_path: Path, playing: bool) -> None:
    agent, _sess, verifier, _st, _c, _d = _make_confirming(tmp_path)
    with pytest.raises(StopResponse):
        await agent.on_user_turn_completed(llm.ChatContext(), llm.ChatMessage(role="user", content=["ஆமா"]))
    assert agent.state.confirmations == 1
    agent._readback_playing = playing
    with pytest.raises(StopResponse):
        await agent.on_user_turn_completed(llm.ChatContext(), llm.ChatMessage(role="user", content=["ம்ம்"]))
    assert agent.state.confirmations == 1
    assert agent.state.stage == "confirming"
    assert verifier.enqueued == []


# ---------------------------------------------------------------------------
# Fix 2 (F3 / F9): Short fixed receipt fits the 8 s close timer (no spelled id)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_seal_plays_one_fixed_receipt_without_id(tmp_path: Path) -> None:
    agent, sess, _v, _st, _c, disc = _make_confirming(tmp_path)
    agent.state.draft_id = "DRAFT-123456"
    tts_opened: list[bool] = []

    class _NoStreamTTS:
        def stream(self):
            tts_opened.append(True)
            raise AssertionError("TTS stream must not be opened for sealed receipt")

    sess.tts = _NoStreamTTS()  # type: ignore[attr-defined]
    agent.audio_cache["goodbye_sealed"] = b"\x00\x00" * 160
    agent.audio_cache["receipt_prefix"] = b"\x00\x00" * 160

    with pytest.raises(StopResponse):
        await agent.on_user_turn_completed(llm.ChatContext(), llm.ChatMessage(role="user", content=["ஆமா"]))
    with pytest.raises(StopResponse):
        await agent.on_user_turn_completed(llm.ChatContext(), llm.ChatMessage(role="user", content=["சரி"]))
    await asyncio.sleep(0.05)

    assert agent.state.stage == "sealed"
    assert disc == [True]
    assert tts_opened == []
    assert sess.said == [
        agent.locale["fixed_lines"]["second_confirm_ask"],
        agent.locale["fixed_lines"]["goodbye_sealed"],
    ]


def test_receipt_fits_close_timer() -> None:
    fixed = load_locale().get("fixed_lines") or {}
    assert "receipt_prefix" not in fixed
    assert len(fixed["goodbye_sealed"]) <= 50


# ---------------------------------------------------------------------------
# Fix 3a (F8 / F10): Prompt rule 9 — no claims of confirmations, seal or ward
# ---------------------------------------------------------------------------


def test_prompt_rule_9_present() -> None:
    import re

    prompt = (DATA_DIR / "talker_prompt.md").read_text(encoding="utf-8")
    assert "9. Things only the system says or does." in prompt
    assert "Never tell the caller how many confirmations were counted" in prompt
    assert "never say the caller said a ward, and never say a ward number aloud" in prompt
    assert "Call `end_call` only with reason `declined` or `incomplete`." in prompt
    reasons = re.findall(r"end_call\(\s*reason\s*=\s*['\"](\w+)['\"]\s*\)", prompt)
    assert set(reasons) <= {"declined", "incomplete"}
    assert "end_call(reason='sealed')" not in prompt and 'end_call(reason="sealed")' not in prompt


# ---------------------------------------------------------------------------
# Fix 3b (F8 / F10): end_call tool no longer accepts "sealed"
# ---------------------------------------------------------------------------


def test_end_call_offers_only_declined_or_incomplete() -> None:
    from core.talker import NammaKuralAgent

    doc = NammaKuralAgent.end_call.__doc__ or ""
    assert "'sealed'" not in doc and '"sealed"' not in doc
    assert "declined" in doc and "incomplete" in doc


@pytest.mark.asyncio
async def test_end_call_sealed_refused_even_when_counts_met(tmp_path: Path) -> None:
    agent, sess, _v, _st, _c, disc = _make_agent(tmp_path, stage="sealed", consent=True)
    agent.state.confirmations = 2
    agent._closing = False

    res = await agent.end_call(reason="sealed")
    assert res.reply_required is True
    assert sess.said == []
    assert disc == []


# ---------------------------------------------------------------------------
# Fix 4 (F8): Nothing missing -> read_back at once; refuse if any slot missing
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_read_back_refuses_while_one_slot_missing(tmp_path: Path) -> None:
    agent, sess, _v, _st, _c, _d = _make_agent(tmp_path, stage="collecting", consent=True)
    agent.state.issue_spoken = "தெருவிளக்கு எரியல"
    agent.state.landmark_spoken = ""
    agent.state.rev = 1

    res = await agent.read_back()
    assert res.reply_required is True
    assert agent.state.stage == "collecting"
    assert sess.said == []


def test_state_block_has_no_ready_false_line() -> None:
    st = DraftState(call_id="fix4-1", consent=True, stage="collecting")
    st.issue_spoken = "தெருவிளக்கு எரியல"
    block = st.to_talker_state_block()
    assert "ready_for_readback=False" not in block


# ---------------------------------------------------------------------------
# Fix 5 (F9): "Later" / defer ends the call with end_call(reason='incomplete')
# ---------------------------------------------------------------------------


def test_prompt_defer_rule_present() -> None:
    prompt = (DATA_DIR / "talker_prompt.md").read_text(encoding="utf-8")
    rule8 = next((line for line in prompt.splitlines() if line.startswith("8.")), "")
    assert "end_call(reason='incomplete')" in rule8
    assert "ZERO text" in rule8


# ---------------------------------------------------------------------------
# Fix 6 (F8): Read-back drops "பதிப்பு N"; verifier keeps issue apart from place/duration/script
# ---------------------------------------------------------------------------


def test_readback_has_no_version_number() -> None:
    st = DraftState(call_id="fix6-1", consent=True, stage="confirming", rev=4)
    st.issue_spoken = "தெருவிளக்கு எரியல"
    st.landmark_spoken = "டவர் பார்க்"
    rb = st.build_readback_text(load_locale())
    assert "பதிப்பு" not in rb
    assert "4" not in rb


def test_verifier_prompt_keeps_issue_apart_from_place() -> None:
    from core.verifier import VERIFIER_SYSTEM

    low = VERIFIER_SYSTEM.lower()
    assert "leave out the place and the duration" in low
    assert "tamil stays in tamil script" in low


# ---------------------------------------------------------------------------
# Fix 7 (F8): Never speak a URL; never ask a voice caller to type
# ---------------------------------------------------------------------------


def test_state_block_has_no_url() -> None:
    from core.state import CivicRouter

    st = DraftState(call_id="fix7-1", consent=True, stage="collecting")
    st.route = CivicRouter().route("streetlight_out", "Anna Nagar Tower Park")
    block = st.to_talker_state_block()
    assert "http" not in block
    assert "how_to_submit=" not in block


def test_prompt_and_state_never_offer_typing() -> None:
    st = DraftState(call_id="fix7-2", consent=True, stage="collecting")
    st.needs_review.add("landmark")
    block = st.to_talker_state_block()
    prompt = (DATA_DIR / "talker_prompt.md").read_text(encoding="utf-8")
    assert "typing box" not in block.lower()
    assert "தட்டச்சு செய்யலாம்" not in prompt
    assert "never ask the caller to type anything" in prompt
    assert "never say a web address" in prompt


# ---------------------------------------------------------------------------
# Fix 8a (D6): web/ confirm card copy says "confirm twice, in your own words"
# ---------------------------------------------------------------------------


def test_web_confirm_copy_is_d6() -> None:
    js = (DATA_DIR.parent / "web" / "assets" / "citizen.js").read_text(encoding="utf-8")
    assert "say உறுதி" not in js
    assert '\\"உறுதி\\" னு சொல்லுங்க' not in js
    assert '"உறுதி" னு சொல்லுங்க' not in js
    assert "சரின்னா சொல்லுங்க" in js
    assert "இன்னும் ஒரு முறை சரின்னு சொல்லுங்க" in js


# ---------------------------------------------------------------------------
# T1 (D26 item 2, D18): Replay library (IDs only, no Tamil, no transcripts)
# ---------------------------------------------------------------------------


def test_replay_library_is_ids_only() -> None:
    import re
    import yaml

    path = DATA_DIR.parent / "tests" / "replay" / "library.yaml"
    raw = path.read_text(encoding="utf-8")
    assert not re.search(r"[\u0B80-\u0BFF]", raw), "Tamil characters found in replay library"
    data = yaml.safe_load(raw) or {}
    rows = data.get("calls") if isinstance(data, dict) else data
    assert isinstance(rows, list) and len(rows) == 13
    allowed_keys = {"session", "folder", "outcome", "close_path", "tags"}
    sessions = []
    for row in rows:
        assert set(row.keys()) == allowed_keys
        sid = row["session"]
        assert isinstance(sid, str) and sid.startswith("nk-")
        assert isinstance(row["tags"], list) and len(row["tags"]) >= 1
        sessions.append(sid)
    assert len(set(sessions)) == 13


# ---------------------------------------------------------------------------
# T2 (D26 item 2, D18): harness_verdict.py makes LLM-worded share report-only
# ---------------------------------------------------------------------------


def test_harness_verdict_passes_run_7_with_report_only_share(capsys: pytest.CaptureFixture[str]) -> None:
    from scripts.harness_verdict import evaluate_report, main

    rep = DATA_DIR.parent / "reports" / "run-aa4de24-7.txt"
    res = evaluate_report(rep.read_text(encoding="utf-8"))
    assert res["ok"] is True
    assert res["parsed"]["llm_share_pct"] == 68.4
    rc = main([str(rep)])
    out = capsys.readouterr().out
    assert rc == 0
    assert "PASS" in out
    assert "68.4%" in out and "report-only" in out

    # Hard bar failures still fail (e.g. exact repeats > 0)
    broken = rep.read_text(encoding="utf-8").replace("Exact LLM Repeats      : 0", "Exact LLM Repeats      : 1")
    bad = evaluate_report(broken)
    assert bad["ok"] is False
    assert any("exact_repeats" in f for f in bad["failures"])


# ---------------------------------------------------------------------------
# T3 (D26 item 2, D18): Turn scorer (synthetic jsonl + synthetic wavs)
# ---------------------------------------------------------------------------


def test_score_turns_synthetic_counts_and_no_transcript_leak(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    import json
    import wave
    import numpy as np
    from scripts.score_turns import main

    def _write_wav(path: Path, sr: int, dur_s: float, tone_spans: list[tuple[float, float]]) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        n = int(sr * dur_s)
        t = np.arange(n, dtype=np.float32) / sr
        sig = np.zeros(n, dtype=np.float32)
        for s0, s1 in tone_spans:
            mask = (t >= s0) & (t < s1)
            sig[mask] = 0.25 * np.sin(2.0 * np.pi * 440.0 * t[mask])
        pcm = (np.clip(sig, -1.0, 1.0) * 32767.0).astype(np.int16)
        with wave.open(str(path), "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(sr)
            w.writeframes(pcm.tobytes())

    folder = tmp_path / "syn-review"
    folder.mkdir()
    base = 1000.0
    # Synthetic session 1: has recordings, 1 barge-in, 1 cut_at_close, 1 normal gap (~1.5 s)
    # t0 = cons_ts - 0.1 = 1000.0 (cons_ts = 1000.1)
    # Caller speaks at rec 1.0..2.0 (user_msg at 1002.2), agent replies 1003.5..1005.0 (gap = 1.5 s, interrupted=True, barge-in by user_msg at 1005.8)
    # Caller speaks at rec 5.0..5.7 (user_msg at 1005.8), agent seals & speaks at 1007.0..1015.0 (gap = 1.3 s, cut_at_close at 1007.0)
    rows = [
        {"type": "event", "session_id": "nk-syn001", "name": "consent_decision", "result": "yes", "ts": base + 0.1},
        {"type": "user_message", "session_id": "nk-syn001", "ts": base + 2.2, "text": "SECRET_CALLER_TEXT_1 தெருவிளக்கு"},
        {
            "type": "assistant_message", "session_id": "nk-syn001", "stage": "collecting",
            "ts": base + 5.0, "started_speaking_at": base + 3.5, "stopped_speaking_at": base + 5.0,
            "interrupted": True, "text": "SECRET_AGENT_TEXT_1",
        },
        {"type": "user_message", "session_id": "nk-syn001", "ts": base + 5.8, "text": "SECRET_CALLER_TEXT_2"},
        {"type": "event", "session_id": "nk-syn001", "name": "close", "path": "sealed", "ts": base + 7.0},
        {
            "type": "assistant_message", "session_id": "nk-syn001", "stage": "sealed",
            "ts": base + 15.0, "started_speaking_at": base + 7.0, "stopped_speaking_at": base + 15.0,
            "interrupted": True, "text": "SECRET_AGENT_TEXT_2",
        },
        {"type": "call_summary", "session_id": "nk-syn001", "start_ts": base, "end_ts": base + 15.0},
        # Synthetic session 2: no recordings -> audio fields must be null
        {"type": "user_message", "session_id": "nk-syn002", "ts": base + 101.0, "text": "SECRET_CALLER_NO_REC"},
        {
            "type": "assistant_message", "session_id": "nk-syn002", "stage": "closed",
            "ts": base + 102.5, "started_speaking_at": base + 102.0, "stopped_speaking_at": base + 102.5,
            "interrupted": False, "text": "SECRET_AGENT_NO_REC",
        },
        {"type": "call_summary", "session_id": "nk-syn002", "start_ts": base + 100.0, "end_ts": base + 103.0},
    ]
    (folder / "metrics-batch.jsonl").write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n", encoding="utf-8")
    _write_wav(folder / "recordings" / "nk-syn001" / "caller.wav", 16000, 10.0, [(1.0, 2.0), (5.0, 5.7)])
    _write_wav(folder / "recordings" / "nk-syn001" / "agent.wav", 16000, 10.0, [(3.5, 5.0), (7.0, 9.0)])

    rc = main([str(folder)])
    out = capsys.readouterr().out
    assert rc == 0

    scores_raw = (folder / "scores.json").read_text(encoding="utf-8")
    for secret in ("SECRET_CALLER", "SECRET_AGENT", "தெருவிளக்கு"):
        assert secret not in scores_raw
        assert secret not in out

    scores = json.loads(scores_raw)
    assert len(scores["calls"]) == 2
    c1, c2 = scores["calls"]
    assert c1["session"] == "nk-syn001"
    assert c1["agent_replies"] == 2
    assert c1["interrupted_total"] == 2
    assert c1["caller_barge_ins"] == 1
    assert c1["cut_at_close"] == 1
    assert c1["agent_talked_over_caller"] == 0
    assert c1["missed_responses_log"] == 0
    assert c1["missed_responses_audio"] == 0
    assert c1["wait_n"] == 2
    assert 1.2 <= c1["wait_p50_s"] <= 1.6
    assert c1["wait_worst_s"] >= c1["wait_p50_s"]

    assert c2["session"] == "nk-syn002"
    assert c2["agent_talked_over_caller"] is None
    assert c2["missed_responses_audio"] is None
    assert c2["wait_n"] is None
    assert c2["wait_p50_s"] is None
    assert c2["wait_p95_s"] is None
    assert c2["wait_worst_s"] is None
    assert scores["batch"]["wait_n"] == 2











