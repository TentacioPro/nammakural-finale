"""Pass 3 deterministic tests (spec 18: verified places, LGD routing, GCC subtypes/draft, copy cards)."""
from __future__ import annotations

from core.state import DATA_DIR

REPO_ROOT = DATA_DIR.parent


# ---------------------------------------------------------------------------
# Commit 1 (B14 / D10 item 6): Hide missing status routes; split mic error
# ---------------------------------------------------------------------------


def test_web_has_no_status_routes() -> None:
    js = (REPO_ROOT / "web" / "assets" / "citizen.js").read_text(encoding="utf-8")
    assert "/v1/public/cases" not in js
    assert "#/case" not in js
    assert "#/history" not in js
    assert "Receipt & status" not in js
    assert "மைக் அனுமதி" in js
    assert not (REPO_ROOT / "web" / "assets" / "civic-card.js").exists()


# ---------------------------------------------------------------------------
# Commit 2 (Data / A4): Correct electricity (TNPDCL) and water (PUNAL) channels
# ---------------------------------------------------------------------------


def test_portal_helplines_match_a4() -> None:
    import json
    from core.state import load_locale

    portals = load_locale()["portals"]
    assert portals["tnpdcl_minnagam"][2] == "94987 94987"
    assert portals["tnpdcl_ccms"][2] == "94987 94987"
    assert portals["twad_punal"] == ["PUNAL (TWAD)", "https://punal.tn.gov.in/", "1916"]

    geo = json.loads((DATA_DIR / "tn_chennai_wards_landmarks.json").read_text(encoding="utf-8"))
    by_id = {p["id"]: p for p in geo["portals"]}
    assert "tangedco_ccms" not in by_id
    assert by_id["tnpdcl_ccms"]["name"] == "TNPDCL Minnagam"
    assert by_id["tnpdcl_ccms"]["helpline"] == "9498794987"


# ---------------------------------------------------------------------------
# Commit 3 (B18 / D10 item 2): Keyterms within Sarvam limits, bias removed
# ---------------------------------------------------------------------------


def test_keyterms_within_sarvam_limits() -> None:
    import json
    import re
    from urllib.parse import urlencode
    from core.state import load_locale

    terms = load_locale().get("keyterms") or []
    assert 1 <= len(terms) <= 50
    assert len(set(terms)) == len(terms), "duplicate keyterms"
    assert all(len(t) <= 64 for t in terms)
    assert len(urlencode({"keyterms": json.dumps(terms)})) <= 8000
    assert not any(re.search(r"ward\s*\d", t, re.IGNORECASE) for t in terms)
    assert "Vth Avenue" not in terms
    for removed in ("விளக்கு எரியல", "லைட் எரியல"):  # எரியல / எரியலை restored by P6-6 (F48)
        assert removed not in terms
    for required in ("தெருவிளக்கு", "மின் கம்பி", "கரண்ட் கம்பி"):
        assert required in terms

    geo = json.loads((DATA_DIR / "tn_chennai_wards_landmarks.json").read_text(encoding="utf-8"))
    assert {landmark["name"] for landmark in geo["landmarks"]}.isdisjoint(terms)


# ---------------------------------------------------------------------------
# Commit 5 (Refactor): Verifier prompt moved to data/verifier_prompt.md
# ---------------------------------------------------------------------------


def test_verifier_prompt_unchanged_after_move() -> None:
    import hashlib
    from core.verifier import VERIFIER_SYSTEM
    from primitives.forms import extra_slots_prompt
    from primitives.routing import CivicRouter

    raw_expected = "4f37fa3915cc7aa87458c113fc1836824b436e828b48dc8660fc68498adf436d"
    fmt_expected = "1812654c4b247daeca52cd4d413e61decf433e37f0bfe63fbc56dfd412c40817"
    assert hashlib.sha256(VERIFIER_SYSTEM.encode("utf-8")).hexdigest() == raw_expected
    formatted = VERIFIER_SYSTEM.format(intents=", ".join(CivicRouter().valid_intents()), extra_slots=extra_slots_prompt())
    assert hashlib.sha256(formatted.encode("utf-8")).hexdigest() == fmt_expected


# ---------------------------------------------------------------------------
# Commit 6 (B4): LGD local-body routing from data (zero route/geo ids in code)
# ---------------------------------------------------------------------------


def test_route_by_lgd_area_type() -> None:
    from primitives.routing import CivicRouter

    router = CivicRouter()
    cases = [
        ("Tower Park", "drinking_water_supply", "cmwssb_gms", "252294"),
        ("Tower Park", "garbage_not_collected", "gcc_pgrs", "252294"),
        ("Madurai", "drinking_water_supply", "ulb_madurai", "252889"),
        ("Salem", "drinking_water_supply", "twad_punal", "252474"),
        ("Tambaram", "streetlight_out", "cm_helpline_1100", "252319"),
        ("Pallavaram", "streetlight_out", "cm_helpline_1100", "252319"),
        ("any unknown spot", "live_wire_fallen_pole", "tnpdcl_minnagam", None),
        ("KTC Nagar", "live_wire_fallen_pole", "tnpdcl_minnagam", None),
    ]
    for place_txt, intent_id, exp_portal, exp_lgd in cases:
        r = router.route(intent_id, place_txt)
        assert r.portal_id == exp_portal, f"{place_txt}/{intent_id}: got {r.portal_id}"
        got_lgd = r.place.lgd_code if r.place else None
        assert got_lgd == exp_lgd, f"{place_txt}/{intent_id}: got lgd={got_lgd}"
        if place_txt == "Pallavaram":
            assert got_lgd != "231700"
    assert router.route("streetlight_out", "KTC Nagar").resolved is False


def test_no_route_ids_in_routing_module() -> None:
    from tests.framework.static_checks import scan_route_ids

    found = scan_route_ids(REPO_ROOT / "primitives", data_dir=DATA_DIR)
    scoped = {k: v for k, v in found.items() if k.startswith(("core/routing.py", "core/places.py", "primitives/routing.py", "primitives/places.py"))}
    assert scoped == {}, f"Hardcoded route/geo IDs in routing/places: {scoped}"


def test_lgd_pack_intact() -> None:
    import hashlib
    import json

    p = DATA_DIR / "tn_lgd_local_bodies.json"
    raw = p.read_bytes()
    assert hashlib.sha256(raw).hexdigest() == "bfffab9cf2bfaf5b5e8842667639bde88d65790f9cf04f2c190cf564f6fd77dd"
    rows = json.loads(raw)["local_bodies"]
    assert len(rows) == 13221
    assert len({r["lgd_code"] for r in rows}) == 13221


def test_district_lgd_complete() -> None:
    import json

    rows = json.loads((DATA_DIR / "tn_38_districts.json").read_text(encoding="utf-8"))["districts"]
    assert len(rows) == 38
    lgds = [r.get("district_lgd") for r in rows]
    assert all(lgds) and len(set(lgds)) == 38
    chennai = next(r for r in rows if r["name"] == "Chennai")
    assert "ward 103" not in [a.lower() for a in chennai["aliases"]]


def test_dedup_key_distinct_for_unverified_wards() -> None:
    from primitives.routing import CivicRouter

    router = CivicRouter()
    r1 = router.route("streetlight_out", "Tower Park")
    r2 = router.route("streetlight_out", "Anna Arch")
    assert r1.dedup_key != r2.dedup_key
    assert r1.dedup_key.startswith("252294:")
    assert r2.dedup_key.startswith("252294:")


def test_place_index_rebuilds_identically() -> None:
    import json
    from scripts.build_place_index import build_index

    committed = json.loads((DATA_DIR / "place_index.json").read_text(encoding="utf-8"))
    rebuilt = build_index(DATA_DIR)
    assert rebuilt == committed


# ---------------------------------------------------------------------------
# Commit 7 (B7 / D10 item 1): Verified demo wards; unverified -> portal pin
# ---------------------------------------------------------------------------


def test_unverified_ward_hidden_from_caller() -> None:
    import json
    import re
    from core.state import DraftState, load_locale
    from primitives.routing import CivicRouter

    loc = load_locale()
    r = CivicRouter().route("streetlight_out", "Tower Park")
    assert r.place is not None and r.place.ward_verified is False
    st = DraftState(call_id="c7-unv", consent=True, stage="collecting", rev=1)
    st.apply_extraction(issue="தெருவிளக்கு எரியல", landmark_spoken="Tower Park", route=r)

    block = st.to_talker_state_block()
    assert "place:" in block
    assert "to be confirmed by the portal pin" in block
    assert not re.search(r"Ward\s+\d+", block)

    card = st.to_card_payload(loc)
    card_s = json.dumps(card, ensure_ascii=False)
    assert not re.search(r"Ward\s+\d+", card_s)
    assert loc["card_text"]["ward_unverified_ta"] in card_s

    # Internal draft payload keeps "Ward 103" for harness scenario 3
    assert st.to_draft_payload()["route"]["ward"] == "Ward 103"


def test_verified_ward_shown() -> None:
    import json
    from dataclasses import replace
    from core.state import DraftState, load_locale
    from primitives.routing import CivicRouter

    loc = load_locale()
    r = CivicRouter().route("streetlight_out", "Tower Park")
    assert r.place is not None
    r_ver = replace(r, place=replace(r.place, ward_verified=True))
    st = DraftState(call_id="c7-ver", consent=True, stage="collecting", rev=1)
    st.apply_extraction(issue="தெருவிளக்கு எரியல", landmark_spoken="Tower Park", route=r_ver)

    block = st.to_talker_state_block()
    assert "ward=Ward 103" in block
    card = st.to_card_payload(loc)
    card_s = json.dumps(card, ensure_ascii=False)
    assert "Ward 103" in card_s
    assert "Zone 08" in card_s


# ---------------------------------------------------------------------------
# Commit 8 (Ambiguity): Same-name bodies & area choices offered once from data
# ---------------------------------------------------------------------------


def test_same_name_bodies_give_choices() -> None:
    from primitives.routing import CivicRouter

    r = CivicRouter().route("water_logging_flood", "சிவகிரி பஸ் ஸ்டாண்ட்")
    assert r.place is not None
    assert r.place.lgd_code is None
    assert len(r.place.choices) == 2
    joined = " | ".join(r.place.choices)
    assert "Erode" in joined and "Tenkasi" in joined


def test_district_answer_resolves_choice() -> None:
    from primitives.routing import CivicRouter

    router = CivicRouter()
    r1 = router.route("water_logging_flood", "சிவகிரி பஸ் ஸ்டாண்ட்")
    assert r1.place is not None
    r2 = router.route("water_logging_flood", "சிவகிரி பஸ் ஸ்டாண்ட்", "Tenkasi", prev_choices=r1.place.choices)
    assert r2.place is not None
    assert r2.place.lgd_code == "252987"
    assert r2.place.choices == ()


def test_choices_offered_once() -> None:
    from primitives.routing import CivicRouter

    router = CivicRouter()
    r1 = router.route("water_logging_flood", "சிவகிரி பஸ் ஸ்டாண்ட்")
    assert r1.place is not None and len(r1.place.choices) == 2
    # Unclear follow-up hitting the same choice set again -> unresolved, no choices, no ward
    r2 = router.route("water_logging_flood", "சிவகிரி பஸ் ஸ்டாண்ட்", None, prev_choices=r1.place.choices)
    assert r2.resolved is False
    assert r2.ward is None
    assert r2.place is None or (r2.place.lgd_code is None and r2.place.choices == ())

    # Same-body area (Velachery) asked twice -> body-level GCC fallback, no choices, no ward
    v1 = router.route("garbage_not_collected", "Velachery")
    assert v1.place is not None and len(v1.place.choices) == 2
    v2 = router.route("garbage_not_collected", "Velachery", None, prev_choices=v1.place.choices)
    assert v2.place is not None and v2.place.lgd_code == "252294"
    assert v2.place.choices == ()
    assert v2.ward is None


def test_velachery_area_gives_landmark_choices() -> None:
    from primitives.routing import CivicRouter

    r = CivicRouter().route("garbage_not_collected", "Velachery")
    assert r.place is not None
    assert len(r.place.choices) == 2
    joined = " | ".join(r.place.choices)
    assert "Vijayanagar" in joined and "Phoenix" in joined


def test_no_question_text_in_code() -> None:
    from tests.framework.static_checks import scan_directives, scan_tamil

    prim_dir = REPO_ROOT / "primitives"
    tamil = {k: v for k, v in scan_tamil(prim_dir).items() if k.endswith(("routing.py", "places.py")) or "routing.py:" in k or "places.py:" in k}
    dirs = {k: v for k, v in scan_directives(prim_dir).items() if "routing.py:" in k or "places.py:" in k}
    assert tamil == {}, f"Tamil found in routing/places: {tamil}"
    assert dirs == {}, f"Directives found in routing/places: {dirs}"


# ---------------------------------------------------------------------------
# Commit 9 (D10 item 3): GCC sub-type id by default from data
# ---------------------------------------------------------------------------


def test_gcc_subtype_default() -> None:
    from primitives.routing import CivicRouter

    router = CivicRouter()
    r_sl = router.route("streetlight_out", "Tower Park")
    assert r_sl.portal_id == "gcc_pgrs"
    assert r_sl.gcc_group_id == 10
    assert r_sl.gcc_subtype_id == 146

    r_gb = router.route("garbage_not_collected", "Tower Park")
    assert r_gb.portal_id == "gcc_pgrs"
    assert r_gb.gcc_group_id == 17
    assert r_gb.gcc_subtype_id == 97

    # Non-GCC portal gets None
    r_wa = router.route("drinking_water_supply", "Tower Park")
    assert r_wa.portal_id == "cmwssb_gms"
    assert r_wa.gcc_subtype_id is None


def test_every_gcc_route_has_ids() -> None:
    import json

    # Valid group and subtype IDs from live 13a-gcc-pgrs-categories-2026-12-06.json
    valid_groups = {10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20, 23, 25, 30}
    valid_subtypes = {
        97, 98, 99, 101, 108, 112, 115, 117, 118, 119, 120, 121, 122, 123, 127,
        138, 139, 142, 146, 147, 148, 152, 158, 164, 165, 181, 200, 229,
        435, 436, 439, 447, 448, 449, 453, 454,
    }
    intents = json.loads((DATA_DIR / "intent_routing.json").read_text(encoding="utf-8"))["intents"]
    checked = 0
    for it in intents:
        for r in it.get("routes", []):
            if r.get("area_type") == "gcc" and any(c.get("contract_id") == "gcc_pgrs" for c in r.get("channels", [])):
                checked += 1
                assert r.get("gcc_group_id") in valid_groups, f"{it['intent']} missing/bad gcc_group_id"
                sids = r.get("gcc_subtype_ids") or []
                assert len(sids) >= 1 and all(s in valid_subtypes for s in sids), f"{it['intent']} bad gcc_subtype_ids={sids}"
    assert checked == 13


# ---------------------------------------------------------------------------
# Commit 10 (D10 item 4): GCC draft <= 400 chars, CMWSSB <= 200 chars
# ---------------------------------------------------------------------------


def test_details_cap_with_600_char_tamil_issue() -> None:
    from core.state import DraftState, load_locale
    from primitives.drafts import details_text
    from primitives.routing import CivicRouter

    loc = load_locale()
    r = CivicRouter().route("streetlight_out", "Tower Park")
    st = DraftState(call_id="c10-gcc", consent=True, stage="sealed", rev=1)
    st.landmark_spoken = "டவர் பார்க் பின்பக்கம்"
    st.duration = "3 நாளா"
    st.issue_spoken = ("தெருவிளக்கு எரியவில்லை இருட்டாக உள்ளது " * 20) + " 🚨"
    assert len(st.issue_spoken) > 600

    txt = details_text(st, r, loc, 400)
    assert len(txt) <= 400
    assert len(txt.encode("utf-16-le")) // 2 == len(txt)  # BMP only: Python len == JS UTF-16 len
    assert "Non burning of Street lights" in txt
    assert "டவர் பார்க் பின்பக்கம்" in txt
    assert txt.endswith("…")


def test_details_cap_cmwssb_200() -> None:
    from core.state import DraftState, load_locale
    from primitives.drafts import details_text
    from primitives.routing import CivicRouter

    loc = load_locale()
    r = CivicRouter().route("drinking_water_supply", "Tower Park")
    st = DraftState(call_id="c10-water", consent=True, stage="sealed", rev=1)
    st.landmark_spoken = "டவர் பார்க்"
    st.issue_spoken = "குடிநீர் சப்ளை மூன்று நாட்களாக சுத்தமாக வரவில்லை " * 8
    txt = details_text(st, r, loc, 200)
    assert len(txt) <= 200
    assert "டவர் பார்க்" in txt
    assert txt.endswith("…")


def test_details_has_no_personal_fields() -> None:
    import re
    from core.state import DraftState, load_locale
    from primitives.drafts import details_text
    from primitives.routing import CivicRouter

    loc = load_locale()
    r = CivicRouter().route("garbage_not_collected", "Tower Park")
    st = DraftState(call_id="c10-priv", consent=True, stage="sealed", rev=1)
    st.landmark_spoken = "Tower Park"
    st.issue_spoken = "குப்பை அள்ளல"
    txt = details_text(st, r, loc, 400)
    low = txt.lower()
    for bad in ("aadhaar", "phone", "mobile", "gender", "email", "otp"):
        assert bad not in low
    assert not re.search(r"\b\d{10,12}\b", txt)


# ---------------------------------------------------------------------------
# Commit 11 (D10 item 5): GCC copy card and WhatsApp prefill
# ---------------------------------------------------------------------------


def test_copy_card_only_when_sealed() -> None:
    from core.state import DraftState, load_locale
    from primitives.routing import CivicRouter

    loc = load_locale()
    r = CivicRouter().route("streetlight_out", "Tower Park")
    for stage in ("consent", "collecting", "confirming"):
        st = DraftState(call_id=f"c11-{stage}", consent=True, stage=stage, rev=1)
        st.apply_extraction(issue="தெருவிளக்கு எரியல", landmark_spoken="டவர் பார்க்", route=r)
        assert st.to_card_payload(loc)["copy"] is None

    st = DraftState(call_id="c11-sealed", consent=True, stage="sealed", draft_id="DRAFT-11", rev=1)
    st.apply_extraction(issue="தெருவிளக்கு எரியல", landmark_spoken="டவர் பார்க்", route=r)
    card = st.to_card_payload(loc)
    assert "petition" not in card
    cp = card["copy"]
    assert cp is not None
    assert cp["portal_id"] == "gcc_pgrs"
    assert cp["details_cap"] == 400
    assert cp["whatsapp"] == "919445061913"
    assert cp["call"] == ["1913"]
    assert cp["no_otp_hint"] is False
    assert cp["whatsapp_menu_hint"]
    assert [f["key"] for f in cp["fields"]] == ["pac-input", "landmark", "specificComplaintType", "specificComplaintSubType", "details"]
    assert "wa.me" not in str(cp)  # URL is built in the browser, never server-side


def test_copy_card_details_le_cap() -> None:
    from core.state import DraftState, load_locale
    from primitives.routing import CivicRouter

    loc = load_locale()
    r = CivicRouter().route("streetlight_out", "Tower Park")
    st = DraftState(call_id="c11-cap", consent=True, stage="sealed", draft_id="DRAFT-11C", rev=1)
    st.apply_extraction(issue="தெருவிளக்கு எரியல இருட்டா இருக்கு " * 20, landmark_spoken="டவர் பார்க்", route=r)
    cp = st.to_card_payload(loc)["copy"]
    assert cp is not None
    assert len(cp["details"]) <= cp["details_cap"] == 400
    det_row = next(f for f in cp["fields"] if f["key"] == "details")
    assert det_row["value"] == cp["details"]


def test_copy_card_has_no_personal_data() -> None:
    import re
    from core.state import DraftState, load_locale
    from primitives.routing import CivicRouter

    loc = load_locale()
    r = CivicRouter().route("garbage_not_collected", "Tower Park")
    st = DraftState(call_id="c11-priv", consent=True, stage="sealed", draft_id="DRAFT-11P", rev=1)
    st.apply_extraction(issue="குப்பை அள்ளல", landmark_spoken="டவர் பார்க்", route=r)
    cp = st.to_card_payload(loc)["copy"]
    assert cp is not None
    bad_keys = {"phone", "mobile", "caller_phone", "name", "citizen_name", "gender", "aadhaar", "email"}
    assert bad_keys.isdisjoint(k.lower() for k in cp.keys())
    for f in cp["fields"]:
        assert f["key"].lower() not in bad_keys
        assert not re.search(r"\b\d{10,12}\b", f["value"])


def test_whatsapp_url_tamil_roundtrip() -> None:
    import json, shutil, subprocess, urllib.parse
    from core.state import DraftState, load_locale
    from primitives.routing import CivicRouter

    loc = load_locale()
    r = CivicRouter().route("streetlight_out", "Tower Park")
    st = DraftState(call_id="c11-wa", consent=True, stage="sealed", draft_id="DRAFT-11W", rev=1)
    st.apply_extraction(issue="டவர் பார்க் பக்கத்துல தெருவிளக்கு எரியல", landmark_spoken="டவர் பார்க்", route=r)
    cp = st.to_card_payload(loc)["copy"]
    assert cp is not None
    sample = cp["details"]
    if shutil.which("node"):
        js = (
            "const s = JSON.parse(process.argv[1]);"
            "const url = `https://wa.me/919445061913?text=${encodeURIComponent(s)}`;"
            "const out = decodeURIComponent(url.split('?text=')[1]);"
            "if (out !== s) process.exit(1);"
            "console.log(url.length);"
        )
        res = subprocess.run(["node", "-e", js, json.dumps(sample)], capture_output=True, text=True, check=False)
        assert res.returncode == 0, res.stderr
    else:
        encoded = urllib.parse.quote(sample, safe="")
        assert urllib.parse.unquote(encoded) == sample


# ---------------------------------------------------------------------------
# Commit 12 (B1): CMWSSB and TNPDCL cards reuse the same copy card from data
# ---------------------------------------------------------------------------


def test_water_card_is_cmwssb() -> None:
    from core.state import DraftState, load_locale
    from primitives.routing import CivicRouter

    loc = load_locale()
    r = CivicRouter().route("drinking_water_supply", "Tower Park")
    assert r.portal_id == "cmwssb_gms"
    st = DraftState(call_id="c12-water", consent=True, stage="sealed", draft_id="DRAFT-12W", rev=1)
    st.apply_extraction(issue="குடிநீர் சப்ளை மூணு நாளா வரல " * 10, landmark_spoken="டவர் பார்க்", route=r)
    cp = st.to_card_payload(loc)["copy"]
    assert cp is not None
    assert cp["portal_id"] == "cmwssb_gms"
    assert cp["details_cap"] == 200
    assert len(cp["details"]) <= 200
    assert cp["whatsapp"] == "918144930308"
    assert cp["call"] == ["1916", "04445674567"]
    assert cp["whatsapp_menu_hint"]
    assert cp["portal_url"] == "https://cms-cmwssb.tn.gov.in/"
    assert cp["p0_first"] == []
    assert [f["key"] for f in cp["fields"]] == ["ccId", "cscId", "details"]


def test_live_wire_card_is_tnpdcl_with_p0_first() -> None:
    from core.state import DraftState, load_locale
    from primitives.drafts import copy_card
    from primitives.routing import CivicRouter, RouteDecision

    loc = load_locale()
    r = CivicRouter().route("live_wire_fallen_pole", "Anna Arch")
    assert r.portal_id == "tnpdcl_minnagam"
    st = DraftState(call_id="c12-wire", consent=True, stage="sealed", draft_id="DRAFT-12E", rev=1, hazard_type="P0_ELECTRICAL_HAZARD")
    st.apply_extraction(issue="கரண்ட் கம்பி அறுந்து கிடக்கு", landmark_spoken="அண்ணா ஆர்ச்", route=r)
    cp = st.to_card_payload(loc)["copy"]
    assert cp is not None
    assert cp["portal_id"] == "tnpdcl_minnagam"
    assert cp["p0_first"] == ["1912", "112"]
    assert cp["whatsapp"] is None  # hidden until owner phone check
    assert cp["call"] == ["9498794987"]
    assert "1912" in cp["keep_ready"]

    # Non-hazard TNPDCL CCMS reuses tnpdcl_minnagam via same_as, with empty p0_first
    st2 = DraftState(call_id="c12-ccms", consent=True, stage="sealed", draft_id="DRAFT-12C", rev=1)
    st2.landmark_spoken, st2.issue_spoken = "டவர் பார்க்", "மின்சாரம் இல்லை"
    cp2 = copy_card(st2, RouteDecision(portal_id="tnpdcl_ccms", resolved=True), loc)
    assert cp2 is not None and cp2["call"] == ["9498794987"] and cp2["whatsapp"] is None and cp2["p0_first"] == []


# ---------------------------------------------------------------------------
# Audit Fix 4: to_draft_payload carries ward_verified next to ward
# ---------------------------------------------------------------------------


def test_draft_payload_carries_ward_verified_flag() -> None:
    from dataclasses import replace
    from core.state import DraftState
    from primitives.routing import CivicRouter

    r_unv = CivicRouter().route("streetlight_out", "Tower Park")
    st_unv = DraftState(call_id="aud4-unv", consent=True, stage="sealed", rev=1)
    st_unv.apply_extraction(issue="தெருவிளக்கு எரியல", landmark_spoken="Tower Park", route=r_unv)
    p_unv = st_unv.to_draft_payload()["route"]
    assert p_unv["ward"] == "Ward 103"
    assert p_unv["ward_verified"] is False

    assert r_unv.place is not None
    r_ver = replace(r_unv, place=replace(r_unv.place, ward_verified=True))
    st_ver = DraftState(call_id="aud4-ver", consent=True, stage="sealed", rev=1)
    st_ver.apply_extraction(issue="தெருவிளக்கு எரியல", landmark_spoken="Tower Park", route=r_ver)
    p_ver = st_ver.to_draft_payload()["route"]
    assert p_ver["ward"] == "Ward 103"
    assert p_ver["ward_verified"] is True











