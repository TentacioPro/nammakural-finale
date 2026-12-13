"""Unit tests for Spec 56 Google reverse geocoding (12 tests, no network, key blanked)."""
from __future__ import annotations

import asyncio, json, logging, time
from dataclasses import asdict
from typing import Any
import pytest

from core.state import DraftState, load_locale, load_runtime
from primitives import geo, revgeo
from primitives.drafts import copy_card
from primitives.forms import Pin
from primitives.revgeo import GeoHint
from primitives.routing import CivicRouter


class _Resp:
    def __init__(self, status_code: int = 200, payload: Any = None, bad_json: bool = False) -> None:
        self.status_code = status_code
        self._payload = payload
        self._bad_json = bad_json

    def json(self) -> Any:
        if self._bad_json:
            raise ValueError("Invalid JSON")
        return self._payload


class _FakeClient:
    def __init__(self, handler: Any) -> None:
        self._handler = handler
        self.calls: list[tuple[str, dict[str, Any], float]] = []

    async def get(self, url: str, params: dict[str, Any], timeout: float) -> Any:
        self.calls.append((url, dict(params), timeout))
        res = self._handler(url, params, timeout)
        return await res if asyncio.iscoroutine(res) else res


def _teynampet_payload(lang: str) -> dict[str, Any]:
    if lang == "ta":
        comps = [
            {"long_name": "42", "types": ["street_number"]},
            {"long_name": "எல்டாம்ஸ் சாலை", "types": ["route"]},
            {"long_name": "தேனாம்பேட்டை", "types": ["political", "sublocality", "sublocality_level_1"]},
            {"long_name": "சென்னை", "types": ["locality", "political"]},
            {"long_name": "600018", "types": ["postal_code"]},
            {"long_name": "தமிழ்நாடு", "types": ["administrative_area_level_1"]},
        ]
    else:
        comps = [
            {"long_name": "42", "types": ["street_number"]},
            {"long_name": "Eldams Road", "types": ["route"]},
            {"long_name": "Teynampet", "types": ["political", "sublocality", "sublocality_level_1"]},
            {"long_name": "Chennai", "types": ["locality", "political"]},
            {"long_name": "600018", "types": ["postal_code"]},
            {"long_name": "Tamil Nadu", "types": ["administrative_area_level_1"]},
        ]
    return {
        "status": "OK",
        "results": [
            {
                "formatted_address": "42, Eldams Road, Teynampet, Chennai, Tamil Nadu 600018, India",
                "place_id": "ChIJfakeplaceid123",
                "geometry": {"location": {"lat": 13.040123, "lng": 80.250456}},
                "address_components": comps,
            }
        ],
    }


@pytest.fixture(autouse=True)
def _reset_revgeo(monkeypatch: pytest.MonkeyPatch) -> Any:
    monkeypatch.delenv("GOOGLE_MAPS_API_KEY", raising=False)
    revgeo.set_client(None)
    yield
    revgeo.set_client(None)


def _rt(**geo_over: Any) -> dict[str, Any]:
    rt = load_runtime()
    rt["geo"] = {**(rt.get("geo") or {}), **geo_over}
    return rt


# 1. Teynampet fixture (ta + en) -> GeoHint; formatted_address & street_number absent
@pytest.mark.asyncio
async def test_1_teynampet_fixture(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GOOGLE_MAPS_API_KEY", "fake-key-only")
    fake = _FakeClient(lambda _u, p, _t: _Resp(200, _teynampet_payload(p["language"])))
    revgeo.set_client(fake)

    st = DraftState(call_id="rg-1", consent=True, stage="collecting")
    st.form.pin = Pin(lat3=13.040, lon3=80.250, source="gps", acc_bucket="<=20")
    rev0 = st.rev

    hint = await revgeo.enrich(st, st.form.pin, _rt())
    assert hint == GeoHint(
        name_ta="தேனாம்பேட்டை",
        name_en="Teynampet",
        route_en="Eldams Road",
        route_ta="எல்டாம்ஸ் சாலை",
        postal_code="600018",
    )
    assert st.form.pin.place == hint
    assert st.rev == rev0  # rev never bumped on hint
    dumped = json.dumps(asdict(hint), ensure_ascii=False)
    for forbidden in ("formatted_address", "42", "ChIJfakeplaceid123", "Tamil Nadu", "13.040123"):
        assert forbidden not in dumped
    assert "google_place=தேனாம்பேட்டை" in st.to_talker_state_block()


# 2. Precedence: sublocality_level_1 > neighborhood > locality
@pytest.mark.asyncio
async def test_2_precedence(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GOOGLE_MAPS_API_KEY", "fake-key-only")

    async def _run(comps: list[dict[str, Any]]) -> GeoHint | None:
        fake = _FakeClient(lambda _u, _p, _t: _Resp(200, {"status": "OK", "results": [{"address_components": comps}]}))
        revgeo.set_client(fake)
        st = DraftState(call_id="rg-2", consent=True, stage="collecting")
        st.form.pin = Pin(lat3=13.040, lon3=80.250, source="gps")
        return await revgeo.enrich(st, st.form.pin, _rt())

    h1 = await _run([
        {"long_name": "Chennai", "types": ["locality"]},
        {"long_name": "Boat Club", "types": ["neighborhood"]},
        {"long_name": "RA Puram", "types": ["sublocality_level_1", "sublocality"]},
    ])
    assert h1 and h1.name_en == "RA Puram"

    h2 = await _run([
        {"long_name": "Chennai", "types": ["locality"]},
        {"long_name": "Boat Club", "types": ["neighborhood"]},
    ])
    assert h2 and h2.name_en == "Boat Club"

    h3 = await _run([{"long_name": "Chennai", "types": ["locality"]}])
    assert h3 and h3.name_en == "Chennai"


# 3. Latin-script ta value -> falls back to en for name_ta
@pytest.mark.asyncio
async def test_3_latin_ta_falls_back_to_en(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GOOGLE_MAPS_API_KEY", "fake-key-only")

    def _handler(_u: str, p: dict[str, Any], _t: float) -> _Resp:
        name = "Teynampet West" if p["language"] == "ta" else "Teynampet"
        route = "Eldams Rd" if p["language"] == "ta" else "Eldams Road"
        return _Resp(200, {"status": "OK", "results": [{"address_components": [
            {"long_name": name, "types": ["sublocality_level_1"]},
            {"long_name": route, "types": ["route"]},
        ]}]})

    revgeo.set_client(_FakeClient(_handler))
    st = DraftState(call_id="rg-3", consent=True, stage="collecting")
    st.form.pin = Pin(lat3=13.040, lon3=80.250, source="gps")

    hint = await revgeo.enrich(st, st.form.pin, _rt())
    assert hint is not None
    assert hint.name_ta == "Teynampet" and hint.name_en == "Teynampet"
    assert hint.route_ta == "Eldams Road" and hint.route_en == "Eldams Road"


# 4. Timeout (fake sleeps 2 s) -> returns None within <= 0.9 s; pin & rev unchanged
@pytest.mark.asyncio
async def test_4_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GOOGLE_MAPS_API_KEY", "fake-key-only")

    async def _slow(_u: str, _p: dict[str, Any], _t: float) -> _Resp:
        await asyncio.sleep(2.0)
        return _Resp(200, _teynampet_payload("en"))

    revgeo.set_client(_FakeClient(_slow))
    st = DraftState(call_id="rg-4", consent=True, stage="collecting", rev=2)
    orig_pin = Pin(lat3=13.040, lon3=80.250, source="gps", acc_bucket="<=20")
    st.form.pin = orig_pin

    t0 = time.perf_counter()
    hint = await revgeo.enrich(st, orig_pin, _rt())
    elapsed = time.perf_counter() - t0
    assert hint is None
    assert elapsed <= 0.9, f"timeout took {elapsed:.3f}s"
    assert st.form.pin == orig_pin and st.form.pin.place is None
    assert st.rev == 2


# 5. ZERO_RESULTS, REQUEST_DENIED, HTTP 500, bad JSON -> None
@pytest.mark.asyncio
@pytest.mark.parametrize(
    "resp",
    [
        _Resp(200, {"status": "ZERO_RESULTS", "results": []}),
        _Resp(200, {"status": "REQUEST_DENIED", "results": []}),
        _Resp(500, {"status": "OK", "results": []}),
        _Resp(200, bad_json=True),
    ],
)
async def test_5_errors_return_none(monkeypatch: pytest.MonkeyPatch, resp: _Resp) -> None:
    monkeypatch.setenv("GOOGLE_MAPS_API_KEY", "fake-key-only")
    revgeo.set_client(_FakeClient(lambda _u, _p, _t: resp))
    st = DraftState(call_id="rg-5", consent=True, stage="collecting", rev=1)
    st.form.pin = Pin(lat3=13.040, lon3=80.250, source="gps")

    hint = await revgeo.enrich(st, st.form.pin, _rt())
    assert hint is None
    assert st.form.pin.place is None
    assert st.rev == 1


# 6. no_key and reverse_geocode: off -> fake is never called
@pytest.mark.asyncio
async def test_6_no_key_and_off_never_call_fake(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = _FakeClient(lambda _u, p, _t: _Resp(200, _teynampet_payload(p["language"])))
    revgeo.set_client(fake)
    st = DraftState(call_id="rg-6", consent=True, stage="collecting")
    st.form.pin = Pin(lat3=13.040, lon3=80.250, source="gps")

    # Blank key
    monkeypatch.delenv("GOOGLE_MAPS_API_KEY", raising=False)
    assert await revgeo.enrich(st, st.form.pin, _rt()) is None
    assert fake.calls == []

    # Key set but reverse_geocode: off
    monkeypatch.setenv("GOOGLE_MAPS_API_KEY", "fake-key-only")
    assert await revgeo.enrich(st, st.form.pin, _rt(reverse_geocode="off")) is None
    assert await revgeo.enrich(st, st.form.pin, _rt(reverse_geocode=False)) is None
    assert fake.calls == []


# 7. Per-room cache: same (lat3, lon3) twice -> 1 lookup; 4th distinct pin -> capped
@pytest.mark.asyncio
async def test_7_per_room_cache_and_cap(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    monkeypatch.setenv("GOOGLE_MAPS_API_KEY", "fake-key-only")
    caplog.set_level(logging.INFO, logger="nammakural.revgeo")
    fake = _FakeClient(lambda _u, p, _t: _Resp(200, _teynampet_payload(p["language"])))
    revgeo.set_client(fake)
    rt = _rt()

    st = DraftState(call_id="rg-7", consent=True, stage="collecting")
    p1 = Pin(lat3=13.040, lon3=80.250, source="gps")
    st.form.pin = p1
    h1 = await revgeo.enrich(st, p1, rt)
    assert h1 is not None and len(fake.calls) == 2  # 1 lookup (ta + en)

    # Same cell again -> cached, no new fake call
    st.form.pin = Pin(lat3=13.040, lon3=80.250, source="drag")
    h1b = await revgeo.enrich(st, st.form.pin, rt)
    assert h1b == h1 and len(fake.calls) == 2

    # 2nd and 3rd distinct pins -> allowed
    for lat3 in (13.041, 13.042):
        st.form.pin = Pin(lat3=lat3, lon3=80.250, source="drag")
        assert await revgeo.enrich(st, st.form.pin, rt) is not None
    assert len(fake.calls) == 6

    # 4th distinct pin -> capped, no new call
    st.form.pin = Pin(lat3=13.043, lon3=80.250, source="drag")
    assert await revgeo.enrich(st, st.form.pin, rt) is None
    assert len(fake.calls) == 6
    assert any("result=capped" in r.getMessage() for r in caplog.records)

    # Separate room does NOT share cache
    st2 = DraftState(call_id="rg-7b", consent=True, stage="collecting")
    st2.form.pin = Pin(lat3=13.040, lon3=80.250, source="gps")
    assert await revgeo.enrich(st2, st2.form.pin, rt) is not None
    assert len(fake.calls) == 8


# 8. Stale: pin moves while in flight -> result is dropped
@pytest.mark.asyncio
async def test_8_stale_pin_dropped(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    monkeypatch.setenv("GOOGLE_MAPS_API_KEY", "fake-key-only")
    caplog.set_level(logging.INFO, logger="nammakural.revgeo")
    gate = asyncio.Event()

    async def _gated(_u: str, p: dict[str, Any], _t: float) -> _Resp:
        await gate.wait()
        return _Resp(200, _teynampet_payload(p["language"]))

    revgeo.set_client(_FakeClient(_gated))
    st = DraftState(call_id="rg-8", consent=True, stage="collecting")
    p_old = Pin(lat3=13.040, lon3=80.250, source="gps")
    st.form.pin = p_old
    task = asyncio.create_task(revgeo.enrich(st, p_old, _rt()))
    await asyncio.sleep(0.02)

    # Caller drags pin elsewhere while request is in flight
    p_new = Pin(lat3=13.060, lon3=80.270, source="drag")
    st.form.pin = p_new
    gate.set()
    res = await task
    assert res is None
    assert st.form.pin == p_new and st.form.pin.place is None
    assert any("result=stale" in r.getMessage() for r in caplog.records)


# 9. Request uses lat3/lon3 (never raw lat/lon) and never routes from Google
@pytest.mark.asyncio
async def test_9_params_use_lat3_lon3_only(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GOOGLE_MAPS_API_KEY", "fake-key-only")
    fake = _FakeClient(lambda _u, p, _t: _Resp(200, _teynampet_payload(p["language"])))
    revgeo.set_client(fake)

    st = DraftState(call_id="rg-9", consent=True, stage="collecting")
    router = CivicRouter()
    info = geo.apply_gps(
        st,
        {"lat": 13.04078, "lon": 80.25091, "lat3": 13.041, "lon3": 80.251, "acc_m": 15, "source": "gps"},
        router,
        _rt(),
    )
    assert info is not None and info["snapped"] is False
    rev_after_pin = st.rev
    await asyncio.gather(*list(revgeo._TASKS))

    assert len(fake.calls) == 2
    for _url, params, _to in fake.calls:
        assert params["latlng"] == "13.041,80.251"
        assert "13.04078" not in params["latlng"] and "80.25091" not in params["latlng"]
    assert st.form.pin is not None and st.form.pin.place is not None
    assert st.rev == rev_after_pin  # hint did not bump rev
    assert st.route.resolved is False  # Google never routes or resolves LGD


# 10. Log capture on failure: no key=, no digits of coords, no place names
@pytest.mark.asyncio
async def test_10_log_capture_no_secrets_coords_or_names(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setenv("GOOGLE_MAPS_API_KEY", "SECRET_KEY_XYZ")
    caplog.set_level(logging.DEBUG)

    def _boom(_u: str, _p: dict[str, Any], _t: float) -> _Resp:
        raise RuntimeError(
            "GET https://maps.googleapis.com/maps/api/geocode/json?latlng=13.04,80.25&key=SECRET_KEY_XYZ Teynampet failed"
        )

    revgeo.set_client(_FakeClient(_boom))
    st = DraftState(call_id="rg-10", consent=True, stage="collecting")
    st.form.pin = Pin(lat3=13.040, lon3=80.250, source="gps")
    assert await revgeo.enrich(st, st.form.pin, _rt()) is None

    # Also capture a successful lookup to confirm no coords or place names are logged
    revgeo.set_client(_FakeClient(lambda _u, p, _t: _Resp(200, _teynampet_payload(p["language"]))))
    st2 = DraftState(call_id="rg-10b", consent=True, stage="collecting")
    st2.form.pin = Pin(lat3=13.040, lon3=80.250, source="gps")
    assert await revgeo.enrich(st2, st2.form.pin, _rt()) is not None

    joined = "\n".join(r.getMessage() for r in caplog.records)
    for forbidden in ("key=", "SECRET_KEY_XYZ", "13.04", "80.25", "Teynampet", "தேனாம்பேட்டை", "Eldams"):
        assert forbidden not in joined, f"Leaked {forbidden!r} in logs: {joined}"
    assert "geocode result=error" in joined and "exc=RuntimeError" in joined
    assert "geocode result=ok" in joined and "sublocality" in joined


# 11. A reliable pin anchors read-back even with a geocode result.
def test_11_readback_with_and_without_place() -> None:
    loc, router = load_locale(), CivicRouter()
    route = router.route("streetlight_out", "Tower Park")
    state = DraftState(call_id="rg-11", consent=True, stage="confirming", route=route)
    state.apply_extraction(issue="தெருவிளக்கு எரியல", landmark_spoken="டவர் பார்க்")
    state.turns.append({"text": "டவர் பார்க் தெருவிளக்கு எரியல"})
    state.form.pin = Pin(lat3=13.040, lon3=80.250, source="gps", acc_bucket="<=20")
    golden = (
        "சரிபார்க்கிறேன் — சென்னை மாநகராட்சி: நீங்க வரைபடத்துல குறிச்ச இடம் "
        "(டவர் பார்க்), தெருவிளக்கு எரியல. சரியா?"
    )
    assert state.build_readback_text(loc) == golden

    state.form.pin = Pin(
        lat3=13.040,
        lon3=80.250,
        source="gps",
        acc_bucket="<=20",
        place=GeoHint("தேனாம்பேட்டை", "Teynampet", "Eldams Road", "எல்டாம்ஸ் சாலை", "600018"),
    )
    assert state.build_readback_text(loc) == golden


# 12. Card gps.place carries hint (D63/56b); rest of card has no Google text; drafts place_hint has attribution; streetName not overridden
def test_12_card_vs_drafts_place_hint_and_fill_hint() -> None:
    loc, router = load_locale(), CivicRouter()
    r_gcc = router.route("streetlight_out", "Tower Park")
    hint = GeoHint("தேனாம்பேட்டை", "Teynampet", "Eldams Road", "எல்டாம்ஸ் சாலை", "600018")

    # Active call page (D63 / Spec 56b): gps.place carries hint (UI gates on call.gmapOk); rest of card has zero Google text
    st_col = DraftState(call_id="rg-12a", consent=True, stage="collecting", rev=1)
    st_col.apply_extraction(issue="தெருவிளக்கு எரியல", landmark_spoken="டவர் பார்க்", route=r_gcc)
    st_col.form.pin = Pin(lat3=13.040, lon3=80.250, source="gps", place=hint)
    card_col = st_col.to_card_payload(loc)
    assert card_col["gps"]["place"] == hint.to_hint()
    rest_json = json.dumps({k: v for k, v in card_col.items() if k != "gps"}, ensure_ascii=False)
    for forbidden in ("place_hint", "Google", "Teynampet", "தேனாம்பேட்டை", "Eldams"):
        assert forbidden not in rest_json

    # Sealed draft WITH spoken street -> streetName NOT overridden
    st_spoken = DraftState(call_id="rg-12b", consent=True, stage="sealed", draft_id="D-12B", rev=1)
    st_spoken.apply_extraction(
        issue="தெருவிளக்கு எரியல", landmark_spoken="டவர் பார்க்", route=r_gcc, extra={"street": "5th Avenue"}
    )
    st_spoken.form.pin = Pin(lat3=13.040, lon3=80.250, source="gps", place=hint)
    cp_spoken = copy_card(st_spoken, st_spoken.route, loc)
    assert cp_spoken is not None
    assert cp_spoken["place_hint"] == {
        "name_en": "Teynampet",
        "name_ta": "தேனாம்பேட்டை",
        "route_en": "Eldams Road",
        "postal_code": "600018",
        "attribution": "Google Maps",
    }
    assert "google.com/maps/search/?api=1&query=13.04,80.25" in cp_spoken["pin"]["map_url"]
    by_k = {f["key"]: f for f in cp_spoken["fields"]}
    assert by_k["streetName"]["value"] == "5th Avenue"
    assert by_k["pac-input"]["value"] == "டவர் பார்க்"

    # Sealed draft WITHOUT spoken street or landmark -> fill_hint fills hints without mutating form.values
    st_empty = DraftState(call_id="rg-12c", consent=True, stage="sealed", draft_id="D-12C", rev=1)
    st_empty.apply_extraction(issue="தெருவிளக்கு எரியல", route=r_gcc)
    st_empty.form.pin = Pin(lat3=13.040, lon3=80.250, source="gps", place=hint)
    cp_empty = copy_card(st_empty, st_empty.route, loc)
    assert cp_empty is not None
    by_e = {f["key"]: f for f in cp_empty["fields"]}
    assert by_e["streetName"]["label"] == "Street (hint from map)"
    assert by_e["streetName"]["value"] == "Eldams Road — pick the closest one on the portal list"
    assert by_e["pac-input"]["value"] == "Teynampet"
    assert "street" not in st_empty.form.values

    # CM Helpline 1100 details with place -> name only (" near Teynampet, Google Maps"), NO coordinates
    r_cmh = router.route("streetlight_out", "KTC Nagar")
    st_cmh = DraftState(call_id="rg-12d", consent=True, stage="sealed", draft_id="D-12D", rev=1)
    st_cmh.apply_extraction(issue="தெருவிளக்கு எரியல", landmark_spoken="KTC Nagar", route=r_cmh)
    st_cmh.form.pin = Pin(lat3=13.040, lon3=80.250, source="gps", place=hint)
    cp_cmh = copy_card(st_cmh, st_cmh.route, loc)
    assert cp_cmh is not None
    assert " near Teynampet, Google Maps" in cp_cmh["details"]
    assert "13.04" not in cp_cmh["details"] and "80.25" not in cp_cmh["details"]


# r2 X10: failure reason code (Google status / HTTP status / network) is logged and emitted; no key, URL or coords
@pytest.mark.asyncio
@pytest.mark.parametrize(
    "handler, reason",
    [
        (lambda _u, _p, _t: _Resp(200, {"status": "REQUEST_DENIED", "error_message": "key=SECRET_KEY_XYZ not authorized", "results": []}), "REQUEST_DENIED"),
        (lambda _u, _p, _t: _Resp(200, {"status": "OVER_QUERY_LIMIT", "results": []}), "OVER_QUERY_LIMIT"),
        (lambda _u, _p, _t: _Resp(403, {"status": "OK", "results": []}), "http_403"),
        (lambda _u, _p, _t: _Resp(200, {"status": "bad status https://x?key=SECRET_KEY_XYZ", "results": []}), "other"),
    ],
)
async def test_r2_x10_failure_reason_code_logged_and_emitted(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, handler: Any, reason: str
) -> None:
    monkeypatch.setenv("GOOGLE_MAPS_API_KEY", "SECRET_KEY_XYZ")
    caplog.set_level(logging.DEBUG)
    revgeo.set_client(_FakeClient(handler))
    st = DraftState(call_id="rg-x10", consent=True, stage="collecting")
    st.form.pin = Pin(lat3=13.040, lon3=80.250, source="gps")
    events: list[tuple[Any, ...]] = []
    assert await revgeo.enrich(st, st.form.pin, _rt(), on_event=lambda *a, **k: events.append((*a, k.get("reason")))) is None
    assert events and events[-1][0] == "error" and events[-1][-1] == reason
    joined = "\n".join(r.getMessage() for r in caplog.records)
    assert f"reason={reason}" in joined
    for forbidden in ("key=", "SECRET_KEY_XYZ", "13.04", "80.25", "https://"):
        assert forbidden not in joined


@pytest.mark.asyncio
async def test_r2_x10_network_failure_reason(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    import httpx

    monkeypatch.setenv("GOOGLE_MAPS_API_KEY", "SECRET_KEY_XYZ")
    caplog.set_level(logging.DEBUG)

    def _down(_u: str, _p: dict[str, Any], _t: float) -> _Resp:
        raise httpx.ConnectError("connect failed to https://maps.googleapis.com?key=SECRET_KEY_XYZ")

    revgeo.set_client(_FakeClient(_down))
    st = DraftState(call_id="rg-x10n", consent=True, stage="collecting")
    st.form.pin = Pin(lat3=13.040, lon3=80.250, source="gps")
    events: list[tuple[Any, ...]] = []
    assert await revgeo.enrich(st, st.form.pin, _rt(), on_event=lambda *a, **k: events.append((*a, k.get("reason")))) is None
    assert events[-1][0] == "error" and events[-1][-1] == "network"
    joined = "\n".join(r.getMessage() for r in caplog.records)
    assert "reason=network" in joined and "SECRET_KEY_XYZ" not in joined


def test_r2_x10_geocode_event_carries_reason_to_metrics() -> None:
    import inspect
    from primitives import post_readback

    assert "reason" in inspect.getsource(post_readback.apply_gps_logged)
