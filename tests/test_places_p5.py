"""Pass 5 fail-first places & routing tests (D1, D2, D3) from Batch B transcripts."""
from __future__ import annotations

from primitives.routing import CivicRouter


def test_p5_d1_gcc_localities_suffix_strip_trichy_and_madurantakam_fuzzy() -> None:
    router = CivicRouter()
    for place in ("வில்லிவாக்கத்துல", "அம்பத்தூர்", "கேகே நகர்ல", "பெருங்குடி", "மைலாப்பூர் LS Corner கிட்ட"):
        r = router.route("streetlight_out", place)
        assert r.resolved and r.place is not None and r.place.lgd_code == "252294", f"Failed GCC for {place}: {r}"
        assert r.portal_id == "gcc_pgrs"

    # N2 Trichy + Srirangam -> ulb_trichy (252749)
    r_n2 = router.route("stray_animals", "திருச்சி ஸ்ரீரங்கம் கோவில் பக்கத்துல தெருநாய் தொல்லை")
    assert r_n2.resolved and r_n2.place is not None and r_n2.place.lgd_code == "252749"
    assert r_n2.portal_id == "ulb_trichy"

    # City-word first even for unindexed landmark
    r_city = router.route("stray_animals", "திருச்சி புது டீ கடை பக்கத்துல")
    assert r_city.resolved and r_city.place is not None and r_city.place.lgd_code == "252749"

    # N9: district_hint extracted from "<X> மாவட்டம்" + fuzzy match (edit distance <= 2) -> Madurantakam municipality
    r_n9 = router.route("public_toilet", "செங்கல்பட்டு மாவட்டம் மதுராங்கம் Town-ல பொது கழிவறை பூட்டியே இருக்கு 5 நாளா.")
    assert r_n9.resolved and r_n9.place is not None
    assert r_n9.place.lgd_code == "252347" and r_n9.place.kind == "municipality"
    assert r_n9.district == "Chengalpattu"
    assert "Corporation" not in r_n9.department


def test_p5_d2_bus_service_mtc_service_area_vs_tnstc() -> None:
    from core.state import DraftState, load_locale

    router = CivicRouter()
    for cma_place in ("தாம்பரம் bus stop-ல 21G bus நிக்காம போகுது", "ஆவடி பஸ் ஸ்டாண்ட்", "பூந்தமல்லி"):
        r = router.route("bus_service", cma_place)
        assert r.portal_id == "mtc_149", f"Expected MTC for {cma_place}, got {r}"
        assert r.department == "MTC" and r.helpline == "149"

    st = DraftState(call_id="p5-d2-mtc", consent=True, stage="sealed", draft_id="DRAFT-D2MTC1", rev=1)
    st.apply_extraction(
        issue="21G bus நிக்காம போகுது",
        landmark_spoken="தாம்பரம் bus stop",
        route=router.route("bus_service", "தாம்பரம் bus stop"),
    )
    cp = st.to_card_payload(load_locale())["copy"]
    assert cp is not None and "149" in cp["call"] and "1100" not in cp["call"]

    r_mdu = router.route("bus_service", "மதுரை மாட்டுத்தாவணி")
    assert r_mdu.portal_id == "tnstc_bus" and "TNSTC" in r_mdu.department


def test_p5_d3_ccmc_whatsapp_and_phone_in_cards() -> None:
    from primitives.drafts import load_cards

    load_cards.cache_clear()
    cards = load_cards()
    ccmc = cards["ccmc_grievance"]
    assert ccmc.get("whatsapp") == "918190000200"
    assert "04222302323" in (ccmc.get("call") or [])
    trichy = cards["ulb_trichy"]
    assert trichy.get("whatsapp") == "918300113000"
    assert "18001021994" in (trichy.get("call") or [])
