"""Pass 6 fail-first tests for P6-2 (/api/ev page_event), P6-4, and P6-8 telemetry."""
from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import api


def test_p6_2_api_ev_stores_whitelisted_page_events_and_enforces_privacy(
    tmp_path: Path, monkeypatch
) -> None:
    log_path = tmp_path / "metrics.jsonl"
    monkeypatch.setattr(api, "METRICS_PATH", log_path)
    api.reset_ev_state()
    api._register_room("nk-2269da6b30")
    client = TestClient(api.app)

    headers = {
        "User-Agent": "Mozilla/5.0 TestAgent/9.9",
        "X-Forwarded-For": "198.51.100.7",
        "X-Real-IP": "198.51.100.8",
    }

    # 1. Valid event with call_id joins the call via session_id; unknown keys are dropped
    r1 = client.post(
        "/api/ev",
        json={
            "ev": "copy_tapped",
            "ts": 1797015880.1,
            "ui_version": "ui-2026-12-06",
            "net": "4g",
            "mem": "le4",
            "vw": "le360",
            "call_id": "nk-2269da6b30",
            "text": "should be dropped",
            "ip": "198.51.100.7",
            "user_agent": "Mozilla/5.0",
            "lat": 13.08,
        },
        headers=headers,
    )
    assert r1.status_code == 204 and r1.content == b""

    # 2. Pre-consent event without call_id -> session_id is None
    r2 = client.post(
        "/api/ev",
        json={"ev": "page_loaded", "ts": 1797015809.5, "net": "4g", "vw": "le360"},
        headers=headers,
    )
    assert r2.status_code == 204 and r2.content == b""

    # 3. All new P6-2 client events accepted
    for ev_name in (
        "mute", "unmute", "leave_prompt", "mic_track_ended",
        "mic_restarted", "portal_tapped", "call_tapped",
    ):
        rn = client.post("/api/ev", json={"ev": ev_name, "call_id": "nk-2269da6b30"}, headers=headers)
        assert rn.status_code == 204 and rn.content == b""

    # 4. Unknown ev is dropped (204, nothing stored)
    r_bad_ev = client.post("/api/ev", json={"ev": "not_a_real_event", "call_id": "nk-2269da6b30"}, headers=headers)
    assert r_bad_ev.status_code == 204

    # 5. Payload > 2 KB is dropped (204, nothing stored)
    r_big = client.post(
        "/api/ev",
        content=json.dumps({"ev": "error", "code": "x" * 2100, "call_id": "nk-2269da6b30"}).encode("utf-8"),
        headers={**headers, "Content-Type": "application/json"},
    )
    assert r_big.status_code == 204

    # 6. Malformed JSON is ignored (204, nothing stored)
    r_bad_json = client.post("/api/ev", content=b"{not json", headers={**headers, "Content-Type": "application/json"})
    assert r_bad_json.status_code == 204

    assert log_path.is_file(), "metrics.jsonl was not written by /api/ev"
    raw_text = log_path.read_text(encoding="utf-8")
    rows = [json.loads(line) for line in raw_text.splitlines() if line.strip()]
    assert len(rows) == 9  # 1 copy_tapped + 1 page_loaded + 7 new P6-2 events

    first = rows[0]
    assert first["type"] == "page_event"
    assert first["session_id"] == "nk-2269da6b30"
    assert first["ev"] == "copy_tapped"
    assert first["net"] == "4g" and first["mem"] == "le4" and first["vw"] == "le360"
    assert first["ui_version"] == "ui-2026-12-06"
    assert first["schema_version"] == 2
    for forbidden_key in ("text", "ip", "user_agent", "lat", "call_id"):
        assert forbidden_key not in first

    assert rows[1]["type"] == "page_event"
    assert rows[1]["session_id"] is None
    assert rows[1]["ev"] == "page_loaded"

    stored_evs = [r["ev"] for r in rows]
    assert "not_a_real_event" not in stored_evs
    assert "error" not in stored_evs

    # Privacy grep: no IP, no client host, no User-Agent anywhere in metrics.jsonl
    for needle in ("198.51.100.7", "198.51.100.8", "testclient", "127.0.0.1", "Mozilla", "TestAgent", "should be dropped"):
        assert needle not in raw_text


def test_p6_4_greeting_text_and_tap_triggered_e2e_from_confirm_tap(tmp_path: Path) -> None:
    """P6-4 / F50: fixed_greeting logs its text; tap replies log trigger='tap' and e2e from confirm_tap."""
    import time
    from types import SimpleNamespace

    from core.metrics import MetricsLogger, validate_metrics_rows
    from core.state import DraftState, load_locale, select_consent_line
    from primitives.privacy_firewall import PrivacyFirewall
    from scripts.audit_calls import audit_sessions

    loc = load_locale()
    greeting_text = select_consent_line(loc, recording_enabled=True)
    log_path = tmp_path / "metrics.jsonl"
    st = DraftState(call_id="nk-p64-tap", consent=False, stage="consent", draft_id="DRAFT-P64A1", rev=1)
    ml = MetricsLogger(log_path, PrivacyFirewall(), st)

    # 1. Pre-consent fixed_greeting carries its locale text; pre-consent user speech still omits text
    ml.expect_fixed_reply("fixed_greeting", cached_audio=True)
    ml.on_conversation_item_added(
        SimpleNamespace(
            item=SimpleNamespace(
                id="m-greet", type="message", role="assistant", text_content=greeting_text,
                interrupted=False, metrics={"playback_latency": 0.08},
            )
        )
    )

    # Grant consent and simulate C1 timing shape: last speech 10s ago, read-back playing, tap 1 -> ack, tap 2 -> goodbye
    st.consent = True
    st.stage = "confirming"
    ml.event("consent_decision", result="yes", matched="yes_phrase", n_tokens=1)
    now = time.time()
    ml.on_conversation_item_added(
        SimpleNamespace(
            item=SimpleNamespace(
                id="u-last", type="message", role="user", text_content="சரி",
                metrics={
                    "stopped_speaking_at": now - 10.0,
                    "transcription_delay": 0.5, "end_of_turn_delay": 0.5, "on_user_turn_completed_delay": 0.0,
                },
            )
        )
    )

    # Read-back starts BEFORE tap 1 (bound via handle so tap 1 does not hijack read-back)
    h_rb = SimpleNamespace(id="h-rb", chat_items=[SimpleNamespace(id="a-rb")])
    ml.expect_fixed_reply("fixed", cached_audio=False, handle=h_rb)

    # Tap 1 arrives 8s after last speech; ack starts speaking 0.35s after tap 1
    ml.event("confirm_tap", confirmations=1)
    tap1_t = time.time()
    h_ack = SimpleNamespace(id="h-ack", chat_items=[SimpleNamespace(id="a-ack")])
    ml.expect_fixed_reply("fixed", cached_audio=True, handle=h_ack)

    # Read-back item finishes first (must stay speech-triggered, not tap)
    ml.on_conversation_item_added(
        SimpleNamespace(
            item=SimpleNamespace(
                id="a-rb", type="message", role="assistant", text_content="சரிபார்க்கிறேன் — சோதனை.",
                interrupted=False,
                metrics={"started_speaking_at": now - 9.0, "tts_node_ttfb": 0.08, "playback_latency": 0.01},
            )
        )
    )
    # Tap 1 ack finishes next (e2e must be from confirm_tap ~0.35s, NOT 10.35s from last speech)
    ml.on_conversation_item_added(
        SimpleNamespace(
            item=SimpleNamespace(
                id="a-ack", type="message", role="assistant", text_content=loc["fixed_lines"]["confirm_tap_ack"],
                interrupted=False,
                metrics={"started_speaking_at": tap1_t + 0.35, "playback_latency": 0.02},
            )
        )
    )

    # Tap 2 arrives -> seals -> goodbye_sealed starts 0.05s after tap 2
    ml.event("confirm_tap", confirmations=2)
    tap2_t = time.time()
    st.stage = "sealed"
    ml.event("close", path="sealed")
    h_bye = SimpleNamespace(id="h-bye", chat_items=[SimpleNamespace(id="a-bye")])
    ml.expect_fixed_reply("fixed", cached_audio=True, handle=h_bye)
    ml.on_conversation_item_added(
        SimpleNamespace(
            item=SimpleNamespace(
                id="a-bye", type="message", role="assistant", text_content=loc["fixed_lines"]["goodbye_sealed"],
                interrupted=False,
                metrics={"started_speaking_at": tap2_t + 0.05, "playback_latency": 0.01},
            )
        )
    )
    ml.write_call_summary(outcome="sealed")

    rows = [json.loads(line) for line in log_path.read_text(encoding="utf-8").splitlines() if line.strip()]
    assert validate_metrics_rows(rows) == []

    assts = [r for r in rows if r["type"] == "assistant_message"]
    greet, rb, ack, bye = assts
    assert greet["reply_kind"] == "fixed_greeting"
    assert greet.get("text") == greeting_text

    assert rb.get("trigger") != "tap"
    assert ack.get("trigger") == "tap"
    assert ack["e2e_latency"] is not None and ack["e2e_latency"] < 2.0

    assert bye.get("trigger") == "tap"
    assert bye["e2e_latency"] is not None and bye["e2e_latency"] < 2.0

    # audit_calls must not flag fixed_greeting text as a pre_consent_text privacy violation
    audit = audit_sessions(rows)
    pre_errs = [e for e in audit["invariant_failures"].get("nk-p64-tap", []) if "pre_consent_text" in e]
    assert pre_errs == [], f"Unexpected pre_consent_text invariant on greeting: {pre_errs}"


@pytest.mark.asyncio
async def test_p6_8_asked_slot_on_assistant_rows_and_issue_en_on_verifier_result(tmp_path: Path) -> None:
    """P6-8 / F52b: assistant rows log asked_slot when asking for a detail; verifier_result logs issue_en."""
    from types import SimpleNamespace

    from core.metrics import MetricsLogger, validate_metrics_rows
    from core.state import DraftState
    from core.verifier import SidecarVerifier
    from primitives.dedup_store import DedupStore
    from primitives.draft_store import SQLiteDraftStore
    from primitives.privacy_firewall import PrivacyFirewall
    from primitives.routing import CivicRouter

    log_path = tmp_path / "metrics.jsonl"
    router = CivicRouter()
    st = DraftState(call_id="nk-p68-1", consent=True, stage="collecting", draft_id="DRAFT-P68A1", rev=0)
    ml = MetricsLogger(log_path, PrivacyFirewall(), st)

    async def _noop(_c):
        pass

    v = SidecarVerifier(
        state=st, router=router, store=SQLiteDraftStore(":memory:"),
        dedup=DedupStore(":memory:"), publish_card=_noop, api_key="fake", metrics=ml,
    )

    async def _fake_ex(_t: str):
        return {"issue": "தெருவுல தெரியல", "landmark_spoken": "அடையார் Bus Stand", "duration": "2 நாளா", "intent_id": "streetlight_out"}

    v._extract = _fake_ex  # type: ignore[method-assign]
    await v.process_one("அடையார் Bus Stand கிட்ட 2 நாளா தெருவுல தெரியல")
    await v._client.aclose()

    # Simulate LLM asking for the nearby street, then a non-question acknowledgement
    ml.on_conversation_item_added(
        SimpleNamespace(
            item=SimpleNamespace(
                id="u1", type="message", role="user", text_content="சோதனை",
                metrics={"stopped_speaking_at": 100.0, "transcription_delay": 0.2, "end_of_turn_delay": 0.2, "on_user_turn_completed_delay": 0.0},
            )
        )
    )
    ml.on_conversation_item_added(
        SimpleNamespace(
            item=SimpleNamespace(
                id="a-street", type="message", role="assistant",
                text_content="பக்கத்து தெரு பெயர் சொல்ல முடியுமா?",
                interrupted=False,
                metrics={"e2e_latency": 0.9, "llm_node_ttft": 0.2, "llm_node_ttfs": 0.25, "tts_node_ttfb": 0.1, "playback_latency": 0.01},
            )
        )
    )
    ml.on_conversation_item_added(
        SimpleNamespace(
            item=SimpleNamespace(
                id="a-dur", type="message", role="assistant",
                text_content="இது எத்தனை நாளா இருக்கு?",
                interrupted=False,
                metrics={"e2e_latency": 0.8, "llm_node_ttft": 0.2, "llm_node_ttfs": 0.25, "tts_node_ttfb": 0.1, "playback_latency": 0.01},
            )
        )
    )

    rows = [json.loads(line) for line in log_path.read_text(encoding="utf-8").splitlines() if line.strip()]
    assert validate_metrics_rows(rows) == []

    vr = [r for r in rows if r.get("type") == "event" and r.get("name") == "verifier_result"]
    assert len(vr) == 1
    assert vr[0]["subtype"] == 146
    assert vr[0].get("issue_en") == "Non burning of Street lights"

    assts = [r for r in rows if r.get("type") == "assistant_message"]
    assert len(assts) == 2
    assert assts[0].get("asked_slot") == "street"
    assert assts[1].get("asked_slot") == "duration"


def test_r6_1_api_ev_hardening_call_id_enums_server_ts_and_rate_limits(
    tmp_path: Path, monkeypatch
) -> None:
    """R6-1: strict call_id regex + known room, enum/regex per key, server-side ts, <=60/session & <=600/min."""
    import time

    log_path = tmp_path / "metrics.jsonl"
    monkeypatch.setattr(api, "METRICS_PATH", log_path)
    monkeypatch.setattr(api, "DB_PATH", str(tmp_path / "empty.db"))
    if hasattr(api, "reset_ev_state"):
        api.reset_ev_state()
    client = TestClient(api.app)

    # Mint a real room via /v1/public/calls so it is in api's room registry
    created = client.post("/v1/public/calls").json()
    real_room = created["room_name"]
    assert real_room.startswith("nk-") and len(real_room) == 13

    before = time.time()
    # 1. Valid event for real room + bogus client ts + valid enum/regex values
    r_ok = client.post(
        "/api/ev",
        json={
            "ev": "sealed",
            "ts": 12345.0,
            "ui_version": "ui-2026-12-06",
            "net": "4g",
            "mem": "le4",
            "vw": "le360",
            "source": "voice",
            "code": "mic_timeout",
            "name": "NotAllowedError",
            "ward": "103",
            "district": "Chennai",
            "call_id": real_room,
        },
    )
    after = time.time()
    assert r_ok.status_code == 204 and r_ok.content == b""

    # 2. Spoofed call_id matching regex but NOT in room registry -> session_id=None
    r_unknown = client.post("/api/ev", json={"ev": "connected", "call_id": "nk-deadbeef00"})
    assert r_unknown.status_code == 204

    # 3. Malformed call_id -> session_id=None
    r_bad_cid = client.post("/api/ev", json={"ev": "connected", "call_id": "arbitrary-call-9840012345"})
    assert r_bad_cid.status_code == 204

    # 4. Bad enum / regex values (including phone number & free text) are dropped, valid ev still written
    r_bad_fields = client.post(
        "/api/ev",
        json={
            "ev": "error",
            "ts": 9999999999.0,
            "ui_version": "bad version with spaces!",
            "net": "5g-free-text",
            "mem": "9840012345",
            "vw": "phone 9840012345",
            "source": "injected",
            "code": "BadCode!123",
            "name": "bad name 9840012345",
            "ward": "Ward 103 extra",
            "district": "Chennai 9840012345",
            "call_id": real_room,
        },
    )
    assert r_bad_fields.status_code == 204

    rows = [json.loads(line) for line in log_path.read_text(encoding="utf-8").splitlines() if line.strip()]
    assert len(rows) == 4
    # Row 0: real room, server-side ts, all valid fields kept
    assert rows[0]["session_id"] == real_room
    assert before - 1.0 <= rows[0]["ts"] <= after + 1.0
    assert rows[0]["net"] == "4g" and rows[0]["mem"] == "le4" and rows[0]["vw"] == "le360"
    assert rows[0]["source"] == "voice" and rows[0]["code"] == "mic_timeout"
    assert rows[0]["name"] == "NotAllowedError" and rows[0]["ward"] == "103" and rows[0]["district"] == "Chennai"
    # Row 1 & 2: unknown/malformed call_id -> session_id is None
    assert rows[1]["session_id"] is None
    assert rows[2]["session_id"] is None
    # Row 3: all bad field values dropped; server-side ts used; no free text leaked
    assert rows[3]["session_id"] == real_room
    assert before - 1.0 <= rows[3]["ts"] <= time.time() + 1.0
    for k in ("ui_version", "net", "mem", "vw", "source", "code", "name", "ward", "district"):
        assert k not in rows[3], f"Invalid field {k!r} should have been dropped: {rows[3]}"
    assert "9840012345" not in log_path.read_text(encoding="utf-8")

    # 5. Per-session cap: <= 60 events per session_id (real_room already has 2 stored -> 58 more allowed, 61st+ dropped)
    for _ in range(65):
        resp = client.post("/api/ev", json={"ev": "mute", "call_id": real_room})
        assert resp.status_code == 204 and resp.content == b""
    rows_after_sess = [json.loads(line) for line in log_path.read_text(encoding="utf-8").splitlines() if line.strip()]
    sess_rows = [r for r in rows_after_sess if r["session_id"] == real_room]
    assert len(sess_rows) == 60, f"Expected <=60 events for session, got {len(sess_rows)}"

    # 6. Global cap: <= 600 events per minute overall (already 62 stored -> 538 more allowed, rest dropped, still 204)
    for _ in range(560):
        resp = client.post("/api/ev", json={"ev": "page_loaded"})
        assert resp.status_code == 204 and resp.content == b""
    rows_after_global = [json.loads(line) for line in log_path.read_text(encoding="utf-8").splitlines() if line.strip()]
    assert len(rows_after_global) == 600, f"Expected <=600 events/min overall, got {len(rows_after_global)}"





def test_r2_p75_mic_denied_keeps_browser_perm_state_and_bool_fast_fail(tmp_path: Path, monkeypatch) -> None:
    """r2 P7-5: mic_denied carries browser/perm_state enums and fast_fail as a JSON bool; bad values dropped."""
    log_path = tmp_path / "metrics.jsonl"
    monkeypatch.setattr(api, "METRICS_PATH", log_path)
    monkeypatch.setattr(api, "DB_PATH", str(tmp_path / "empty.db"))
    if hasattr(api, "reset_ev_state"):
        api.reset_ev_state()
    client = TestClient(api.app)
    ok = {"ev": "mic_denied", "name": "NotAllowedError", "browser": "samsung", "perm_state": "denied", "fast_fail": True}
    assert client.post("/api/ev", json=ok).status_code == 204
    bad = {"ev": "mic_denied", "browser": "netscape", "perm_state": "maybe", "fast_fail": "yes"}
    assert client.post("/api/ev", json=bad).status_code == 204
    other = {"ev": "connected", "fast_fail": True}
    assert client.post("/api/ev", json=other).status_code == 204
    rows = [json.loads(x) for x in log_path.read_text(encoding="utf-8").splitlines() if x.strip()]
    assert rows[0]["browser"] == "samsung" and rows[0]["perm_state"] == "denied" and rows[0]["fast_fail"] is True
    assert "browser" not in rows[1] and "perm_state" not in rows[1] and "fast_fail" not in rows[1]
    assert "fast_fail" not in rows[2]
