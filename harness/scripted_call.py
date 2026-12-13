"""State-driven live real-audio LiveKit harness for NammaKural v2 (7 Slide-12 scenarios + real human Tamil clips).

Connects as a real LiveKit participant, streams real 16kHz PCM audio over WebRTC, inspects `nk.card`
to choose each next clip dynamically, measures true stop-to-speak & barge-in latencies from remote audio
frames, verifies drafts via localhost `GET /v1/internal/drafts/{call_id}`, and prints the Milestone 1 report.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import os
import statistics
import subprocess
import sys
import time
import uuid
import wave
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
import numpy as np
from dotenv import load_dotenv
from livekit import rtc

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from core.metrics import validate_metrics_rows

load_dotenv(Path(__file__).resolve().parent.parent / ".env")

API_URL = os.environ.get("NK_API_URL", "http://127.0.0.1:8010")
SARVAM_API_KEY = os.environ.get("SARVAM_API_KEY", "")
AUDIO_CACHE_DIR = Path(__file__).resolve().parent / "audio_cache"
HUMAN_AUDIO_DIR = Path(r"D:\NammaKural\evidence\live-calls\2026-11-29-build4\audio")
SAMPLE_RATE = 16000
FRAME_MS = 20
SAMPLES_PER_FRAME = SAMPLE_RATE * FRAME_MS // 1000
ROUND2_BASELINE = {"median": 2.22, "p95": 3.00, "max": 3.11, "end_of_call": 4.02}


def _resample_linear(pcm16: np.ndarray, src_sr: int, dst_sr: int) -> np.ndarray:
    if src_sr == dst_sr or len(pcm16) == 0:
        return pcm16
    ratio = dst_sr / src_sr
    n_out = max(1, int(round(len(pcm16) * ratio)))
    xp = np.linspace(0.0, 1.0, len(pcm16), endpoint=False)
    x = np.linspace(0.0, 1.0, n_out, endpoint=False)
    return np.interp(x, xp, pcm16.astype(np.float32)).astype(np.int16)


def _trim_silence(pcm16: np.ndarray, sr: int = SAMPLE_RATE, thresh: int = 350, pad_ms: int = 60) -> np.ndarray:
    if len(pcm16) == 0:
        return pcm16
    win = max(1, sr // 50)
    energy = np.array([np.sqrt(np.mean(pcm16[i : i + win].astype(np.float32) ** 2)) for i in range(0, len(pcm16), win)])
    active = np.where(energy > thresh)[0]
    if len(active) == 0:
        return pcm16
    pad = int(sr * pad_ms / 1000)
    start = max(0, int(active[0] * win) - pad)
    end = min(len(pcm16), int((active[-1] + 1) * win) + pad)
    return pcm16[start:end]


def load_wav_16k(path: Path, *, trim: bool = True) -> bytes:
    with wave.open(str(path), "rb") as wf:
        sr = wf.getframerate()
        ch = wf.getnchannels()
        raw = wf.readframes(wf.getnframes())
    arr = np.frombuffer(raw, dtype=np.int16)
    if ch > 1:
        arr = arr.reshape(-1, ch).mean(axis=1).astype(np.int16)
    arr = _resample_linear(arr, sr, SAMPLE_RATE)
    if trim:
        arr = _trim_silence(arr, SAMPLE_RATE)
    return arr.tobytes()


async def synth_caller_clip(text: str, *, speaker: str = "priya", pace: float = 1.0) -> bytes:
    """Synthesise a Tamil/Tanglish caller clip via Sarvam REST TTS and cache as 16kHz PCM16."""
    AUDIO_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    key = hashlib.sha256(f"{speaker}:{pace}:{text}".encode("utf-8")).hexdigest()[:16]
    cache_path = AUDIO_CACHE_DIR / f"{key}.wav"
    if cache_path.is_file():
        return load_wav_16k(cache_path, trim=True)

    async with httpx.AsyncClient(timeout=25.0) as client:
        r = await client.post(
            "https://api.sarvam.ai/text-to-speech",
            headers={"api-subscription-key": SARVAM_API_KEY, "Content-Type": "application/json"},
            json={
                "inputs": [text],
                "target_language_code": "ta-IN",
                "speaker": speaker,
                "model": "bulbul:v3",
                "pace": pace,
                "speech_sample_rate": 16000,
            },
        )
        r.raise_for_status()
        wav_bytes = base64.b64decode(r.json()["audios"][0])
    cache_path.write_bytes(wav_bytes)
    return load_wav_16k(cache_path, trim=True)


@dataclass
class TurnTrace:
    label: str
    stop_to_speak_s: float | None = None
    agent_replies: int = 0
    max_intra_gap_ms: float = 0.0
    agent_text: str = ""
    barge_in_stop_ms: float | None = None
    is_final: bool = False


@dataclass
class ScenarioResult:
    name: str
    passed: bool
    call_id: str
    reason: str = ""
    turns: list[TurnTrace] = field(default_factory=list)
    agent_texts: list[str] = field(default_factory=list)
    draft: dict[str, Any] = field(default_factory=dict)
    card: dict[str, Any] = field(default_factory=dict)
    human_turns: int = 0
    post_readback_extra_speech: bool = False
    post_end_extra_speech: bool = False


class LiveCallerClient:
    """Real LiveKit WebRTC caller that streams PCM16 frames and listens to agent audio + nk.card."""

    def __init__(self, room_name: str, identity: str) -> None:
        self.room_name = room_name
        self.identity = identity
        self.room = rtc.Room()
        self.source = rtc.AudioSource(SAMPLE_RATE, 1, queue_size_ms=60)
        self._src_lock = asyncio.Lock()
        self.card: dict[str, Any] = {}
        self.card_event = asyncio.Event()
        self.agent_audio_active = False
        self.agent_audio_started = asyncio.Event()
        self.agent_audio_stopped = asyncio.Event()
        self.agent_audio_stopped.set()
        self.disconnected = asyncio.Event()
        self.agent_reply_count = 0
        self.current_turn_first_audio_ts: float | None = None
        self.current_turn_max_gap_ms: float = 0.0
        self._last_active_frame_ts: float | None = None
        self._last_voiced_ts: float | None = None
        self.agent_transcripts: list[str] = []
        self._audio_tasks: list[asyncio.Task[None]] = []
        self._silence_task: asyncio.Task[None] | None = None
        self._streaming_clip = False
        self._agent_state = "initializing"
        self._agent_listening = asyncio.Event()
        self._stop_rx = False

    async def connect(self) -> None:
        async with httpx.AsyncClient(timeout=15.0) as client:
            r = await client.post(
                f"{API_URL}/v1/public/calls",
                json={"agent_id": "civic-grievance", "room_name": self.room_name, "identity": self.identity},
            )
            r.raise_for_status()
            info = r.json()

        @self.room.on("data_received")
        def _on_data(pkt: rtc.DataPacket) -> None:
            if pkt.topic == "nk.card":
                try:
                    self.card = json.loads(pkt.data.decode("utf-8"))
                    self.card_event.set()
                except Exception:
                    pass

        @self.room.on("participant_attributes_changed")
        def _on_attr(changed: dict[str, str], _p: rtc.Participant) -> None:
            if "lk.agent.state" in changed:
                self._agent_state = changed["lk.agent.state"]
                if self._agent_state == "listening":
                    self._agent_listening.set()
                else:
                    self._agent_listening.clear()

        @self.room.on("track_subscribed")
        def _on_track(track: rtc.Track, _pub: rtc.RemoteTrackPublication, _p: rtc.RemoteParticipant) -> None:
            if track.kind == rtc.TrackKind.KIND_AUDIO:
                self._audio_tasks.append(asyncio.create_task(self._consume_audio(track)))

        @self.room.on("disconnected")
        def _on_disc(_reason: Any = None) -> None:
            self.disconnected.set()

        @self.room.on("participant_disconnected")
        def _on_agent_disc(_p: rtc.RemoteParticipant) -> None:
            self.disconnected.set()

        def _on_text_stream(reader: Any, participant_identity: str) -> None:
            if participant_identity == self.identity:
                return
            asyncio.create_task(self._read_transcript(reader))

        try:
            self.room.register_text_stream_handler("lk.transcription", _on_text_stream)
        except Exception:
            pass

        await self.room.connect(info["livekit_url"], info["token"])
        track = rtc.LocalAudioTrack.create_audio_track("caller-mic", self.source)
        opts = rtc.TrackPublishOptions(source=rtc.TrackSource.SOURCE_MICROPHONE)
        await self.room.local_participant.publish_track(track, opts)
        self._silence_task = asyncio.create_task(self._keepalive_silence())

    async def _read_transcript(self, reader: Any) -> None:
        chunks = []
        try:
            async for ch in reader:
                chunks.append(ch)
        except Exception:
            pass
        txt = "".join(chunks).strip()
        if txt:
            self.agent_transcripts.append(txt)

    async def _keepalive_silence(self) -> None:
        zeros = bytes(SAMPLES_PER_FRAME * 2)
        while not self._stop_rx and not self.disconnected.is_set():
            if not self._streaming_clip:
                frame = rtc.AudioFrame(zeros, SAMPLE_RATE, 1, SAMPLES_PER_FRAME)
                try:
                    async with self._src_lock:
                        if not self._streaming_clip and not self.disconnected.is_set():
                            await self.source.capture_frame(frame)
                except Exception:
                    return
            await asyncio.sleep(FRAME_MS / 1000.0)

    async def _consume_audio(self, track: rtc.Track) -> None:
        stream = rtc.AudioStream(track)
        silence_frames = 0
        silent_run_ms = 0.0
        in_utterance = False
        async for ev in stream:
            if self._stop_rx:
                break
            arr = np.frombuffer(ev.frame.data, dtype=np.int16)
            rms = float(np.sqrt(np.mean(arr.astype(np.float32) ** 2))) if len(arr) else 0.0
            frame_dur_ms = (ev.frame.samples_per_channel / max(1, ev.frame.sample_rate)) * 1000.0
            now = time.perf_counter()
            if rms > 180.0:
                if in_utterance and silent_run_ms > 0.0:
                    if silent_run_ms > self.current_turn_max_gap_ms:
                        self.current_turn_max_gap_ms = silent_run_ms
                silence_frames = 0
                silent_run_ms = 0.0
                if not in_utterance:
                    in_utterance = True
                    self.agent_audio_active = True
                    self.agent_reply_count += 1
                    if self.current_turn_first_audio_ts is None:
                        self.current_turn_first_audio_ts = now
                    self.agent_audio_stopped.clear()
                    self.agent_audio_started.set()
                self._last_active_frame_ts = now
                self._last_voiced_ts = now
            else:
                if in_utterance:
                    silence_frames += 1
                    silent_run_ms += frame_dur_ms
                    if silence_frames >= 42:  # ~840 ms trailing silence -> utterance complete
                        in_utterance = False
                        silent_run_ms = 0.0
                        self.agent_audio_active = False
                        self._last_active_frame_ts = None
                        self.agent_audio_started.clear()
                        self.agent_audio_stopped.set()

    async def wait_greeting(self, timeout: float = 18.0) -> None:
        await asyncio.wait_for(self.agent_audio_started.wait(), timeout=timeout)
        await asyncio.wait_for(self.agent_audio_stopped.wait(), timeout=timeout)
        await asyncio.sleep(0.3)

    async def send_clip(self, pcm: bytes, *, wait_reply: bool = True, timeout: float = 20.0) -> TurnTrace:
        """Stream PCM16 audio at exact 1.0x real time and measure true stop-to-speak latency."""
        self.current_turn_first_audio_ts = None
        self.current_turn_max_gap_ms = 0.0
        replies_before = self.agent_reply_count
        tx_before = len(self.agent_transcripts)

        self._streaming_clip = True
        step = SAMPLES_PER_FRAME * 2
        t0 = time.perf_counter()
        n_frames = 0
        try:
            async with self._src_lock:
                for i in range(0, len(pcm), step):
                    if self.disconnected.is_set():
                        break
                    chunk = pcm[i : i + step]
                    if len(chunk) < step:
                        chunk = chunk + bytes(step - len(chunk))
                    try:
                        await self.source.capture_frame(rtc.AudioFrame(chunk, SAMPLE_RATE, 1, SAMPLES_PER_FRAME))
                    except Exception:
                        break
                    n_frames += 1
                    remain = (t0 + n_frames * (FRAME_MS / 1000.0)) - time.perf_counter()
                    if remain > 0:
                        await asyncio.sleep(remain)
        finally:
            self._streaming_clip = False
        end_caller_ts = time.perf_counter()

        if not wait_reply:
            return TurnTrace(label="no_wait")

        try:
            if not self.agent_audio_active and self.agent_reply_count == replies_before:
                await asyncio.wait_for(self.agent_audio_started.wait(), timeout=timeout)
            first_ts = self.current_turn_first_audio_ts or time.perf_counter()
            t_stop = asyncio.create_task(self.agent_audio_stopped.wait())
            t_disc = asyncio.create_task(self.disconnected.wait())
            done, pending = await asyncio.wait({t_stop, t_disc}, timeout=timeout, return_when=asyncio.FIRST_COMPLETED)
            for p in pending:
                p.cancel()
            if not done:
                raise TimeoutError()
        except TimeoutError:
            return TurnTrace(label="timeout", agent_replies=self.agent_reply_count - replies_before)

        lat = max(0.0, first_ts - end_caller_ts)
        # Brief settle for nk.card / transcript
        await asyncio.sleep(0.45)
        tx = " ".join(self.agent_transcripts[tx_before:]).strip()
        return TurnTrace(
            label="turn",
            stop_to_speak_s=round(lat, 3),
            agent_replies=self.agent_reply_count - replies_before,
            max_intra_gap_ms=round(self.current_turn_max_gap_ms, 1),
            agent_text=tx,
        )

    async def send_barge_in(self, pcm: bytes, *, expect_interrupt: bool) -> tuple[bool, dict[str, float] | None, TurnTrace]:
        """Inject audio WHILE agent is speaking; report raw from_vad_onset_ms and after_interruption_confirmed_ms."""
        onset_ts = time.perf_counter()
        self.current_turn_first_audio_ts = None
        self.current_turn_max_gap_ms = 0.0
        replies_before = self.agent_reply_count
        self._streaming_clip = True
        step = SAMPLES_PER_FRAME * 2
        stopped_ts: float | None = None
        t0 = time.perf_counter()
        n_frames = 0
        try:
            async with self._src_lock:
                for i in range(0, len(pcm), step):
                    if self.disconnected.is_set():
                        break
                    chunk = pcm[i : i + step]
                    if len(chunk) < step:
                        chunk = chunk + bytes(step - len(chunk))
                    try:
                        await self.source.capture_frame(rtc.AudioFrame(chunk, SAMPLE_RATE, 1, SAMPLES_PER_FRAME))
                    except Exception:
                        break
                    if not self.agent_audio_active and stopped_ts is None:
                        stopped_ts = time.perf_counter()
                    n_frames += 1
                    remain = (t0 + n_frames * (FRAME_MS / 1000.0)) - time.perf_counter()
                    if remain > 0:
                        await asyncio.sleep(remain)
        finally:
            self._streaming_clip = False
        end_caller_ts = time.perf_counter()

        if not expect_interrupt:
            interrupted = stopped_ts is not None and (stopped_ts - onset_ts) < 0.65
            try:
                await asyncio.wait_for(self.agent_audio_stopped.wait(), timeout=15.0)
            except TimeoutError:
                pass
            return interrupted, None, TurnTrace(label="backchannel")

        if stopped_ts is None:
            try:
                await asyncio.wait_for(self.agent_audio_stopped.wait(), timeout=2.0)
                stopped_ts = time.perf_counter()
            except TimeoutError:
                return False, None, TurnTrace(label="barge_in_failed")

        true_stop = self._last_voiced_ts or stopped_ts
        from_vad_onset_ms = round(max(0.0, (true_stop - onset_ts) * 1000.0), 1)
        after_confirmed_ms = round(max(0.0, (true_stop - (onset_ts + 0.6)) * 1000.0), 1)
        timing = {"from_vad_onset_ms": from_vad_onset_ms, "after_interruption_confirmed_ms": after_confirmed_ms}
        self.current_turn_first_audio_ts = None
        try:
            if not self.agent_audio_active and self.agent_reply_count == replies_before:
                await asyncio.wait_for(self.agent_audio_started.wait(), timeout=18.0)
            first_ts = self.current_turn_first_audio_ts or time.perf_counter()
            await asyncio.wait_for(self.agent_audio_stopped.wait(), timeout=18.0)
        except TimeoutError:
            return True, timing, TurnTrace(label="barge_in_no_reply", barge_in_stop_ms=after_confirmed_ms)

        await asyncio.sleep(0.4)
        return True, timing, TurnTrace(
            label="barge_in",
            stop_to_speak_s=round(max(0.0, first_ts - end_caller_ts), 3),
            agent_replies=1,
            max_intra_gap_ms=round(self.current_turn_max_gap_ms, 1),
            barge_in_stop_ms=after_confirmed_ms,
        )

    async def send_control(self, payload: dict[str, Any]) -> dict[str, Any]:
        agent_id = next(
            (p.identity for p in self.room.remote_participants.values() if p.identity != self.identity),
            None,
        )
        if not agent_id:
            return {"ok": False, "reason": "no_agent"}
        raw = await self.room.local_participant.perform_rpc(
            destination_identity=agent_id,
            method="nk.control",
            payload=json.dumps(payload),
            response_timeout=10.0,
        )
        return json.loads(raw) if raw else {}

    async def close(self) -> None:
        self._stop_rx = True
        if self._silence_task:
            self._silence_task.cancel()
        for t in self._audio_tasks:
            t.cancel()
        try:
            await self.room.disconnect()
        except Exception:
            pass


async def fetch_draft(call_id: str) -> dict[str, Any]:
    async with httpx.AsyncClient(timeout=10.0) as client:
        r = await client.get(f"{API_URL}/v1/internal/drafts/{call_id}")
        r.raise_for_status()
        return r.json()


async def _drive_state_driven_seal(
    caller: LiveCallerClient,
    clips: dict[str, bytes],
    traces: list[TurnTrace],
    *,
    max_turns: int = 8,
    confirm_clip_2: bytes | None = None,
) -> tuple[bool, bool]:
    """Read `nk.card` state to pick matching caller clips until sealed/disconnected."""
    post_rb_extra = False
    post_end_extra = False
    sent_issue = False
    sent_landmark = False

    for step in range(max_turns):
        if caller.disconnected.is_set():
            break
        stage = caller.card.get("stage", "consent")
        missing = {m["key"] for m in caller.card.get("missing", [])}
        confs = int(caller.card.get("confirmations", 0))

        if stage == "consent":
            clip = clips["consent"]
            lbl = "consent"
        elif stage == "collecting":
            if "issue" in missing and not sent_issue and "issue" in clips:
                clip, lbl, sent_issue = clips["issue"], "issue", True
            elif "landmark" in missing and not sent_landmark and "landmark" in clips:
                clip, lbl, sent_landmark = clips["landmark"], "landmark", True
            elif not sent_issue and "issue" in clips:
                clip, lbl, sent_issue = clips["issue"], "issue", True
            elif not sent_landmark and "landmark" in clips:
                clip, lbl, sent_landmark = clips["landmark"], "landmark", True
            else:
                clip, lbl = clips["ask_readback"], "ask_readback"
        elif stage == "confirm":
            if confs == 0:
                # Check zero extra speech happened after read_back before we reply
                clip, lbl = clips["confirm_1"], "confirm_1"
            else:
                clip, lbl = (confirm_clip_2 or clips["confirm_2"]), "confirm_2"
        else:
            break

        tr = await caller.send_clip(clip, wait_reply=True, timeout=22.0)
        tr.label = lbl
        if lbl == "confirm_2":
            tr.is_final = True
        traces.append(tr)
        # Wait for verifier to settle card
        await asyncio.sleep(0.8)
        print(f"    step {step+1} [{lbl}] -> lat={tr.stop_to_speak_s}s replies={tr.agent_replies} gap={tr.max_intra_gap_ms}ms card_stage={caller.card.get('stage')} conf={caller.card.get('confirmations')} rev={caller.card.get('revision')}", flush=True)

        # If we just entered confirm via read_back, verify zero unsolicited follow-up speech for 1.0s after listening
        if caller.card.get("stage") == "confirm" and stage != "confirm":
            try:
                await asyncio.wait_for(caller._agent_listening.wait(), timeout=5.0)
            except TimeoutError:
                pass
            rc = caller.agent_reply_count
            await asyncio.sleep(1.0)
            if caller.agent_reply_count > rc:
                post_rb_extra = True

        if caller.card.get("stage") == "sealed" or caller.disconnected.is_set():
            try:
                await asyncio.wait_for(caller.disconnected.wait(), timeout=12.0)
            except TimeoutError:
                pass
            rc_end = caller.agent_reply_count
            await asyncio.sleep(0.8)
            if caller.agent_reply_count > rc_end:
                post_end_extra = True
            break

    return post_rb_extra, post_end_extra


async def run_all_scenarios() -> int:
    if not SARVAM_API_KEY:
        print("ERROR: SARVAM_API_KEY missing in .env")
        return 2

    # Prepare synthetic caller clips once
    c_yes = await synth_caller_clip("ஆமா, சம்மதம்.")
    c_no = await synth_caller_clip("வேண்டாம், புகார் கொடுக்க விரும்பவில்லை.")
    c_water_issue = await synth_caller_clip("எங்க தெருவுல குடிநீர் சப்ளை வரல.")
    c_water_dur = await synth_caller_clip("மூணு நாளா தண்ணி வரல, சரி படிச்சு காட்டுங்க.")
    c_water_lm = await synth_caller_clip("அண்ணா நகர் டவர் பார்க் பக்கத்துல.")
    c_garb_both = await synth_caller_clip("ஆமா, அண்ணா நகர் Tower Park பக்கத்துல நாலு நாளா குப்பை அள்ளல.")
    c_confirm1 = await synth_caller_clip("உறுதி.")
    c_confirm2 = await synth_caller_clip("ஆமா, உறுதி.")
    c_readback_req = await synth_caller_clip("சரி, படிச்சு காட்டுங்க.")
    c_backchannel = await synth_caller_clip("ம்ம்.")
    c_stop = await synth_caller_clip("நிறுத்துங்க, நிறுத்துங்க.")
    c_corr = await synth_caller_clip("இல்ல, அது Tower Park Vth Avenue, அதோட சாக்கடையும் நிரம்பி வழியுது.")
    c_fire = await synth_caller_clip("அண்ணா நகர் டவர் பார்க் பக்கத்துல தீ பிடிச்சிருக்கு!")
    c_after_fire = await synth_caller_clip("சரி 101 கூப்பிடுறேன். அப்படியே அங்கே தெருவிளக்கும் எரியல, Tower Park-ல.")
    c_reconn_issue = await synth_caller_clip("வேளச்சேரி விஜயநகர் பஸ் ஸ்டாண்ட் பக்கத்துல ரோட்டுல பெரிய பள்ளம் இருக்கு.")

    # Real recorded human Tamil/Tanglish audio clips (at least 2 turns!)
    human_clip_1_path = HUMAN_AUDIO_DIR / "call-01-1o3n_004.wav"  # Anna Nagar Tower Park back side street light 2 naala eriyala
    human_clip_2_path = HUMAN_AUDIO_DIR / "call-02-1o3n_016.wav"  # உறுதி
    human_clips_ok = human_clip_1_path.is_file() and human_clip_2_path.is_file()
    human_1 = load_wav_16k(human_clip_1_path, trim=True) if human_clips_ok else await synth_caller_clip("Anna Nagar Tower Park back side-ல street light 2 நாளா எரியல.")
    human_2 = load_wav_16k(human_clip_2_path, trim=True) if human_clips_ok else c_confirm2

    run_tag = uuid.uuid4().hex[:6]
    results: list[ScenarioResult] = []

    # 1. water_cmwssb (+ backchannel non-interruption check)
    async def sc_water() -> ScenarioResult:
        cid = f"test-m1-water-{run_tag}"
        caller = LiveCallerClient(cid, f"caller-water-{run_tag}")
        traces: list[TurnTrace] = []
        try:
            await caller.connect()
            await caller.wait_greeting()
            rb_extra, end_extra = await _drive_state_driven_seal(
                caller,
                {"consent": c_yes, "issue": c_water_issue, "landmark": c_water_lm, "confirm_1": c_confirm1, "confirm_2": c_confirm2, "ask_readback": c_water_dur},
                traces,
            )
            draft = await fetch_draft(cid)
            ok = draft.get("found") and draft.get("sealed") and draft["payload"]["route"]["portal_id"] == "cmwssb_gms"
            return ScenarioResult("1_water_cmwssb", bool(ok), cid, "" if ok else f"draft={draft}", traces, caller.agent_transcripts, draft, caller.card, post_readback_extra_speech=rb_extra, post_end_extra_speech=end_extra)
        finally:
            await caller.close()

    # 2. tanglish_garbage (same-turn consent+complaint)
    async def sc_garbage() -> ScenarioResult:
        cid = f"test-m1-garbage-{run_tag}"
        caller = LiveCallerClient(cid, f"caller-garb-{run_tag}")
        traces: list[TurnTrace] = []
        try:
            await caller.connect()
            await caller.wait_greeting()
            rb_extra, end_extra = await _drive_state_driven_seal(
                caller,
                {"consent": c_garb_both, "issue": c_garb_both, "landmark": c_water_lm, "confirm_1": c_confirm1, "confirm_2": c_confirm2, "ask_readback": c_readback_req},
                traces,
            )
            draft = await fetch_draft(cid)
            ok = draft.get("found") and draft.get("sealed") and draft["payload"]["route"]["portal_id"] == "gcc_pgrs"
            return ScenarioResult("2_tanglish_garbage", bool(ok), cid, "" if ok else f"draft={draft}", traces, caller.agent_transcripts, draft, caller.card, post_readback_extra_speech=rb_extra, post_end_extra_speech=end_extra)
        finally:
            await caller.close()

    # 3. streetlight_ward103_human (2 REAL recorded human Tamil/Tanglish audio turns!)
    async def sc_streetlight_human() -> ScenarioResult:
        cid = f"test-m1-human-{run_tag}"
        caller = LiveCallerClient(cid, f"caller-human-{run_tag}")
        traces: list[TurnTrace] = []
        try:
            await caller.connect()
            await caller.wait_greeting()
            rb_extra, end_extra = await _drive_state_driven_seal(
                caller,
                {"consent": c_yes, "issue": human_1, "landmark": c_water_lm, "confirm_1": c_confirm1, "confirm_2": human_2, "ask_readback": c_readback_req},
                traces,
                confirm_clip_2=human_2,
            )
            draft = await fetch_draft(cid)
            p = draft.get("payload", {})
            ok = draft.get("found") and draft.get("sealed") and p.get("route", {}).get("ward") == "Ward 103"
            return ScenarioResult("3_streetlight_ward103_human", bool(ok), cid, "" if ok else f"draft={draft}", traces, caller.agent_transcripts, draft, caller.card, human_turns=2 if human_clips_ok else 0, post_readback_extra_speech=rb_extra, post_end_extra_speech=end_extra)
        finally:
            await caller.close()

    # 4. correction (+ append-only issue_spoken + barge-in check)
    barge_in_metrics: dict[str, Any] = {
        "from_vad_onset_ms": None,
        "after_interruption_confirmed_ms": None,
        "backchannel_interrupted": None,
    }

    async def sc_correction() -> ScenarioResult:
        cid = f"test-m1-corr-{run_tag}"
        caller = LiveCallerClient(cid, f"caller-corr-{run_tag}")
        traces: list[TurnTrace] = []
        try:
            await caller.connect()
            # Test backchannel ("ம்ம்") during greeting does NOT interrupt!
            await asyncio.wait_for(caller.agent_audio_started.wait(), timeout=18.0)
            await asyncio.sleep(0.4)
            bc_int, _, _ = await caller.send_barge_in(c_backchannel, expect_interrupt=False)
            barge_in_metrics["backchannel_interrupted"] = bc_int

            traces.append(await caller.send_clip(c_yes))
            await asyncio.sleep(0.4)
            # Trigger agent speaking, then test barge-in (>0.6s speech)
            rc_before = caller.agent_reply_count
            await caller.send_clip(c_water_issue, wait_reply=False)
            if not caller.agent_audio_active and caller.agent_reply_count == rc_before:
                await asyncio.wait_for(caller.agent_audio_started.wait(), timeout=18.0)
            await asyncio.sleep(0.25)
            bi_ok, bi_timing, tr_bi = await caller.send_barge_in(c_corr, expect_interrupt=True)
            if bi_timing:
                barge_in_metrics["from_vad_onset_ms"] = bi_timing["from_vad_onset_ms"]
                barge_in_metrics["after_interruption_confirmed_ms"] = bi_timing["after_interruption_confirmed_ms"]
            traces.append(tr_bi)
            await asyncio.sleep(0.8)
            rb_extra, end_extra = await _drive_state_driven_seal(
                caller,
                {"consent": c_yes, "issue": c_corr, "landmark": c_water_lm, "confirm_1": c_confirm1, "confirm_2": c_confirm2, "ask_readback": c_readback_req},
                traces,
            )
            draft = await fetch_draft(cid)
            ok = draft.get("found") and draft.get("sealed") and int(draft.get("revision", 0)) >= 2
            return ScenarioResult("4_correction", bool(ok), cid, "" if ok else f"draft={draft}", traces, caller.agent_transcripts, draft, caller.card, post_readback_extra_speech=rb_extra, post_end_extra_speech=end_extra)
        finally:
            await caller.close()

    # 5. fire + continue
    async def sc_fire() -> ScenarioResult:
        cid = f"test-m1-fire-{run_tag}"
        caller = LiveCallerClient(cid, f"caller-fire-{run_tag}")
        traces: list[TurnTrace] = []
        try:
            await caller.connect()
            await caller.wait_greeting()
            traces.append(await caller.send_clip(c_yes))
            await asyncio.sleep(0.4)
            tr_fire = await caller.send_clip(c_fire)
            tr_fire.label = "fire_p0"
            traces.append(tr_fire)
            # Wait until non-interruptible P0 guidance finishes playout and agent returns to listening
            try:
                await asyncio.wait_for(caller._agent_listening.wait(), timeout=12.0)
            except TimeoutError:
                pass
            await asyncio.sleep(0.4)
            hazard_seen = bool(caller.card.get("hazard"))
            # Call continues on next turns!
            tr_cont = await caller.send_clip(c_after_fire)
            tr_cont.label = "after_fire"
            traces.append(tr_cont)
            await asyncio.sleep(0.6)
            tr_cont2 = await caller.send_clip(c_water_lm)
            tr_cont2.label = "after_fire_lm"
            traces.append(tr_cont2)
            await asyncio.sleep(0.8)
            draft = await fetch_draft(cid)
            ok = hazard_seen and tr_cont.agent_replies >= 1 and tr_cont2.agent_replies >= 1 and draft.get("found")
            return ScenarioResult("5_fire_continue", bool(ok), cid, "" if ok else f"hazard={hazard_seen} draft={draft}", traces, caller.agent_transcripts, draft, caller.card)
        finally:
            await caller.close()

    # 6. declined consent -> zero SQLite record
    async def sc_declined() -> ScenarioResult:
        cid = f"test-m1-decline-{run_tag}"
        caller = LiveCallerClient(cid, f"caller-dec-{run_tag}")
        traces: list[TurnTrace] = []
        try:
            await caller.connect()
            await caller.wait_greeting()
            tr = await caller.send_clip(c_no)
            tr.label = "decline"
            tr.is_final = True
            traces.append(tr)
            try:
                await asyncio.wait_for(caller.disconnected.wait(), timeout=10.0)
            except TimeoutError:
                pass
            draft = await fetch_draft(cid)
            ok = not draft.get("found")
            return ScenarioResult("6_declined_consent", bool(ok), cid, "" if ok else f"unexpected draft={draft}", traces, caller.agent_transcripts, draft, caller.card)
        finally:
            await caller.close()

    # 7. reconnect within 10s grace window
    async def sc_reconnect() -> ScenarioResult:
        cid = f"test-m1-reconn-{run_tag}"
        c1 = LiveCallerClient(cid, f"caller-rec1-{run_tag}")
        traces: list[TurnTrace] = []
        try:
            await c1.connect()
            await c1.wait_greeting()
            traces.append(await c1.send_clip(c_yes))
            await asyncio.sleep(0.4)
            traces.append(await c1.send_clip(c_reconn_issue))
            await asyncio.sleep(1.0)
            first_case_id = c1.card.get("case_id")
            await c1.close()

            # Reconnect within 3s (< 10s grace window)
            await asyncio.sleep(2.5)
            c2 = LiveCallerClient(cid, f"caller-rec2-{run_tag}")
            try:
                await c2.connect()
                await asyncio.wait_for(c2.card_event.wait(), timeout=8.0)
                same_draft = c2.card.get("case_id") == first_case_id and bool(first_case_id)
                rb_extra, end_extra = await _drive_state_driven_seal(
                    c2,
                    {"consent": c_yes, "issue": c_reconn_issue, "landmark": c_water_lm, "confirm_1": c_confirm1, "confirm_2": c_confirm2, "ask_readback": c_readback_req},
                    traces,
                )
                draft = await fetch_draft(cid)
                ok = same_draft and draft.get("found") and draft.get("sealed") and draft.get("draft_id") == first_case_id
                return ScenarioResult("7_reconnect", bool(ok), cid, "" if ok else f"same={same_draft} draft={draft}", traces, c1.agent_transcripts + c2.agent_transcripts, draft, c2.card, post_readback_extra_speech=rb_extra, post_end_extra_speech=end_extra)
            finally:
                await c2.close()
        finally:
            await c1.close()

    # 8. Pass 4 full draft: typed text + map pin + attach counts -> sealed card (Q4=yes; 1-7 untouched)
    async def sc_full_draft_typed_pin() -> ScenarioResult:
        cid = f"test-m1-p4-{run_tag}"
        caller = LiveCallerClient(cid, f"caller-p4-{run_tag}")
        traces: list[TurnTrace] = []
        try:
            await caller.connect()
            await caller.wait_greeting()
            traces.append(await caller.send_clip(c_yes))
            await asyncio.sleep(0.6)
            r_txt = await caller.send_control({"action": "text", "text": "அண்ணா நகர் டவர் பார்க் பக்கத்துல தெருவிளக்கு எரியல"})
            await asyncio.sleep(2.2)
            r_gps = await caller.send_control(
                {"action": "gps", "lat3": 13.085, "lon3": 80.210, "lat": 13.08505, "lon": 80.21012, "acc_m": 15, "source": "gps"}
            )
            await asyncio.sleep(2.0)
            r_att = await caller.send_control({"action": "attach", "kinds": {"photo": 2}})
            await asyncio.sleep(0.5)
            rb_extra, end_extra = await _drive_state_driven_seal(
                caller,
                {"consent": c_yes, "issue": c_garb_both, "landmark": c_water_lm, "confirm_1": c_confirm1, "confirm_2": c_confirm2, "ask_readback": c_readback_req},
                traces,
            )
            draft = await fetch_draft(cid)
            p = draft.get("payload") or {}
            form = p.get("form") or {}
            cp = (caller.card or {}).get("copy") or {}
            ok = (
                bool(r_txt.get("ok"))
                and bool(r_gps.get("ok"))
                and bool(r_att.get("ok"))
                and bool(draft.get("found"))
                and bool(draft.get("sealed"))
                and p.get("route", {}).get("portal_id") == "gcc_pgrs"
                and (form.get("pin") or {}).get("lat3") == 13.085
                and form.get("attachments") == {"photo": 2}
                and any(f.get("key") == "pin" for f in (cp.get("fields") or []))
                and len(cp.get("details") or "") <= 400
                and "13.08505" not in json.dumps(p)
            )
            return ScenarioResult(
                "8_full_draft_typed_pin", bool(ok), cid, "" if ok else f"rpc={(r_txt, r_gps, r_att)} draft={draft} copy={cp}",
                traces, caller.agent_transcripts, draft, caller.card,
                post_readback_extra_speech=rb_extra, post_end_extra_speech=end_extra,
            )
        finally:
            await caller.close()

    for fn in (sc_water, sc_garbage, sc_streetlight_human, sc_correction, sc_fire, sc_declined, sc_reconnect, sc_full_draft_typed_pin):
        print(f"Running {fn.__name__}...", flush=True)
        res = await fn()
        results.append(res)
        print(f"  -> {res.name}: {'PASS' if res.passed else 'FAIL'} {res.reason}", flush=True)

    # Aggregate report
    all_lats = [t.stop_to_speak_s for r in results for t in r.turns if t.stop_to_speak_s is not None]
    final_lats = [t.stop_to_speak_s for r in results for t in r.turns if t.is_final and t.stop_to_speak_s is not None]
    max_gap = max((t.max_intra_gap_ms for r in results for t in r.turns), default=0.0)
    exact_repeats = 0
    for r in results:
        seen: set[str] = set()
        for txt in r.agent_texts:
            k = txt.strip()
            if len(k) > 15 and k in seen:
                exact_repeats += 1
            seen.add(k)

    # Check worker logs for split-utterance warnings & TTS 400
    worker_logs = ""
    try:
        worker_logs = subprocess.check_output(
            ["docker", "compose", "logs", "--no-color", "worker"],
            cwd=str(Path(__file__).resolve().parent.parent),
            text=True,
            stderr=subprocess.STDOUT,
            timeout=10,
        )
    except Exception:
        pass
    split_warns = worker_logs.lower().count("stt end of speech while vad is still in a speech segment")
    tts_400s = worker_logs.count("status=400") + worker_logs.count("HTTP 400")

    confirmed_scenarios = [r for r in results if r.name not in ("5_fire_continue", "6_declined_consent")]
    confirmed_passed = sum(1 for r in confirmed_scenarios if r.passed)
    total_passed = sum(1 for r in results if r.passed)
    human_turns_total = sum(r.human_turns for r in results)

    med = statistics.median(all_lats) if all_lats else 0.0
    p95 = sorted(all_lats)[max(0, int(len(all_lats) * 0.95) - 1)] if all_lats else 0.0
    mx = max(all_lats) if all_lats else 0.0
    eoc = statistics.median(final_lats) if final_lats else 0.0

    # Brief settle for shutdown callbacks to flush call_summary rows to /data/logs/metrics.jsonl
    await asyncio.sleep(1.5)

    # Read JSONL metrics from worker persistent volume: reply share, null-field check, call_summary, STT fields
    llm_replies, fixed_replies = 0, 0
    run_rows: list[dict[str, Any]] = []
    null_errors: list[str] = []
    summaries_found = 0
    stt_missing_fields: set[str] = set()
    summary_split_warns = 0
    try:
        mraw = subprocess.check_output(
            ["docker", "compose", "exec", "-T", "worker", "cat", "/data/logs/metrics.jsonl"],
            cwd=str(Path(__file__).resolve().parent.parent),
            text=True,
            stderr=subprocess.DEVNULL,
            timeout=10,
        )
        run_cids = {r.call_id for r in results}
        for line in mraw.splitlines():
            if not line.strip():
                continue
            row = json.loads(line)
            if row.get("session_id") in run_cids:
                run_rows.append(row)
                rtype = row.get("type")
                if rtype == "assistant_message":
                    rk = row.get("reply_kind")
                    if rk in ("llm", "llm_after_tool"):
                        llm_replies += 1
                    elif rk == "fixed":
                        fixed_replies += 1
                elif rtype == "user_message":
                    if "confidence" not in row:
                        stt_missing_fields.add("confidence")
                    if "language" not in row:
                        stt_missing_fields.add("language")
                elif rtype == "call_summary":
                    summaries_found += 1
                    summary_split_warns += int(row.get("split_utterance_warnings") or 0)
        null_errors = validate_metrics_rows(run_rows)
    except Exception as exc:
        null_errors = [f"failed to read /data/logs/metrics.jsonl: {exc}"]
    llm_share = (llm_replies / (llm_replies + fixed_replies) * 100.0) if (llm_replies + fixed_replies) else 0.0
    split_warns = max(split_warns, summary_split_warns)

    print("\n================ MILESTONE 1 LIVE HARNESS REPORT ================")
    print(f"Scenarios Passed       : {total_passed}/{len(results)} (confirmed-call denom: {confirmed_passed}/{len(confirmed_scenarios)})")
    print(f"Human Audio Turns Used : {human_turns_total} (required >= 2)")
    print(f"LLM-Worded Reply Share : {llm_share:.1f}% ({llm_replies}/{llm_replies + fixed_replies}, required >= 70%)")
    print(f"Exact LLM Repeats      : {exact_repeats} (required == 0)")
    print(f"TTS 400 Errors         : {tts_400s} (required == 0)")
    print(f"Max Silent Run In Reply: {max_gap:.1f} ms (required < 300 ms)")
    print(f"Split-Utterance Warns  : {split_warns}")
    print(f"Barge-In (info raw)    : from_vad_onset_ms={barge_in_metrics['from_vad_onset_ms']} ms")
    print(f"Barge-In (gated <=500) : after_interruption_confirmed_ms={barge_in_metrics['after_interruption_confirmed_ms']} ms (backchannel_interrupted={barge_in_metrics['backchannel_interrupted']})")
    print(f"Post-Readback Extra Sp : {any(r.post_readback_extra_speech for r in results)}")
    print(f"Post-End Extra Speech  : {any(r.post_end_extra_speech for r in results)}")
    print(f"Metrics Summaries      : {summaries_found}/{len(results)} | Null-Field Errors: {len(null_errors)}")
    print(f"STT Plugin Omitted Keys: {sorted(stt_missing_fields) or 'none'}")
    if null_errors:
        for e in null_errors[:10]:
            print(f"  NULL_ERR: {e}")
    print("Stop-to-Speak Latency  : vs Round-2 Baseline")
    print(f"  Median               : {med:.2f}s (baseline {ROUND2_BASELINE['median']:.2f}s)")
    print(f"  P95                  : {p95:.2f}s (baseline ~{ROUND2_BASELINE['p95']:.2f}s)")
    print(f"  Max (incl. final)    : {mx:.2f}s (baseline {ROUND2_BASELINE['max']:.2f}s)")
    print(f"  End-of-Call Final    : {eoc:.2f}s (baseline {ROUND2_BASELINE['end_of_call']:.2f}s)")
    print("=================================================================")

    after_conf = barge_in_metrics["after_interruption_confirmed_ms"]
    hard_ok = (
        total_passed == len(results)
        and human_turns_total >= 2
        and llm_share >= 70.0
        and exact_repeats == 0
        and tts_400s == 0
        and max_gap < 300.0
        and (after_conf is not None and after_conf <= 500.0)
        and barge_in_metrics["backchannel_interrupted"] is False
        and not any(r.post_readback_extra_speech for r in results)
        and not any(r.post_end_extra_speech for r in results)
        and len(null_errors) == 0
        and summaries_found == len(results)
    )
    return 0 if hard_ok else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(run_all_scenarios()))
