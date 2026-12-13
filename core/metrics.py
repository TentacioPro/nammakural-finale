"""Native LiveKit 1.9 telemetry, events, UsageCollector cost tracking, split-utterance filter, and strict validator."""
from __future__ import annotations

import json, logging, os, shutil, threading, time, warnings, wave
from collections import deque; from pathlib import Path
from typing import Any
from primitives.post_readback import detect_asked_slot
import numpy as np, yaml
from livekit import rtc
from livekit.agents.metrics import UsageCollector
from livekit.agents.voice import io as voice_io

from core.state import DATA_DIR, DraftState
from primitives.privacy_firewall import PrivacyFirewall

SCHEMA_VERSION = 2
SPLIT_WARNING_PHRASE = "stt end of speech received while vad is still in a speech segment"
VALID_EVENTS = frozenset({"consent_decision", "tool_call", "verifier_result", "p0_trigger", "llm_fallback", "close", "typed_turn", "pin", "confirm_tap", "geocode"})
TIMING_8 = ("e2e_latency", "transcription_delay", "end_of_turn_delay", "on_user_turn_completed_delay", "llm_node_ttft", "llm_node_ttfs", "tts_node_ttfb", "playback_latency")
TIMING_TOOL_4 = ("llm_node_ttft", "llm_node_ttfs", "tts_node_ttfb", "playback_latency")
SUMMARY_FIELDS = ("session_id", "start_ts", "end_ts", "duration_s", "outcome", "turn_count", "tts_400_count", "llm_worded_replies", "fixed_replies", "split_utterance_warnings", "max_intra_reply_gap_ms", "reconnected")
SUMMARY_V2_REQUIRED = ("nudges", "tts_chars", "cached_tts_chars", "stt_audio_s", "llm_prompt_tokens", "llm_completion_tokens", "cost_inr", "recording_s")


def load_pricing(path: Path = DATA_DIR / "pricing.yaml") -> dict[str, Any]:
    return yaml.safe_load(path.read_text(encoding="utf-8")) or {}


def compute_cost_inr(tts_chars: int, stt_audio_s: float, llm_prompt_tokens: int, llm_completion_tokens: int, pricing: dict[str, Any] | None = None) -> float:
    r = (pricing or load_pricing()).get("rates") or {}; g = lambda k: float(r.get(k, 0.0))
    return round(
        (tts_chars / 1000.0) * g("bulbul_v4_flash_per_1k_chars")
        + (stt_audio_s / 60.0) * g("saaras_v4_per_min")
        + (llm_prompt_tokens * g("llm_input_per_1m_tokens") + llm_completion_tokens * g("llm_output_per_1m_tokens")) / (1000.0 * 1000.0),
        6,
    )


class CallRecorder:
    """Consent-gated 2-track 16-bit mono WAV recorder (zero disk/memory before start())."""
    def __init__(self, base_dir: Path, session_id: str, *, enabled: bool, store_agent_track: bool = True, pad_tolerance_s: float = 0.06) -> None:
        self._dir, self.enabled, self.store_agent_track, self._pad_tol_s = base_dir / session_id, enabled, store_agent_track, pad_tolerance_s
        self.active = self._closed = False
        self._wf: dict[str, wave.Wave_write] = {}
        self._dur: dict[str, float] = {"caller": 0.0, "agent": 0.0}
        self._started_at: float | None = None

    def start(self) -> None:
        if self.enabled and not self.active and not self._closed:
            self._dir.mkdir(parents=True, exist_ok=True); self.active, self._started_at = True, time.time()

    def _write(self, track: str, frame: rtc.AudioFrame) -> None:
        if not self.active or self._closed or (track == "agent" and not self.store_agent_track):
            return
        if (wf := self._wf.get(track)) is None:
            wf = wave.open(str(self._dir / f"{track}.wav"), "wb")
            wf.setnchannels(1); wf.setsampwidth(2); wf.setframerate(frame.sample_rate); self._wf[track] = wf
        raw = bytes(frame.data)
        if frame.num_channels > 1:
            raw = np.frombuffer(raw, dtype=np.int16).reshape(-1, frame.num_channels).mean(axis=1).astype(np.int16).tobytes()
        frame_s = (len(raw) // 2) / max(1, frame.sample_rate)
        gap_s = (time.time() - (self._started_at or 0.0)) - frame_s - self._dur[track]
        if gap_s > self._pad_tol_s:
            n = int(gap_s * frame.sample_rate)
            wf.writeframes(b"\x00\x00" * n); self._dur[track] += n / frame.sample_rate
        wf.writeframes(raw); self._dur[track] += frame_s

    def write_caller(self, frame: rtc.AudioFrame) -> None: self._write("caller", frame)
    def write_agent(self, frame: rtc.AudioFrame) -> None: self._write("agent", frame)

    def close(self) -> tuple[str | None, float]:
        if self._closed:
            return (str(self._dir) if self.active else None), round(max(self._dur.values()), 3)
        self._closed = True
        for wf in self._wf.values():
            wf.close()
        self._wf.clear()
        if not self.active:
            return None, 0.0
        return str(self._dir), round(max(max(self._dur.values()), (time.time() - self._started_at) if self._started_at else 0.0), 3)

class RecordingAudioOutput(voice_io.AudioOutput):
    def __init__(self, next_sink: voice_io.AudioOutput, recorder: CallRecorder) -> None:
        super().__init__(label="nk-recorder", capabilities=next_sink._capabilities, next_in_chain=next_sink, sample_rate=next_sink.sample_rate)
        self._rec = recorder

    async def capture_frame(self, frame: rtc.AudioFrame) -> None:
        await super().capture_frame(frame); self._rec.write_agent(frame)
        if self.next_in_chain is not None:
            await self.next_in_chain.capture_frame(frame)

    def flush(self) -> None:
        super().flush()
        if self.next_in_chain is not None:
            self.next_in_chain.flush()

    def clear_buffer(self) -> None:
        if self.next_in_chain is not None:
            self.next_in_chain.clear_buffer()

def prune_old_recordings(base_dir: Path, retention_days: int, *, now: float | None = None) -> int:
    if not base_dir.is_dir():
        return 0
    cutoff, deleted = (now if now is not None else time.time()) - retention_days * 86400.0, 0
    for d in list(base_dir.iterdir()):
        if d.stat().st_mtime < cutoff:
            if d.is_dir():
                shutil.rmtree(d, ignore_errors=True); deleted += 1
            elif d.is_file():
                d.unlink(missing_ok=True); deleted += 1
    return deleted


class SplitUtteranceFilter(logging.Filter):
    def __init__(self, metrics: MetricsLogger) -> None:
        super().__init__()
        self._metrics = metrics

    def filter(self, record: logging.LogRecord) -> bool:
        if SPLIT_WARNING_PHRASE in record.getMessage().lower():
            self._metrics.split_utterance_warnings += 1
        return True


class MetricsLogger:
    def __init__(self, path: Path, firewall: PrivacyFirewall, state: DraftState, *, pricing: dict[str, Any] | None = None, recorder: CallRecorder | None = None, dev_trace_dir: Path | None = None) -> None:
        self.path, self.firewall, self.state, self.recorder = path, firewall, state, recorder
        self._dev_trace_dir = dev_trace_dir if dev_trace_dir is not None else (Path(os.environ.get("NK_DEV_TRACE_DIR", "/data/dev")) if os.environ.get("NK_DEV_TRACE") == "1" else None)
        self.pricing = pricing if pricing is not None else load_pricing()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self.start_ts = time.time()
        self.turn_count = self.tts_400_count = self.llm_worded_replies = self.fixed_replies = 0
        self.split_utterance_warnings = self.nudges = self.cached_tts_chars = 0
        self.max_intra_reply_gap_ms, self.reconnected = 0.0, False
        self.recording_path: str | None = None
        self.recording_s: float = 0.0
        self._summary_written = self._seen_user_turn = self._tool_ran_since_user = self._close_logged = False
        self._last_user_metrics: dict[str, Any] = {}
        self._last_stt_meta: dict[str, Any] = {}
        self._last_stt_timing: tuple[float, float] | None = None
        self._logged_msg_ids: set[str] = set(); self._pending_tap_ts: float | None = None
        self._fixed_by_handle: dict[str, tuple[str, bool, float | None]] = {}
        self._fixed_by_msg: dict[str, tuple[str, bool, float | None]] = {}
        self._pending_fixed_kinds: deque[tuple[str, bool, float | None]] = deque()
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", DeprecationWarning)
            self._usage = UsageCollector()

    def dev_trace(self, who: str, text: str) -> None:
        if self._dev_trace_dir is None or not text or not self.state.consent:
            return
        self._dev_trace_dir.mkdir(parents=True, exist_ok=True)
        row = {"ts": round(time.time(), 3), "stage": self.state.stage, "who": who, "text": self.firewall.scrub(text).redacted_text}
        with self._lock, (self._dev_trace_dir / f"{self.state.call_id}.log").open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")

    def _append(self, row: dict[str, Any]) -> None:
        row.setdefault("schema_version", SCHEMA_VERSION)
        safe = self.firewall.scrub_dict(row)
        with self._lock, self.path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(safe, ensure_ascii=False) + "\n")

    def event(self, event_name: str, /, **fields: Any) -> dict[str, Any] | None:
        if event_name not in VALID_EVENTS:
            raise ValueError(f"Unknown event name: {event_name}")
        if event_name == "close" and self._close_logged: return None
        if event_name == "close": self._close_logged = True
        elif event_name == "pin": self._tool_ran_since_user = True
        elif event_name == "confirm_tap" or fields.get("result") == "screen": self._pending_tap_ts = time.time()
        if not self.state.consent:
            fields = {k: v for k, v in fields.items() if k not in ("text", "user_text", "transcript")}
        if "name" in fields:
            fields["tool"] = fields.pop("name")
        row = {"type": "event", "session_id": self.state.call_id, "ts": round(time.time(), 3), "stage": self.state.stage, "name": event_name, **fields}
        self._append(row)
        return row

    def on_metrics_collected(self, ev: Any) -> None:
        if (m := getattr(ev, "metrics", None)) is not None:
            self._usage.collect(m)

    def expect_fixed_reply(self, kind: str = "fixed", *, cached_audio: bool = False, cached_chars: int = 0, handle: Any = None) -> None:
        tap_ts, self._pending_tap_ts = (self._pending_tap_ts, None) if kind != "fixed_greeting" else (None, self._pending_tap_ts)
        if cached_audio and cached_chars > 0: self.cached_tts_chars += cached_chars
        if handle is not None and (hid := str(getattr(handle, "id", "") or "")):
            self._fixed_by_handle[hid] = (kind, cached_audio, tap_ts)
            def _bind(it: Any) -> None:
                if (entry := self._fixed_by_handle.pop(hid, None)) is not None and (mid := str(getattr(it, "id", "") or "")):
                    self._fixed_by_msg[mid] = entry
            for it in (getattr(handle, "chat_items", None) or ()):
                _bind(it)
            if hid in self._fixed_by_handle:
                if callable(is_done := getattr(handle, "done", None)) and is_done():
                    self._fixed_by_handle.pop(hid, None)
                    return
                if callable(add_item := getattr(handle, "_add_item_added_callback", None)):
                    add_item(_bind)
                if callable(add_done := getattr(handle, "add_done_callback", None)):
                    add_done(lambda _h: self._fixed_by_handle.pop(hid, None))
            return
        self._pending_fixed_kinds.append((kind, cached_audio, tap_ts))

    def note_stt_meta(self, *, language: str | None = None, confidence: float | None = None) -> None:
        self._last_stt_meta = {k: v for k, v in (("language", language), ("confidence", confidence)) if v is not None}

    def note_stt_turn_timing(self, *, speech_end_at: float, final_at: float) -> None:
        self._last_stt_timing = (speech_end_at, final_at)

    def note_user_turn_metrics(self, user_metrics: dict[str, Any] | None) -> None:
        if user_metrics:
            self._last_user_metrics = dict(user_metrics)
        self._seen_user_turn, self._tool_ran_since_user, self._pending_tap_ts = True, False, None

    def note_intra_gap(self, gap_ms: float) -> None:
        self.max_intra_reply_gap_ms = max(self.max_intra_reply_gap_ms, round(gap_ms, 2))

    def log_user_message(self, item: Any) -> None:
        msg_id = str(getattr(item, "id", "") or "")
        if msg_id and msg_id in self._logged_msg_ids:
            return
        if msg_id:
            self._logged_msg_ids.add(msg_id)
        self.turn_count += 1
        now = time.time()
        m = dict(getattr(item, "metrics", None) or {})
        if self._last_stt_timing is not None:
            sp_end, fin_at = self._last_stt_timing
            self._last_stt_timing = None
            m.setdefault("stopped_speaking_at", sp_end)
            m.setdefault("transcription_delay", max(0.0, fin_at - sp_end))
            m.setdefault("end_of_turn_delay", max(0.0, now - sp_end)); m.setdefault("on_user_turn_completed_delay", 0.0)
        self.note_user_turn_metrics(m)
        raw_text = getattr(item, "text_content", "") or ""
        row: dict[str, Any] = {
            "type": "user_message", "ts": round(now, 3), "session_id": self.state.call_id,
            "rev": self.state.rev, "stage": self.state.stage, "words": len(raw_text.split()),
        }
        if self.state.consent:
            row["text"] = raw_text
        for k in ("transcription_delay", "end_of_turn_delay", "on_user_turn_completed_delay"):
            if m.get(k) is not None:
                row[k] = round(float(m[k]), 4)
        for k in ("language", "confidence"):
            if k in self._last_stt_meta:
                row[k] = self._last_stt_meta[k]
        self._append(row)

    def on_conversation_item_added(self, ev: Any) -> None:
        item = getattr(ev, "item", None)
        if item is None:
            return
        itype = getattr(item, "type", "")
        if itype == "function_call_output":
            self._tool_ran_since_user = True
            return
        if itype != "message":
            return
        role = getattr(item, "role", "")
        if role == "user":
            self.log_user_message(item)
            return
        if role != "assistant":
            return
        msg_id = str(getattr(item, "id", "") or "")
        if msg_id and msg_id in self._logged_msg_ids:
            return
        if msg_id:
            self._logged_msg_ids.add(msg_id)
        interrupted, used_cache, tap_ts = bool(getattr(item, "interrupted", False)), False, None
        m = dict(getattr(item, "metrics", None) or {})
        if msg_id and msg_id in self._fixed_by_msg:
            reply_kind, used_cache, tap_ts = self._fixed_by_msg.pop(msg_id)
        elif self._pending_fixed_kinds and m.get("llm_node_ttft") is None:
            reply_kind, used_cache, tap_ts = self._pending_fixed_kinds.popleft()
        elif self._tool_ran_since_user:
            reply_kind = "llm_after_tool"
        else:
            reply_kind = "llm"
        if reply_kind in ("llm", "llm_after_tool"):
            self.llm_worded_replies += 1
        else: self.fixed_replies += 1
        raw_text = getattr(item, "text_content", "") or ""
        self.dev_trace("agent", raw_text); um = self._last_user_metrics
        row: dict[str, Any] = {
            "type": "assistant_message", "ts": round(time.time(), 3), "session_id": self.state.call_id,
            "rev": self.state.rev, "stage": self.state.stage, "reply_kind": reply_kind,
            "has_prior_user_turn": self._seen_user_turn and reply_kind != "fixed_greeting",
            "interrupted": interrupted, "chars": len(raw_text), "words": len(raw_text.split()),
            "started_speaking_at": round(float(m["started_speaking_at"]), 4) if m.get("started_speaking_at") is not None else None,
            "stopped_speaking_at": round(float(m["stopped_speaking_at"]), 4) if m.get("stopped_speaking_at") is not None else None,
            "llm_node_tps": round(float(m["llm_node_tps"]), 2) if m.get("llm_node_tps") is not None else None,
        }
        if self.state.consent or reply_kind == "fixed_greeting": row["text"] = raw_text
        if tap_ts is not None: row["trigger"] = "tap"
        if slot := detect_asked_slot(raw_text, self.state, reply_kind): row["asked_slot"] = slot
        merged: dict[str, float | None] = {
            "e2e_latency": m.get("e2e_latency"),
            "transcription_delay": m.get("transcription_delay", um.get("transcription_delay")),
            "end_of_turn_delay": m.get("end_of_turn_delay", um.get("end_of_turn_delay")),
            "on_user_turn_completed_delay": m.get("on_user_turn_completed_delay", um.get("on_user_turn_completed_delay")),
            "llm_node_ttft": m.get("llm_node_ttft"), "llm_node_ttfs": m.get("llm_node_ttfs"),
            "tts_node_ttfb": m.get("tts_node_ttfb"), "playback_latency": m.get("playback_latency"),
        }
        if tap_ts is not None: merged["e2e_latency"] = max(0.0, float(m.get("started_speaking_at") or time.time()) - tap_ts)
        elif merged["e2e_latency"] is None and row["has_prior_user_turn"] and m.get("started_speaking_at") is not None and um.get("stopped_speaking_at") is not None:
            merged["e2e_latency"] = max(0.0, float(m["started_speaking_at"]) - float(um["stopped_speaking_at"]))
        if used_cache and merged["tts_node_ttfb"] is None and not interrupted: merged["tts_node_ttfb"] = 0.0
        for k, v in merged.items():
            row[k] = round(float(v), 4) if v is not None else None
        self._append(row)

    def resolve_outcome(self) -> str:
        if self.state.stage == "sealed":
            return "sealed"
        if self.state.consent_declined:
            return "declined"
        return "incomplete" if (self.state.consent and self.state.stage == "closed") else "dropped"

    def write_call_summary(self, *, outcome: str | None = None) -> dict[str, Any] | None:
        if self._summary_written:
            return None
        self._summary_written = True
        if self.recorder is not None:
            self.recording_path, self.recording_s = self.recorder.close()
        end_ts, resolved = time.time(), outcome or self.resolve_outcome()
        u = self._usage.get_summary()
        tts_chars, stt_s = int(u.tts_characters_count), round(float(u.stt_audio_duration), 3)
        ptok, ctok = int(u.llm_prompt_tokens), int(u.llm_completion_tokens)
        has_draft = resolved not in ("declined", "dropped") and self.state.consent
        row = {
            "type": "call_summary", "session_id": self.state.call_id, "start_ts": round(self.start_ts, 3),
            "end_ts": round(end_ts, 3), "duration_s": round(max(0.0, end_ts - self.start_ts), 3),
            "outcome": resolved, "turn_count": self.turn_count, "tts_400_count": self.tts_400_count,
            "llm_worded_replies": self.llm_worded_replies, "fixed_replies": self.fixed_replies,
            "split_utterance_warnings": self.split_utterance_warnings, "max_intra_reply_gap_ms": round(self.max_intra_reply_gap_ms, 2),
            "reconnected": self.reconnected, "nudges": self.nudges,
            "draft_id": self.state.draft_id if has_draft else None, "final_rev": self.state.rev if has_draft else None,
            "tts_chars": tts_chars, "cached_tts_chars": self.cached_tts_chars, "stt_audio_s": stt_s,
            "llm_prompt_tokens": ptok, "llm_completion_tokens": ctok,
            "cost_inr": compute_cost_inr(tts_chars, stt_s, ptok, ctok, self.pricing),
            "recording_path": self.recording_path if self.recording_s > 0.0 else None, "recording_s": round(self.recording_s, 3),
        }
        self._append(row)
        return row


def validate_metrics_rows(rows: list[dict[str, Any]]) -> list[str]:
    """Strict null-field validator per reply type + v2 conditional-null rules for draft_id/final_rev/recording_path."""
    errors: list[str] = []
    for idx, row in enumerate(rows):
        rtype, sid = row.get("type"), row.get("session_id", "?")
        if rtype == "call_summary":
            req = SUMMARY_FIELDS + (SUMMARY_V2_REQUIRED if int(row.get("schema_version") or 1) >= 2 else ())
            if missing := [f for f in req if row.get(f) is None]:
                errors.append(f"row {idx} ({sid}) call_summary null fields: {missing}")
            if int(row.get("schema_version") or 1) >= 2:
                out = row.get("outcome")
                if out not in ("declined", "dropped"):
                    if miss_d := [f for f in ("draft_id", "final_rev") if row.get(f) is None]:
                        errors.append(f"row {idx} ({sid}) call_summary {out} null fields: {miss_d}")
                if float(row.get("recording_s") or 0.0) > 0.0 and row.get("recording_path") is None:
                    errors.append(f"row {idx} ({sid}) call_summary recording_s>0 with null recording_path")
        elif rtype == "assistant_message":
            if row.get("interrupted") is True:
                continue
            rk = row.get("reply_kind")
            if rk == "llm":
                req = TIMING_8
            elif rk == "llm_after_tool":
                req = TIMING_TOOL_4
            elif rk in ("fixed", "fixed_greeting"):
                req = ("tts_node_ttfb", "playback_latency") + (("e2e_latency",) if row.get("has_prior_user_turn") else ())
            else:
                errors.append(f"row {idx} ({sid}) unknown reply_kind: {rk}")
                continue
            if missing := [f for f in req if row.get(f) is None]:
                errors.append(f"row {idx} ({sid}) {rk} null fields: {missing}")
    return errors
