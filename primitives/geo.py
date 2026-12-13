"""Map-pin validation, landmark snap, and attachment count sanitization (raw coords never stored)."""
from __future__ import annotations
import functools, json, math
from pathlib import Path
from typing import Any
from primitives import revgeo
from primitives.forms import Pin, load_slots
from primitives.routing import DATA_DIR
@functools.lru_cache(maxsize=1)
def _landmarks(d: Path = DATA_DIR) -> list[dict[str, Any]]:
    return [r for r in (json.loads((d / "tn_chennai_wards_landmarks.json").read_text(encoding="utf-8")).get("landmarks") or []) if r.get("lat") is not None and r.get("lon") is not None]
def _haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r1, r2, dlat, dlon = math.radians(lat1), math.radians(lat2), math.radians(lat2 - lat1), math.radians(lon2 - lon1)
    a = math.sin(dlat / 2) ** 2 + math.cos(r1) * math.cos(r2) * math.sin(dlon / 2) ** 2
    return 6371000.0 * 2 * math.atan2(math.sqrt(a), math.sqrt(max(0.0, 1.0 - a)))
def validate(payload: dict[str, Any], bbox: list[float]) -> tuple[Pin, float, float] | None:
    try: lat, lon, lat3, lon3 = float(payload["lat"]), float(payload["lon"]), float(payload["lat3"]), float(payload["lon3"])
    except (KeyError, TypeError, ValueError): return None
    if not all(math.isfinite(x) for x in (lat, lon, lat3, lon3)) or not (bbox[0] <= lat <= bbox[1] and bbox[2] <= lon <= bbox[3]): return None
    if abs(round(lat, 3) - round(lat3, 3)) > 0.0011 or abs(round(lon, 3) - round(lon3, 3)) > 0.0011: return None
    try:
        acc = float(payload["acc_m"])
    except (KeyError, TypeError, ValueError):
        acc = None
    bkt = None
    if acc is not None and math.isfinite(acc) and acc >= 0:
        buckets = load_slots()["pin_place"]["accuracy_buckets_m"]
        bkt = next((f"<={limit}" for limit in buckets if acc <= limit), f">{buckets[-1]}")
    return Pin(round(lat3, 3), round(lon3, 3), str(payload.get("source") or "gps"), bkt), lat, lon
def snap(lat: float, lon: float, landmarks: list[dict[str, Any]] | None = None, max_m: float = 150.0) -> str | None:
    best_name, best_d = None, max_m
    for row in (landmarks if landmarks is not None else _landmarks()):
        if (d := _haversine_m(lat, lon, float(row["lat"]), float(row["lon"]))) <= best_d: best_name, best_d = str(row["name"]), d
    return best_name
def apply_gps(
    state: Any, payload: dict[str, Any], router: Any, runtime: dict[str, Any], *, on_geocode: Any = None
) -> dict[str, Any] | None:
    geo = runtime.get("geo") or {}
    if (parsed := validate(payload, list(geo.get("bbox") or [8.0, 13.7, 76.2, 80.4]))) is None: return None
    pin, raw_lat, raw_lon = parsed; near = snap(raw_lat, raw_lon, max_m=float(geo.get("snap_m", 150.0)))
    old = state.form.pin
    place = old.place if old and (old.lat3, old.lon3) == (pin.lat3, pin.lon3) else None
    new_pin = Pin(pin.lat3, pin.lon3, pin.source, pin.acc_bucket, near, place)
    if new_pin != old: state.form.pin = new_pin; state._bump_rev()
    revgeo.schedule(state, new_pin, runtime, on_event=on_geocode)
    if near and new_pin.fills_place and not state.route.resolved: state.route = router.route(state.route.intent_id, near)
    return {"source": new_pin.source, "acc_bucket": new_pin.acc_bucket, "snapped": bool(near)}
def apply_attach(form: Any, kinds: Any) -> None:
    ok, src = set(load_slots().get("attach_kinds") or ()), (kinds if isinstance(kinds, dict) else {})
    form.attachments = {k: max(0, min(int(v), 20)) for k, v in src.items() if k in ok and isinstance(v, (int, float))}
