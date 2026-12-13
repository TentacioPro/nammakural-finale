"""Full-call text scenario (greeting -> consent -> collect -> read_back -> confirm 1 -> confirm 2 -> seal).

No preset state, no Sarvam TTS/STT. Uses real NammaKuralAgent, real SidecarVerifier, real Sarvam LLM,
real MetricsLogger, and verifies the double-seal invariant (1st 'உறுதி' must NOT seal; 2nd seals).
"""
from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path

import pytest
from dotenv import load_dotenv
from livekit.agents.voice import AgentSession
from livekit.plugins import sarvam

from core.metrics import MetricsLogger
from core.state import DATA_DIR, CivicRouter, DraftState, load_locale, load_runtime, select_consent_line
from core.talker import NammaKuralAgent
from core.verifier import SidecarVerifier
from primitives.dedup_store import DedupStore
from primitives.draft_store import DraftLifecycle, SQLiteDraftStore
from primitives.emergency import EmergencyAudio
from primitives.filing_guard import FilingGuard
from primitives.privacy_firewall import PrivacyConfig, PrivacyFirewall
from primitives.safety_guard import SafetyConfig, SafetyGuard

load_dotenv(Path(__file__).resolve().parent.parent / ".env")
LLM_MODEL = os.environ.get("NK_LLM_MODEL", "sarvam-105b-conversations")


# Guard: Deck rule 01 (double seal from clean greeting -> seal, no preset state), item 7
@pytest.mark.asyncio
async def test_full_call_greeting_to_seal_requires_two_confirmations(tmp_path: Path) -> None:
    api_key = os.environ.get("SARVAM_API_KEY", "").strip()
    if not api_key:
        pytest.skip("SARVAM_API_KEY missing in .env")

    locale, runtime = load_locale(), load_runtime()
    router = CivicRouter()
    fw = PrivacyFirewall(PrivacyConfig.from_locale(locale))
    safety = SafetyGuard(SafetyConfig.from_locale(locale))
    fg = FilingGuard.from_data(DATA_DIR / "filing_claims.yaml")
    ea = EmergencyAudio.from_manifest(DATA_DIR / "emergency_clips" / "manifest.json", strict=False)
    store, dedup = SQLiteDraftStore(":memory:"), DedupStore(":memory:")
    lifecycle = DraftLifecycle(store)
    state = DraftState(call_id="full-call-text-1")  # ZERO preset state: stage=consent, consent=False, rev=0

    out_env = os.environ.get("NK_FULL_CALL_METRICS_OUT", "").strip()
    metrics_path = Path(out_env) if out_env else (tmp_path / "metrics.jsonl")
    if metrics_path.exists():
        metrics_path.unlink()
    metrics = MetricsLogger(metrics_path, fw, state)
    disconnected: list[bool] = []

    async def publish_card(_c: dict) -> None:
        return None

    async def disconnect_room() -> None:
        disconnected.append(True)

    verifier = SidecarVerifier(
        state=state, router=router, store=store, dedup=dedup,
        publish_card=publish_card, model=LLM_MODEL, api_key=api_key, metrics=metrics,
    )
    verifier.start()
    agent = NammaKuralAgent(
        state=state, locale=locale, firewall=fw, safety=safety, filing_guard=fg,
        verifier=verifier, lifecycle=lifecycle, dedup=dedup, metrics=metrics,
        audio_cache={}, emergency_audio=ea, publish_card=publish_card,
        disconnect_room=disconnect_room, runtime=runtime,
    )

    llm_client = sarvam.LLM(model=LLM_MODEL, temperature=0.2)
    try:
        async with AgentSession(llm=llm_client) as session:
            session.on("conversation_item_added")(metrics.on_conversation_item_added)
            await session.start(agent)

            # 1. Fixed greeting
            rec_on = bool((runtime.get("recording") or {}).get("enabled", False))
            consent_text = select_consent_line(locale, recording_enabled=rec_on)
            h_greet = session.say(consent_text, allow_interruptions=True)
            metrics.expect_fixed_reply("fixed_greeting", cached_audio=True, handle=h_greet)
            await h_greet.wait_for_playout()
            assert state.stage == "consent" and state.consent is False

            # 2. Spoken consent
            r1 = await agent.submit_text_turn("ஆமா, சம்மதம்", use_run=True)
            if r1 is not None:
                await r1
            assert state.consent is True and state.stage == "collecting"

            # 3. Issue + landmark -> real sidecar verifier extracts & routes
            r2 = await agent.submit_text_turn("அண்ணா நகர் டவர் பார்க் பக்கத்துல நாலு நாளா தெருவிளக்கு எரியல", use_run=True)
            if r2 is not None:
                await r2
            await verifier.wait_idle(timeout=10.0)
            assert state.issue_spoken and state.landmark_spoken

            # 4. Trigger read_back if not yet in confirming
            if state.stage != "confirming":
                r3 = await agent.submit_text_turn("சரி, படிச்சு காட்டுங்க", use_run=True)
                if r3 is not None:
                    await r3
            assert state.stage == "confirming" and state.confirmations == 0

            # 5. Confirmation 1 ("ஆமா, சரி" in reply to "சரியா?") MUST NOT seal; agent asks 2nd prepare-for-filing question
            r4 = await agent.submit_text_turn("ஆமா, சரி", use_run=True)
            res4 = await r4 if r4 is not None else None
            await asyncio.sleep(0.35)  # allow any buggy premature seal task to flush call_summary
            assert state.stage == "confirming", f"1st confirmation must not seal (got stage={state.stage}, conf={state.confirmations})"
            assert state.confirmations == 1
            if res4 is not None:
                c1_replies = [(e.item.text_content or "") for e in res4.events if e.type == "message" and e.item.role == "assistant"]
                assert c1_replies and all("சரிபார்க்கிறேன்" not in m for m in c1_replies), f"2nd question repeated read-back: {c1_replies}"

            # 6. Confirmation 2 ("உறுதி") MUST seal
            r5 = await agent.submit_text_turn("உறுதி", use_run=True)
            if r5 is not None:
                await r5
            for _ in range(40):
                if disconnected:
                    break
                await asyncio.sleep(0.05)
            assert state.stage == "sealed"
            assert state.confirmations == 2
            assert disconnected == [True]
    finally:
        await verifier.flush_and_close()
        await llm_client.aclose()

    rows = [json.loads(l) for l in metrics_path.read_text(encoding="utf-8").splitlines() if l.strip()]
    summaries = [r for r in rows if r.get("type") == "call_summary"]
    assert len(summaries) == 1 and summaries[0]["outcome"] == "sealed"
    rb_rows = [r for r in rows if r.get("type") == "assistant_message" and "சரிபார்க்கிறேன்" in (r.get("text") or "")]
    assert rb_rows and rb_rows[-1]["text"].strip().endswith("சரியா?"), f"Read-back must end with சரியா?: {rb_rows}"
    assert "இரண்டு முறை" not in rb_rows[-1]["text"]
    # Verify distinct confirming user_message count >= 2
    from scripts.audit_calls import audit_sessions

    audit = audit_sessions(rows)
    seal_errs = [e for errs in audit["invariant_failures"].values() for e in errs if "sealed after" in e]
    assert seal_errs == [], f"Audit seal invariant failed: {seal_errs}"
