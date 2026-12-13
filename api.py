"""Minimal token API (~55 LOC): POST /v1/public/calls, static /call UI, and localhost read-only draft inspection."""

from __future__ import annotations

import functools
import ipaddress
import json
import os
import re
import time
import uuid
from collections import deque
from pathlib import Path
from typing import Any

import yaml
from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles
from livekit import api as lk_api
from pydantic import BaseModel

from core.metrics import MetricsLogger
from core.state import DraftState, load_locale
from primitives.draft_store import SQLiteDraftStore
from primitives.privacy_firewall import PrivacyConfig, PrivacyFirewall

load_dotenv()

BASE_DIR = Path(__file__).resolve().parent
WEB_DIR = BASE_DIR / "web"
RUNTIME_PATH = BASE_DIR / "data" / "runtime.yaml"
DB_PATH = os.environ.get("NK_DB_PATH", "/data/nammakural.db")
METRICS_PATH = Path(os.environ.get("NK_METRICS_PATH", "/data/logs/metrics.jsonl"))
LIVEKIT_API_KEY = os.environ.get("LIVEKIT_API_KEY", "nammakuraldev")
LIVEKIT_API_SECRET = os.environ.get("LIVEKIT_API_SECRET", "nammakural-local-dev-secret-change-me")
LIVEKIT_PUBLIC_URL = os.environ.get("LIVEKIT_PUBLIC_URL", "ws://127.0.0.1:7880")
DEFAULT_AGENT = os.environ.get("NK_AGENT_NAME", "civic-grievance")

app = FastAPI(title="NammaKural v2 Token API")
app.mount("/assets", StaticFiles(directory=WEB_DIR / "assets"), name="assets")


class CallRequest(BaseModel):
    agent_id: str | None = None
    room_name: str | None = None
    identity: str | None = None


@app.get("/healthz")
def healthz() -> dict[str, Any]:
    vp = BASE_DIR / "data" / "build_version.json"
    build = json.loads(vp.read_text(encoding="utf-8")) if vp.is_file() else {"sha": os.environ.get("NK_BUILD_SHA", "dev")}
    return {"status": "ok", "build": build}


@app.get("/call")
def call_page() -> FileResponse:
    return FileResponse(WEB_DIR / "call.html")


_EV_MAX_BYTES = 2048
_EV_MAX_PER_SESSION = 60
_EV_MAX_PER_MINUTE = 600
_EV_ROOM_TTL_S = 86400.0
_EV_MAX_ROOMS = 10000
_EV_KEYS = frozenset({"ev", "ts", "ui_version", "net", "mem", "vw", "source", "code", "name", "ward", "district", "call_id",
                      "browser", "perm_state", "fast_fail"})
_EV_ALLOWED = frozenset({
    "page_loaded", "mic_allowed", "mic_denied", "connected", "reconnect", "consent", "readback",
    "typed_fallback_used", "sealed", "copy_tapped", "whatsapp_tapped", "error",
    "mute", "unmute", "leave_prompt", "mic_track_ended", "mic_restarted", "portal_tapped", "call_tapped",
})
_EV_CALL_ID_RE = re.compile(r"^nk-[0-9a-f]{10}$")
_EV_ENUMS: dict[str, frozenset[str]] = {
    "net": frozenset({"slow-2g", "2g", "3g", "4g", "unknown"}),
    "mem": frozenset({"le2", "le4", "gt4", "unknown"}),
    "vw": frozenset({"le360", "le412", "gt412"}),
    "source": frozenset({"voice", "tap", "declined"}),
    "browser": frozenset({"chrome", "samsung", "safari", "firefox", "inapp", "other"}),
    "perm_state": frozenset({"granted", "denied", "prompt", "unknown"}),
}
_EV_PATTERNS: dict[str, re.Pattern[str]] = {
    "ui_version": re.compile(r"^[A-Za-z0-9._-]{1,32}$"),
    "code": re.compile(r"^[a-z_]{1,40}$"),
    "name": re.compile(r"^[A-Za-z_]{1,40}$"),
    "ward": re.compile(r"^\d{1,3}$"),
    "district": re.compile(r"^[A-Za-z ]{1,40}$"),
}
_EV_LOGGER: tuple[Path, MetricsLogger] | None = None
_KNOWN_ROOMS: dict[str, float] = {}
_EV_GLOBAL_TS: deque[float] = deque()
_EV_SESSION_COUNTS: dict[str, int] = {}


def reset_ev_state() -> None:
    """Clear in-process /api/ev room registry and rate-limit counters (tests)."""
    _KNOWN_ROOMS.clear()
    _EV_GLOBAL_TS.clear()
    _EV_SESSION_COUNTS.clear()


def _register_room(room_name: str) -> None:
    now_m = time.monotonic()
    _KNOWN_ROOMS[room_name] = now_m
    if len(_KNOWN_ROOMS) > _EV_MAX_ROOMS:
        cutoff = now_m - _EV_ROOM_TTL_S
        for k in [rk for rk, ts in _KNOWN_ROOMS.items() if ts < cutoff]:
            _KNOWN_ROOMS.pop(k, None)
            _EV_SESSION_COUNTS.pop(k, None)
        while len(_KNOWN_ROOMS) > _EV_MAX_ROOMS:
            oldest = next(iter(_KNOWN_ROOMS))
            _KNOWN_ROOMS.pop(oldest, None)
            _EV_SESSION_COUNTS.pop(oldest, None)


def _is_known_room(room_name: str) -> bool:
    if room_name in _KNOWN_ROOMS:
        return True
    try:
        dbp = Path(DB_PATH)
        if dbp.is_file() and SQLiteDraftStore(DB_PATH).get(room_name) is not None:
            _register_room(room_name)
            return True
    except Exception:
        pass
    return False


def _ev_logger(path: Path) -> MetricsLogger:
    global _EV_LOGGER
    if _EV_LOGGER is None or _EV_LOGGER[0] != path:
        fw = PrivacyFirewall(PrivacyConfig.from_locale(load_locale()))
        _EV_LOGGER = (path, MetricsLogger(path, fw, DraftState(call_id="page")))
    return _EV_LOGGER[1]


@app.post("/api/ev", status_code=204)
async def page_event(request: Request) -> Response:
    raw = await request.body()
    if not raw or len(raw) > _EV_MAX_BYTES:
        return Response(status_code=204)
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return Response(status_code=204)
    if not isinstance(data, dict):
        return Response(status_code=204)
    ev = data.get("ev")
    if not isinstance(ev, str) or ev not in _EV_ALLOWED:
        return Response(status_code=204)
    cid = data.get("call_id")
    sid = (
        cid.strip()
        if isinstance(cid, str) and _EV_CALL_ID_RE.fullmatch(cid.strip()) and _is_known_room(cid.strip())
        else None
    )
    now_m = time.monotonic()
    while _EV_GLOBAL_TS and (now_m - _EV_GLOBAL_TS[0]) >= 60.0:
        _EV_GLOBAL_TS.popleft()
    if len(_EV_GLOBAL_TS) >= _EV_MAX_PER_MINUTE:
        return Response(status_code=204)
    if sid is not None and _EV_SESSION_COUNTS.get(sid, 0) >= _EV_MAX_PER_SESSION:
        return Response(status_code=204)
    _EV_GLOBAL_TS.append(now_m)
    if sid is not None:
        _EV_SESSION_COUNTS[sid] = _EV_SESSION_COUNTS.get(sid, 0) + 1
    row: dict[str, Any] = {"type": "page_event", "session_id": sid, "ts": round(time.time(), 3), "ev": ev}
    if ev == "mic_denied" and isinstance(data.get("fast_fail"), bool):
        row["fast_fail"] = data["fast_fail"]  # P7-5: the one JSON-bool key
    for k in _EV_KEYS - {"ev", "ts", "call_id", "fast_fail"}:
        v = data.get(k)
        if not isinstance(v, str) or not (sv := v.strip()):
            continue
        if k in _EV_ENUMS and sv not in _EV_ENUMS[k]:
            continue
        if k in _EV_PATTERNS and not _EV_PATTERNS[k].fullmatch(sv):
            continue
        row[k] = sv
    try:
        _ev_logger(Path(METRICS_PATH))._append(row)
    except OSError:
        pass
    return Response(status_code=204)


def _dev_harness() -> bool:
    return os.environ.get("NK_DEV_HARNESS") == "1"


@functools.lru_cache(maxsize=1)
def _runtime() -> dict[str, Any]:
    return yaml.safe_load(RUNTIME_PATH.read_text(encoding="utf-8")) or {}


def _maps() -> dict[str, str]:
    prov = (os.environ.get("NK_MAP_PROVIDER", "").strip() or str((_runtime().get("geo") or {}).get("map_provider") or "leaflet").strip()).lower()
    key = os.environ.get("GOOGLE_MAPS_BROWSER_KEY", "").strip()
    return {"provider": "google", "key": key} if prov == "google" and key else {"provider": "leaflet", "key": ""}


@app.post("/v1/public/calls")
def create_call(req: CallRequest | None = None) -> dict[str, Any]:
    dev = _dev_harness()
    agent_name = (req.agent_id if dev and req and req.agent_id else DEFAULT_AGENT).strip()
    room_name = (req.room_name if dev and req and req.room_name else f"nk-{uuid.uuid4().hex[:10]}").strip()
    identity = (req.identity if dev and req and req.identity else f"citizen-{uuid.uuid4().hex[:8]}").strip()
    token = (
        lk_api.AccessToken(LIVEKIT_API_KEY, LIVEKIT_API_SECRET)
        .with_identity(identity)
        .with_grants(lk_api.VideoGrants(room_join=True, room=room_name, can_publish=True, can_subscribe=True, can_publish_data=True))
        .with_room_config(lk_api.RoomConfiguration(agents=[lk_api.RoomAgentDispatch(agent_name=agent_name)]))
        .to_jwt()
    )
    _register_room(room_name)
    return {"token": token, "livekit_url": LIVEKIT_PUBLIC_URL, "room_name": room_name, "identity": identity, "maps": _maps()}


@app.get("/v1/public/calls/{room_name}/card")
def get_sealed_card(room_name: str) -> dict[str, Any]:
    card = SQLiteDraftStore(DB_PATH).get_sealed_card(room_name)
    if card is None:
        raise HTTPException(status_code=404, detail="no sealed card")
    return {"found": True, "card": card}


@app.get("/v1/internal/drafts/{call_id}")
def inspect_draft(call_id: str, request: Request) -> dict[str, Any]:
    client_host = request.client.host if request.client else ""
    allowed = False
    if client_host:
        try:
            ip = ipaddress.ip_address(client_host)
            allowed = ip.is_loopback or (_dev_harness() and ip.is_private)
        except ValueError:
            allowed = False
    if not allowed:
        raise HTTPException(status_code=403, detail="localhost only")
    store = SQLiteDraftStore(DB_PATH)
    rec = store.get(call_id)
    if rec is None:
        return {"found": False, "call_id": call_id}
    return {
        "found": True,
        "draft_id": rec.draft_id,
        "call_id": rec.call_id,
        "revision": rec.revision,
        "sealed": rec.sealed,
        "lifecycle": {"state": rec.lifecycle.state, "outcome": rec.lifecycle.outcome},
        "payload": rec.payload,
    }
