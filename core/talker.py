"""Talker Agent: stt_node (safety/PII/stop cues), on_user_turn_completed, tts_node, read_back & end_call tools."""
from __future__ import annotations

import asyncio, logging, re, time
from collections.abc import AsyncGenerator, AsyncIterable, Awaitable, Callable
from typing import Any

import numpy as np
from livekit import rtc
from livekit.agents import llm, stt
from livekit.agents.llm import StopResponse, ToolResult, function_tool
from livekit.agents.voice import Agent, ModelSettings

from core.metrics import MetricsLogger
from core.state import (
    DATA_DIR, DraftState, consent_features, detect_consent_detail, detect_register, has_phrase,
    is_backchannel, is_filler_only, is_pure_confirmation, is_trailing_hesitation, load_runtime,
)
from core.verifier import SidecarVerifier
from primitives.dedup_store import DedupStore
from primitives.draft_store import DraftLifecycle
from primitives.emergency import EmergencyAudio
from primitives.filing_guard import FilingGuard
from primitives.forms import p5, readback_block_reason, slot_unknown_ok
from primitives.geo import apply_attach, apply_gps
from primitives.privacy_firewall import PrivacyFirewall
from primitives.reply_guard import checked_chunks
from primitives.safety_guard import SafetyGuard, SafetyVerdict
log = logging.getLogger("nammakural.talker")
SPEAKABLE_RE = re.compile(r"[A-Za-z0-9\u0B80-\u0BFF]")
_CLAUSE_RE, _SENT_RE = re.compile(r"([,.;!?।—]+)\s*"), re.compile(r"([.!?।]+)\s*")
TALKER_INSTRUCTIONS = (DATA_DIR / "talker_prompt.md").read_text(encoding="utf-8")
def _frame_rms(pcm_slice: bytes) -> float:
    return float(np.sqrt(np.mean(np.frombuffer(pcm_slice, dtype=np.int16).astype(np.float32) ** 2))) if len(pcm_slice) >= 2 else 0.0

def trim_and_cap_pcm(pcm: bytes, sample_rate: int = 22050, *, thresh: float = 200.0, edge_pad_ms: int = 20, max_silence_ms: int = 160) -> bytes:
    step = int(sample_rate * 0.02) * 2
    if step <= 0 or len(pcm) < step:
        return pcm
    slices = [pcm[i : i + step] for i in range(0, len(pcm), step) if len(pcm[i : i + step]) >= 2]
    if not (voiced := [idx for idx, sl in enumerate(slices) if _frame_rms(sl) > thresh]):
        return pcm
    pad_n, max_sil, out, sil_run, seen = max(0, edge_pad_ms // 20), max(1, max_silence_ms // 20), bytearray(), 0, False
    for sl in slices[max(0, voiced[0] - pad_n) : min(len(slices), voiced[-1] + 1 + pad_n)]:
        if _frame_rms(sl) > thresh:
            seen, sil_run = True, 0; out.extend(sl)
        elif not seen or (sil_run := sil_run + 1) <= max_sil:
            out.extend(sl)
    return bytes(out)

async def pcm_to_frames(pcm: bytes, sample_rate: int = 22050, chunk_ms: int = 20) -> AsyncGenerator[rtc.AudioFrame, None]:
    step = int(sample_rate * (chunk_ms / 1000.0)) * 2
    for i in range(0, len(pcm), step):
        if len(c := pcm[i : i + step]) >= 2:
            yield rtc.AudioFrame(c, sample_rate=sample_rate, num_channels=1, samples_per_channel=len(c) // 2)

def chunk_for_tts(text: str, *, first_clause_sent: bool) -> tuple[list[str], str, bool]:
    out, buf = [], text
    if not first_clause_sent:
        if (m := _SENT_RE.search(buf)) and m.end() >= 12:
            out.append(buf[: m.end()].strip()); buf, first_clause_sent = buf[m.end() :], True
        elif (m := _CLAUSE_RE.search(buf)) and m.end() >= 24:
            out.append(buf[: m.end()].strip()); buf, first_clause_sent = buf[m.end() :], True
        elif len(buf) >= 48 and " " in buf[32:] and (cut := buf.rfind(" ", 0, 56)) > 20:
            out.append(buf[:cut].strip()); buf, first_clause_sent = buf[cut + 1 :], True
    if first_clause_sent:
        while m := _SENT_RE.search(buf):
            out.append(buf[: m.end()].strip()); buf = buf[m.end() :]
    return out, buf, first_clause_sent

class NammaKuralAgent(Agent):
    def __init__(self, *, state: DraftState, locale: dict[str, Any], firewall: PrivacyFirewall, safety: SafetyGuard, filing_guard: FilingGuard, verifier: SidecarVerifier, lifecycle: DraftLifecycle, dedup: DedupStore, metrics: MetricsLogger, audio_cache: dict[str, bytes], emergency_audio: EmergencyAudio, publish_card: Callable[[dict[str, Any]], Awaitable[None]], disconnect_room: Callable[[], Awaitable[None]], tts_sample_rate: int = 22050, runtime: dict[str, Any] | None = None, recorder: Any = None) -> None:
        super().__init__(instructions=TALKER_INSTRUCTIONS)
        self.state, self.locale, self.fixed = state, locale, locale.get("fixed_lines") or {}
        self.runtime = runtime if runtime is not None else load_runtime()
        self.firewall, self.safety, self.filing_guard = firewall, safety, filing_guard
        self.verifier, self.lifecycle, self.dedup, self.metrics = verifier, lifecycle, dedup, metrics
        self.audio_cache, self.emergency_audio, self.recorder = audio_cache, emergency_audio, recorder
        self.publish_card, self.disconnect_room, self.tts_sample_rate = publish_card, disconnect_room, tts_sample_rate
        self.agent_speaking = self._closing = self._from_hesitation_fallback = False
        self._readback_playing = self._readback_interrupted = self._consent_reasked = False
        self._consent_unclear_streak = 0
        self._pending_p0: SafetyVerdict | None = None
        self._last_stt_meta: dict[str, Any] = {}
        self._missing_at_last_reply: set[str] = set(); self._pre_ids: set[str] = set(); self._last_typed_at: float | None = None
        self._stt_input_started_at: float | None = None
        self._last_eos_wall: float | None = None
        self._held_hesitation, self._injected_core, self._away_count, self._turn_source = "", "", 0, "voice"
        self._hesitation_task: asyncio.Task[None] | None = None
        self._consent_timer: asyncio.Task[None] | None = None
        self._max_dur_timer: asyncio.Task[None] | None = None

    def _req_conf(self) -> int:
        return int((self.runtime.get("seal") or {}).get("required_confirmations", 2))

    def _event(self, event_name: str, /, **fields: Any) -> None:
        if callable(fn := getattr(self.metrics, "event", None)):
            fn(event_name, **fields)

    def _say_fixed(self, key: str, text: str, *, allow_interruptions: bool = False, kind: str = "fixed") -> Any:
        pcm = self.audio_cache.get(key)
        h = self.session.say(text, audio=pcm_to_frames(pcm, self.tts_sample_rate), allow_interruptions=allow_interruptions) if pcm else self.session.say(text, allow_interruptions=allow_interruptions)
        self.metrics.expect_fixed_reply(kind, cached_audio=bool(pcm), cached_chars=len(text) if pcm else 0, handle=h)
        return h

    def start_timers(self) -> None:
        if self.state.stage == "consent" and self._consent_timer is None:
            self._consent_timer = asyncio.create_task(self._timer_close(float((self.runtime.get("consent") or {}).get("backstop_s", 90.0)), "consent_backstop"))
        if self._max_dur_timer is None:
            self._max_dur_timer = asyncio.create_task(self._timer_close(float((self.runtime.get("silence") or {}).get("max_call_duration_s", 360.0)), "max_duration"))

    def cancel_timers(self) -> None:
        cur = asyncio.current_task()
        for attr in ("_consent_timer", "_max_dur_timer", "_hesitation_task"):
            if (t := getattr(self, attr)) is not None and t is not cur and not t.done():
                t.cancel()
            setattr(self, attr, None)

    async def _timer_close(self, wait_s: float, path: str) -> None:
        await asyncio.sleep(wait_s)
        if self._closing or (path == "consent_backstop" and (self.state.stage != "consent" or self.state.consent)) or p5.zero_turn_hold(self, path):
            return
        if path == "consent_backstop":
            await self._close_call("goodbye_declined", "declined", path)
        else:
            await self._close_call("goodbye_incomplete" if self.state.consent else "goodbye_declined", "incomplete", path)

    def on_user_state_changed(self, ev: Any) -> None:
        new_st = str(getattr(ev, "new_state", ""))
        if new_st == "speaking":
            if self._hesitation_task and not self._hesitation_task.done():
                self._hesitation_task.cancel()
            self._away_count = 0
        elif new_st == "away" and not self._closing:
            asyncio.create_task(self._handle_user_away())

    async def _handle_user_away(self) -> None:
        if self._closing or getattr(self, "_caller_muted", False):
            return
        self._away_count += 1
        if self._away_count <= int((self.runtime.get("silence") or {}).get("max_nudges", 2)):
            if hasattr(self.metrics, "nudges"):
                self.metrics.nudges += 1
            await self._say_fixed(*p5.nudge_line(self), allow_interruptions=True).wait_for_playout()
            if not self._closing and hasattr(self.session, "reset_away_timer"):
                self.session.reset_away_timer()
            return
        if not p5.zero_turn_hold(self, "away"): await self._close_call("goodbye_incomplete" if self.state.consent else "goodbye_declined", "incomplete" if self.state.consent else "dropped", "away")

    async def _close_call(self, key: str, outcome: str, path: str, *, await_playout: bool = True) -> None:
        if self._closing:
            return
        self._closing = True; self.cancel_timers()
        if not self.state.consent:
            self.state.consent_declined = outcome == "declined"; self.state.clear_pre_consent()
        elif outcome == "incomplete":
            self.verifier.persist_if_consented(sealed=False); self.lifecycle.end_call(self.state.call_id)
        self.state.stage = "closed"; self._event("close", path=path)
        await self.publish_card(self.state.to_card_payload(self.locale, self._req_conf()))
        cur = getattr(self.session, "current_speech", None)
        if self.agent_speaking or (cur is not None and not (callable(getattr(cur, "done", None)) and cur.done())):
            try:
                res = self.session.interrupt(force=True)
            except TypeError:
                res = self.session.interrupt()
            if res is not None and hasattr(res, "__await__"):
                try:
                    await asyncio.wait_for(res, timeout=1.0)
                except Exception:
                    pass
        handle = self._say_fixed(key, self.fixed[key], allow_interruptions=False)
        timeout_s = float((self.runtime.get("silence") or {}).get("close_playout_timeout_s", 8.0))

        async def _finish() -> None:
            try:
                await asyncio.wait_for(handle.wait_for_playout(), timeout=timeout_s)
            except Exception:
                pass
            finally:
                self.metrics.write_call_summary(outcome=outcome)
                await self.disconnect_room()

        await _finish() if await_playout else asyncio.create_task(_finish())

    def _drop_pre_ids(self, items: Any, keep: str | None = None) -> None:
        self._pre_ids.update(i.id for i in items if getattr(i, "role", None) != "system" and getattr(i, "id", None) and i.id != keep)

    async def _grant_consent(self, *, source: str, rem: str = "", matched: str | None = None, n_tokens: int = 0, features: dict[str, str] | None = None, keep_id: str | None = None) -> bool:
        self.state.clear_pre_consent(); self._held_hesitation = ""; self._drop_pre_ids(self.chat_ctx.items, keep_id)
        self.state.consent, self.state.stage = True, "collecting"
        for t in (self._consent_timer, self._hesitation_task):
            if t and not t.done(): t.cancel()
        self._event("consent_decision", result=source, matched="screen" if source == "screen" else matched, n_tokens=0 if source == "screen" else n_tokens, **({} if source == "screen" or not features else features))
        if self.recorder is not None: self.recorder.start()
        self.verifier.persist_if_consented()
        await self.publish_card(self.state.to_card_payload(self.locale, self._req_conf()))
        if rem_clean := rem.strip():
            self.verifier.enqueue(rem_clean); return True
        return False

    async def stt_node(self, audio: AsyncIterable[rtc.AudioFrame], model_settings: ModelSettings) -> AsyncGenerator[stt.SpeechEvent, None]:
        async def _tracked() -> AsyncGenerator[rtc.AudioFrame, None]:
            async for frame in audio:
                if self._stt_input_started_at is None:
                    self._stt_input_started_at = time.time() - frame.duration
                if self.recorder is not None:
                    self.recorder.write_caller(frame)
                yield frame

        async for ev in Agent.default.stt_node(self, _tracked(), model_settings):
            if ev.type == stt.SpeechEventType.END_OF_SPEECH:
                self._last_eos_wall = float(ev.speech_end_time) if getattr(ev, "speech_end_time", None) is not None else time.time()
            if ev.type in (stt.SpeechEventType.INTERIM_TRANSCRIPT, stt.SpeechEventType.PREFLIGHT_TRANSCRIPT, stt.SpeechEventType.FINAL_TRANSCRIPT) and ev.alternatives:
                raw = ev.alternatives[0].text or ""
                if ev.type == stt.SpeechEventType.INTERIM_TRANSCRIPT and self.agent_speaking and has_phrase(raw, self.locale):
                    self.session.interrupt()
                if ev.type == stt.SpeechEventType.FINAL_TRANSCRIPT:
                    now, alt0 = time.time(), ev.alternatives[0]
                    wall_end = (getattr(alt0, "metadata", None) or {}).get("speech_end_wall_time")
                    if p5.is_stale_stt_final(self, now, wall_end): continue
                    if callable(dt := getattr(self.metrics, "dev_trace", None)): dt("user", raw)
                    if (v := self.safety.check_deterministic(raw)).triggered and v.priority == "P0": self._pending_p0 = v
                    elif (pk := self.firewall.detect_pii_cue(raw)): self._pending_pii = pk
                    if isinstance(wall_end, (int, float)) and self._stt_input_started_at is not None:
                        alt0.end_time = max(0.0, float(wall_end) - self._stt_input_started_at)
                    if callable(note_fn := getattr(self.metrics, "note_stt_turn_timing", None)):
                        note_fn(speech_end_at=float(wall_end) if isinstance(wall_end, (int, float)) else (self._last_eos_wall or now), final_at=now)
                    lang = str(getattr(alt0, "language", "") or "") or None
                    raw_conf = getattr(alt0, "confidence", None)
                    conf = float(raw_conf) if isinstance(raw_conf, (int, float)) and raw_conf != 1.0 else None
                    self._last_stt_meta = {k: val for k, val in (("language", lang), ("confidence", conf)) if val is not None}
                    self.metrics.note_stt_meta(language=lang, confidence=conf)
                for alt in ev.alternatives:
                    alt.text = self.firewall.scrub(alt.text or "").redacted_text
            yield ev

    async def _play_p0_emergency(self, v: SafetyVerdict) -> None:
        self.state.hazard_type = v.rule_code
        self.state.hazard_info = {"code": v.rule_code, "emergency_number": v.emergency_number, "message_ta": v.spoken_response}
        self._event("p0_trigger", code=v.rule_code)
        self.verifier.persist_if_consented()
        await self.publish_card(self.state.to_card_payload(self.locale, self._req_conf()))
        ea_pcm = self.emergency_audio.get(v.guidance_id, "ta")
        pcm = trim_and_cap_pcm(ea_pcm, self.emergency_audio.sample_rate) if ea_pcm else self.audio_cache.get(v.guidance_id)
        sr = self.emergency_audio.sample_rate if ea_pcm else self.tts_sample_rate
        h = self.session.say(v.spoken_response, audio=pcm_to_frames(pcm, sr), allow_interruptions=False) if pcm else self.session.say(v.spoken_response, allow_interruptions=False)
        self.metrics.expect_fixed_reply("fixed", cached_audio=bool(pcm), cached_chars=len(v.spoken_response) if pcm else 0, handle=h)

    async def _fast_seal_and_finish(self) -> None:
        if self._closing: return
        self._closing, self.state.stage = True, "sealed"; self.cancel_timers()
        c = self.state.to_card_payload(self.locale, self._req_conf(), getattr(getattr(self.verifier, "router", None), "cards", None)).get("copy") or {}; det = c.get("details", "")
        self._event("close", path="sealed", card=c.get("portal_id") or "none", details_len=len(det), wa=bool(c.get("whatsapp")))
        self.verifier.persist_if_consented(sealed=True)

        async def _bg_persist() -> None:
            self.verifier.persist_if_consented(sealed=True)
            if self.state.draft_id:
                self.dedup.record(self.state.route.dedup_key, self.state.route.department, self.state.draft_id, is_hazard=bool(self.state.hazard_type), is_test=self.state.is_test)
            self.lifecycle.end_call(self.state.call_id)
            await p5.publish_and_cache_sealed(self)

        bg_task = asyncio.create_task(_bg_persist())
        timeout_s = float((self.runtime.get("silence") or {}).get("close_playout_timeout_s", 8.0))
        async def _finish_seal() -> None:
            cur = getattr(self.session, "current_speech", None)
            if self.agent_speaking or (cur is not None and not (callable(getattr(cur, "done", None)) and cur.done())):
                try: res = self.session.interrupt(force=True)
                except TypeError: res = self.session.interrupt()
                if res is not None and hasattr(res, "__await__"):
                    try: await asyncio.wait_for(res, timeout=1.0)
                    except Exception: pass
            try:
                await asyncio.wait_for(self._say_fixed("goodbye_sealed", self.fixed["goodbye_sealed"]).wait_for_playout(), timeout=timeout_s)
            except Exception: pass
            finally:
                try: await bg_task
                except Exception: pass
                self.metrics.write_call_summary(outcome="sealed"); await self.disconnect_room()
        asyncio.create_task(_finish_seal())

    async def handle_control_rpc(self, payload: dict[str, Any]) -> dict[str, Any]:
        action = str(payload.get("action") or "").lower()
        if action == "consent" and self.state.stage == "consent":
            self.session.generate_reply() if await self._grant_consent(source="screen") else self._say_fixed("after_consent", self.fixed["after_consent"], allow_interruptions=True)
            return {"ok": True, "stage": self.state.stage}
        if action == "confirm":
            res = await p5.handle_confirm_tap(self)
            if res is not None:
                return res
            return {"ok": False, "stage": self.state.stage}
        if action == "text" and (raw := str(payload.get("text") or "").strip()):
            tt, now = self.runtime.get("text_turns") or {}, time.monotonic()
            mc, min_s = int(tt.get("max_chars", 0)), float(tt.get("min_interval_s", 0.0))
            if mc and len(raw) > mc: return {"ok": False, "reason": "too_long"}
            if self._last_typed_at is not None and now - self._last_typed_at < min_s: return {"ok": False, "reason": "too_fast"}
            self._last_typed_at = now; self.session.interrupt() if self.agent_speaking else None
            await self.submit_text_turn(raw, source="typed")
            if self.state.consent: self._event("typed_turn", chars=len(raw))
            return {"ok": True}
        if action == "gps" and self.state.consent and self.state.stage not in ("sealed", "closed"):
            if not (info := p5.apply_gps_logged(self, payload, apply_gps)):
                return {"ok": False, "reason": "invalid_gps"}
            self._event("pin", **info); self.verifier.persist_if_consented()
            await self.publish_card(self.state.to_card_payload(self.locale, self._req_conf())); self.session.generate_reply()
            return {"ok": True, "snapped": info["snapped"]}
        if action == "attach" and self.state.consent and self.state.stage not in ("sealed", "closed"):
            apply_attach(self.state.form, payload.get("kinds"))
            await self.publish_card(self.state.to_card_payload(self.locale, self._req_conf()))
            return {"ok": True}
        return await p5.handle_extra_rpc(self, action, payload)

    async def submit_text_turn(self, raw: str, *, use_run: bool = False, keep_stt_timing: bool = False, source: str = "voice") -> Any:
        """Explicit text-turn entrypoint (nk.control text RPC & 14B behaviour tests): runs turn logic once."""
        if not keep_stt_timing and callable(note_fn := getattr(self.metrics, "note_stt_turn_timing", None)):
            now = time.time()
            note_fn(speech_end_at=now, final_at=now)
        if (v := self.safety.check_deterministic(raw)).triggered and v.priority == "P0": self._pending_p0 = v
        elif (pk := self.firewall.detect_pii_cue(raw)): self._pending_pii = pk
        scrubbed = self.firewall.scrub(raw).redacted_text
        msg = llm.ChatMessage(role="user", content=[scrubbed])
        turn_ctx, self._turn_source = self.chat_ctx.copy(), source
        try:
            await self.on_user_turn_completed(turn_ctx, msg)
        except StopResponse: return None
        finally: self._turn_source = "voice"
        text_to_send = (msg.text_content or "").strip() or scrubbed
        return self.session.run(user_input=text_to_send) if use_run else self.session.generate_reply(user_input=text_to_send)

    async def _hesitation_fallback(self, wait_s: float) -> None:
        await asyncio.sleep(wait_s)
        if self._held_hesitation and not self._closing:
            held, self._held_hesitation, self._from_hesitation_fallback = self._held_hesitation, "", True
            self._hesitation_task = None  # never let the hook below cancel this task
            await self.submit_text_turn(held, keep_stt_timing=True)

    def _inject_live_state(self, chat_ctx: llm.ChatContext) -> None:
        raw_ns = [it for it in list(chat_ctx.items) if getattr(it, "role", None) != "system"]
        if not self.state.consent:
            self._drop_pre_ids(raw_ns)
            non_sys = raw_ns[-1:] if raw_ns and getattr(raw_ns[-1], "role", None) == "user" else []
        else:
            non_sys = [it for it in raw_ns if getattr(it, "id", None) not in self._pre_ids][-6:]
        if self.state.stage == "collecting" and not self.state.missing_slots():
            non_sys = [it for it in non_sys if getattr(it, "type", None) not in ("function_call", "function_call_output")]
        while non_sys and getattr(non_sys[0], "type", None) == "function_call_output": non_sys.pop(0)
        for it in non_sys:
            if getattr(it, "type", None) == "function_call_output" and not getattr(it, "output", ""): it.output = "done"
        chat_ctx.items.clear()
        self._injected_core = self.state.to_talker_state_block(self._req_conf(), False, bool(self._consent_unclear_streak))
        chat_ctx.add_message(role="system", content=f"{TALKER_INSTRUCTIONS}\n\nLIVE STATE:\n{self.state.to_talker_state_block(self._req_conf(), True, bool(self._consent_unclear_streak))}")
        chat_ctx.items.extend(non_sys)

    async def on_user_turn_completed(self, turn_ctx: llm.ChatContext, new_message: llm.ChatMessage) -> None:
        if self._closing or self.state.stage in ("sealed", "closed"): raise StopResponse()
        if self._hesitation_task and not self._hesitation_task.done(): self._hesitation_task.cancel()
        text = (new_message.text_content or "").strip()
        if self._held_hesitation:
            text, self._held_hesitation = f"{self._held_hesitation} {text}".strip(), ""
            new_message.content = [text]
        if self.state.consent:
            log.info("stage=%s rev=%d user=%r", self.state.stage, self.state.rev, self.firewall.scrub(text).redacted_text)
            self.state.turns.append({"turn_id": len(self.state.turns) + 1, "text": text, "rev": self.state.rev, "source": self._turn_source, "ts": round(time.time(), 3), **self._last_stt_meta})
        else:
            log.info("stage=%s rev=%d chars=%d words=%d", self.state.stage, self.state.rev, len(text), len(text.split()))
        self.state.register, self._waived_turn, self._heard = detect_register(text, self.state.register), False, True
        if self._missing_at_last_reply and self.state.stage == "collecting":
            if self.state.last_turn_extraction_pending:
                await self.verifier.wait_idle(timeout=0.5)
            for slot in list(self._missing_at_last_reply):
                if not self.state.slot_values().get(slot):
                    self.state.asks[slot] = self.state.asks.get(slot, 0) + 1
                    if self.state.asks[slot] >= 2 or slot_unknown_ok(self.state, slot, text, self.locale):
                        self.state.needs_review.add(slot); self._waived_turn |= slot_unknown_ok(self.state, slot, text, self.locale)
            self._missing_at_last_reply.clear()
        p0, self._pending_p0 = self._pending_p0, None
        if p0 is None and (v := self.safety.check_deterministic(text)).triggered and v.priority == "P0": p0 = v
        if p0 is not None:
            self._from_hesitation_fallback = False
            await p5.handle_p0_turn(self, p0, text, new_message); raise StopResponse()
        if await p5.handle_pii_cue(self, text, new_message): raise StopResponse()
        hes = self.runtime.get("hesitation") or {}
        if not self._from_hesitation_fallback and self._turn_source != "typed" and self.state.stage != "closed" and is_trailing_hesitation(text, self.locale, max_words=int(hes.get("max_words", 4))):
            self._held_hesitation = text
            self._hesitation_task = asyncio.create_task(self._hesitation_fallback(float(hes.get("wait_s", 1.5))))
            raise StopResponse()
        self._from_hesitation_fallback = False
        if self.state.stage == "collecting" and is_backchannel(text, self.locale, silent_only=not self.agent_speaking): raise StopResponse()
        if self.state.stage == "consent":
            decision, rem, matched, n_tokens = detect_consent_detail(text, self.locale, max_no_words=int((self.runtime.get("consent") or {}).get("max_no_words", 3)))
            feats = consent_features(text, self.locale)
            if decision == "no":
                self._consent_unclear_streak = 0
                self._event("consent_decision", result="no", matched=matched, n_tokens=n_tokens, **feats); self.metrics.log_user_message(new_message)
                await self._close_call("goodbye_declined", "declined", "declined_word", await_playout=False); raise StopResponse()
            if decision == "yes":
                self._consent_unclear_streak = 0; self._drop_pre_ids(turn_ctx.items, new_message.id)
                if await p5.grant_spoken_consent(self, rem, matched, n_tokens, feats, new_message): raise StopResponse()
            else:
                self._consent_unclear_streak += 1; self._drop_pre_ids((*turn_ctx.items, new_message))
                self._event("consent_decision", result="unclear", matched=matched, n_tokens=n_tokens, **feats)
                if self._consent_unclear_streak >= 2 and not self._consent_reasked and self.fixed.get("consent_reask"):
                    self._consent_reasked = True
                    self.metrics.log_user_message(new_message)
                    self._say_fixed("consent_reask", self.fixed["consent_reask"], allow_interruptions=True)
                    raise StopResponse()
        elif (handled := await p5.handle_landmark_negation(self, text, new_message)) is not None:
            if handled: raise StopResponse()
        elif self.state.stage == "confirming" and self.state.readback_rev == self.state.rev:
            if (self._readback_playing or self._readback_interrupted) and is_backchannel(text, self.locale):
                self._readback_interrupted = False; raise StopResponse()
            self._readback_interrupted = False
            if p5.is_confirm_turn(text, self.locale, is_pure_confirmation):
                req = self._req_conf()
                self.state.confirmations, self.state.confirmed_rev = self.state.confirmations + 1, self.state.rev
                self.verifier.persist_if_consented()
                await self.publish_card(self.state.to_card_payload(self.locale, req))
                await p5.finish_confirm_step(self, req, new_message)
                raise StopResponse()
            elif is_filler_only(text, self.locale): raise StopResponse()
            elif has_phrase(text, self.locale, "defer_phrases", whole=True):
                self.metrics.log_user_message(new_message)
                await self._close_call("goodbye_incomplete", "incomplete", "defer_word", await_playout=False); raise StopResponse()
            else:
                if has_phrase(text, self.locale, "readback_reject_words"): self.state.confirmations, self.state.stage = 0, "collecting"
                if await p5.handle_post_readback(self, text, new_message): raise StopResponse()
        elif self.state.stage == "collecting":
            if await p5.collect_or_readback_waived(self, text, new_message): raise StopResponse()
        if self.state.to_talker_state_block(self._req_conf(), False, bool(self._consent_unclear_streak)) != self._injected_core:
            self._inject_live_state(turn_ctx)
    async def llm_node(self, chat_ctx: llm.ChatContext, tools: list[llm.Tool], model_settings: ModelSettings) -> AsyncGenerator[llm.ChatChunk | str, None]:
        if self._closing or self.state.stage in ("sealed", "closed"): return
        await p5.wait_verifier_before_llm(self); self._inject_live_state(chat_ctx)
        hold_cap_s = float((self.runtime.get("read_back") or {}).get("text_hold_max_s", 1.0))
        for attempt in range(2):
            hold_text, hold_t0 = p5.should_hold_llm(self), time.perf_counter()
            collected: list[str] = []
            held: list[llm.ChatChunk | str] = []
            saw_readback = False
            try:
                stream = Agent.default.llm_node(self, chat_ctx, p5.turn_tools(self, tools), model_settings)
                async for chunk, received_at in checked_chunks(stream, self.locale.get("llm_output_block_patterns", [])):
                    if self._closing or self.state.stage in ("sealed", "closed"): return
                    delta = getattr(chunk, "delta", None)
                    tcs = getattr(delta, "tool_calls", None) or []
                    txt = chunk if isinstance(chunk, str) else ((delta.content or "") if delta else "")
                    if hold_text and not saw_readback and (received_at - hold_t0 > hold_cap_s or not p5.should_hold_llm(self)):
                        for h in held:
                            yield h
                        held.clear(); hold_text = False
                    if hold_text:
                        if any(getattr(tc, "name", None) == "read_back" for tc in tcs):
                            saw_readback = True; held.clear(); collected.clear()
                            if txt and delta is not None:
                                chunk = chunk.model_copy(update={"delta": delta.model_copy(update={"content": None})})
                            yield chunk; continue
                        if saw_readback:
                            if not txt:
                                yield chunk
                            continue
                        if txt and not tcs:
                            held.append(chunk); collected.append(txt); continue
                        if tcs and held:
                            for h in held:
                                yield h
                            held.clear()
                    elif txt:
                        collected.append(txt)
                    yield chunk
                if hold_text and held and not saw_readback and not (self._closing or self.state.stage in ("sealed", "closed")):
                    for h in await p5.check_confirm_ask_or_flush(self, held, collected): yield h
                if (reply := "".join(collected).strip()) and self.state.consent:
                    self.state.previous_agent_replies.append(reply)
                    if self.state.stage == "collecting":
                        self._missing_at_last_reply = {m["key"] for m in self.state.missing_slots(self.locale)}
                return
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                log.warning("LLM attempt %d failed: %s", attempt + 1, exc)
                self._event("llm_fallback", attempt=attempt + 1, error=str(exc)[:120])
                key = "llm_filler" if attempt == 0 else "llm_apology"
                await self._say_fixed(key, self.fixed[key], allow_interruptions=True).wait_for_playout()
                if attempt > 0:
                    return
    async def tts_node(self, text: AsyncIterable[str], model_settings: ModelSettings) -> AsyncGenerator[rtc.AudioFrame, None]:
        buf, first_sent, last_ts = "", False, None
        async with self.session.tts.stream() as tts_stream:
            async def _feeder() -> None:
                nonlocal buf, first_sent
                async for delta in text:
                    buf += delta
                    ready, buf, first_sent = chunk_for_tts(buf, first_clause_sent=first_sent)
                    for seg in ready:
                        self._push_safe(tts_stream, seg)
                if buf.strip():
                    self._push_safe(tts_stream, buf.strip())
                tts_stream.end_input()

            feed_task, seen_voice, silent_run_ms, pending_ud = asyncio.create_task(_feeder()), False, 0.0, {}
            try:
                async for ev in tts_stream:
                    now = time.perf_counter()
                    if last_ts is not None:
                        self.metrics.note_intra_gap((now - last_ts) * 1000.0)
                    last_ts, fr = now, ev.frame
                    if fr.userdata:
                        pending_ud.update(fr.userdata)
                    sr, ch, raw_bytes = fr.sample_rate, fr.num_channels, bytes(fr.data)
                    sub_step = int(sr * 0.02) * 2 * ch
                    slices = [raw_bytes] if (sub_step <= 0 or len(raw_bytes) <= sub_step) else [raw_bytes[i : i + sub_step] for i in range(0, len(raw_bytes), sub_step) if len(raw_bytes[i : i + sub_step]) >= 2 * ch]
                    out_buf = bytearray()
                    for sl in slices:
                        if _frame_rms(sl) > 200.0:
                            seen_voice, silent_run_ms = True, 0.0; out_buf.extend(sl)
                        elif not seen_voice or (silent_run_ms := silent_run_ms + (len(sl) / (2 * ch) / max(1, sr)) * 1000.0) <= 160.0:
                            out_buf.extend(sl)
                    if len(out_buf) >= 2 * ch:
                        ud, pending_ud = (pending_ud if pending_ud else None), {}
                        yield rtc.AudioFrame(bytes(out_buf), sample_rate=sr, num_channels=ch, samples_per_channel=len(out_buf) // (2 * ch), userdata=ud)
            except Exception as exc:
                if "400" in str(exc):
                    self.metrics.tts_400_count += 1
                raise
            finally:
                await feed_task

    def _push_safe(self, tts_stream: Any, segment: str) -> None:
        if SPEAKABLE_RE.search(seg := segment.strip()):
            tts_stream.push_text((seg if self.filing_guard.check(seg, self.state.register).ok else self.fixed["filing_safe"]) + " ")

    @function_tool()
    async def read_back(self) -> ToolResult:
        """Speak the official read-back to start confirmation. Call with no text summary once issue and place are heard; waits if pending."""
        if self._readback_playing: return ToolResult("done", reply_required=False)
        if err := readback_block_reason(self.state, self.locale): return await p5.refuse_read_back(self, err)
        self._readback_playing, self._readback_interrupted, self.state.form.readback_interrupted = True, False, False
        rb = self.runtime.get("read_back") or {}
        filler_s, cap_s = float(rb.get("filler_wait_s", 0.6)), float(rb.get("verifier_timeout_s", 2.0))
        try:
            await self.verifier.wait_idle(timeout=filler_s)
            if not self.verifier.is_idle():
                h = self._say_fixed("llm_filler", self.fixed["llm_filler"], allow_interruptions=False)
                await asyncio.gather(self.verifier.wait_idle(timeout=max(0.0, cap_s - filler_s)), h.wait_for_playout())
            if missing := [m["key"] for m in self.state.missing_slots()]:
                return await p5.refuse_read_back(self, f"Still missing: {missing}. Ask only for that, in one short question.")
            self._event("tool_call", name="read_back", reason="ready", result="played")
            self.state.stage, self.state.readback_rev, self.state.confirmations, self.state.screen_confirm_used = "confirming", self.state.rev, 0, False
            self.verifier.persist_if_consented()
            await self.publish_card(self.state.to_card_payload(self.locale, self._req_conf()))
            h = self.session.say(self.state.build_readback_text(self.locale), allow_interruptions=True)
            self.metrics.expect_fixed_reply("fixed", cached_audio=False, handle=h)
            await h.wait_for_playout()
            self._readback_interrupted = self.state.form.readback_interrupted = bool(getattr(h, "interrupted", False))
        finally: self._readback_playing = False
        return ToolResult("done", reply_required=False)

    @function_tool()
    async def end_call(self, reason: str = "declined") -> ToolResult:
        """End the call. reason: 'declined' (caller refused) or 'incomplete' (caller stops or defers). Sealing is done by the system."""
        if self._closing: return ToolResult("done", reply_required=False)
        if reason not in ("declined", "incomplete") or self.state.stage == "confirming":
            return p5.refuse_tool(self, "end_call", f"Refused: ask once more to confirm; system closes confirming calls ({self.state.confirmations}/{self._req_conf()}).", reply_required=self.state.stage != "confirming", reason=reason)
        self._event("tool_call", name="end_call", reason=reason, result="played")
        if reason == "declined" or not self.state.consent:
            await self._close_call("goodbye_declined", "declined", "declined_llm")
        else:
            await self._close_call("goodbye_incomplete", "incomplete", "end_call")
        return ToolResult("done", reply_required=False)
