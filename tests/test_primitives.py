"""Deterministic unit tests for salvaged & companion primitives (NO FakeSTT/FakeLLM)."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from core.state import DATA_DIR, load_locale
from primitives.dedup_store import DedupStore
from primitives.draft_store import DraftLifecycle, SQLiteDraftStore
from primitives.emergency import EmergencyAudio, EmergencyClipError
from primitives.filing_guard import FilingGuard
from primitives.privacy_firewall import AADHAAR_MARK, PrivacyConfig, PrivacyFirewall, looks_like_aadhaar


class FakeClock:
    def __init__(self, t: float = 1_700_000_000.0) -> None:
        self.t = t

    def now(self) -> float:
        return self.t

    def advance(self, dt: float) -> None:
        self.t += dt


def test_privacy_firewall_redacts_pii_and_preserves_service_number_and_civic_ids() -> None:
    locale = load_locale()
    fw = PrivacyFirewall(PrivacyConfig.from_locale(locale))

    # Phone digits + email + OTP
    r = fw.scrub("Call 9840123456 or test@example.com OTP is 482910 at Ward 103 Zone 08 CASE-99A")
    assert "[REDACTED_PHONE]" in r.redacted_text
    assert "[REDACTED_EMAIL]" in r.redacted_text
    assert "[REDACTED_OTP]" in r.redacted_text
    assert "9840123456" not in r.redacted_text
    assert "Ward 103" in r.redacted_text
    assert "Zone 08" in r.redacted_text
    assert "CASE-99A" in r.redacted_text

    # Valid Verhoeff Aadhaar redacted
    valid_aadhaar = "234123412346"
    assert looks_like_aadhaar(valid_aadhaar)
    r_aa = fw.scrub(f"என் ஆதார் {valid_aadhaar}")
    assert AADHAAR_MARK in r_aa.redacted_text
    assert valid_aadhaar not in r_aa.redacted_text

    # Fixed \b boundary in _SERVICE_NO_RE: EB service number NOT mislabelled as Aadhaar
    r_sc = fw.scrub(f"EB service number {valid_aadhaar}")
    assert AADHAAR_MARK not in r_sc.redacted_text

    # Spoken Tamil/English phone digits redacted
    r_sp = fw.scrub("என் நம்பர் ஒன்பது எட்டு நாலு பூஜ்ஜியம் ஒன்னு ரெண்டு மூணு நாலு அஞ்சு ஆறு")
    assert "[REDACTED_PHONE]" in r_sp.redacted_text
    assert "phone_spoken" in r_sp.redactions_applied

    # Deep dict scrub masks phone keys & inline phone strings
    d = fw.scrub_dict({"contact_phone": "9840123456", "note": "call 9840123456 at Ward 103"})
    assert d["contact_phone"] == "[REDACTED]"
    assert "9840123456" not in d["note"]
    assert "Ward 103" in d["note"]


def test_filing_guard_blocks_claims_in_en_ta_tanglish() -> None:
    fg = FilingGuard.from_data(DATA_DIR / "filing_claims.yaml")
    for bad in [
        "Your complaint has been filed with GCC.",
        "We submitted your grievance to CMWSSB.",
        "உங்கள் புகார் பதிவு செய்யப்பட்டது.",
        "நாம் அனுப்பிவிட்டோம்.",
        "Complaint file pannitom sir.",
        "Register aayiduchu.",
    ]:
        res = fg.check(bad)
        assert not res.ok, f"FilingGuard missed: {bad}"
        assert res.reason == "filing_claim"

    for good in [
        "உங்கள் புகார் வரைவு தயார் ஆகிவிட்டது.",
        "இது எந்த அலுவலகத்திற்கும் அனுப்பப்படவில்லை.",
        "Anna Nagar Tower Park streetlight draft saved for your confirmation.",
    ]:
        assert fg.check(good).ok, f"FilingGuard false positive: {good}"


def test_draft_store_lifecycle_and_idempotency() -> None:
    clk = FakeClock()
    store = SQLiteDraftStore(":memory:", clock=clk)
    lc = DraftLifecycle(store, clock=clk, grace_s=10.0)

    rec = store.get_or_create("call-1")
    store.save_revision(rec.draft_id, 1, {"issue_spoken": "தெருவிளக்கு எரியல"}, sealed=False)
    assert store.count_drafts("call-1") == 1

    # Unexpected disconnect starts grace; reconnect inside 10s cancels it
    lc.on_disconnect("call-1")
    clk.advance(5.0)
    assert lc.sweep() == []
    lc.on_reconnect("call-1")
    clk.advance(10.0)
    assert lc.sweep() == []

    # Second disconnect expires after 10s -> finalized as incomplete
    lc.on_disconnect("call-1")
    clk.advance(11.0)
    finalized = lc.sweep()
    assert finalized == [rec.draft_id]
    assert store.get("call-1").lifecycle.outcome == "incomplete"
    # Idempotent finalize
    assert store.finalize(rec.draft_id) is False
    assert len(store.finalizations(rec.draft_id)) == 1


def test_dedup_store_24h_window_hazard_and_test_bypass() -> None:
    clk = FakeClock()
    dd = DedupStore(":memory:", clock=clk, window_s=86400.0)
    assert not dd.check("Ward 103", "GCC Electrical Dept").duplicate
    assert dd.record("Ward 103", "GCC Electrical Dept", "DRAFT-AAA") is True

    # Duplicate inside 24h
    hit = dd.check("Ward 103", "GCC Electrical Dept")
    assert hit.duplicate and hit.existing_draft_id == "DRAFT-AAA"

    # Bypassed for safety hazards & test runs
    assert not dd.check("Ward 103", "GCC Electrical Dept", is_hazard=True).duplicate
    assert not dd.check("Ward 103", "GCC Electrical Dept", is_test=True).duplicate

    # Expires after 24h
    clk.advance(86401.0)
    assert not dd.check("Ward 103", "GCC Electrical Dept").duplicate


def test_emergency_manifest_sha256_verification(tmp_path: Path) -> None:
    pcm = b"\x00\x01" * 100
    clip_file = tmp_path / "fire.pcm"
    clip_file.write_bytes(pcm)
    digest = hashlib.sha256(pcm).hexdigest()

    manifest = tmp_path / "manifest.json"
    manifest.write_text(
        json.dumps({
            "sample_rate": 22050,
            "clips": [{"guidance_id": "guidance/P0_FIRE_EXPLOSION", "language": "ta", "file": "fire.pcm", "sha256": digest}],
        }),
        encoding="utf-8",
    )
    ea = EmergencyAudio.from_manifest(manifest, required=[("guidance/P0_FIRE_EXPLOSION", "ta")], strict=True)
    assert ea.get("guidance/P0_FIRE_EXPLOSION", "ta") == pcm

    # Tampered clip fails sha256 verification
    clip_file.write_bytes(b"\xff\xff" * 100)
    with pytest.raises(EmergencyClipError, match="sha256 mismatch"):
        EmergencyAudio.from_manifest(manifest, strict=True)
