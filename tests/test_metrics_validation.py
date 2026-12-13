"""Deterministic unit tests for native conversation_item_added telemetry, split-utterance filter, and null-field validator."""
from __future__ import annotations

import json
import logging
from pathlib import Path
from types import SimpleNamespace

from core.metrics import MetricsLogger, SplitUtteranceFilter, validate_metrics_rows
from core.state import DraftState
from primitives.privacy_firewall import PrivacyFirewall


def test_metrics_logger_conversation_items_unconsented_omits_text_and_summary(tmp_path: Path) -> None:
    log_path = tmp_path / "metrics.jsonl"
    st = DraftState(call_id="test-unconsented", consent=False, stage="consent")
    ml = MetricsLogger(log_path, PrivacyFirewall(), st)

    # Split-utterance logging filter
    filt = SplitUtteranceFilter(ml)
    rec = logging.LogRecord("livekit.agents", logging.WARNING, "", 0, "stt end of speech received while vad is still in a speech segment", (), None)
    assert filt.filter(rec) is True
    assert ml.split_utterance_warnings == 1

    # Initial fixed greeting (no prior user turn -> e2e_latency may be None)
    ml.expect_fixed_reply("fixed_greeting", cached_audio=True)
    ml.on_conversation_item_added(SimpleNamespace(
        item=SimpleNamespace(id="m0", type="message", role="assistant", text_content="வணக்கம்", interrupted=False, metrics={"playback_latency": 0.02})
    ))

    # User declines (unconsented -> NO text key written, NO placeholder confidence)
    ml.note_stt_meta(language="ta-IN", confidence=None)
    ml.on_conversation_item_added(SimpleNamespace(
        item=SimpleNamespace(id="m1", type="message", role="user", text_content="வேண்டாம்", metrics={"stopped_speaking_at": 100.0, "transcription_delay": 0.1, "end_of_turn_delay": 0.08, "on_user_turn_completed_delay": 0.01})
    ))

    # Fixed declined goodbye (prior user turn -> e2e_latency computed cleanly)
    ml.expect_fixed_reply("fixed", cached_audio=True)
    ml.on_conversation_item_added(SimpleNamespace(
        item=SimpleNamespace(id="m2", type="message", role="assistant", text_content="நன்றி", interrupted=False, metrics={"started_speaking_at": 100.4, "playback_latency": 0.03})
    ))
    ml.write_call_summary(outcome="declined")

    rows = [json.loads(l) for l in log_path.read_text(encoding="utf-8").splitlines() if l.strip()]
    assert len(rows) == 4
    user_row = rows[1]
    assert user_row["type"] == "user_message"
    assert "text" not in user_row
    assert "confidence" not in user_row
    assert user_row["language"] == "ta-IN"
    assert validate_metrics_rows(rows) == []


def test_validate_metrics_rows_enforces_all_five_reply_types() -> None:
    good_rows = [
        {
            "type": "assistant_message", "session_id": "s1", "reply_kind": "llm", "interrupted": False,
            "e2e_latency": 1.2, "transcription_delay": 0.1, "end_of_turn_delay": 0.08,
            "on_user_turn_completed_delay": 0.01, "llm_node_ttft": 0.15, "llm_node_ttfs": 0.25,
            "tts_node_ttfb": 0.14, "playback_latency": 0.03,
        },
        {
            "type": "assistant_message", "session_id": "s1", "reply_kind": "llm_after_tool", "interrupted": False,
            "llm_node_ttft": 0.14, "llm_node_ttfs": 0.22, "tts_node_ttfb": 0.13, "playback_latency": 0.02,
        },
        {
            "type": "assistant_message", "session_id": "s1", "reply_kind": "fixed", "has_prior_user_turn": True,
            "interrupted": False, "tts_node_ttfb": 0.0, "playback_latency": 0.02, "e2e_latency": 0.35,
        },
        {
            "type": "assistant_message", "session_id": "s1", "reply_kind": "llm", "interrupted": True,
            "e2e_latency": None, "tts_node_ttfb": None,
        },
        {
            "type": "call_summary", "session_id": "s1", "start_ts": 1.0, "end_ts": 10.0, "duration_s": 9.0,
            "outcome": "sealed", "turn_count": 5, "tts_400_count": 0, "llm_worded_replies": 3,
            "fixed_replies": 2, "split_utterance_warnings": 0, "max_intra_reply_gap_ms": 18.0, "reconnected": False,
        },
    ]
    assert validate_metrics_rows(good_rows) == []

    # Missing llm_node_ttfs fails LLM check
    bad = [dict(good_rows[0], llm_node_ttfs=None)]
    errs = validate_metrics_rows(bad)
    assert len(errs) == 1 and "llm_node_ttfs" in errs[0]

    # Missing e2e_latency on post-user fixed reply fails
    bad_fixed = [dict(good_rows[2], e2e_latency=None)]
    errs_f = validate_metrics_rows(bad_fixed)
    assert len(errs_f) == 1 and "e2e_latency" in errs_f[0]


def test_fixed_reply_queue_does_not_mislab_llm_preamble_before_tool(tmp_path: Path) -> None:
    log_path = tmp_path / "metrics_preamble.jsonl"
    st = DraftState(call_id="test-preamble", consent=True, stage="collecting")
    ml = MetricsLogger(log_path, PrivacyFirewall(), st)
    ml.on_conversation_item_added(SimpleNamespace(
        item=SimpleNamespace(id="u1", type="message", role="user", text_content="Anna Nagar குப்பை", metrics={"stopped_speaking_at": 10.0, "transcription_delay": 0.2, "end_of_turn_delay": 0.2, "on_user_turn_completed_delay": 0.01})
    ))
    # Tool queues expect_fixed_reply BEFORE the LLM preamble finishes playout
    ml.expect_fixed_reply("fixed", cached_audio=False)
    ml.on_conversation_item_added(SimpleNamespace(
        item=SimpleNamespace(id="a1", type="message", role="assistant", text_content="ஒரு நிமிஷம்.", interrupted=False, metrics={"e2e_latency": 0.8, "llm_node_ttft": 0.25, "llm_node_ttfs": 0.30, "tts_node_ttfb": 0.14, "playback_latency": 0.001})
    ))
    ml.on_conversation_item_added(SimpleNamespace(
        item=SimpleNamespace(id="a2", type="message", role="assistant", text_content="சரிபார்க்கிறேன்", interrupted=False, metrics={"e2e_latency": 2.0, "tts_node_ttfb": 0.13, "playback_latency": 0.001})
    ))
    rows = [json.loads(l) for l in log_path.read_text(encoding="utf-8").splitlines() if l.strip()]
    assert rows[1]["reply_kind"] == "llm"
    assert rows[2]["reply_kind"] == "fixed"
    assert validate_metrics_rows(rows) == []
