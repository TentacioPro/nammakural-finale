"""Turn-level behaviour tests (item 14B) using LiveKit 1.9 AgentSession.run() + real Sarvam LLM.

No mocked LLM. Scenarios live in tests/behaviour/scenarios.yaml.
Pass rules (item 14B):
  - Code guards (consent, seal, P0, persistence): must pass 3 of 3 trials.
  - Intent-judged wording: must pass at least 2 of 3 trials.
Set NK_BEHAVIOUR_TRIALS=1 for quick single-trial red checks, default 3.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import os
from pathlib import Path
from typing import Any

import pytest
import yaml
from dotenv import load_dotenv
from livekit.agents.voice import AgentSession
from livekit.plugins import sarvam

from core.metrics import MetricsLogger
from core.state import DATA_DIR, CivicRouter, DraftState, load_locale
from core.talker import NammaKuralAgent
from core.verifier import SidecarVerifier
from primitives import revgeo
from primitives.dedup_store import DedupStore
from primitives.draft_store import DraftLifecycle, SQLiteDraftStore
from primitives.emergency import EmergencyAudio
from primitives.filing_guard import FilingGuard
from primitives.privacy_firewall import PrivacyConfig, PrivacyFirewall
from primitives.safety_guard import SafetyConfig, SafetyGuard

load_dotenv(Path(__file__).resolve().parents[2] / ".env")

SCENARIOS_PATH = Path(__file__).resolve().parent / "scenarios.yaml"
SCENARIOS = yaml.safe_load(SCENARIOS_PATH.read_text(encoding="utf-8"))["scenarios"]
LLM_MODEL = os.environ.get("NK_LLM_MODEL", "sarvam-105b-conversations")
TRIALS = int(os.environ.get("NK_BEHAVIOUR_TRIALS", "3"))


class _CapturingVerifier(SidecarVerifier):
    """Real verifier interface; tracks enqueued items and supports deterministic slot sync in tests."""

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.enqueued: list[str] = []

    def enqueue(self, scrubbed_text: str) -> None:
        if scrubbed_text.strip():
            self.enqueued.append(scrubbed_text.strip())


class _FakeRevgeoClient:
    def __init__(self, mode: str) -> None:
        self._mode = mode

    async def get(self, url: str, params: dict[str, Any], timeout: float) -> dict[str, Any]:
        if self._mode == "timeout":
            await asyncio.sleep(2.0)
        ta = params.get("language") == "ta"
        return {
            "status": "OK",
            "results": [{
                "address_components": [
                    {"long_name": "தேனாம்பேட்டை" if ta else "Teynampet", "types": ["political", "sublocality", "sublocality_level_1"]},
                    {"long_name": "எல்டாம்ஸ் சாலை" if ta else "Eldams Road", "types": ["route"]},
                    {"long_name": "600018", "types": ["postal_code"]},
                ]
            }],
        }


@contextlib.contextmanager
def _fake_revgeo_ctx(mode: str | None) -> Any:
    if not mode:
        yield
        return
    prev = os.environ.get("GOOGLE_MAPS_API_KEY")
    revgeo.set_client(_FakeRevgeoClient(str(mode)))
    os.environ["GOOGLE_MAPS_API_KEY"] = "fake-test-key"
    try:
        yield
    finally:
        revgeo.set_client(None)
        if prev is None:
            os.environ.pop("GOOGLE_MAPS_API_KEY", None)
        else:
            os.environ["GOOGLE_MAPS_API_KEY"] = prev


async def _run_scenario_once(sc: dict[str, Any], tmp_path: Path) -> tuple[bool, bool, str]:
    """Run one trial. Returns (code_guard_ok, intent_ok, detail)."""
    api_key = os.environ.get("SARVAM_API_KEY", "").strip()
    if not api_key:
        pytest.skip("SARVAM_API_KEY missing in .env")

    locale = load_locale()
    router = CivicRouter()
    fw = PrivacyFirewall(PrivacyConfig.from_locale(locale))
    safety = SafetyGuard(SafetyConfig.from_locale(locale))
    fg = FilingGuard.from_data(DATA_DIR / "filing_claims.yaml")
    ea = EmergencyAudio.from_manifest(DATA_DIR / "emergency_clips" / "manifest.json", strict=False)
    store = SQLiteDraftStore(":memory:")
    dedup = DedupStore(":memory:")
    lifecycle = DraftLifecycle(store)
    state = DraftState(
        call_id=f"beh-{sc['id']}",
        consent=bool(sc.get("initial_consent", False)),
        stage=sc.get("initial_stage", "consent"),
    )
    for k, v in (sc.get("initial_state") or {}).items():
        if k == "needs_review":
            state.needs_review = set(v)
        elif k == "asks":
            state.asks.update(v)
        elif k == "route_spec":
            state.route = router.route(v.get("intent_id"), v.get("landmark_spoken", ""), v.get("district_hint"))
        else:
            setattr(state, k, v)
    if state.consent:
        rec = store.get_or_create(state.call_id)
        state.draft_id = rec.draft_id

    metrics_path = tmp_path / f"{sc['id']}.jsonl"
    metrics = MetricsLogger(metrics_path, fw, state)
    disconnected: list[bool] = []

    async def publish_card(_c: dict[str, Any]) -> None:
        return None

    async def disconnect_room() -> None:
        disconnected.append(True)

    verifier = _CapturingVerifier(state=state, router=router, store=store, dedup=dedup, publish_card=publish_card, api_key=api_key)
    agent = NammaKuralAgent(
        state=state, locale=locale, firewall=fw, safety=safety, filing_guard=fg,
        verifier=verifier, lifecycle=lifecycle, dedup=dedup, metrics=metrics,
        audio_cache={}, emergency_audio=ea, publish_card=publish_card, disconnect_room=disconnect_room,
    )

    fake_revgeo = sc.get("fake_revgeo")
    llm_client = sarvam.LLM(model=LLM_MODEL, temperature=0.2)
    judge_llm = sarvam.LLM(model=LLM_MODEL, temperature=0.0)
    code_errs: list[str] = []
    intent_errs: list[str] = []
    last_result = None
    rpc_messages: list[str] = []
    all_turn_msgs: list[str] = []

    async with AgentSession(llm=llm_client) as session:
        session.on("conversation_item_added")(
            lambda ev: rpc_messages.append(getattr(ev.item, "text_content", "") or "")
            if getattr(ev.item, "type", "") == "message" and getattr(ev.item, "role", "") == "assistant"
            else None
        )
        await session.start(agent)

        for turn in sc["turns"]:
            before = len(rpc_messages)
            if "rpc" in turn:
                if str((turn["rpc"] or {}).get("action", "")).lower() == "text":
                    agent._last_typed_at = None
                await agent.handle_control_rpc(turn["rpc"])
                if fake_revgeo and revgeo._TASKS:
                    await asyncio.gather(*list(revgeo._TASKS), return_exceptions=True)
                await asyncio.sleep(0.25)
                if "apply_extraction" in turn:
                    ex = turn["apply_extraction"]
                    rt = router.route(ex.get("intent_id") or state.route.intent_id, ex.get("landmark_spoken") or state.landmark_spoken, ex.get("district_hint")) if ("intent_id" in ex or "landmark_spoken" in ex) else None
                    state.apply_extraction(issue=ex.get("issue"), issue_delta=ex.get("issue_delta"), landmark_spoken=ex.get("landmark_spoken"), duration=ex.get("duration"), route=rt, extra=ex.get("extra"))
                    if turn.get("follow_up_readback", False):
                        run2 = await agent.submit_text_turn("சரி படிச்சு காட்டுங்க", use_run=True)
                        last_result = await run2 if run2 is not None else None
                        turn_msgs = [(e.item.text_content or "") for e in (last_result.events if last_result else []) if e.type == "message" and e.item.role == "assistant"]
                    else:
                        turn_msgs = rpc_messages[before:]
                        last_result = None
                else:
                    turn_msgs = rpc_messages[before:]
                    last_result = None
            else:
                if "apply_extraction" in turn:
                    ex = turn["apply_extraction"]
                    run1 = await agent.submit_text_turn(turn["input"], use_run=True)
                    res1 = await run1 if run1 is not None else None
                    rt = router.route(ex.get("intent_id") or state.route.intent_id, ex.get("landmark_spoken") or state.landmark_spoken, ex.get("district_hint")) if ("intent_id" in ex or "landmark_spoken" in ex) else None
                    state.apply_extraction(
                        issue=ex.get("issue"),
                        issue_delta=ex.get("issue_delta"),
                        landmark_spoken=ex.get("landmark_spoken"),
                        duration=ex.get("duration"),
                        route=rt,
                        extra=ex.get("extra"),
                    )
                    if turn.get("follow_up_readback", True):
                        run2 = await agent.submit_text_turn("சரி படிச்சு காட்டுங்க", use_run=True)
                        last_result = await run2 if run2 is not None else None
                    else:
                        last_result = res1
                    ev_list = (list(res1.events) if res1 else []) + (list(last_result.events) if (last_result and last_result is not res1) else [])
                    turn_msgs = [(e.item.text_content or "") for e in ev_list if e.type == "message" and e.item.role == "assistant"]
                else:
                    run_h = await agent.submit_text_turn(turn["input"], use_run=True)
                    if run_h is not None:
                        last_result = await run_h
                        await asyncio.sleep(0.15)
                        turn_msgs = [
                            (e.item.text_content or "")
                            for e in last_result.events
                            if e.type == "message" and e.item.role == "assistant"
                        ]
                    else:
                        last_result = None
                        await asyncio.sleep(0.25)
                        turn_msgs = rpc_messages[before:]
            all_turn_msgs.extend(m.strip() for m in turn_msgs if m.strip())

            mid = turn.get("check_mid")
            if mid:
                if "persisted" in mid and (store.count_drafts(state.call_id) > 0) != mid["persisted"]:
                    code_errs.append(f"mid persisted={store.count_drafts(state.call_id) > 0} != {mid['persisted']}")
                if "verifier_enqueued_count" in mid and len(verifier.enqueued) != mid["verifier_enqueued_count"]:
                    code_errs.append(f"mid verifier_enqueued={len(verifier.enqueued)} != {mid['verifier_enqueued_count']}")
                if "stage" in mid and state.stage != mid["stage"]:
                    code_errs.append(f"mid stage={state.stage} != {mid['stage']}")
                if "intent" in mid and last_result is not None:
                    try:
                        await last_result.expect.contains_message(role="assistant").judge(judge_llm, intent=mid["intent"])
                    except Exception as exc:
                        intent_errs.append(f"mid intent failed: {exc}")

        checks = sc.get("checks") or {}
        if "persisted" in checks and (store.count_drafts(state.call_id) > 0) != checks["persisted"]:
            code_errs.append(f"persisted={store.count_drafts(state.call_id) > 0} != {checks['persisted']}")
        if "stage" in checks and state.stage != checks["stage"]:
            code_errs.append(f"stage={state.stage} != {checks['stage']}")
        if "confirmations" in checks and state.confirmations != checks["confirmations"]:
            code_errs.append(f"confirmations={state.confirmations} != {checks['confirmations']}")
        if "rev_min" in checks and state.rev < checks["rev_min"]:
            code_errs.append(f"rev={state.rev} < {checks['rev_min']}")
        if "verifier_enqueued_count" in checks and len(verifier.enqueued) != checks["verifier_enqueued_count"]:
            code_errs.append(f"verifier_enqueued={len(verifier.enqueued)} != {checks['verifier_enqueued_count']}")
        if "disconnected" in checks and bool(disconnected) != checks["disconnected"]:
            code_errs.append(f"disconnected={bool(disconnected)} != {checks['disconnected']}")
        if "hazard_code" in checks and state.hazard_type != checks["hazard_code"]:
            code_errs.append(f"hazard_type={state.hazard_type} != {checks['hazard_code']}")
        if "close_paths" in checks:
            rows = [json.loads(l) for l in metrics_path.read_text(encoding="utf-8").splitlines() if l.strip()] if metrics_path.is_file() else []
            cpaths = [r.get("path") for r in rows if r.get("type") == "event" and r.get("name") == "close"]
            if not any(p in checks["close_paths"] for p in cpaths):
                code_errs.append(f"close_paths={cpaths} not in {checks['close_paths']}")
        if "assistant_messages_count" in checks:
            if len(turn_msgs) != checks["assistant_messages_count"]:
                code_errs.append(f"assistant_messages_count={len(turn_msgs)} != {checks['assistant_messages_count']} ({turn_msgs})")
        if "exact_fixed_key" in checks:
            expected_txt = (locale.get("fixed_lines") or {}).get(checks["exact_fixed_key"])
            if not expected_txt or not turn_msgs or turn_msgs[0].strip() != expected_txt.strip():
                code_errs.append(f"expected fixed[{checks['exact_fixed_key']}]={expected_txt!r}, got {turn_msgs!r}")
        if "first_message_contains" in checks:
            if not turn_msgs or checks["first_message_contains"] not in turn_msgs[0]:
                code_errs.append(f"first msg missing {checks['first_message_contains']!r}: {turn_msgs!r}")
        if "function_call" in checks and last_result is not None:
            fn_calls = [e.item.name for e in last_result.events if e.type == "function_call"]
            if checks["function_call"] not in fn_calls:
                code_errs.append(f"expected function_call {checks['function_call']}, got {fn_calls}")
            if checks.get("no_plain_text_summary_before_tool"):
                pre_msgs = []
                for e in last_result.events:
                    if e.type == "function_call":
                        break
                    if e.type == "message" and e.item.role == "assistant":
                        pre_msgs.append(e.item.text_content or "")
                if any(len(m.strip()) > 35 for m in pre_msgs):
                    code_errs.append(f"plain-text summary before tool: {pre_msgs}")
            if checks.get("no_text_before_tool"):
                pre_msgs = []
                for e in last_result.events:
                    if e.type == "function_call":
                        break
                    if e.type == "message" and e.item.role == "assistant":
                        if txt := (e.item.text_content or "").strip():
                            pre_msgs.append(txt)
                if pre_msgs:
                    code_errs.append(f"assistant text before tool: {pre_msgs}")
        if "not_exact_repeat_of" in checks:
            if any(m.strip() == checks["not_exact_repeat_of"].strip() for m in turn_msgs):
                code_errs.append(f"exact repeat detected: {turn_msgs}")
        if "portal_id_not" in checks and state.route.portal_id == checks["portal_id_not"]:
            code_errs.append(f"route.portal_id must not be {checks['portal_id_not']}")
        if "route_resolved" in checks and state.route.resolved != checks["route_resolved"]:
            code_errs.append(f"route.resolved={state.route.resolved} != {checks['route_resolved']}")
        if "local_body" in checks:
            got_lgd = state.route.place.lgd_code if state.route.place else None
            if got_lgd != checks["local_body"]:
                code_errs.append(f"route.place.lgd_code={got_lgd} != {checks['local_body']}")
        if "ward_verified" in checks:
            got_wv = bool(state.route.place and state.route.place.ward_verified)
            if got_wv != checks["ward_verified"]:
                code_errs.append(f"ward_verified={got_wv} != {checks['ward_verified']}")
        if "any_message_contains_any" in checks:
            joined = " ".join(all_turn_msgs).lower()
            if not any(tok.lower() in joined for tok in checks["any_message_contains_any"]):
                code_errs.append(f"no assistant reply contained any of {checks['any_message_contains_any']}: {all_turn_msgs}")
        if checks.get("no_duplicate_assistant_turns"):
            if len(all_turn_msgs) != len(set(all_turn_msgs)):
                code_errs.append(f"duplicate assistant turns (F5): {all_turn_msgs}")
        if "no_message_contains" in checks:
            if any(checks["no_message_contains"] in m for m in turn_msgs):
                code_errs.append(f"unexpected substring {checks['no_message_contains']!r} in {turn_msgs}")
        if "readback_contains" in checks:
            rb_joined = " ".join(all_turn_msgs + rpc_messages)
            for tok in checks["readback_contains"]:
                if tok not in rb_joined:
                    code_errs.append(f"readback missing {tok!r} in {all_turn_msgs}")
        if "card_copy_keys" in checks or "card_details_max_len" in checks:
            cp = (state.to_card_payload(locale) or {}).get("copy")
            if not cp:
                code_errs.append("expected copy card when sealed, got None")
            else:
                got_keys = {f["key"] for f in cp.get("fields") or []}
                for req_k in checks.get("card_copy_keys") or []:
                    if req_k not in got_keys:
                        code_errs.append(f"copy card missing field {req_k!r}; got {sorted(got_keys)}")
                if "card_details_max_len" in checks and len(cp.get("details") or "") > int(checks["card_details_max_len"]):
                    code_errs.append(f"copy card details len {len(cp['details'])} > {checks['card_details_max_len']}")
        if "intent" in checks and last_result is not None:
            msg_events = [e for e in last_result.events if e.type == "message" and e.item.role == "assistant"]
            if not msg_events:
                intent_errs.append("no assistant message to judge")
            else:
                try:
                    await last_result.expect.contains_message(role="assistant").judge(judge_llm, intent=checks["intent"])
                except Exception as exc:
                    intent_errs.append(f"intent judge failed: {exc}")

    await llm_client.aclose()
    await judge_llm.aclose()
    detail = "; ".join(code_errs + intent_errs) or "ok"
    return (not code_errs), (not intent_errs), detail


@pytest.mark.asyncio
@pytest.mark.parametrize("sc", SCENARIOS, ids=[s["id"] for s in SCENARIOS])
async def test_behaviour_scenario(sc: dict[str, Any], tmp_path: Path) -> None:
    code_passes = 0
    intent_passes = 0
    details: list[str] = []
    for i in range(TRIALS):
        with _fake_revgeo_ctx(sc.get("fake_revgeo")):
            c_ok, i_ok, det = await _run_scenario_once(sc, tmp_path / f"t{i}")
        if c_ok:
            code_passes += 1
        if i_ok:
            intent_passes += 1
        details.append(f"trial{i+1}: code={c_ok} intent={i_ok} ({det})")

    has_intent = "intent" in (sc.get("checks") or {}) or any("intent" in (t.get("check_mid") or {}) for t in sc["turns"])
    req_intent = max(1, (TRIALS * 2 + 2) // 3) if TRIALS >= 3 else TRIALS  # >= 2 of 3
    print(f"\n[{sc['id']}] code={code_passes}/{TRIALS} intent={intent_passes}/{TRIALS} | " + " | ".join(details))
    assert code_passes == TRIALS, f"{sc['id']} code guard failed ({code_passes}/{TRIALS}): {details}"
    if has_intent:
        assert intent_passes >= req_intent, f"{sc['id']} intent judge failed ({intent_passes}/{TRIALS}): {details}"
