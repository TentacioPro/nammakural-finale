"""Pass 5 fail-first draft, read-back hygiene & multi-issue tests (B2, B3, B1, B5-B7, B4)."""
from __future__ import annotations

import pytest

from core.state import DraftState, load_locale
from primitives.forms import readback_block_reason
from primitives.routing import CivicRouter


def test_p5_b2_no_placeholder_in_copy_fields_or_readback_and_refuse_placeless() -> None:
    loc = load_locale()
    ct = loc["card_text"]
    forbidden = [ct["fallback_landmark_ta"], ct["fallback_issue_ta"], ct["unresolved_location_ta"]]

    router = CivicRouter()
    # Unresolved place on TNPDCL (N3-like)
    st = DraftState(call_id="p5-b2-n3", consent=True, stage="sealed", draft_id="DRAFT-B2N3A1", rev=1)
    r = router.route("electricity_outage_voltage_meter_bill", "Unknown Tiny Hamlet")
    st.apply_extraction(issue="நேத்து ராத்திரியிலிருந்து கரண்ட் இல்ல", landmark_spoken="", route=r, extra={"area": "வில்லிவாக்கம்"})
    st.stage = "sealed"

    rb = st.build_readback_text(loc)
    assert "வில்லிவாக்கம்" in rb
    for bad in forbidden:
        assert bad not in rb, f"Placeholder {bad!r} leaked in read-back: {rb}"

    cp = st.to_card_payload(loc)["copy"]
    assert cp is not None
    for f in cp["fields"]:
        for bad in forbidden:
            assert bad not in str(f.get("value", "")), f"Placeholder {bad!r} leaked in field {f}"
    for bad in forbidden:
        assert bad not in cp["details"], f"Placeholder {bad!r} leaked in details: {cp['details']}"
        assert bad not in cp["copy_all"], f"Placeholder {bad!r} leaked in copy_all: {cp['copy_all']}"

    # read_back refuses with no place at all, even under P0 (P6-10 / F54)
    st_empty = DraftState(call_id="p5-b2-empty", consent=True, stage="collecting", issue_spoken="மரம் விழுந்து கிடக்கு")
    assert readback_block_reason(st_empty) is not None
    st_empty.hazard_type = "P0_ELECTRICAL_HAZARD"
    assert readback_block_reason(st_empty) is not None
    st_empty.landmark_spoken = "அடையார்"
    assert readback_block_reason(st_empty) is None


def test_p5_b3_readback_and_details_hygiene_n3_n4_n8() -> None:
    from primitives.drafts import details_text

    loc = load_locale()
    router = CivicRouter()

    # N3: no duplicate duration; "since last night" in details; no "(1 days)"
    st3 = DraftState(
        call_id="p5-b3-n3", consent=True, stage="confirming",
        issue_spoken="நேத்து ராத்திரியிலிருந்து கரண்ட் இல்லை",
        landmark_spoken="வெங்கடாஜலபதி கோயில்",
        duration="நேத்து ராத்திரியிலிருந்து",
        route=router.route("electricity_outage_voltage_meter_bill", "வில்லிவாக்கம்"),
    )
    rb3 = st3.build_readback_text(loc)
    assert rb3.count("நேத்து ராத்திரியிலிருந்து") == 1, f"Duplicate duration in rb3: {rb3}"
    det3 = details_text(st3, st3.route, loc, 400)
    assert "since last night" in det3.lower() and "1 days" not in det3.lower(), f"Bad det3: {det3}"

    # N4: no duplicate 2 months; locative stripped before "near"
    st4 = DraftState(
        call_id="p5-b3-n4", consent=True, stage="confirming",
        issue_spoken="ரேஷன் கடையில 2 மாசமா அரிசி சரியா தரல",
        landmark_spoken="அம்பத்தூர் Main Bus Stand பக்கத்துல",
        duration="2 மாசம்",
        route=router.route("ration_shop_pds", "அம்பத்தூர்"),
    )
    rb4 = st4.build_readback_text(loc)
    assert ", 2 மாசம்" not in rb4, f"Duplicate duration in rb4: {rb4}"
    det4 = details_text(st4, st4.route, loc, 400)
    assert "பக்கத்துல" not in det4.split("Caller's words")[0], f"Locative not stripped in det4: {det4}"

    # N8: cut at clause boundary, never mid-phrase ", புகை."
    st8 = DraftState(
        call_id="p5-b3-n8", consent=True, stage="confirming",
        issue_spoken="குப்பை கிடங்கில் தினமும் குப்பை எரிக்கிறார்கள், புகை தாங்க முடியல",
        landmark_spoken="பெருங்குடி குப்பை கிடங்கு",
        route=router.route("pollution_burning", "பெருங்குடி"),
    )
    rb8 = st8.build_readback_text(loc)
    assert not rb8.endswith(", புகை. சரியா?"), f"Cut mid-phrase in rb8: {rb8}"

    # Singular "1 day" never "1 days"
    st1 = DraftState(
        call_id="p5-b3-1d", consent=True, stage="confirming",
        issue_spoken="குடிநீர் வரல", landmark_spoken="டவர் பார்க்", duration="1 நாள்",
        route=router.route("drinking_water_supply", "டவர் பார்க்"),
    )
    det1 = details_text(st1, st1.route, loc, 400)
    assert "1 day" in det1 and "1 days" not in det1, f"Plural 1 days in det1: {det1}"


def test_p5_b1_grievance_grade_details_all_intents_n2_n5() -> None:
    from primitives.drafts import details_text, load_cards

    loc, router, cards = load_locale(), CivicRouter(), load_cards()
    dept_prefixes = ("Corporation", "TNPDCL", "TNSTC", "TNPCB", "GCC ", "Civil Supplies", "MTC", "Municipality")

    for intent_id in router.valid_intents():
        for place in ("Tower Park", "திருச்சி ஸ்ரீரங்கம் கோவில்", "தாம்பரம் bus stop", "KTC Nagar"):
            r = router.route(intent_id, place)
            cap = int((cards.get(r.portal_id) or {}).get("details_cap", 400))
            st = DraftState(
                call_id=f"p5-b1-{intent_id}", consent=True, stage="sealed",
                issue_spoken="சோதனை புகார் விவரம்", landmark_spoken=place, duration="3 நாளா", route=r,
            )
            det = details_text(st, r, loc, cap)
            assert 0 < len(det) <= cap, f"{intent_id}/{r.portal_id}: len={len(det)} cap={cap}"
            assert det.startswith("Subject:"), f"{intent_id}/{r.portal_id} missing Subject: {det}"
            assert not any(det.startswith(dp) for dp in dept_prefixes), f"Started with dept: {det}"
            assert not any(det.removeprefix("Subject: ").startswith(dp) for dp in dept_prefixes), f"Subject starts with dept: {det}"

    # N2 state: Trichy stray dogs 7 days
    r_n2 = router.route("stray_animals", "திருச்சி ஸ்ரீரங்கம் கோவில்")
    st_n2 = DraftState(
        call_id="p5-b1-n2", consent=True, stage="sealed",
        issue_spoken="தெருநாய் தொல்லை, குழந்தைகள் வெளியே போக பயப்படுறாங்க",
        landmark_spoken="ஸ்ரீரங்கம் கோவில்", duration="ஒரு வாரமா", route=r_n2,
    )
    det_n2 = details_text(st_n2, r_n2, loc, 400)
    for tok in ("Tiruchirappalli", "Stray dog", "7 days", "ஸ்ரீரங்கம் கோவில்", "Request:"):
        assert tok in det_n2, f"Missing {tok!r} in N2 details: {det_n2}"

    # N5 state: Tambaram 21G bus daily
    r_n5 = router.route("bus_service", "தாம்பரம் bus stop")
    st_n5 = DraftState(
        call_id="p5-b1-n5", consent=True, stage="sealed",
        issue_spoken="21G bus நிக்காம போகுது, தினமும் இப்படி தான்",
        landmark_spoken="தாம்பரம் bus stop", duration="", route=r_n5,
    )
    det_n5 = details_text(st_n5, r_n5, loc, 400)
    assert "21G" in det_n5 and "daily" in det_n5.lower(), f"Missing 21G/daily in N5 details: {det_n5}"


def test_p5_b5_b6_b7_enums_labels_and_route_only_drafts() -> None:
    loc, router = load_locale(), CivicRouter()

    # B5: TNPDCL Problem Type is real problem type, never department "TNPDCL"
    r_eb = router.route("electricity_outage_voltage_meter_bill", "வில்லிவாக்கம்")
    st_eb = DraftState(
        call_id="p5-b5-eb", consent=True, stage="sealed", draft_id="DRAFT-B5EB1",
        issue_spoken="நேத்து ராத்திரியிலிருந்து கரண்ட் இல்ல", landmark_spoken="கோயில்", route=r_eb,
    )
    cp_eb = st_eb.to_card_payload(loc)["copy"]
    assert cp_eb is not None
    pt_row = next((f for f in cp_eb["fields"] if f["key"] == "problem_type"), None)
    assert pt_row is not None and pt_row["value"] != "TNPDCL" and "Power" in pt_row["value"]

    # B5: 1100 unknown enum -> department not filled with fake "TNPCB / local body"
    r_1100 = router.route("pollution_burning", "KTC Nagar")
    st_1100 = DraftState(
        call_id="p5-b5-1100", consent=True, stage="sealed", draft_id="DRAFT-B511A",
        issue_spoken="குப்பை எரிக்கிறாங்க புகை", landmark_spoken="KTC Nagar", route=r_1100,
    )
    cp_1100 = st_1100.to_card_payload(loc)["copy"]
    assert cp_1100 is not None
    assert not any(f.get("value") == "TNPCB / local body" for f in cp_1100["fields"])

    # B6: GCC pac-input label & no "::" in copy_all
    r_gcc = router.route("streetlight_out", "Tower Park")
    st_gcc = DraftState(
        call_id="p5-b6-gcc", consent=True, stage="sealed", draft_id="DRAFT-B6GC1",
        issue_spoken="தெருவிளக்கு எரியல", landmark_spoken="Tower Park", route=r_gcc,
    )
    cp_gcc = st_gcc.to_card_payload(loc)["copy"]
    assert cp_gcc is not None
    pac = next(f for f in cp_gcc["fields"] if f["key"] == "pac-input")
    assert pac["label"] == "Location (search box)"
    assert "::" not in cp_gcc["copy_all"]

    # B7: CCMC, Madurai, Trichy route-only seals still show the full draft (details_len > 0)
    for place, exp_pid in (("காந்திபுரம் கோயம்புத்தூர்", "ccmc_grievance"), ("மதுரை சிம்மக்கல்", "ulb_madurai"), ("திருச்சி ஸ்ரீரங்கம்", "ulb_trichy")):
        r = router.route("streetlight_out", place)
        assert r.portal_id == exp_pid
        st = DraftState(
            call_id=f"p5-b7-{exp_pid}", consent=True, stage="sealed", draft_id="DRAFT-B7R01",
            issue_spoken="தெருவிளக்கு எரியல", landmark_spoken=place, duration="3 நாளா", route=r,
        )
        cp = st.to_card_payload(loc)["copy"]
        assert cp is not None and cp["portal_id"] == exp_pid
        assert len(cp["details"]) > 0 and cp["copy_all"]
        if exp_pid == "ccmc_grievance":
            assert cp["whatsapp"] == "918190000200" and "04222302323" in cp["call"]


@pytest.mark.asyncio
async def test_p5_b4_n8_multi_issue_asks_which_and_drafts_only_chosen(tmp_path) -> None:
    from core.verifier import SidecarVerifier
    from primitives.dedup_store import DedupStore
    from primitives.draft_store import SQLiteDraftStore
    from primitives.drafts import details_text

    loc, router = load_locale(), CivicRouter()
    st = DraftState(call_id="p5-b4-n8", consent=True, stage="collecting")

    async def _noop(_c):
        pass

    v = SidecarVerifier(
        state=st, router=router, store=SQLiteDraftStore(str(tmp_path / "b4.db")),
        dedup=DedupStore(str(tmp_path / "b4.db")), publish_card=_noop, api_key="fake",
    )
    turns = iter([
        {"issue": "குப்பை எரிக்கிறாங்க. புகை தாங்க முடியல. கொசுவும் அதிகம்.", "landmark_spoken": "பெருங்குடி குப்பை கிடங்கு", "intent_id": "pollution_burning", "issues": ["pollution_burning", "mosquito_public_health"]},
        {"issue": "புகை தான் முக்கியம்", "intent_id": "pollution_burning"},
    ])
    async def _fake_ex(_t: str):
        return next(turns)
    v._extract = _fake_ex  # type: ignore[method-assign]

    n8_line = "பெருங்குடி குப்பை கிடங்குல தினமும் குப்பை எரிக்கிறாங்க. புகை தாங்க முடியல. கொசுவும் அதிகம்."
    await v.process_one(n8_line)
    assert len(st.form.multi_issues) >= 2
    assert "multi_issue=" in st.to_talker_state_block()
    assert readback_block_reason(st) is not None

    await v.process_one("புகை தான் முக்கியம்")
    assert st.form.multi_issues == []
    assert st.form.deferred_issue == "mosquito_public_health"
    assert st.route.intent_id == "pollution_burning"
    assert "கொசு" not in st.issue_spoken
    det = details_text(st, st.route, loc, 400)
    assert "கொசு" not in det and "mosquito" not in det.lower()
    await v._client.aclose()


def test_p5_d4_readback_includes_place_name_for_municipality_tp_vp() -> None:
    from dataclasses import replace
    from primitives.forms import Pin
    from primitives.revgeo import GeoHint

    loc, router = load_locale(), CivicRouter()

    # The municipality is named in a spoken-place read-back. A reliable pin anchors its own read-back.
    r_muni = router.route("drinking_water_supply", "செங்கல்பட்டு மாவட்டம் மதுராங்கம்")
    assert r_muni.place is not None and r_muni.place.kind == "municipality"
    st_muni = DraftState(
        call_id="p5-d4-muni", consent=True, stage="confirming", rev=1,
        issue_spoken="குடிநீர் வரல", landmark_spoken="பஸ் ஸ்டாண்ட்", duration="10 நாள்", route=r_muni,
    )
    assert (r_muni.place.name_ta or r_muni.place.name_en) in st_muni.build_readback_text(loc)
    st_muni.form.pin = Pin(12.510, 79.885, "gps", "<=20", place=GeoHint("மெயின் ரோடு", "Main Road", None, None, None))
    rb_muni = st_muni.build_readback_text(loc)
    assert loc["card_text"]["pin_readback_ta"] in rb_muni
    assert "மெயின் ரோடு" not in rb_muni

    # 2. Town panchayat & village panchayat include local body name in read-back
    for kind, name_en, name_ta in (
        ("town_panchayat", "Thiruporur", "திருப்போரூர்"),
        ("village_panchayat", "Kelambakkam", "கேளம்பாக்கம்"),
    ):
        r_lb = replace(
            r_muni,
            resolved=True,
            zone=None,
            place=replace(r_muni.place, name_en=name_en, name_ta=name_ta, kind=kind),
        )
        st_lb = DraftState(
            call_id=f"p5-d4-{kind}", consent=True, stage="confirming", rev=1,
            issue_spoken="தெருவிளக்கு எரியல", landmark_spoken="பஸ் ஸ்டாண்ட்", route=r_lb,
        )
        assert name_ta in st_lb.build_readback_text(loc)
