"""Deterministic tests for Chennai GCC/CMWSSB + Ward 103 routing, consent, double seal, and TTS chunking."""
from __future__ import annotations

from core.state import (
    CivicRouter,
    DraftState,
    detect_consent_detail,
    detect_register,
    has_phrase,
    is_backchannel,
    is_pure_confirmation,
    load_locale,
)
from core.talker import SPEAKABLE_RE, chunk_for_tts, trim_and_cap_pcm


def test_chennai_gcc_cmwssb_crosswalk_and_ward_103_pilot() -> None:
    router = CivicRouter()
    assert len(router.valid_intents()) == 17

    # Ward 103 / Zone 08 streetlight -> GCC PGRS (both Latin & Tamil script)
    r1 = router.route("streetlight_out", "Anna Nagar Tower Park Vth Ave")
    assert r1.portal_id == "gcc_pgrs"
    assert r1.helpline == "1913"
    assert r1.ward == "Ward 103"
    assert r1.zone == "Zone 08"
    assert r1.route_label == "draft route"
    assert router.route("streetlight_out", "அண்ணா நகர் டவர் பார்க் பின்புறம்").ward == "Ward 103"

    # Chennai drinking water -> CMWSSB crosswalk
    r2 = router.route("drinking_water_supply", "Tower Park back side")
    assert r2.portal_id == "cmwssb_gms"
    assert r2.helpline == "1916"
    assert r2.ward == "Ward 103"

    # Ambiguous Anna Nagar without landmark -> NEVER guesses ward!
    r3 = router.route("garbage_not_collected", "Anna Nagar")
    assert r3.portal_id == "gcc_pgrs"
    assert r3.ward is None
    assert r3.place is not None and len(r3.place.choices) >= 2

    # Outside Chennai: Madurai water -> ulb_madurai (P4-9b), other corporations (Salem) -> TWAD Punal
    r4 = router.route("drinking_water_supply", "Kuruvikaran Salai, Madurai")
    assert r4.portal_id == "ulb_madurai"
    assert r4.district == "Madurai"
    r5 = router.route("drinking_water_supply", "Salem")
    assert r5.portal_id == "twad_punal"
    assert r5.district == "Salem"


def test_same_turn_consent_plus_complaint_and_decline() -> None:
    locale = load_locale()
    dec, rem = detect_consent_detail("ஆமா, அண்ணா நகர்ல தெருவிளக்கு எரியல", locale)[:2]
    assert dec == "yes"
    assert "அண்ணா நகர்ல" in rem and "தெருவிளக்கு" in rem

    # சம்மதம் grants consent; removed English-homophone "சம் ஆஃப் தெம்" is unclear (2e item 11)
    assert detect_consent_detail("சம்மதம்", locale)[:2] == ("yes", "")
    assert detect_consent_detail("சம் ஆஃப் தெம்", locale)[:2] == ("unclear", "")
    dec3, rem3 = detect_consent_detail("ஆ ஆமாம்.", locale)[:2]
    assert dec3 == "yes" and rem3 == ""
    dec4, rem4 = detect_consent_detail("ஆ ஆமாம், Anna Nagar-ல street light எரியல", locale)[:2]
    assert dec4 == "yes" and "Anna Nagar" in rem4
    assert is_pure_confirmation("ஆ உறுதி.", locale)

    dec_no, _ = detect_consent_detail("வேண்டாம்", locale)[:2]
    assert dec_no == "no"

    dec_unc, _ = detect_consent_detail("என்ன சொல்றீங்க?", locale)[:2]
    assert dec_unc == "unclear"
    dec_clar, _ = detect_consent_detail("இல்ல புரியல. Hello.", locale)[:2]
    assert dec_clar == "unclear"


def test_append_only_issue_exact_landmark_and_rev_bound_seal() -> None:
    locale = load_locale()
    router = CivicRouter()
    st = DraftState(call_id="c1", consent=True, stage="collecting")

    r = router.route("streetlight_out", "Tower Park கிட்ட")
    st.apply_extraction(issue_delta="தெருவிளக்கு எரியல", landmark_spoken="Tower Park கிட்ட", route=r)
    assert st.rev == 1
    assert st.landmark_spoken == "Tower Park கிட்ட"  # never overwritten with canonical street!
    assert st.route.canonical_landmark == "Tower Park Back Side · Vth Ave"

    # Corrections append to issue_spoken, never overwrite
    st.apply_extraction(issue_delta="மூணு நாளா இருட்டா இருக்கு")
    assert "தெருவிளக்கு எரியல" in st.issue_spoken
    assert "மூணு நாளா இருட்டா இருக்கு" in st.issue_spoken
    assert st.rev == 2

    # Confirming on rev 2, then edit resets confirmations to 0
    st.stage, st.readback_rev, st.confirmations = "confirming", st.rev, 1
    st.apply_extraction(landmark_spoken="Anna Arch பக்கத்துல")
    assert st.rev == 3
    assert st.confirmations == 0
    assert st.stage == "collecting"

    # Pure confirmation accepts natural variants + Sarvam mishears, rejects mixed edits
    for ok in ["உறுதி", "ஆமா", "சரி", "கரெக்ட்", "ok", "ஒழி", "ஒளிதி", "ஆமா சரி"]:
        assert is_pure_confirmation(ok, locale), f"Should accept: {ok}"
    for mixed in ["ஆமா ஆனால் அது Anna Arch", "இல்ல தப்பு", "தெருவிளக்கு மாத்துங்க"]:
        assert not is_pure_confirmation(mixed, locale), f"Should reject mixed: {mixed}"

    # Card exposes draft route label
    card = st.to_card_payload()
    assert card["draft_route"]["label"] == "draft route"


def test_sticky_register_stop_cues_backchannels_and_tts_chunking() -> None:
    locale = load_locale()
    # Ignore 1-2 word flips
    assert detect_register("ok", "ta") == "ta"
    assert detect_register("ஆமா சரி", "en") == "en"
    assert detect_register("Anna Nagar ல street light எரியல", "ta") == "tanglish"
    assert detect_register("The street light is not working here", "ta") == "en"

    assert has_phrase("நிறுத்துங்க", locale)
    assert has_phrase("இல்ல இல்ல அது தப்பு", locale)
    assert has_phrase("please stop now", locale)
    assert is_backchannel("ம்ம்", locale, silent_only=True)
    assert not is_backchannel("ஆமா", locale, silent_only=True)
    assert is_backchannel("ok", locale, silent_only=False)

    # Does not flush tiny 1-word lead-in ("சரிங்க,") alone (prevents mid-reply TTS underrun); SPEAKABLE filters empty punctuation
    chunks, rem, sent = chunk_for_tts("சரிங்க, எந்த இடத்தில் பிரச்சனை? உடனே சொல்லுங்க. ", first_clause_sent=False)
    assert sent is True
    assert chunks[0] == "சரிங்க, எந்த இடத்தில் பிரச்சனை?"
    assert any("உடனே சொல்லுங்க." in c for c in chunks)
    assert not SPEAKABLE_RE.search("... — ! ")
    assert SPEAKABLE_RE.search("சரி.")

    # trim_and_cap_pcm trims dead-air edges and caps 400ms intra-reply silence to <=160ms
    import numpy as np
    sr = 22050
    step = sr // 50  # 20ms
    tone = (np.sin(np.linspace(0, 2 * np.pi * 440 * 0.1, step * 5)) * 8000).astype(np.int16)
    lead_sil = np.zeros(step * 10, dtype=np.int16)   # 200ms
    mid_sil = np.zeros(step * 20, dtype=np.int16)    # 400ms
    trail_sil = np.zeros(step * 10, dtype=np.int16)  # 200ms
    raw = np.concatenate([lead_sil, tone, mid_sil, tone, trail_sil]).tobytes()
    capped = trim_and_cap_pcm(raw, sr, edge_pad_ms=20, max_silence_ms=160)
    arr = np.frombuffer(capped, dtype=np.int16)
    # 20ms lead + 100ms tone + 160ms capped silence + 100ms tone + 20ms trail = 400ms (20 frames)
    assert len(arr) <= step * 21
    assert len(arr) >= step * 18
