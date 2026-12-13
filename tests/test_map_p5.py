"""Unit tests for Spec 56b (D63) Google Maps browser config and card gps.place (no network, keys blanked)."""
from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

import api
from core.state import DraftState, load_locale
from primitives.forms import Pin
from primitives.revgeo import GeoHint
from primitives.routing import CivicRouter


@pytest.fixture(autouse=True)
def _blank_map_env(monkeypatch: pytest.MonkeyPatch) -> Any:
    for var in ("NK_MAP_PROVIDER", "GOOGLE_MAPS_BROWSER_KEY", "GOOGLE_MAPS_API_KEY"):
        monkeypatch.delenv(var, raising=False)
    api._runtime.cache_clear()
    yield
    api._runtime.cache_clear()


# 1. No env set -> maps == {"provider": "leaflet", "key": ""}
def test_1_maps_default_no_env() -> None:
    resp = TestClient(api.app).post("/v1/public/calls", json={})
    assert resp.status_code == 200
    assert resp.json()["maps"] == {"provider": "leaflet", "key": ""}


# 2. NK_MAP_PROVIDER=google and GOOGLE_MAPS_BROWSER_KEY=b-test -> google + key
def test_2_maps_google_with_env_and_browser_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NK_MAP_PROVIDER", "google")
    monkeypatch.setenv("GOOGLE_MAPS_BROWSER_KEY", "b-test")
    resp = TestClient(api.app).post("/v1/public/calls", json={})
    assert resp.status_code == 200
    assert resp.json()["maps"] == {"provider": "google", "key": "b-test"}


# 3. Flag google but no browser key -> leaflet
def test_3_maps_google_flag_without_browser_key_falls_back(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NK_MAP_PROVIDER", "google")
    client = TestClient(api.app)
    assert client.post("/v1/public/calls", json={}).json()["maps"] == {"provider": "leaflet", "key": ""}
    monkeypatch.setenv("GOOGLE_MAPS_BROWSER_KEY", "   ")
    assert client.post("/v1/public/calls", json={}).json()["maps"] == {"provider": "leaflet", "key": ""}


# 4. GOOGLE_MAPS_API_KEY=srv-secret -> never appears anywhere in response text, in any mode
@pytest.mark.parametrize(
    ("prov", "bkey"),
    [
        (None, None),
        ("google", None),
        ("google", "b-test"),
        ("leaflet", "b-test"),
    ],
)
def test_4_server_key_never_leaks_in_any_mode(
    monkeypatch: pytest.MonkeyPatch, prov: str | None, bkey: str | None
) -> None:
    monkeypatch.setenv("GOOGLE_MAPS_API_KEY", "srv-secret")
    if prov is not None:
        monkeypatch.setenv("NK_MAP_PROVIDER", prov)
    if bkey is not None:
        monkeypatch.setenv("GOOGLE_MAPS_BROWSER_KEY", bkey)
    resp = TestClient(api.app).post("/v1/public/calls", json={})
    assert resp.status_code == 200
    assert "srv-secret" not in resp.text


# 5. runtime.yaml alone with map_provider: google + browser key -> google (env unset)
def test_5_runtime_yaml_google_with_browser_key_and_no_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rt = tmp_path / "runtime.yaml"
    rt.write_text("geo:\n  map_provider: google\n", encoding="utf-8")
    monkeypatch.setattr(api, "RUNTIME_PATH", rt)
    api._runtime.cache_clear()
    monkeypatch.setenv("GOOGLE_MAPS_BROWSER_KEY", "b-test")

    client = TestClient(api.app)
    resp = client.post("/v1/public/calls", json={})
    assert resp.status_code == 200
    assert resp.json()["maps"] == {"provider": "google", "key": "b-test"}

    # Env override still takes precedence over runtime.yaml
    monkeypatch.setenv("NK_MAP_PROVIDER", "leaflet")
    assert client.post("/v1/public/calls", json={}).json()["maps"] == {"provider": "leaflet", "key": ""}


# 6. Card gps.place is None without Pin.place, and has attribution: "Google Maps" with it
def test_6_card_gps_place_none_and_with_attribution() -> None:
    loc = load_locale()
    r_gcc = CivicRouter().route("streetlight_out", "Tower Park")

    st = DraftState(call_id="map-6", consent=True, stage="collecting", rev=1, route=r_gcc)
    assert st.to_card_payload(loc)["gps"]["place"] is None

    st.form.pin = Pin(lat3=13.040, lon3=80.250, source="gps", acc_bucket="<=20")
    assert st.to_card_payload(loc)["gps"]["place"] is None

    hint = GeoHint("தேனாம்பேட்டை", "Teynampet", "Eldams Road", "எல்டாம்ஸ் சாலை", "600018")
    st.form.pin = Pin(lat3=13.040, lon3=80.250, source="gps", acc_bucket="<=20", place=hint)
    place = st.to_card_payload(loc)["gps"]["place"]
    assert place == {
        "name_en": "Teynampet",
        "name_ta": "தேனாம்பேட்டை",
        "route_en": "Eldams Road",
        "postal_code": "600018",
        "attribution": "Google Maps",
    }
    assert place["attribution"] == "Google Maps"
