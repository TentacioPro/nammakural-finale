"""Pass 4 full-draft tests (45-PASS-4-FULL-DRAFT-SPEC.md, P4-1 through P4-8)."""
from __future__ import annotations

from pathlib import Path
import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = REPO_ROOT / "data"


# ---------------------------------------------------------------------------
# P4-1: portal_forms.yaml seed + form_slots.yaml + forms loader
# ---------------------------------------------------------------------------


def test_forms_rules() -> None:
    from primitives.forms import FormSlots, Pin, ask_groups, load_forms, load_slots, missing, portal_form

    slots_doc = load_slots()
    never = set(slots_doc["never_collect"])
    assert {"name", "mobile", "otp", "email", "gender", "door_no", "home_address", "aadhaar"} <= never
    assert never.isdisjoint(slots_doc["slots"].keys())

    forms_doc = load_forms()
    cards = yaml.safe_load((DATA_DIR / "cards.yaml").read_text(encoding="utf-8")) or {}
    portals = forms_doc["portals"]

    for pid, raw in portals.items():
        if "same_as" in raw:
            assert raw["same_as"] in portals
            continue
        fields = raw["fields"]
        agent = raw["agent"]
        assert len(agent["ask"]) <= 4, f"{pid} has >4 ask groups: {agent['ask']}"

        field_keys = {f["id"] for f in fields} | {f["label_en"] for f in fields}
        personal_keys = {f["id"] for f in fields if f.get("personal")} | {
            f["label_en"] for f in fields if f.get("personal")
        }

        # No never_collect or personal:true field under ask, optional, fill, derive
        for grp in agent["ask"]:
            for sk in grp:
                assert sk not in never, f"{pid} ask contains never_collect {sk}"
                assert sk in slots_doc["slots"], f"{pid} ask slot {sk} missing from form_slots.yaml"
        for sk in agent.get("optional", []):
            assert sk not in never
            assert sk in slots_doc["slots"]

        for section in ("fill", "derive"):
            for target, src in (agent.get(section) or {}).items():
                assert target in field_keys, f"{pid} {section} target {target!r} missing from fields[]"
                assert target not in personal_keys, f"{pid} {section} targets personal field {target!r}"
                assert src.split(".")[0] not in never, f"{pid} {section} source {src!r} in never_collect"

        # Details textarea cap must equal cards.yaml details_cap when portal is in cards.yaml
        card_cfg = cards.get(pid)
        if card_cfg and "same_as" in card_cfg:
            card_cfg = cards[card_cfg["same_as"]]
        if card_cfg:
            det_targets = [t for t, s in (agent.get("fill") or {}).items() if s == "details"]
            assert det_targets, f"{pid} missing details fill target"
            det_field = next(f for f in fields if f["id"] == det_targets[0] or f["label_en"] == det_targets[0])
            assert det_field["max_len"] == card_cfg["details_cap"], (
                f"{pid} details max_len {det_field['max_len']} != cards.yaml {card_cfg['details_cap']}"
            )

    # Unknown portal falls back to [[issue], [landmark]]
    assert ask_groups("unknown_portal_xyz") == [["issue"], ["landmark"]]
    assert portal_form("tnpdcl_ccms") == portal_form("tnpdcl_minnagam")

    # missing() satisfies [street, location_pin] via street OR pin, and skips needs_review
    assert missing({"issue": "light out", "landmark": "Tower Park"}, None, "gcc_pgrs", set()) == ["street"]
    assert missing({"issue": "light out", "landmark": "Tower Park", "street": "5th Ave"}, None, "gcc_pgrs", set()) == []
    pin = Pin(lat3=13.085, lon3=80.210, source="gps", acc_bucket="<=20")
    assert missing({"issue": "light out", "landmark": "Tower Park"}, pin, "gcc_pgrs", set()) == []
    assert missing({"issue": "light out", "landmark": "Tower Park"}, None, "gcc_pgrs", {"street"}) == []
    fs = FormSlots()
    assert fs.values == {} and fs.pin is None and fs.attachments == {}


# ---------------------------------------------------------------------------
# P4-2: required slots from data (missing_slots reads portal_forms)
# ---------------------------------------------------------------------------


def test_missing_follows_route() -> None:
    from core.state import DraftState, load_locale
    from primitives.forms import Pin
    from primitives.routing import CivicRouter

    router, loc = CivicRouter(), load_locale()

    # GCC route with issue + landmark is still missing street until street OR pin
    r_gcc = router.route("streetlight_out", "Tower Park")
    assert r_gcc.portal_id == "gcc_pgrs"
    st = DraftState(call_id="p4-gcc", consent=True, stage="collecting")
    st.apply_extraction(issue="தெருவிளக்கு எரியல", landmark_spoken="Tower Park", route=r_gcc)
    assert [m["key"] for m in st.missing_slots(loc)] == ["street"]
    assert "ready_for_readback=True" not in st.to_talker_state_block()

    rev0 = st.rev
    changed = st.apply_extraction(extra={"street": "5th Avenue"})
    assert changed is True and st.rev == rev0 + 1
    assert st.form.values["street"] == "5th Avenue"
    assert st.missing_slots(loc) == []
    assert "ready_for_readback=True" in st.to_talker_state_block()

    # Pin also satisfies GCC [street, location_pin]
    st_pin = DraftState(call_id="p4-gcc-pin", consent=True, stage="collecting")
    st_pin.apply_extraction(issue="தெருவிளக்கு எரியல", landmark_spoken="Tower Park", route=r_gcc)
    st_pin.form.pin = Pin(lat3=13.085, lon3=80.210, source="gps", acc_bucket="<=20")
    assert st_pin.missing_slots(loc) == []

    # CMWSSB needs area, street, and duration
    r_w = router.route("drinking_water_supply", "Tower Park")
    assert r_w.portal_id == "cmwssb_gms"
    st_w = DraftState(call_id="p4-water", consent=True, stage="collecting")
    st_w.apply_extraction(issue="குடிநீர் வரல", landmark_spoken="Tower Park", route=r_w)
    assert [m["key"] for m in st_w.missing_slots(loc)] == ["area", "street", "duration"]

    # 2-ask rule moves street to needs_review and makes readback ready
    st2 = DraftState(call_id="p4-2ask", consent=True, stage="collecting")
    st2.apply_extraction(issue="தெருவிளக்கு எரியல", landmark_spoken="Tower Park", route=r_gcc)
    st2.asks["street"] = 2
    st2.needs_review.add("street")
    assert st2.missing_slots(loc) == []
    assert "ready_for_readback=True" in st2.to_talker_state_block()


# ---------------------------------------------------------------------------
# P4-3: verifier extracts street, area from data + duration_days
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_verifier_extra_keys(tmp_path: Path) -> None:
    from core.state import DraftState
    from core.verifier import SidecarVerifier
    from primitives.dedup_store import DedupStore
    from primitives.draft_store import SQLiteDraftStore
    from primitives.routing import CivicRouter

    st = DraftState(call_id="p4-v1", consent=True, stage="collecting")
    cards: list[dict] = []

    async def _pub(c: dict) -> None:
        cards.append(c)

    v = SidecarVerifier(
        state=st,
        router=CivicRouter(),
        store=SQLiteDraftStore(tmp_path / "d.db"),
        dedup=DedupStore(tmp_path / "d.db"),
        publish_card=_pub,
        api_key="fake",
    )
    assert '"street"' in v._prompt and '"area"' in v._prompt

    async def _stub(_text: str) -> dict:
        return {
            "issue": "குடிநீர் வரல",
            "landmark_spoken": "டவர் பார்க்",
            "duration": "மூணு நாளா",
            "intent_id": "drinking_water_supply",
            "district_hint": None,
            "street": "5th Avenue",
            "area": "Anna Nagar",
        }

    v._extract = _stub  # type: ignore[method-assign]
    await v.process_one("அண்ணா நகர் 5th Avenue டவர் பார்க் பக்கத்துல மூணு நாளா குடிநீர் வரல")
    assert st.form.values["street"] == "5th Avenue"
    assert st.form.values["area"] == "Anna Nagar"
    assert st.rev == 1
    assert st.missing_slots() == []
    await v._client.aclose()


@pytest.mark.asyncio
async def test_confirming_question_no_bump_extra(tmp_path: Path) -> None:
    from core.state import DraftState
    from core.verifier import SidecarVerifier
    from primitives.dedup_store import DedupStore
    from primitives.draft_store import SQLiteDraftStore
    from primitives.routing import CivicRouter

    router = CivicRouter()
    st = DraftState(call_id="p4-v2", consent=True, stage="confirming", rev=2, readback_rev=2, confirmations=1)
    st.apply_extraction(
        issue="தெருவிளக்கு எரியல",
        landmark_spoken="டவர் பார்க்",
        route=router.route("streetlight_out", "Tower Park"),
        extra={"street": "5th Avenue", "area": "Anna Nagar"},
    )
    st.stage, st.rev, st.readback_rev, st.confirmations = "confirming", 2, 2, 1

    async def _pub(_c: dict) -> None:
        pass

    v = SidecarVerifier(
        state=st,
        router=router,
        store=SQLiteDraftStore(tmp_path / "d2.db"),
        dedup=DedupStore(tmp_path / "d2.db"),
        publish_card=_pub,
        api_key="fake",
    )

    async def _reword(_text: str) -> dict:
        return {"street": "Fifth Avenue Road", "area": "Anna Nagar West"}

    v._extract = _reword  # type: ignore[method-assign]
    await v.process_one("இப்போ எங்க போய் submit பண்றது?", enqueued_stage="confirming")
    assert st.rev == 2
    assert st.confirmations == 1
    assert st.form.values["street"] == "5th Avenue"
    await v._client.aclose()


def test_duration_days() -> None:
    from primitives.forms import parse_duration_days

    assert parse_duration_days("மூணு நாளா") == 3
    assert parse_duration_days("ஒரு வாரமா") == 7
    assert parse_duration_days("2 days") == 2
    assert parse_duration_days("ரொம்ப நாளா") is None
    assert parse_duration_days("") is None


# ---------------------------------------------------------------------------
# P4-4: typed text is a full caller turn
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_typed_before_consent_not_kept(tmp_path: Path) -> None:
    from tests.test_pass2_guards import _make_agent

    agent, _sess, verifier, _st, _c, _d = _make_agent(tmp_path, stage="consent", consent=False)
    r1 = await agent.handle_control_rpc({"action": "text", "text": "அண்ணா நகர்ல தெருவிளக்கு எரியல"})
    assert r1["ok"] is True
    assert verifier.enqueued == []
    assert agent.state.turns == []
    assert agent.state.issue_spoken == ""

    agent._last_typed_at = None  # allow next typed turn immediately in test
    r2 = await agent.handle_control_rpc({"action": "text", "text": "ஆமா"})
    assert r2["ok"] is True
    assert agent.state.consent is True
    assert agent.state.stage == "collecting"
    assert verifier.enqueued == []
    assert agent.state.issue_spoken == ""
    assert agent.state.landmark_spoken == ""


@pytest.mark.asyncio
async def test_typed_yes_grants_consent(tmp_path: Path) -> None:
    from tests.test_pass2_guards import _make_agent

    agent, _sess, _v, _st, _c, _d = _make_agent(tmp_path, stage="consent", consent=False)
    res = await agent.handle_control_rpc({"action": "text", "text": "ஆமா சம்மதம்"})
    assert res["ok"] is True
    assert agent.state.consent is True
    assert agent.state.stage == "collecting"
    assert agent.state.turns == []  # consent turn itself preceded consent grant


@pytest.mark.asyncio
async def test_typed_phone_scrubbed(tmp_path: Path) -> None:
    from tests.test_pass2_guards import _make_agent

    agent, _sess, verifier, _st, _c, _d = _make_agent(tmp_path, stage="collecting", consent=True)
    events: list[tuple[str, dict]] = []
    agent.metrics.event = lambda name, **kw: events.append((name, kw))

    res = await agent.handle_control_rpc({"action": "text", "text": "என் நம்பர் 9840123456 டவர் பார்க் லைட் எரியல"})
    assert res["ok"] is True
    assert len(agent.state.turns) == 1
    assert agent.state.turns[0]["source"] == "typed"
    assert "9840123456" not in agent.state.turns[0]["text"]
    assert verifier.enqueued and "9840123456" not in verifier.enqueued[-1]
    typed_ev = [kw for n, kw in events if n == "typed_turn"]
    assert typed_ev and set(typed_ev[0].keys()) == {"chars"}


@pytest.mark.asyncio
async def test_typed_too_long(tmp_path: Path) -> None:
    from tests.test_pass2_guards import _make_agent

    agent, _sess, verifier, _st, _c, _d = _make_agent(tmp_path, stage="collecting", consent=True)
    res_long = await agent.handle_control_rpc({"action": "text", "text": "அ" * 401})
    assert res_long == {"ok": False, "reason": "too_long"}
    assert verifier.enqueued == []

    # Also check min_interval_s rate limit (too_fast)
    r_ok = await agent.handle_control_rpc({"action": "text", "text": "வந்து"})  # trailing hesitation must NOT hold
    assert r_ok["ok"] is True
    assert agent._held_hesitation == ""
    r_fast = await agent.handle_control_rpc({"action": "text", "text": "டவர் பார்க்"})
    assert r_fast == {"ok": False, "reason": "too_fast"}


@pytest.mark.asyncio
async def test_typed_confirmation(tmp_path: Path) -> None:
    from tests.test_pass2_guards import _make_agent

    agent, _sess, _v, _st, _c, _d = _make_agent(tmp_path, stage="confirming", consent=True)
    agent.state.rev = agent.state.readback_rev = 1
    agent.state.issue_spoken = "தெருவிளக்கு எரியல"
    agent.state.landmark_spoken = "டவர் பார்க்"

    r1 = await agent.handle_control_rpc({"action": "text", "text": "ஆமா உறுதி"})
    assert r1["ok"] is True
    assert agent.state.confirmations == 1
    assert agent.state.screen_confirm_used is False  # counts as caller's own words, not screen tap


@pytest.mark.asyncio
async def test_typed_during_speech_interrupts(tmp_path: Path) -> None:
    from tests.test_pass2_guards import _make_agent

    agent, sess, _v, _st, _c, _d = _make_agent(tmp_path, stage="collecting", consent=True)
    interrupted: list[bool] = []
    sess.interrupt = lambda: interrupted.append(True)
    agent.agent_speaking = True

    res = await agent.handle_control_rpc({"action": "text", "text": "5th Avenue"})
    assert res["ok"] is True
    assert interrupted == [True]


# ---------------------------------------------------------------------------
# P4-5: map pin over nk.control gps fills location (zero raw coords stored/logged)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_gps_before_consent_refused(tmp_path: Path) -> None:
    from tests.test_pass2_guards import _make_agent

    agent, _sess, _v, _st, _c, _d = _make_agent(tmp_path, stage="consent", consent=False)
    res = await agent.handle_control_rpc(
        {"action": "gps", "lat3": 13.085, "lon3": 80.210, "lat": 13.08512, "lon": 80.21014, "acc_m": 15, "source": "gps"}
    )
    assert res["ok"] is False
    assert agent.state.form.pin is None


@pytest.mark.asyncio
async def test_gps_outside_tn_refused(tmp_path: Path) -> None:
    from tests.test_pass2_guards import _make_agent

    agent, _sess, _v, _st, _c, _d = _make_agent(tmp_path, stage="collecting", consent=True)
    # New Delhi coords outside TN bbox
    res = await agent.handle_control_rpc(
        {"action": "gps", "lat3": 28.614, "lon3": 77.209, "lat": 28.61393, "lon": 77.20902, "acc_m": 12, "source": "gps"}
    )
    assert res["ok"] is False
    assert agent.state.form.pin is None


@pytest.mark.asyncio
async def test_gps_fills_location_group(tmp_path: Path) -> None:
    from primitives.routing import CivicRouter
    from tests.test_pass2_guards import _make_agent

    agent, _sess, _v, _st, cards, _d = _make_agent(tmp_path, stage="collecting", consent=True)
    r_gcc = CivicRouter().route("streetlight_out", "Tower Park")
    agent.state.apply_extraction(issue="தெருவிளக்கு எரியல", landmark_spoken="டவர் பார்க்", route=r_gcc)
    assert [m["key"] for m in agent.state.missing_slots()] == ["street"]

    res = await agent.handle_control_rpc(
        {"action": "gps", "lat3": 13.085, "lon3": 80.210, "lat": 13.08505, "lon": 80.21012, "acc_m": 18, "source": "gps"}
    )
    assert res["ok"] is True
    assert agent.state.form.pin is not None
    assert agent.state.form.pin.lat3 == 13.085 and agent.state.form.pin.lon3 == 80.210
    assert agent.state.form.pin.acc_bucket == "<=20"
    assert agent.state.missing_slots() == []
    assert "pin=shared" in agent.state.to_talker_state_block()
    assert cards and cards[-1]["gps"]["ask"] is False


@pytest.mark.asyncio
async def test_gps_snap_sets_place_not_landmark(tmp_path: Path) -> None:
    from tests.test_pass2_guards import _make_agent

    agent, _sess, _v, _st, _c, _d = _make_agent(tmp_path, stage="collecting", consent=True)
    agent.state.apply_extraction(issue="தெருவிளக்கு எரியல", landmark_spoken="என் வீட்டு பக்கத்துல")
    assert agent.state.route.resolved is False

    # Within 150m of Tower Park (13.085, 80.2101)
    res = await agent.handle_control_rpc(
        {"action": "gps", "lat3": 13.085, "lon3": 80.210, "lat": 13.08502, "lon": 80.21011, "acc_m": 15, "source": "gps"}
    )
    assert res["ok"] is True and res["snapped"] is True
    assert agent.state.landmark_spoken == "என் வீட்டு பக்கத்துல"  # S13: never overwritten
    assert agent.state.route.resolved is True
    assert agent.state.route.place is not None and agent.state.route.place.lgd_code == "252294"
    assert "near=Tower Park" in agent.state.to_talker_state_block()


@pytest.mark.asyncio
async def test_gps_no_snap_keeps_portal_fallback(tmp_path: Path) -> None:
    from tests.test_pass2_guards import _make_agent

    agent, _sess, _v, _st, cards, _d = _make_agent(tmp_path, stage="collecting", consent=True)
    agent.state.apply_extraction(issue="தெருவிளக்கு எரியல", landmark_spoken="ஏதோ ஒரு தெரு")
    # Valid TN spot far from any curated landmark (e.g. Chengalpattu area)
    res = await agent.handle_control_rpc(
        {"action": "gps", "lat3": 12.682, "lon3": 79.984, "lat": 12.68214, "lon": 79.98421, "acc_m": 85, "source": "drag"}
    )
    assert res["ok"] is True and res["snapped"] is False
    assert agent.state.form.pin is not None and agent.state.form.pin.acc_bucket == "<=100"
    assert agent.state.route.resolved is False
    assert "pin=shared near=none" in agent.state.to_talker_state_block()
    assert cards


@pytest.mark.asyncio
async def test_no_raw_coords_anywhere(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    import json, logging, re
    from core.metrics import MetricsLogger
    from primitives.draft_store import SQLiteDraftStore
    from tests.test_pass2_guards import _make_agent

    caplog.set_level(logging.DEBUG)
    agent, _sess, verifier, store, _c, _d = _make_agent(tmp_path, stage="collecting", consent=True)
    metrics_path = tmp_path / "metrics.jsonl"
    agent.metrics = MetricsLogger(metrics_path, agent.firewall, agent.state)
    agent.state.apply_extraction(issue="தெருவிளக்கு எரியல", landmark_spoken="டவர் பார்க்")

    # Send 5-decimal raw coordinates
    res = await agent.handle_control_rpc(
        {"action": "gps", "lat3": 13.085, "lon3": 80.210, "lat": 13.08547, "lon": 80.21063, "acc_m": 15, "source": "gps"}
    )
    assert res["ok"] is True
    # Persist to SQLite store
    rec = store.get_or_create(agent.state.call_id)
    store.save_revision(rec.draft_id, agent.state.rev, agent.state.to_draft_payload(), sealed=True)

    raw_re = re.compile(r"\b(?:[89]|1[0-4]|7[6-9]|8[01])\.\d{4,}\b")
    metrics_txt = metrics_path.read_text(encoding="utf-8") if metrics_path.exists() else ""
    assert '"name": "pin"' in metrics_txt
    assert not raw_re.search(metrics_txt), f"Raw coords in metrics.jsonl: {metrics_txt}"
    stored = json.dumps(store.get(agent.state.call_id).payload, ensure_ascii=False)
    assert not raw_re.search(stored), f"Raw coords in draft store: {stored}"
    logs_txt = "\n".join(r.getMessage() for r in caplog.records)
    assert not raw_re.search(logs_txt), f"Raw coords in logs: {logs_txt}"


def test_card_gps_ask_only_after_consent() -> None:
    from core.state import DraftState
    from primitives.routing import CivicRouter

    r_gcc = CivicRouter().route("streetlight_out", "Tower Park")
    st_pre = DraftState(call_id="p4-g1", consent=False, stage="consent", route=r_gcc)
    assert st_pre.to_card_payload()["gps"]["ask"] is False

    st_col = DraftState(call_id="p4-g2", consent=True, stage="collecting", route=r_gcc)
    assert st_col.to_card_payload()["gps"]["ask"] is True

    st_punal = DraftState(call_id="p4-g3", consent=True, stage="collecting", route=CivicRouter().route("drinking_water_supply", "Salem"))
    assert st_punal.to_card_payload()["gps"]["ask"] is True






# ---------------------------------------------------------------------------
# P4-6: copy card carries every portal field, pin, and attach reminder
# ---------------------------------------------------------------------------


def _sealed(portal_intent: str, landmark: str, call_id: str, **extra: str):
    from core.state import DraftState
    from primitives.forms import Pin
    from primitives.routing import CivicRouter

    route = CivicRouter().route(portal_intent, landmark)
    st = DraftState(call_id=call_id, consent=True, stage="sealed", draft_id="DRAFT-P4", rev=1)
    st.apply_extraction(issue="தெருவிளக்கு எரியல", landmark_spoken=landmark, route=route, extra=extra or None)
    return st, Pin


def test_card_fields_follow_portal_order() -> None:
    from core.state import load_locale
    from primitives.forms import load_forms

    st, Pin = _sealed("streetlight_out", "Tower Park", "p4-order", street="5th Avenue")
    st.form.pin = Pin(lat3=13.085, lon3=80.210, source="gps", acc_bucket="<=20")
    cp = st.to_card_payload(load_locale())["copy"]
    portal_ids = [f["id"] for f in load_forms()["portals"]["gcc_pgrs"]["fields"]]
    keys = [f["key"] for f in cp["fields"]]
    assert keys == ["pac-input", "pin", "streetName", "landmark", "specificComplaintType", "specificComplaintSubType", "details"]
    idx = [portal_ids.index({"pin": "latitude_field", "details": "specificComplaintDetails"}.get(k, k)) for k in keys]
    assert idx == sorted(idx)
    assert [f["n"] for f in cp["fields"]] == list(range(1, len(keys) + 1))
    assert {f["of"] for f in cp["fields"]} == {len(keys)}


def test_field_kinds() -> None:
    from core.state import load_locale
    from primitives.forms import load_forms

    for intent, lm in (("streetlight_out", "Tower Park"), ("drinking_water_supply", "Tower Park"), ("live_wire_fallen_pole", "Anna Arch")):
        st, Pin = _sealed(intent, lm, f"p4-kind-{intent}", street="5th Avenue", area="Anna Nagar")
        st.form.pin = Pin(lat3=13.085, lon3=80.210, source="gps", acc_bucket="<=20")
        st.duration = "மூணு நாளா"
        cp = st.to_card_payload(load_locale())["copy"]
        types = {f["id"]: f["type"] for f in load_forms()["portals"][cp["portal_id"].replace("tnpdcl_ccms", "tnpdcl_minnagam")]["fields"]}
        for f in cp["fields"]:
            assert f.get("kind") in ("pick", "text", "pin"), f
            if f["key"] == "pin":
                assert f["kind"] == "pin"
            elif f["key"] == "details":
                assert f["kind"] == "text"
            else:
                assert f["kind"] == ("pick" if types[f["key"]] in ("enum", "dynamic_enum") else "text")


def test_copy_all_lines() -> None:
    from core.state import load_locale

    st, Pin = _sealed("streetlight_out", "Tower Park", "p4-copyall", street="5th Avenue")
    st.form.pin = Pin(lat3=13.085, lon3=80.210, source="gps", acc_bucket="<=20")
    cp = st.to_card_payload(load_locale())["copy"]
    lines = cp["copy_all"].splitlines()
    assert len(lines) == len([f for f in cp["fields"] if f["kind"] in ("text", "pick")])
    assert all(": " in ln for ln in lines)
    low = cp["copy_all"].lower()
    for bad in ("name:", "mobile", "otp", "gender", "13.085"):
        assert bad not in low
    assert cp["pin"]["lat3"] == 13.085 and "google.com/maps" in cp["pin"]["map_url"]


def test_details_cap_with_street_area() -> None:
    from core.state import load_locale

    long_issue = "தெருவிளக்கு எரியவில்லை இருட்டாக உள்ளது " * 20
    for intent, cap in (("streetlight_out", 400), ("drinking_water_supply", 200)):
        st, _pin = _sealed(intent, "டவர் பார்க்", f"p4-cap-{intent}", street="5th Avenue", area="Anna Nagar")
        st.issue_spoken, st.duration = long_issue, "மூணு நாளா"
        cp = st.to_card_payload(load_locale())["copy"]
        assert len(cp["details"]) <= cap == cp["details_cap"]
        assert "டவர் பார்க்" in cp["details"] and "5th Avenue" in cp["details"]
        assert cp["details"].endswith("…")
    gcc = _sealed("streetlight_out", "Tower Park", "p4-cap-sub", street="5th Avenue")[0].to_card_payload(load_locale())["copy"]
    assert "Non burning of Street lights" in gcc["details"]


def test_card_has_no_personal_keys() -> None:
    from core.state import load_locale
    from primitives.forms import load_slots

    never = set(load_slots()["never_collect"])

    def walk(o, path=""):
        if isinstance(o, dict):
            for k, v in o.items():
                assert str(k).lower() not in never, f"{path}/{k}"
                walk(v, f"{path}/{k}")
        elif isinstance(o, list):
            for i in o:
                walk(i, path)

    for intent, lm in (("streetlight_out", "Tower Park"), ("drinking_water_supply", "Tower Park"), ("live_wire_fallen_pole", "Anna Arch")):
        st, _pin = _sealed(intent, lm, f"p4-pers-{intent}")
        cp = st.to_card_payload(load_locale())["copy"]
        walk(cp)
        assert cp["citizen_fields"], "citizen line must list what the citizen adds on the portal"
        assert not any(f["key"] in never for f in cp["fields"])


@pytest.mark.asyncio
async def test_attach_counts_only(tmp_path: Path) -> None:
    from tests.test_pass2_guards import _make_agent

    agent, _s, _v, _st, cards, _d = _make_agent(tmp_path, stage="collecting", consent=True)
    res = await agent.handle_control_rpc({"action": "attach", "kinds": {"photo": 2, "pdf": 1, "IMG_0001.jpg": 1, "evil": 5}, "names": ["a.jpg"]})
    assert res["ok"] is True
    assert agent.state.form.attachments == {"photo": 2, "pdf": 1}
    assert "IMG_0001" not in str(agent.state.to_draft_payload()) and "a.jpg" not in str(agent.state.to_draft_payload())
    agent.state.stage = "sealed"
    assert agent.state.to_card_payload(agent.locale)["copy"]["attach"]["have"] == {"photo": 2, "pdf": 1}


@pytest.mark.asyncio
async def test_attach_before_consent_refused(tmp_path: Path) -> None:
    from tests.test_pass2_guards import _make_agent

    agent, _s, _v, _st, _c, _d = _make_agent(tmp_path, stage="consent", consent=False)
    res = await agent.handle_control_rpc({"action": "attach", "kinds": {"photo": 1}})
    assert res["ok"] is False
    assert agent.state.form.attachments == {}


# ---------------------------------------------------------------------------
# P4-7: read-back names office and zone (plus street and map-pin note)
# ---------------------------------------------------------------------------


def test_readback_office_zone() -> None:
    from core.state import DraftState, load_locale
    from primitives.forms import Pin
    from primitives.routing import CivicRouter

    loc, router = load_locale(), CivicRouter()

    # A spoken place without a pin keeps the civic office, known zone and street.
    r_gcc = router.route("streetlight_out", "Tower Park")
    st = DraftState(call_id="p4-rb1", consent=True, stage="confirming", rev=1)
    st.apply_extraction(issue="தெருவிளக்கு எரியல", landmark_spoken="டவர் பார்க்", route=r_gcc, extra={"street": "5th Avenue"})
    rb = st.build_readback_text(loc)
    assert "சென்னை மாநகராட்சி" in rb
    assert "Zone 08" in rb
    assert "5th Avenue" in rb
    assert "Ward" not in rb and "வார்டு" not in rb
    assert rb.endswith("சரியா?")

    st.form.pin = Pin(lat3=13.085, lon3=80.210, source="gps", acc_bucket="<=20")
    pinned = st.build_readback_text(loc)
    assert loc["card_text"]["pin_readback_ta"] in pinned
    assert "Zone 08" not in pinned and "5th Avenue" not in pinned

    # Unresolved -> office only, no zone
    r_un = router.route("streetlight_out", "KTC Nagar")
    st_un = DraftState(call_id="p4-rb2", consent=True, stage="confirming", rev=1)
    st_un.apply_extraction(issue="தெருவிளக்கு எரியல", landmark_spoken="KTC Nagar", route=r_un)
    rb_un = st_un.build_readback_text(loc)
    assert "முதல்வர் உதவி மையம் 1100" in rb_un
    assert "Zone" not in rb_un
    assert "Ward" not in rb_un and "வார்டு" not in rb_un


# ---------------------------------------------------------------------------
# P4-7b: route-only and sealed card text shows no internal labels
# ---------------------------------------------------------------------------


def test_card_text_no_internal_labels() -> None:
    from core.state import DraftState, load_locale
    from primitives.drafts import load_cards
    from primitives.routing import CivicRouter, RouteDecision

    loc, router = load_locale(), CivicRouter()
    cards = load_cards()
    portal_ids = set((loc.get("portals") or {}).keys()) | set(cards.keys())
    forbidden = {"draft route", "pgrs", "otp", "captcha", "contract_id"} | {p.lower() for p in portal_ids}

    for pid in list(cards.keys()) + ["cm_helpline_1100", "twad_punal"]:
        pname, purl, helpline = (loc.get("portals") or {})[pid]
        route = RouteDecision(
            intent_id="streetlight_out", portal_id=pid, portal_name=pname, portal_url=purl,
            helpline=helpline, department="Street Light", district="Chennai", zone="Zone 08", resolved=True,
        )
        for stage in ("collecting", "sealed"):
            st = DraftState(call_id=f"p4-7b-{pid}-{stage}", consent=True, stage=stage, draft_id="D-7B", rev=1)
            st.apply_extraction(issue="தெருவிளக்கு எரியல", landmark_spoken="டவர் பார்க்", route=route)
            card = st.to_card_payload(loc)
            citizen_strings: list[str] = [str(card.get("subject_ta") or "")]
            for f in card.get("facts") or []:
                citizen_strings.extend([str(f.get("label_ta") or ""), str(f.get("label_en") or ""), str(f.get("value") or "")])
            if card.get("submission"):
                citizen_strings.append(str(card["submission"].get("note_ta") or ""))
            if card.get("copy"):
                cp = card["copy"]
                citizen_strings.extend([str(cp.get("headline") or ""), str(cp.get("keep_ready") or ""), str(cp.get("whatsapp_menu_hint") or "")])
                citizen_strings.extend(str(v) for v in (cp.get("buttons") or {}).values())
                for rf in cp.get("fields") or []:
                    citizen_strings.extend([str(rf.get("label") or ""), str(rf.get("value") or "")])
            for s in citizen_strings:
                low = s.lower()
                for bad in forbidden:
                    assert bad not in low, f"Internal label {bad!r} leaked in {pid}/{stage}: {s!r}"


@pytest.mark.asyncio
async def test_2ask_rule_tracks_portal_missing_slots_in_talker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from livekit.agents import llm
    from livekit.agents.voice import Agent, ModelSettings
    from primitives.routing import CivicRouter
    from tests.test_pass2_guards import _make_agent

    agent, _s, _v, _st, _c, _d = _make_agent(tmp_path, stage="collecting", consent=True)
    r_gcc = CivicRouter().route("streetlight_out", "Tower Park")
    agent.state.apply_extraction(issue="தெருவிளக்கு எரியல", landmark_spoken="டவர் பார்க்", route=r_gcc)
    assert [m["key"] for m in agent.state.missing_slots()] == ["street"]

    async def _ask_street(_self, _ctx, _tools, _ms):
        yield "தெரு பெயர் சொல்ல முடியுமா?"

    monkeypatch.setattr(Agent.default, "llm_node", _ask_street)
    ctx = llm.ChatContext()
    ctx.add_message(role="user", content="சரி")
    _ = [ch async for ch in agent.llm_node(ctx, [], ModelSettings())]
    assert agent._missing_at_last_reply == {"street"}

    # Two non-street turns move street to needs_review so read-back becomes ready
    await agent.on_user_turn_completed(ctx, llm.ChatMessage(role="user", content=["அங்கே இருட்டா இருக்கு"]))
    assert agent.state.asks["street"] == 1
    _ = [ch async for ch in agent.llm_node(ctx, [], ModelSettings())]
    await agent.on_user_turn_completed(ctx, llm.ChatMessage(role="user", content=["படிச்சு காட்டுங்க"]))
    assert agent.state.asks["street"] == 2
    assert "street" in agent.state.needs_review
    assert agent.state.missing_slots() == []


def test_typed_turn_metrics_has_zero_null_fields(tmp_path: Path) -> None:
    import json, time
    from types import SimpleNamespace
    from core.metrics import MetricsLogger, validate_metrics_rows
    from core.state import DraftState
    from primitives.privacy_firewall import PrivacyConfig, PrivacyFirewall

    st = DraftState(call_id="p4-m1", consent=True, stage="collecting")
    mp = tmp_path / "metrics.jsonl"
    ml = MetricsLogger(mp, PrivacyFirewall(PrivacyConfig()), st)
    now = time.time()
    ml.note_stt_turn_timing(speech_end_at=now, final_at=now)
    ml.log_user_message(SimpleNamespace(id="u1", role="user", type="message", text_content="5th Avenue", metrics={}))
    ml.on_conversation_item_added(
        SimpleNamespace(
            item=SimpleNamespace(
                id="a1", role="assistant", type="message", text_content="சரி", interrupted=False,
                metrics={"started_speaking_at": now + 0.5, "stopped_speaking_at": now + 1.2, "llm_node_ttft": 0.2, "llm_node_ttfs": 0.3, "llm_node_tps": 50.0, "tts_node_ttfb": 0.1, "playback_latency": 0.05},
            )
        )
    )
    rows = [json.loads(l) for l in mp.read_text(encoding="utf-8").splitlines() if l.strip()]
    assert validate_metrics_rows(rows) == []


# ---------------------------------------------------------------------------
# P4-9b: corporation routes keyed by LGD code (gap 1 in 46-COVERAGE.md)
# ---------------------------------------------------------------------------


def test_corporation_routing_by_lgd() -> None:
    import json
    from core.state import DraftState, load_locale
    from primitives.routing import CivicRouter

    router, loc = CivicRouter(), load_locale()
    ir = json.loads((DATA_DIR / "intent_routing.json").read_text(encoding="utf-8"))
    lgd = json.loads((DATA_DIR / "tn_lgd_local_bodies.json").read_text(encoding="utf-8"))

    corp_intents = [
        it["intent"]
        for it in ir["intents"]
        if any(
            r.get("area_type") == "corporation"
            and any(c.get("contract_id") == "ccmc_grievance" for c in r.get("channels", []))
            for r in it["routes"]
        )
    ]
    assert len(corp_intents) == 12

    corps = sorted((b for b in lgd["local_bodies"] if b.get("kind") == "corporation"), key=lambda x: x["name_en"])
    assert len(corps) == 23

    expected_urls = {
        "ccmc_grievance": "https://grievance.smartccmc.com/Public/Newgrievance.aspx",
        "ulb_madurai": "https://maduraipublic.grievancecell.org/",
        "ulb_trichy": "https://trichypublic.grievancecell.org/",
    }
    gcc_expected = {
        "drinking_water_supply": "cmwssb_gms",
        "drainage_sewage_overflow": "cmwssb_gms",
    }
    other_non_1100 = {
        "drinking_water_supply": "twad_punal",
        "fallen_dangerous_tree": "tnpdcl_minnagam",
    }

    table_rows: list[str] = []
    for c in corps:
        code, name = c["lgd_code"], c["name_en"]
        seen_portals: dict[str, str] = {}
        for intent_id in corp_intents:
            dec = router.route(intent_id, name)
            assert dec.place is not None and dec.place.lgd_code == code, f"{name}/{intent_id}: lgd={dec.place}"
            if code == "252653":
                exp = "ccmc_grievance"
            elif code == "252889":
                exp = "ulb_madurai"
            elif code == "252749":
                exp = "ulb_trichy"
            elif code == "252294":
                exp = gcc_expected.get(intent_id, "gcc_pgrs")
            else:
                exp = other_non_1100.get(intent_id, "cm_helpline_1100")
            assert dec.portal_id == exp, f"{code} {name} / {intent_id}: got {dec.portal_id!r}, expected {exp!r}"
            seen_portals[intent_id] = dec.portal_id

            st = DraftState(call_id=f"p4-9b-{code}-{intent_id}", consent=True, stage="sealed", draft_id="D-9B", rev=1)
            st.apply_extraction(issue="தெருவிளக்கு எரியல", landmark_spoken=name, route=dec)
            card = st.to_card_payload(loc)
            if code != "252653":
                assert "smartccmc" not in dec.how_to_submit.lower(), f"{code} {name} leaked smartccmc in how_to_submit"
                assert "smartccmc" not in json.dumps(card, ensure_ascii=False).lower(), (
                    f"{code} {name} leaked smartccmc in card"
                )
            if dec.portal_id in expected_urls:
                assert card["copy"] is not None and len(card["copy"]["details"]) > 0, f"{dec.portal_id} must show draft (B7)"
                assert card["submission"] is not None
                assert card["submission"]["portal"] == expected_urls[dec.portal_id]
                assert card["submission"]["helpline"] == ""
                assert card["submission"]["note_ta"] and "  " not in card["submission"]["note_ta"]

        uniq = sorted(set(seen_portals.values()))
        table_rows.append(
            f"{code} | {name:27s} | default={seen_portals['streetlight_out']:16s} | "
            f"water={seen_portals['drinking_water_supply']:14s} | tree={seen_portals['fallen_dangerous_tree']:15s} | all={uniq}"
        )

    print("\n=== Per-corporation routing table (23 corporations x 12 corporation intents) ===")
    for row in table_rows:
        print(row)


# ---------------------------------------------------------------------------
# P4-9: portal_forms.yaml from Gemini P10 (45 §7.3)
# ---------------------------------------------------------------------------


def test_p10_every_required_accounted() -> None:
    from primitives.forms import load_forms

    portals = load_forms()["portals"]
    for pid, raw in portals.items():
        if "same_as" in raw:
            continue
        agent = raw["agent"]
        covered = set((agent.get("fill") or {}).keys()) | set((agent.get("derive") or {}).keys())
        unmapped = agent.get("unmapped") or {}
        assert isinstance(unmapped, dict), f"{pid} agent.unmapped must be a dict"
        for f in raw["fields"]:
            if f.get("required") in (True, "conditional") and not f.get("personal"):
                fid = f["id"]
                assert fid in covered or (fid in unmapped and str(unmapped[fid]).strip()), (
                    f"{pid}.{fid} (required={f['required']}, personal=False) missing from fill/derive/unmapped"
                )


def test_p10_evidence() -> None:
    from primitives.forms import load_forms

    doc = load_forms()
    assert doc.get("retrieved_by") == "gemini-tasks P10 + hub check 2026-12-09"
    for pid, raw in doc["portals"].items():
        if "same_as" in raw:
            continue
        assert raw["access"].get("evidence"), f"{pid} access.evidence is empty"
        for f in raw["fields"]:
            ev = f.get("evidence")
            assert isinstance(ev, list), f"{pid}.{f['id']} evidence must be a list"
            if not ev:
                assert "not re-checked" in str(f.get("note") or "").lower(), (
                    f"{pid}.{f['id']} has empty evidence without 'not re-checked' note"
                )


def test_p10_gcc_landmark_not_filled() -> None:
    from primitives.forms import load_forms

    gcc_fill = load_forms()["portals"]["gcc_pgrs"]["agent"]["fill"]
    assert gcc_fill.get("landmark") == "landmark"  # P6-7 / F51: offer GCC Landmark copy field
    assert gcc_fill.get("pac-input") == "landmark"


def test_p10_routed_only() -> None:
    from core.state import load_locale
    from primitives.drafts import load_cards
    from primitives.forms import load_forms

    loc_portals = set((load_locale().get("portals") or {}).keys())
    route_only = {k for k, v in load_cards().items() if isinstance(v, dict) and v.get("route_only")}
    form_portals = set(load_forms()["portals"].keys())
    assert form_portals <= loc_portals
    assert form_portals.isdisjoint(route_only)
    for bad_prefix in ("ulb_", "tnrd_", "whatsapp_", "ccmc_"):
        assert not any(p.startswith(bad_prefix) for p in form_portals), f"Forbidden portal in portal_forms: {form_portals}"
    assert form_portals == {"gcc_pgrs", "cmwssb_gms", "tnpdcl_minnagam", "tnpdcl_ccms", "twad_punal", "cm_helpline_1100"}


def test_duration_today_is_one() -> None:
    from primitives.forms import parse_duration_days

    assert parse_duration_days("இன்னைக்கு") == 1
    assert parse_duration_days("today") == 1


# ---------------------------------------------------------------------------
# P4-5b: offer the pin when the portal has a geo fill (CMWSSB complLocation)
# ---------------------------------------------------------------------------


def test_offer_gps_cmwssb() -> None:
    from core.state import DraftState
    from primitives.forms import Pin, offer_gps
    from primitives.routing import CivicRouter

    router = CivicRouter()
    r_cmwssb = router.route("drinking_water_supply", "Tower Park")
    assert r_cmwssb.portal_id == "cmwssb_gms"
    st = DraftState(call_id="p4-5b-w", consent=True, stage="collecting", route=r_cmwssb)
    assert offer_gps(st) is True
    assert st.to_card_payload()["gps"]["ask"] is True
    st.form.pin = Pin(lat3=13.085, lon3=80.210, source="gps", acc_bucket="<=20")
    assert offer_gps(st) is False

    # GCC and TWAD both accept an on-screen pin for their place requirements.
    st_gcc = DraftState(call_id="p4-5b-g", consent=True, stage="collecting", route=router.route("streetlight_out", "Tower Park"))
    assert offer_gps(st_gcc) is True
    st_punal = DraftState(call_id="p4-5b-p", consent=True, stage="collecting", route=router.route("drinking_water_supply", "Salem"))
    assert st_punal.route.portal_id == "twad_punal"
    assert offer_gps(st_punal) is True


# ---------------------------------------------------------------------------
# P4-6 (P10-aligned): address_line, intent_map.*, per-portal details_template
# ---------------------------------------------------------------------------


def test_gcc_details_has_landmark() -> None:
    from core.state import load_locale

    st, _pin = _sealed("streetlight_out", "அண்ணா நகர் டவர் பார்க்", "p4-gcc-det", street="5th Avenue")
    st.issue_spoken = "தெருவிளக்கு எரியவில்லை மிகவும் இருட்டாக உள்ளது " * 18
    cp = st.to_card_payload(load_locale())["copy"]
    assert len(cp["details"]) <= 400
    assert "அண்ணா நகர் டவர் பார்க்" in cp["details"]
    assert "Non burning of Street lights" in cp["details"]
    assert "5th Avenue" in cp["details"]
    assert any(f["key"] == "landmark" and f["value"] == "அண்ணா நகர் டவர் பார்க்" for f in cp["fields"])  # P6-7 / F51
    assert any(f["key"] == "pac-input" and f["value"] == "அண்ணா நகர் டவர் பார்க்" for f in cp["fields"])


def test_cmh_details_has_landmark_street_pin() -> None:
    from core.state import load_locale

    st, Pin = _sealed("streetlight_out", "KTC Nagar", "p4-cmh-det", street="Cross Street")
    st.form.pin = Pin(lat3=11.664, lon3=78.146, source="gps", acc_bucket="<=20")
    st.issue_spoken = "தெருவிளக்கு எரியவில்லை மிகவும் இருட்டாக உள்ளது " * 18
    assert st.route.portal_id == "cm_helpline_1100"
    cp = st.to_card_payload(load_locale())["copy"]
    assert len(cp["details"]) <= 400
    assert "KTC Nagar" in cp["details"]
    assert "Cross Street" in cp["details"]
    assert "11.664, 78.146" in cp["details"]


def test_punal_address_line() -> None:
    from core.state import load_locale

    st, _pin = _sealed("drinking_water_supply", "Salem Bus Stand", "p4-punal-addr", street="Main Road")
    assert st.route.portal_id == "twad_punal"
    cp = st.to_card_payload(load_locale())["copy"]
    by_key = {f["key"]: f for f in cp["fields"]}
    assert "address" in by_key and by_key["address"]["kind"] == "text"
    addr = by_key["address"]["value"]
    assert "Main Road" in addr and "Salem Bus Stand" in addr and "Salem" in addr
    assert by_key["district_id"]["kind"] == "pick"
    assert by_key["organisation_id"]["kind"] == "pick"
    assert by_key["local_body_cascade"]["kind"] == "pick"


def test_cmwssb_intent_map_picks() -> None:
    from core.state import DraftState, load_locale
    from primitives.routing import RouteDecision

    loc = load_locale()
    st_w, _ = _sealed("drinking_water_supply", "Tower Park", "p4-im-water", area="Anna Nagar", street="5th Ave")
    by_w = {f["key"]: f for f in st_w.to_card_payload(loc)["copy"]["fields"]}
    assert by_w["ccId"]["value"] == "Water" and by_w["ccId"]["kind"] == "pick"
    assert by_w["cscId"]["value"] == "No Water Supply" and by_w["cscId"]["kind"] == "pick"

    st_s, _ = _sealed("drainage_sewage_overflow", "Tower Park", "p4-im-sewer", area="Anna Nagar", street="5th Ave")
    by_s = {f["key"]: f for f in st_s.to_card_payload(loc)["copy"]["fields"]}
    assert by_s["ccId"]["value"] == "Sewer" and by_s["ccId"]["kind"] == "pick"
    assert by_s["cscId"]["value"] == "Sewer Main Block" and by_s["cscId"]["kind"] == "pick"

    # Missing intent in intent_map -> ccId/cscId omitted for citizen to choose
    r_other = RouteDecision(
        intent_id="road_damage_pothole", portal_id="cmwssb_gms", portal_name="CMWSSB Metro Water",
        portal_url="https://cms-cmwssb.tn.gov.in/", helpline="1916", resolved=True,
    )
    st_o = DraftState(call_id="p4-im-other", consent=True, stage="sealed", draft_id="D-O", rev=1)
    st_o.apply_extraction(issue="சாலை பள்ளம்", landmark_spoken="Tower Park", route=r_other)
    keys_o = {f["key"] for f in st_o.to_card_payload(loc)["copy"]["fields"]}
    assert "ccId" not in keys_o and "cscId" not in keys_o


# ---------------------------------------------------------------------------
# Run-12 fixes: needs_review strips stale Still-missing tool output;
# concurrent read_back plays once (prevents double read-back repeat & 360ms gap)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_needs_review_drops_stale_readback_error_from_llm_context(tmp_path: Path) -> None:
    from livekit.agents import llm
    from primitives.routing import CivicRouter
    from tests.test_pass2_guards import _make_agent

    agent, _s, _v, _st, _c, _d = _make_agent(tmp_path, stage="collecting", consent=True)
    r_w = CivicRouter().route("drinking_water_supply", "Tower Park")
    agent.state.apply_extraction(
        issue="குடிநீர் வரல", landmark_spoken="Tower Park", duration="மூணு நாளா", route=r_w, extra={"area": "Vijayanagar"}
    )
    assert [m["key"] for m in agent.state.missing_slots()] == ["street"]

    # Simulate prior failed read_back tool output still sitting in chat_ctx
    ctx = llm.ChatContext()
    ctx.add_message(role="user", content="மூணு நாளா தண்ணி வரல")
    ctx.items.append(llm.FunctionCall(call_id="rb1", name="read_back", arguments="{}"))
    ctx.items.append(llm.FunctionCallOutput(call_id="rb1", name="read_back", output="Still missing: ['street']. Ask only for that.", is_error=False))
    ctx.add_message(role="assistant", content="தெருவின் பெயர் மட்டும் சொல்லுங்க.")
    ctx.add_message(role="user", content="படிச்சு காட்டுங்க")

    # 2-ask cap moves street into needs_review -> missing is empty, ready_for_readback=True
    agent.state.asks["street"] = 2
    agent.state.needs_review.add("street")
    assert agent.state.missing_slots() == []

    agent._inject_live_state(ctx)
    sys_msg = ctx.items[0].text_content or ""
    assert "missing=[]" in sys_msg
    assert "ready_for_readback=True" in sys_msg
    assert "slots_in_needs_review=['street']" in sys_msg
    assert not any(getattr(it, "type", None) in ("function_call", "function_call_output") for it in ctx.items)


@pytest.mark.asyncio
async def test_concurrent_read_back_plays_once(tmp_path: Path) -> None:
    import asyncio
    from primitives.routing import CivicRouter
    from tests.test_pass2_guards import _make_agent

    agent, sess, verifier, _st, _c, _d = _make_agent(tmp_path, stage="collecting", consent=True)
    r_gcc = CivicRouter().route("streetlight_out", "Tower Park")
    agent.state.apply_extraction(issue="தெருவிளக்கு எரியல", landmark_spoken="Tower Park", route=r_gcc, extra={"street": "5th Ave"})

    async def _slow_wait_idle(timeout: float = 1.0) -> None:
        await asyncio.sleep(0.05)

    verifier.wait_idle = _slow_wait_idle  # type: ignore[method-assign]
    r1, r2 = await asyncio.gather(agent.read_back(), agent.read_back())
    assert len(sess.said) == 1, f"read_back spoke {len(sess.said)} times: {sess.said}"
    assert r1.reply_required is False and r2.reply_required is False


# ---------------------------------------------------------------------------
# Hosted call 1 fixes: F3 (pin button + unknown street), F4 (single read_back), F5 (sealed close)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_f3_unknown_street_accepted_and_pin_request_waits(tmp_path: Path) -> None:
    from livekit.agents import llm
    from livekit.agents.llm import StopResponse
    from primitives.routing import CivicRouter
    from tests.test_pass2_guards import _make_agent

    # Case 1: landmark set, street asked once, caller says "don't know street" -> street moves to needs_review & plays read_back in same turn (P6-3)
    agent, sess, _v, _st, _c, _d = _make_agent(tmp_path / "c1", stage="collecting", consent=True)
    r_gcc = CivicRouter().route("streetlight_out", "Tower Park")
    agent.state.apply_extraction(issue="தெருவிளக்கு எரியல", landmark_spoken="Tower Park", route=r_gcc)
    assert [m["key"] for m in agent.state.missing_slots()] == ["street"]
    agent._missing_at_last_reply = {"street"}

    with pytest.raises(StopResponse):
        await agent.on_user_turn_completed(llm.ChatContext(), llm.ChatMessage(role="user", content=["எனக்கு தெரு பெயர் தெரியல"]))
    assert "street" in agent.state.needs_review
    assert agent.state.missing_slots() == []
    assert agent.state.stage == "confirming" and len(sess.said) == 1

    # Case 2: caller mentions map/location/share -> wait for pin, do NOT jump to needs_review yet
    agent2, _s2, _v2, _st2, _c2, _d2 = _make_agent(tmp_path / "c2", stage="collecting", consent=True)
    agent2.state.apply_extraction(issue="தெருவிளக்கு எரியல", landmark_spoken="Tower Park", route=r_gcc)
    agent2._missing_at_last_reply = {"street"}
    await agent2.on_user_turn_completed(
        llm.ChatContext(), llm.ChatMessage(role="user", content=["தெரு தெரியல, map-ல location share பண்ணலாமா?"])
    )
    assert "street" not in agent2.state.needs_review
    assert [m["key"] for m in agent2.state.missing_slots()] == ["street"]

    # Case 3: once pin is shared, street is NOT missing anymore
    res = await agent2.handle_control_rpc(
        {"action": "gps", "lat3": 13.085, "lon3": 80.210, "lat": 13.08505, "lon": 80.21012, "acc_m": 15, "source": "gps"}
    )
    assert res["ok"] is True
    assert agent2.state.missing_slots() == []
    assert "இடத்தை பகிர" in (DATA_DIR / "talker_prompt.md").read_text(encoding="utf-8")


@pytest.mark.asyncio
async def test_f4_read_back_refused_twice_same_rev(tmp_path: Path) -> None:
    from primitives.routing import CivicRouter
    from tests.test_pass2_guards import _make_agent

    agent, sess, _v, _st, _c, _d = _make_agent(tmp_path, stage="collecting", consent=True)
    r_gcc = CivicRouter().route("streetlight_out", "Tower Park")
    agent.state.apply_extraction(issue="தெருவிளக்கு எரியல", landmark_spoken="Tower Park", route=r_gcc, extra={"street": "5th Ave"})

    r1 = await agent.read_back()
    assert r1.reply_required is False and agent.state.stage == "confirming"
    assert len(sess.said) == 1

    # Second read_back at the same revision must be refused (no duplicate read-back!)
    r2 = await agent.read_back()
    assert r2.reply_required is True
    assert len(sess.said) == 1

    # After a real correction bumps rev, read_back is allowed once for the new revision
    agent.state.apply_extraction(issue="குப்பை அள்ளல")
    assert agent.state.rev > agent.state.readback_rev
    r3 = await agent.read_back()
    assert r3.reply_required is False
    assert len(sess.said) == 2


@pytest.mark.asyncio
async def test_f5_seal_interrupts_active_speech_and_closing_llm_emits_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import asyncio
    from livekit.agents import llm
    from livekit.agents.voice import Agent, ModelSettings
    from tests.test_pass2_guards import _make_agent

    agent, sess, _v, _st, _c, _d = _make_agent(tmp_path, stage="confirming", consent=True)
    agent.state.rev = agent.state.readback_rev = 1
    agent.state.confirmations = 1
    agent.agent_speaking = True
    events: list[str] = []
    sess.interrupt = lambda **_kw: events.append("interrupt")
    orig_say = sess.say

    def _say(text: str, **kw):
        events.append(f"say:{text}")
        return orig_say(text, **kw)

    sess.say = _say  # type: ignore[method-assign]
    await agent._fast_seal_and_finish()
    await asyncio.sleep(0.05)

    assert events and events[0] == "interrupt", f"Expected interrupt before goodbye_sealed, got {events}"
    assert any(e.startswith("say:") for e in events)
    assert all("?" not in s for s in sess.said), f"Sealed goodbye must not ask a question: {sess.said}"

    async def _llm_would_ask(_self, _ctx, _tools, _ms):
        yield "இதை லாக் பண்ணி confirm பண்ணிடட்டுமா?"

    monkeypatch.setattr(Agent.default, "llm_node", _llm_would_ask)
    out = [ch async for ch in agent.llm_node(llm.ChatContext(), [], ModelSettings())]
    assert out == [], f"Closing/sealed llm_node must emit nothing, got {out}"











