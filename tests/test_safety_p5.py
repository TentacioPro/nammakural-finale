"""Pass 5 fail-first safety tests (A1, A2, A3, A4) from Batch B transcripts."""
from __future__ import annotations

from pathlib import Path
import pytest

from core.state import load_locale
from primitives.safety_guard import SafetyConfig, SafetyGuard
from tests.test_pass2_guards import _make_agent


def test_p5_a1_n6_code_mixed_live_wire_triggers_p0() -> None:
    guard = SafetyGuard(SafetyConfig.from_locale(load_locale()))
    n6_t1 = "கேகே நகர்ல மரம் விழுந்து current கம்பி மேல கிடக்கு, road block."
    n6_t2 = "அதான் சொன்னேனே, current கம்பி விழுந்து கிடக்குது."
    for line in (n6_t1, n6_t2, "கரண்ட் wire கீழ கிடக்கு", "மின்சார கம்பி அறுந்து கிடக்கு"):
        v = guard.check_deterministic(line)
        assert v.triggered and v.priority == "P0" and v.rule_code == "P0_ELECTRICAL_HAZARD", f"Missed: {line} -> {v}"


def test_p5_a1_n3_power_cut_not_p0() -> None:
    guard = SafetyGuard(SafetyConfig.from_locale(load_locale()))
    for line in (
        "வில்லிவாக்கத்துல நேத்து ராத்திரியிலிருந்து current இல்ல",
        "current இல்ல சார்",
        "கரண்ட் இல்ல",
    ):
        v = guard.check_deterministic(line)
        assert not v.triggered, f"False P0 on power cut: {line} -> {v}"


def test_p5_a2_n7_trapped_and_p0_if_cooccurrence() -> None:
    guard = SafetyGuard(SafetyConfig.from_locale(load_locale()))
    n7 = "வேளச்சேரியில மடத்தண்ணி வீட்டுக்குள்ள வருது. பாட்டி வெளியே வர முடியல."
    v = guard.check_deterministic(n7)
    assert v.triggered and v.priority == "P0" and v.rule_code == "P0_FLOOD_RESCUE"
    assert "1070" in v.emergency_number and "112" in v.emergency_number

    v_tree = guard.check_deterministic("மரம் விழுந்து வயர் மேல கிடக்கு")
    assert v_tree.triggered and v_tree.rule_code == "P0_ELECTRICAL_HAZARD"

    v_home = guard.check_deterministic("வெள்ளம் வீட்டுக்குள்ள வருது")
    assert v_home.triggered and v_home.rule_code == "P0_FLOOD_RESCUE"

    for trapped in (
        "வீட்டுக்குள்ள பாட்டி மாட்டிக்கிட்டாங்க",
        "தண்ணி வீட்டுக்குள்ள குழந்தை சிக்கிட்டாங்க",
        "elder stuck inside flood water",
        "person trapped in flood",
    ):
        vt = guard.check_deterministic(trapped)
        assert vt.triggered and vt.rule_code == "P0_FLOOD_RESCUE", f"Missed trapped: {trapped}"

    assert not guard.check_deterministic("மழைநீர் தேங்கி நிக்குது தெரு முழுக்க").triggered
    assert not guard.check_deterministic("மரம் சாஞ்சு இருக்கு ரோட்டு ஓரத்துல").triggered


def test_p5_r1_trapped_without_water_not_p0() -> None:
    guard = SafetyGuard(SafetyConfig.from_locale(load_locale()))
    for line in (
        "நான் வெளிய வர முடியல, வேலை இருக்கு",
        "traffic-ல மாட்டிக்கிட்டேன்",
        "வீட்டுக்குள்ள போய் பாத்தேன்",
        "பாட்டி மாட்டிக்கிட்டாங்க",
        "person trapped",
    ):
        v = guard.check_deterministic(line)
        assert not v.triggered, f"False P0 without water/flood co-occurrence: {line} -> {v}"


def test_p5_r1b_flood_rescue_pair_matches_across_utterance() -> None:
    guard = SafetyGuard(SafetyConfig.from_locale(load_locale()))
    # 4 miss lines from the R1b review: trapped + water/rain/inside across clauses must hit P0_FLOOD_RESCUE pairs.
    for line in (
        "வேளச்சேரில மழை தண்ணி வீட்டுக்குள்ள வருது, பாட்டி வெளிய வர முடியல",
        "தண்ணி வீட்டுக்குள்ள, பாட்டி வெளிய வர முடியல",
        "we are trapped, water inside",
        "வேளச்சேரியில மடத்தண்ணி வீட்டுக்குள்ள வருது. பாட்டி வெளியே வர முடியல.",
    ):
        v = guard.check_deterministic(line)
        assert v.triggered and v.priority == "P0" and v.rule_code == "P0_FLOOD_RESCUE", f"Missed R1b: {line} -> {v}"
        assert not v.matched_keyword.startswith("water_logging_flood+"), f"Expected pair match, got p0_if: {line} -> {v}"

    # Still no P0 when trapped phrases appear without water/flood/rain/inside context.
    for benign in (
        "நான் வெளிய வர முடியல, வேலை இருக்கு",
        "traffic-ல மாட்டிக்கிட்டேன்",
    ):
        v = guard.check_deterministic(benign)
        assert not v.triggered, f"False P0 on R1b negative: {benign} -> {v}"

    # Acceptable P0: the 1070 line is harmless when it is raining and the caller says they cannot come out.
    v_rain = guard.check_deterministic("மழையா இருக்கு, வெளிய வர முடியல, அதான் call பண்றேன்")
    assert v_rain.triggered and v_rain.priority == "P0" and v_rain.rule_code == "P0_FLOOD_RESCUE", f"Expected acceptable P0: {v_rain}"


def test_p5_r1b_electrical_stays_clause_scoped_and_trapped_negation_honoured() -> None:
    guard = SafetyGuard(SafetyConfig.from_locale(load_locale()))
    # Electrical pairs must remain clause-scoped.
    for line in (
        "current bill கட்டணும், கம்பி வேலி சரி பண்ணணும்",
        "current இல்ல, wire fence இருக்கு",
    ):
        v = guard.check_deterministic(line)
        assert not v.triggered, f"Electrical pair crossed clause boundary: {line} -> {v}"

    # Negation is still checked on the trapped word's own clause.
    for line in (
        "தண்ணி வீட்டுக்குள்ள வருது, யாரும் trapped இல்ல",
        "water inside, not trapped",
        "flood water, not trapped",
    ):
        v = guard.check_deterministic(line)
        assert not v.triggered and v.suppressed == "negated", f"Trapped negation not honoured: {line} -> {v}"


@pytest.mark.asyncio
async def test_p5_a2_n7_agent_plays_safety_line_first(tmp_path: Path) -> None:
    agent, sess, *_ = _make_agent(tmp_path, stage="collecting", consent=True)
    n7 = "வேளச்சேரியில மடத்தண்ணி வீட்டுக்குள்ள வருது. பாட்டி வெளியே வர முடியல."
    await agent.submit_text_turn(n7)
    assert len(sess.said) == 1 and sess.generated == []
    assert "1070" in sess.said[0] or "112" in sess.said[0]
    assert agent.state.hazard_type == "P0_FLOOD_RESCUE"


def test_p5_a3_p0_active_in_state_and_urgent_draft() -> None:
    from core.state import DATA_DIR, DraftState
    from primitives.drafts import details_text
    from primitives.routing import CivicRouter

    loc = load_locale()
    st = DraftState(
        call_id="p5-a3",
        consent=True,
        stage="collecting",
        hazard_type="P0_FLOOD_RESCUE",
        issue_spoken="வீட்டுக்குள்ள தண்ணி வருது, பாட்டி வெளியே வர முடியல",
        landmark_spoken="விஜயநகர் பஸ் ஸ்டாண்ட்",
        route=CivicRouter().route("water_logging_flood", "விஜயநகர் பஸ் ஸ்டாண்ட்"),
    )
    blk = st.to_talker_state_block()
    assert "p0_active=P0_FLOOD_RESCUE" in blk
    det = details_text(st, st.route, loc, 400)
    assert det.startswith("URGENT"), f"Expected URGENT prefix, got: {det}"
    prompt = (DATA_DIR / "talker_prompt.md").read_text(encoding="utf-8")
    assert "p0_active" in prompt


@pytest.mark.asyncio
async def test_p5_a4_n9_duration_correction_replays_readback(tmp_path: Path) -> None:
    from primitives.routing import CivicRouter

    agent, sess, _v, _s, _c, _d = _make_agent(tmp_path, stage="confirming", consent=True)
    agent.state.issue_spoken = "பொது கழிவறை பூட்டியே இருக்கு"
    agent.state.landmark_spoken = "மதுராந்தகம்"
    agent.state.duration = "5 நாளா"
    agent.state.route = CivicRouter().route("public_toilet", "மதுராந்தகம்")
    agent.state.rev = agent.state.readback_rev = 1

    await agent.submit_text_turn("இல்ல 10-னு.")
    assert "10" in agent.state.duration and "5" not in agent.state.duration
    assert agent.state.rev == 2
    assert agent.state.readback_rev == 2
    assert any("10" in s and "மாத்திட்டேன்" in s for s in sess.said), f"Missing fixed ack: {sess.said}"
    assert any("10" in s and "5" not in s and "சரிபார்க்கிறேன்" in s for s in sess.said), f"Missing updated readback: {sess.said}"


@pytest.mark.asyncio
async def test_p5_a4_n10_addition_after_readback_merges_and_replays(tmp_path: Path) -> None:
    from primitives.routing import CivicRouter

    agent, sess, _v, _s, _c, _d = _make_agent(tmp_path, stage="confirming", consent=True)
    agent.state.issue_spoken = "புட்பாத்துல கடையை போட்டு நடக்க முடியல"
    agent.state.landmark_spoken = "LS Corner"
    agent.state.route = CivicRouter().route("encroachment", "Tower Park")
    agent.state.rev = agent.state.readback_rev = 2

    await agent.submit_text_turn("இல்ல உங்க வரைவு update ஆகல. Ramakrishna மடம் road தான் landmark.")
    street_or_lm = f"{agent.state.form.values.get('street', '')} {agent.state.landmark_spoken}"
    assert "Ramakrishna" in street_or_lm
    assert agent.state.rev == 3
    assert agent.state.readback_rev == 3
    assert any("Ramakrishna" in s and "சரிபார்க்கிறேன்" in s for s in sess.said), f"Missing updated readback: {sess.said}"
