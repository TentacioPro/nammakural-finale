"""LiveKit 1.9 worker entrypoint: prewarm, Sarvam STT/TTS/LLM, Silero barge-in, grace reconnect, nk.control."""
from __future__ import annotations

import asyncio, hashlib, json, logging, os, time
from pathlib import Path
from typing import Any

import aiohttp
from dotenv import load_dotenv
from livekit import rtc
from livekit.agents import AutoSubscribe, JobContext, JobProcess, WorkerOptions, cli
from livekit.agents.voice import AgentSession
from livekit.agents.voice.turn import EndpointingOptions, InterruptionOptions, PreemptiveGenerationOptions, TurnHandlingOptions
from livekit.plugins import sarvam, silero

from core.metrics import CallRecorder, MetricsLogger, RecordingAudioOutput, SplitUtteranceFilter, prune_old_recordings
from core.state import DraftState, load_locale, load_runtime, select_consent_line
from core.talker import NammaKuralAgent, pcm_to_frames, trim_and_cap_pcm
from core.verifier import SidecarVerifier
from primitives.dedup_store import DedupStore
from primitives.draft_store import DraftLifecycle, SQLiteDraftStore
from primitives.emergency import EmergencyAudio
from primitives.filing_guard import FilingGuard
from primitives.privacy_firewall import PrivacyConfig, PrivacyFirewall
from primitives.routing import CivicRouter
from primitives.safety_guard import SafetyConfig, SafetyGuard
from primitives.noise import room_options
load_dotenv()
log = logging.getLogger("nammakural.agent")

DATA_DIR = Path(__file__).resolve().parent.parent / "data"
DB_PATH = os.environ.get("NK_DB_PATH", "/data/nammakural.db")
METRICS_PATH = Path(os.environ.get("NK_METRICS_PATH", "/data/logs/metrics.jsonl"))
TTS_CACHE_DIR = Path(os.environ.get("NK_TTS_CACHE_DIR", "/data/tts_cache"))
RECORDINGS_DIR = Path(os.environ.get("NK_RECORDINGS_DIR", "/data/recordings"))
AGENT_NAME = os.environ.get("NK_AGENT_NAME", "civic-grievance")
LLM_MODEL = os.environ.get("NK_LLM_MODEL", "sarvam-105b-conversations")
TTS_MODEL = os.environ.get("NK_TTS_MODEL", "bulbul:v4-flash")
TTS_SPEAKER = os.environ.get("NK_TTS_SPEAKER", "gokul_ta_narration" if TTS_MODEL == "bulbul:v4-flash" else "shubh")
TTS_SAMPLE_RATE, TTS_PACE = int(os.environ.get("NK_TTS_SAMPLE_RATE", "22050")), 1.05


def require_env() -> None:
    if missing := [k for k in ("SARVAM_API_KEY",) if not os.environ.get(k, "").strip()]:
        raise RuntimeError(f"Missing required environment variable(s): {', '.join(missing)}. Check .env.")


def _make_tts(http_session: aiohttp.ClientSession | None = None) -> sarvam.TTS:
    return sarvam.TTS(target_language_code="ta-IN", model=TTS_MODEL, speaker=TTS_SPEAKER, speech_sample_rate=TTS_SAMPLE_RATE, pace=TTS_PACE, output_audio_codec="linear16", http_session=http_session)


async def _warm_static_cache(locale: dict[str, Any], cache_dir: Path = TTS_CACHE_DIR) -> dict[str, bytes]:
    cache, targets = {}, dict(locale.get("fixed_lines") or {})
    for rule in locale.get("emergency_rules", []):
        if rule.get("priority") == "P0":
            targets[str(rule.get("guidance_id") or f"guidance/{rule.get('code')}")] = str(rule.get("spoken_response", ""))
    cache_dir.mkdir(parents=True, exist_ok=True)
    lock_fh = (cache_dir / ".prewarm.lock").open("a+b")
    try:
        try:
            import fcntl
            await asyncio.to_thread(fcntl.flock, lock_fh, fcntl.LOCK_EX)
        except ImportError:
            pass
        disk_hits, to_synth, synth_chars = 0, [], 0
        for k, text in targets.items():
            if not text.strip():
                continue
            p = cache_dir / f"{hashlib.sha256(f'{text}|{TTS_SPEAKER}|{TTS_MODEL}|{TTS_PACE}|{TTS_SAMPLE_RATE}'.encode('utf-8')).hexdigest()[:24]}.pcm"
            if p.is_file():
                cache[k] = p.read_bytes(); disk_hits += 1
            else:
                to_synth.append((k, text, p))
        if to_synth:
            async with aiohttp.ClientSession() as http_session:
                tts = _make_tts(http_session=http_session)

                async def _one(key: str, text: str, path: Path) -> int:
                    buf = bytearray()
                    try:
                        async with tts.stream() as s:
                            s.push_text(text); s.flush(); s.end_input()
                            async for ev in s:
                                buf.extend(ev.frame.data)
                        if buf:
                            pcm = trim_and_cap_pcm(bytes(buf), TTS_SAMPLE_RATE)
                            cache[key] = pcm
                            tmp = path.with_suffix(f".{os.getpid()}.tmp"); tmp.write_bytes(pcm); tmp.replace(path)
                            return len(text)
                    except Exception as exc:
                        log.warning("prewarm cache skip %s: %s", key, exc)
                    return 0

                synth_chars = sum(await asyncio.gather(*(_one(k, t, p) for k, t, p in to_synth)))
                await tts.aclose()
        log.info("prewarm tts cache: clips=%d synth_chars=%d disk_hits=%d used_disk_cache=%s", len(cache), synth_chars, disk_hits, disk_hits > 0)
        return cache
    finally:
        lock_fh.close()


def prewarm(proc: JobProcess) -> None:
    import openai.pagination  # noqa: F401
    require_env()
    locale, runtime = load_locale(DATA_DIR / "locale.yaml"), load_runtime(DATA_DIR / "runtime.yaml")
    proc.userdata.update({
        "locale": locale, "runtime": runtime, "router": CivicRouter(DATA_DIR),
        "firewall": PrivacyFirewall(PrivacyConfig.from_locale(locale)),
        "safety": SafetyGuard(SafetyConfig.from_locale(locale)),
        "filing_guard": FilingGuard.from_data(DATA_DIR / "filing_claims.yaml"),
        "emergency_audio": EmergencyAudio.from_manifest(DATA_DIR / "emergency_clips" / "manifest.json", strict=False),
        "vad": silero.VAD.load(), "audio_cache": {},
    })
    rec_cfg = runtime.get("recording") or {}
    deleted = prune_old_recordings(RECORDINGS_DIR, int(rec_cfg.get("retention_days", 30)))
    log.info("recording retention prune: deleted=%d dir=%s", deleted, RECORDINGS_DIR)
    dev_dir = Path(os.environ.get("NK_DEV_TRACE_DIR", "/data/dev"))
    prune_old_recordings(dev_dir, int((runtime.get("dev_trace") or {}).get("retention_days", 2)))
    proc.userdata["last_prune_ts"] = time.time()
    try:
        proc.userdata["audio_cache"] = asyncio.run(_warm_static_cache(locale))
    except Exception as exc:
        log.warning("prewarm TTS cache skipped: %s", exc)


async def entrypoint(ctx: JobContext) -> None:
    require_env()
    await ctx.connect(auto_subscribe=AutoSubscribe.AUDIO_ONLY)
    ud = ctx.proc.userdata
    locale, runtime, audio_cache = ud["locale"], ud["runtime"], ud.get("audio_cache") or {}
    grace_s = float(os.environ.get("NK_GRACE_SECONDS", str(runtime.get("grace_seconds", 10.0))))
    Path(DB_PATH).parent.mkdir(parents=True, exist_ok=True)
    store, dedup = SQLiteDraftStore(DB_PATH), DedupStore(DB_PATH)
    lifecycle = DraftLifecycle(store, grace_s=grace_s)
    rec_cfg = runtime.get("recording") or {}
    if time.time() - float(ud.get("last_prune_ts", 0.0)) >= 86400.0:
        deleted = prune_old_recordings(RECORDINGS_DIR, int(rec_cfg.get("retention_days", 30)))
        log.info("recording daily retention prune: deleted=%d", deleted)
        ud["last_prune_ts"] = time.time()
    state = DraftState(call_id=ctx.room.name or "call-local", is_test="test" in (ctx.room.name or "").lower())
    recorder = CallRecorder(RECORDINGS_DIR, state.call_id, enabled=bool(rec_cfg.get("enabled", False)), store_agent_track=bool(rec_cfg.get("store_agent_track", True)), pad_tolerance_s=float(rec_cfg.get("pad_tolerance_ms", 60)) / 1000.0)
    metrics = MetricsLogger(METRICS_PATH, ud["firewall"], state, recorder=recorder)
    split_filter, lk_logger = SplitUtteranceFilter(metrics), logging.getLogger("livekit.agents")
    lk_logger.addFilter(split_filter)

    async def publish_card(card: dict[str, Any]) -> None:
        try:
            await ctx.room.local_participant.publish_data(json.dumps(card, ensure_ascii=False).encode("utf-8"), reliable=True, topic="nk.card")
        except Exception as exc:
            log.debug("publish_card skipped: %s", exc)

    async def disconnect_room() -> None:
        try:
            await ctx.room.disconnect()
        except Exception:
            pass

    verifier = SidecarVerifier(state=state, router=ud["router"], store=store, dedup=dedup, publish_card=publish_card, model=LLM_MODEL, metrics=metrics, timeout_s=float((runtime.get("verifier") or {}).get("http_timeout_s", 4.0)))
    verifier.start()
    if not audio_cache:
        audio_cache = await _warm_static_cache(locale)

    bi, stt_cfg, sil_cfg = runtime.get("barge_in") or {}, runtime.get("stt") or {}, runtime.get("silence") or {}
    session = AgentSession(
        stt=sarvam.STTRealtime(model="saaras:v4", language="ta-IN", mode="codemix", stream_type="fast", endpointing="vad", vad_min_silence_ms=int(stt_cfg.get("vad_min_silence_ms", 800)), keyterms=locale.get("keyterms", [])),
        vad=ud["vad"], llm=sarvam.LLM(model=LLM_MODEL, temperature=0.3), tts=_make_tts(),
        user_away_timeout=float(sil_cfg.get("user_away_timeout_s", 15.0)),
        aec_warmup_duration=float(bi.get("aec_warmup_duration", 1.0)),
        turn_handling=TurnHandlingOptions(
            turn_detection="stt", endpointing=EndpointingOptions(min_delay=float(stt_cfg.get("endpointing_min_delay", 0.07))),
            preemptive_generation=PreemptiveGenerationOptions(enabled=bool(stt_cfg.get("preemptive_generation", False))),
            interruption=InterruptionOptions(enabled=True, mode=str(bi.get("mode", "vad")), min_duration=float(bi.get("min_duration", 0.4)), min_words=int(bi.get("min_words", 0)), resume_false_interruption=bool(bi.get("resume_false_interruption", True))),
        ),
    )
    agent = NammaKuralAgent(state=state, locale=locale, firewall=ud["firewall"], safety=ud["safety"], filing_guard=ud["filing_guard"], verifier=verifier, lifecycle=lifecycle, dedup=dedup, metrics=metrics, audio_cache=audio_cache, emergency_audio=ud["emergency_audio"], publish_card=publish_card, disconnect_room=disconnect_room, tts_sample_rate=TTS_SAMPLE_RATE, runtime=runtime, recorder=recorder)
    session.on("conversation_item_added")(metrics.on_conversation_item_added)
    session.on("metrics_collected")(metrics.on_metrics_collected)
    session.on("agent_state_changed")(lambda ev: setattr(agent, "agent_speaking", str(getattr(ev, "new_state", "")) == "speaking"))
    session.on("user_state_changed")(agent.on_user_state_changed)

    @ctx.room.local_participant.register_rpc_method("nk.control")
    async def _on_control(rpc_data: Any) -> str:
        return json.dumps(await agent.handle_control_rpc(json.loads(rpc_data.payload or "{}")), ensure_ascii=False)

    grace_task: asyncio.Task[None] | None = None

    async def _on_shutdown() -> None:
        agent.cancel_timers(); lk_logger.removeFilter(split_filter)
        if not state.consent:
            state.clear_pre_consent()
        metrics.write_call_summary()
        await verifier.flush_and_close()

    ctx.add_shutdown_callback(_on_shutdown)

    async def _expire_grace() -> None:
        await asyncio.sleep(grace_s)
        agent.cancel_timers(); lifecycle.sweep()
        if not state.consent:
            state.clear_pre_consent()
        if callable(fn := getattr(metrics, "event", None)):
            fn("close", path="caller_left")
        metrics.write_call_summary(outcome="incomplete" if state.consent else "dropped")
        await verifier.flush_and_close(); await session.aclose(); await disconnect_room()

    @ctx.room.on("participant_disconnected")
    def _on_disc(_p: rtc.RemoteParticipant) -> None:
        nonlocal grace_task
        if state.stage in ("sealed", "closed"):
            return
        lifecycle.on_disconnect(state.call_id)
        if grace_task is None or grace_task.done():
            grace_task = asyncio.create_task(_expire_grace())

    @ctx.room.on("participant_connected")
    def _on_reconn(p: rtc.RemoteParticipant) -> None:
        nonlocal grace_task
        lifecycle.on_reconnect(state.call_id)
        if grace_task and not grace_task.done():
            grace_task.cancel(); metrics.reconnected = True
        if getattr(session, "room_io", None) is not None:
            try:
                session.room_io.set_participant(p.identity)
            except Exception as exc:
                log.debug("room_io.set_participant skipped: %s", exc)
        asyncio.create_task(publish_card(store.get_sealed_card(state.call_id) or state.to_card_payload(locale, agent._req_conf())))

    await session.start(agent=agent, room=ctx.room, room_options=room_options(runtime), record=False)
    if session.output.audio is not None:
        session.output.audio = RecordingAudioOutput(session.output.audio, recorder)
    await publish_card(state.to_card_payload(locale, agent._req_conf()))
    rec_enabled = bool((runtime.get("recording") or {}).get("enabled", False))
    consent_key = "consent_with_recording" if rec_enabled else "consent"
    consent_text = select_consent_line(locale, recording_enabled=rec_enabled)
    pcm = audio_cache.get(consent_key)
    h = session.say(consent_text, audio=pcm_to_frames(pcm, TTS_SAMPLE_RATE), allow_interruptions=True) if pcm else session.say(consent_text, allow_interruptions=True)
    metrics.expect_fixed_reply("fixed_greeting", cached_audio=bool(pcm), cached_chars=len(consent_text) if pcm else 0, handle=h)
    await h.wait_for_playout()
    agent.start_timers()


if __name__ == "__main__":
    if os.environ.get("NK_DEV_TRACE") == "1":
        logging.basicConfig(level=logging.INFO)
        log.warning("WARNING: NK_DEV_TRACE=1 (local dev transcript dump enabled)")
    cli.run_app(WorkerOptions(entrypoint_fnc=entrypoint, prewarm_fnc=prewarm, agent_name=AGENT_NAME))
