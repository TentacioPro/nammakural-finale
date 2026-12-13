"""Pass 6 fail-first tests for P6-5 (details hygiene), P6-6 (verbatim Caller's words & keyterms), P6-7 (GCC landmark copy)."""
from __future__ import annotations

import re

from core.state import DraftState, load_locale
from primitives.drafts import details_text
from primitives.routing import CivicRouter


def test_p6_5_details_hygiene_no_lowercase_after_period_and_no_subject_repeat() -> None:
    """P6-5 / F49: join duration with comma, capitalise after full stops, do not repeat subject phrase in body."""
    loc, router = load_locale(), CivicRouter()
    r_gcc = router.route("streetlight_out", "Adyar Bus Stand")
    st = DraftState(
        call_id="p6-5-c1",
        consent=True,
        stage="sealed",
        issue_spoken="தெருவுல தெரியல",
        landmark_spoken="அடையார் Bus Stand",
        duration="2 நாளா",
        route=r_gcc,
    )
    det = details_text(st, r_gcc, loc, 400)
    assert len(det) <= 400
    assert det.startswith("Subject: Non burning of Street lights")

    # 1. No lowercase English letter after a full stop (e.g. ". for 2 days")
    head = det.split("Caller's words")[0]
    assert ". for " not in head and ". since " not in head and ". daily" not in head
    assert not re.search(r"\.\s+[a-z]", head), f"Lowercase letter after period in details head: {head!r}"
    assert ", for 2 days." in head, f"Expected duration joined with comma in details head: {head!r}"

    # 2. Subject issue phrase must not be repeated as the first sentence of the body
    assert head.count("Non burning of Street lights") == 1, f"Repeated subject phrase in head: {head!r}"


def test_p6_6_callers_words_quotes_scrubbed_stt_verbatim_and_streetlight_keyterms() -> None:
    """P6-6 / F48: Caller's words quotes scrubbed STT text verbatim (never verifier paraphrase); streetlight keyterms added."""
    loc, router = load_locale(), CivicRouter()
    r_gcc = router.route("streetlight_out", "Adyar Bus Stand")

    stt_verbatim = "அடையார் Bus Stand கிட்ட 2 நாளா தெருவுல தெரியல"
    verifier_paraphrase = "தெருவிளக்கு தெரியவில்லை"

    st = DraftState(
        call_id="p6-6-c1",
        consent=True,
        stage="sealed",
        issue_spoken=verifier_paraphrase,
        landmark_spoken="அடையார் Bus Stand",
        duration="2 நாளா",
        route=r_gcc,
        turns=[
            {"turn_id": 1, "text": stt_verbatim, "rev": 0},
            {"turn_id": 2, "text": "தெரியலையே", "rev": 1},
            {"turn_id": 3, "text": "சரி", "rev": 1},
        ],
    )
    det = details_text(st, r_gcc, loc, 400)
    assert "Caller's words (Tamil): " in det
    quoted = det.split("Caller's words (Tamil): ", 1)[1]
    assert quoted == stt_verbatim, f"Expected verbatim STT text, got: {quoted!r}"
    assert verifier_paraphrase not in det

    # When both turns and issue_spoken are empty, omit the "Caller's words" label cleanly
    st_empty = DraftState(
        call_id="p6-6-empty", consent=True, stage="sealed",
        issue_spoken="", landmark_spoken="அடையார்", route=r_gcc,
    )
    det_empty = details_text(st_empty, r_gcc, loc, 400)
    assert "Caller's words" not in det_empty

    # Streetlight keyterms present in locale.yaml
    kts = set(loc.get("keyterms") or [])
    for term in ("எரியல", "எரியலை", "எரியவில்லை"):
        assert term in kts, f"Missing streetlight keyterm: {term}"


def test_p6_7_gcc_card_no_pin_has_5_copy_fields_including_landmark_and_no_pin_hint() -> None:
    """P6-7 / F51: GCC card with no pin offers 5 copy fields (including Landmark) and TA/EN no-pin guidance."""
    loc, router = load_locale(), CivicRouter()
    r_gcc = router.route("streetlight_out", "Adyar Bus Stand")
    st = DraftState(
        call_id="p6-7-gcc",
        consent=True,
        stage="sealed",
        draft_id="DRAFT-P67A1",
        rev=1,
        issue_spoken="தெருவுல தெரியல",
        landmark_spoken="அடையார் Bus Stand",
        duration="2 நாளா",
        route=r_gcc,
    )
    cp = st.to_card_payload(loc)["copy"]
    assert cp is not None
    keys = [f["key"] for f in cp["fields"]]
    assert len(keys) == 5, f"Expected 5 GCC copy fields with no pin, got {keys}"
    assert keys == ["pac-input", "landmark", "specificComplaintType", "specificComplaintSubType", "details"]
    lm_row = next(f for f in cp["fields"] if f["key"] == "landmark")
    assert lm_row["label"] == "Landmark" and lm_row["value"] == "அடையார் Bus Stand"
    hint = cp.get("no_pin_hint")
    assert isinstance(hint, dict)
    assert "அடையார் Bus Stand" in hint["ta"] and "pin" in hint["ta"].lower()
    assert "அடையார் Bus Stand" in hint["en"] and "pin" in hint["en"].lower()


def test_p6_15_c3_details_under_400_keeps_urgent_no_place_repeat_and_word_boundary_cut() -> None:
    """P6-15 / F61: C3 details shape <= 400, keeps URGENT prefix, no repeated place/office, no mid-word cut."""
    loc, router = load_locale(), CivicRouter()
    r_gcc = router.route("water_logging_flood", "திருவான்மியூர்")
    lm = "திருவான்மியூர் bus stand back side street, Saravana Bakery left turn"
    long_words = (
        "வெள்ளம் சரி இல்ல மழைத்தண்ணி வீட்டுக்குள்ள வருது முதியவர் வெளியே வர முடியல "
        "தெருவுல முழங்கால் அளவு தண்ணி நிக்குது உடனடியா உதவி தேவைப்படுது "
        "பக்கத்து வீடுகளுக்கும் தண்ணி புகுந்து மின்சாரம் துண்டிக்கப்பட்டு ரொம்ப சிரமமா இருக்கு"
    )
    st = DraftState(
        call_id="p6-15-c3",
        consent=True,
        stage="sealed",
        hazard_type="P0_FLOOD_RESCUE",
        issue_spoken="வீட்டுக்குள்ள மழைத்தண்ணி வருது",
        landmark_spoken=lm,
        route=r_gcc,
        turns=[{"turn_id": 1, "text": long_words, "rev": 0}],
    )
    det = details_text(st, r_gcc, loc, 400)
    assert len(det) <= 400
    assert det.startswith("URGENT: person trapped. Subject: Stagnation of Water")

    head, _, quoted = det.partition("Caller's words (Tamil): ")
    # Landmark and office must appear only once in head (no repeated Subject place in body)
    assert head.count("திருவான்மியூர் bus stand") == 1, f"Repeated landmark in head: {head!r}"
    assert head.count("Greater Chennai Corporation") == 1, f"Repeated office in head: {head!r}"

    # When Caller's words is truncated, it must end at a whole word followed by '…' (never mid-word)
    assert quoted.endswith("…"), f"Expected word-boundary ellipsis in long C3 details: {quoted!r}"
    kept_words = quoted[:-1].strip().split()
    src_words = long_words.split()
    assert kept_words and kept_words == src_words[: len(kept_words)], (
        f"Mid-word cut detected! kept_last={kept_words[-1]!r}, expected={src_words[len(kept_words)-1]!r}"
    )


def test_p6_17_places_resolve_folds_tamil_letter_variants() -> None:
    """P6-17 / F58: places.resolve folds ல/ள/ழ, ன/ண/ந, ர/ற before comparing."""
    from primitives.places import resolve as resolve_place
    from primitives.routing import norm_text

    router = CivicRouter()

    # 1. Exact spec check: "வேலச்சேரியில" -> Velachery (GCC), even on an index containing ONLY "வேளச்சேரி"
    vel_only_index = {
        "districts": {},
        "aliases": {"வேளச்சேரி": router._index["aliases"]["வேளச்சேரி"]},
    }
    pl_vel = resolve_place(vel_only_index, norm_text, "வேலச்சேரியில")
    assert pl_vel is not None and pl_vel.area_type == "gcc" and pl_vel.district == "Chennai"

    # Full router check for "வேலச்சேரியில" and "வேழச்சேரியில" (ல/ள/ழ)
    for variant in ("வேலச்சேரியில", "வேழச்சேரியில"):
        r = router.route("water_logging_flood", variant)
        assert r.resolved and r.portal_id == "gcc_pgrs" and r.district == "Chennai", f"Failed on {variant}: {r}"

    # 2. ல/ள/ழ on another Chennai place without manual variant: கொலத்தூர்ல -> Kolathur (GCC)
    r_kol = router.route("water_logging_flood", "கொலத்தூர்ல")
    assert r_kol.resolved and r_kol.portal_id == "gcc_pgrs" and r_kol.district == "Chennai"

    # 3. ன/ண/ந folding: அன்னா நகர்ல -> Anna Nagar (GCC)
    r_anna = router.route("streetlight_out", "அன்னா நகர்ல")
    assert r_anna.resolved and r_anna.portal_id == "gcc_pgrs" and r_anna.district == "Chennai"

    # 4. ர/ற folding: மதுறையில -> Madurai
    r_mdu = router.route("streetlight_out", "மதுறையில")
    assert r_mdu.resolved and r_mdu.district == "Madurai"




