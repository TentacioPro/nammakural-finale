"""Smoke tests for the P4-10 citizen call page port from nammakural-v2-ui (45 §7.5)."""
from __future__ import annotations

import re
from pathlib import Path

from fastapi.testclient import TestClient

import api

REPO_ROOT = Path(__file__).resolve().parent.parent
WEB_DIR = REPO_ROOT / "web"
ASSETS_DIR = WEB_DIR / "assets"

ALLOWED_EXTERNAL_PREFIXES = (
    "https://tile.openstreetmap.org/",
    "https://www.openstreetmap.org/copyright",
    "https://openstreetmap.org/copyright",
    "https://maps.googleapis.com/",
    "https://wa.me/",
    "http://www.w3.org/2000/svg",
    "https://www.w3.org/2000/svg",
)


def _web_source_files() -> list[Path]:
    files: list[Path] = []
    if (WEB_DIR / "call.html").is_file():
        files.append(WEB_DIR / "call.html")
    for p in sorted(ASSETS_DIR.glob("*")):
        if p.is_file() and p.suffix in (".js", ".css"):
            files.append(p)
    return files


def test_call_page_and_referenced_assets_return_200() -> None:
    client = TestClient(api.app)
    r = client.get("/call")
    assert r.status_code == 200

    asset_re = re.compile(r"/assets/[A-Za-z0-9_./-]+")
    refs: set[str] = set()
    for path in _web_source_files():
        refs.update(asset_re.findall(path.read_text(encoding="utf-8")))
    refs.discard("/assets/demo.js")  # intentionally absent outside dev demo
    assert refs, "expected /assets/... references in call.html / assets"
    for ref in sorted(refs):
        resp = client.get(ref)
        assert resp.status_code == 200, f"GET {ref} returned {resp.status_code}"


def test_api_ev_stub_returns_204() -> None:
    client = TestClient(api.app)
    resp = client.post("/api/ev", json={"ev": "page_open", "lang": "ta"})
    assert resp.status_code == 204
    assert resp.content == b""


def test_no_unexpected_external_urls() -> None:
    url_re = re.compile(r"https?://[^\s'\"`<>)]+")
    offenders: list[tuple[str, str]] = []
    for path in _web_source_files():
        for url in url_re.findall(path.read_text(encoding="utf-8")):
            if not any(url.startswith(pref) for pref in ALLOWED_EXTERNAL_PREFIXES):
                offenders.append((str(path.relative_to(REPO_ROOT)), url))
    assert offenders == [], f"Unexpected external URLs: {offenders}"


def test_vendored_licenses_and_clean_assets() -> None:
    assert (ASSETS_DIR / "vendor" / "leaflet" / "LICENSE").is_file()
    assert (ASSETS_DIR / "fonts" / "OFL-barlow.txt").is_file()
    assert (ASSETS_DIR / "vendor" / "livekit-client-2.15.8.umd.js").is_file()
    assert not (ASSETS_DIR / "demo.js").exists()
    assert not (ASSETS_DIR / "app.css").exists()


def test_p5_f6_re_ported_citizen_js_has_pass5_ui_and_mute_rejoin() -> None:
    js = (ASSETS_DIR / "citizen.js").read_text(encoding="utf-8")
    css = (ASSETS_DIR / "citizen.css").read_text(encoding="utf-8")
    assert "dock-pin" in js  # G1 permanent Place button
    assert "nk.drafts" in js  # G3 My drafts localStorage
    assert "மீண்டும் இணைக்கிறோம்" in js  # E6 reconnecting
    assert "beforeunload" in js  # G5 leave warning
    assert 'action: "mute"' in js  # C7 mute RPC to agent
    assert 'action: "rejoin"' in js  # E6 rejoin RPC to agent
    assert "/v1/public/calls/" in js  # E6 cached sealed-card fallback
    assert "strip" in css and "dock" in css  # G2 sticky draft strip
    assert "loc_tiles_g" in js and "gm_authFailure" in js  # 56b Google map + Leaflet fallback
    assert "maps.googleapis.com/maps/api/js" in js  # 56b Google Maps JS loader
    assert ".mapwrap.g .fab" in css  # 56b Google logo clearance


def test_p6_step8_merged_v2_ui_4363701_keeps_rejoin_x2_and_mute_rpc() -> None:
    """Step 8: v2-ui@4363701 merged into v2 keeps P6-1/2/7/12 AND v2's rejoin x2 (after ensureMic) + mute RPC."""
    js = (ASSETS_DIR / "citizen.js").read_text(encoding="utf-8")
    css = (ASSETS_DIR / "citizen.css").read_text(encoding="utf-8")
    ev_js = (ASSETS_DIR / "nk-ev.js").read_text(encoding="utf-8")

    # P6-1: disconnectOnPageLeave:false, ensureMic, pagehide
    assert "disconnectOnPageLeave: false" in js
    assert "async function ensureMic(" in js
    assert "pagehide" in js

    # Merge checks: rejoin RPC x2 (after ensureMic on both reconnect paths) + mute RPC + sealed card fallback
    rejoin_n = js.count('action: "rejoin"')
    assert rejoin_n == 2, f"Expected action rejoin x2, got {rejoin_n}"
    assert re.search(r"await\s+ensureMic\(false\);[^\n]*action:\s*\"rejoin\"", js), "E.Reconnected must call rejoin after ensureMic(false)"
    assert re.search(r"await\s+ensureMic\(true\);[^\n]*action:\s*\"rejoin\"", js), "retry() must call rejoin after ensureMic(true)"
    assert 'action: "mute"' in js
    assert "/v1/public/calls/" in js

    # P6-2 client events in nk-ev.js + citizen.js
    for ev_name in ("mute", "unmute", "leave_prompt", "mic_track_ended", "mic_restarted", "portal_tapped", "call_tapped"):
        assert f'"{ev_name}"' in ev_js and f'"{ev_name}"' in js

    # P6-7 GCC no-pin guidance + P6-12 collapsed danger bar
    assert "gcc-pin-tip" in js and "gcc_pin_hint" in js
    assert "safe_ack" in js and "hazard bar" in js and ".hazard.bar" in css

def test_r1_ux5_pick_row_shows_place_with_separate_choose_hint() -> None:
    """Mirrors v2-ui@9802299: the pick value shows alone, with a small localized Choose hint under it."""
    js = (ASSETS_DIR / "citizen.js").read_text(encoding="utf-8")
    css = (ASSETS_DIR / "citizen.css").read_text(encoding="utf-8")

    assert '`${t("choose")}: ${value}`' not in js
    assert 'pick ? h("dd", { class: "hint pick-hint" }, t("choose")) : null' in js
    assert ".rows dd.pick-hint{font-weight:400;font-size:var(--t-sm)}" in css


def test_r2_p75_mic_help_merged_from_v2_ui_7a61045_keeps_rejoin_and_mute() -> None:
    """r2 P7-5: v2-ui@7a61045 mic primer/help + nk-ev browser() merged; v2's rejoin x2 and mute RPC kept."""
    js = (ASSETS_DIR / "citizen.js").read_text(encoding="utf-8")
    ev_js = (ASSETS_DIR / "nk-ev.js").read_text(encoding="utf-8")
    for key in ("mic_primer", "mic_android", "mic_samsung", "mic_ios", "mic_os", "inapp", "copy_link"):
        assert f"{key}: [" in js
    assert "perm_state: MIC.pre || MIC.st, fast_fail: MIC.fast" in js
    assert 'navigator.permissions.query({ name: "microphone" })' in js
    assert "send, browser," in ev_js and '"inapp"' in ev_js and "fast_fail: x.fast_fail === true" in ev_js
    assert js.count('action: "rejoin"') == 2 and 'action: "mute"' in js
