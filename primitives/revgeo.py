"""Google reverse geocoding: name the place from a 3-dp map pin (never routes or resolves LGD)."""
from __future__ import annotations
import asyncio, logging, os, re, time, weakref, httpx
from dataclasses import dataclass, replace
from typing import Any
logging.getLogger("httpx").setLevel(logging.WARNING); logging.getLogger("httpcore").setLevel(logging.WARNING)
log, _TAMIL_RE = logging.getLogger("nammakural.revgeo"), re.compile(r"[\u0B80-\u0BFF]")
_URL, _TYPES = "https://maps.googleapis.com/maps/api/geocode/json", "sublocality|neighborhood|locality|route|postal_code"
_KEEP = ("sublocality_level_1", "sublocality", "neighborhood", "locality", "route", "postal_code")
_TASKS: set[asyncio.Task[Any]] = set(); _ROOMS: dict[int, dict[str, Any]] = {}; _CLIENT: Any = None
@dataclass(frozen=True)
class GeoHint:
    name_ta: str | None; name_en: str | None; route_en: str | None; route_ta: str | None; postal_code: str | None
    @property
    def spoken(self) -> str | None: return self.name_ta or self.name_en
    def to_hint(self) -> dict[str, Any]:
        return {**{k: getattr(self, k) for k in ("name_en", "name_ta", "route_en", "postal_code")}, "attribution": "Google Maps"}
def set_client(client: Any) -> None: global _CLIENT; _CLIENT = client
def _log(res: str, ms: int = 0, flds: list[str] | None = None, reason: str | None = None) -> None:
    log.info("geocode result=%s ms=%d fields=%s%s", res, ms, flds or [], f" reason={reason}" if reason else "")
def _reason(st: Any) -> str:  # X10: Google status code only (REQUEST_DENIED ...), never error_message, key, URL or coords
    return str(st) if re.fullmatch(r"[A-Z_]{3,32}", str(st)) else "other"
def _parse(data: Any) -> tuple[str, dict[str, str]]:
    if not isinstance(data, dict): return "error", {"reason": "bad_json"}
    if (st := data.get("status")) != "OK": return ("zero", {}) if st == "ZERO_RESULTS" else ("error", {"reason": _reason(st)})
    found: dict[str, str] = {}
    for res in data.get("results") or ():
        for c in (res.get("address_components") or ()) if isinstance(res, dict) else ():
            val, ts = str(c.get("long_name") or "").strip(), set(c.get("types") or ())
            for k in _KEEP if val else ():
                if k in ts and k not in found: found[k] = val
    return "ok", found
def _pick(d: dict[str, str]) -> tuple[str | None, str | None]:
    return next((("sublocality" if k == "sublocality_level_1" else k, d[k]) for k in _KEEP[:4] if k in d), (None, None))
async def _fetch(cli: Any, cell: tuple[float, float], lang: str, key: str, timeout: float) -> tuple[str, dict[str, str]]:
    params = {"latlng": f"{cell[0]},{cell[1]}", "language": lang, "result_type": _TYPES, "key": key}
    resp = await cli.get(_URL, params=params, timeout=timeout)
    if isinstance(resp, dict): return _parse(resp)
    if (code := getattr(resp, "status_code", None)) != 200: return "error", {"reason": f"http_{code}"}
    try: return _parse(resp.json())
    except ValueError: return "error", {"reason": "bad_json"}
async def _call(cell: tuple[float, float], langs: list[str], key: str, timeout: float) -> list[tuple[str, dict[str, str]]]:
    if _CLIENT is not None: return await asyncio.gather(*(_fetch(_CLIENT, cell, lg, key, timeout) for lg in langs))
    async with httpx.AsyncClient() as cli: return await asyncio.gather(*(_fetch(cli, cell, lg, key, timeout) for lg in langs))
async def enrich(
    state: Any, pin: Any, runtime: dict[str, Any], *, on_event: Any = None
) -> GeoHint | None:
    t0, geo = time.perf_counter(), runtime.get("geo") or {}; ms = lambda: int((time.perf_counter() - t0) * 1000)
    emit = lambda res, pl=None, **kw: on_event(res, pl, **kw) if callable(on_event) else None
    raw, cfg = geo.get("reverse_geocode", True), geo.get("reverse_geocode_cfg") or {}
    if raw is False or (not isinstance(raw, bool) and str(raw).strip().lower() in ("off", "false", "0", "no")):
        _log("off"); emit("off"); return None
    if not (key := os.environ.get("GOOGLE_MAPS_API_KEY", "").strip()):
        _log("no_key"); emit("no_key"); return None
    cell, sid = (round(float(pin.lat3), 3), round(float(pin.lon3), 3)), id(state)
    if sid not in _ROOMS: _ROOMS[sid] = {"c": {}, "n": 0}; weakref.finalize(state, _ROOMS.pop, sid, None)
    room, cap = _ROOMS[sid], int(cfg.get("max_calls_per_room", 3))
    if cell in room["c"]:
        if (h := room["c"][cell]) and (cur := state.form.pin) and (cur.lat3, cur.lon3) == cell: state.form.pin = replace(cur, place=h)
        emit("ok" if room["c"][cell] else "zero", room["c"][cell].spoken if room["c"][cell] else None)
        return room["c"][cell]
    if room["n"] >= cap: _log("capped"); emit("capped"); return None
    room["n"] += 1; timeout_s, langs = float(cfg.get("timeout_s", 0.8)), list(cfg.get("languages") or ("ta", "en"))
    try: pairs = await asyncio.wait_for(_call(cell, langs, key, timeout_s), timeout=timeout_s)
    except (TimeoutError, httpx.TimeoutException): _log("timeout", ms()); emit("timeout"); return None
    except Exception as exc:
        why = "network" if isinstance(exc, (httpx.HTTPError, OSError)) else "exception"
        log.warning("geocode result=error ms=%d fields=[] exc=%s reason=%s", ms(), type(exc).__name__, why)
        emit("error", reason=why); return None
    by_l = dict(zip(langs, pairs)); ta_st, ta_d = by_l.get("ta", ("zero", {})); en_st, en_d = by_l.get("en", ("zero", {}))
    if "ok" not in (ta_st, en_st):
        st_r = "error" if "error" in (ta_st, en_st) else "zero"
        why = (ta_d if ta_st == "error" else en_d).get("reason") if st_r == "error" else None
        _log(st_r, ms(), reason=why); emit(st_r, reason=why) if why else emit(st_r); return None
    tk, tn = _pick(ta_d); ek, en = _pick(en_d); r_en, r_ta = en_d.get("route"), ta_d.get("route")
    n_ta = tn if (tn and _TAMIL_RE.search(tn)) else en; rt_ta = r_ta if (r_ta and _TAMIL_RE.search(r_ta)) else r_en
    pc = en_d.get("postal_code") or ta_d.get("postal_code")
    flds = [k for k in (tk or ek, "route" if (r_en or r_ta) else None, "postal_code" if pc else None) if k]
    if not flds: room["c"][cell] = None; _log("zero", ms()); emit("zero"); return None
    if not (cur := state.form.pin) or (cur.lat3, cur.lon3) != cell: _log("stale", ms(), flds); emit("stale"); return None
    hint = GeoHint(n_ta, en, r_en, rt_ta, pc); room["c"][cell] = hint; state.form.pin = replace(cur, place=hint)
    _log("ok", ms(), flds); emit("ok", hint.spoken); return hint
def schedule(state: Any, pin: Any, runtime: dict[str, Any], *, on_event: Any = None) -> asyncio.Task[GeoHint | None] | None:
    try: task = asyncio.get_running_loop().create_task(enrich(state, pin, runtime, on_event=on_event))
    except RuntimeError: return None
    _TASKS.add(task); task.add_done_callback(_TASKS.discard); return task
