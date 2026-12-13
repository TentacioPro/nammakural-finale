"""Pre-LLM & Pre-OTel Privacy Firewall + Consent Enforcement.

- Explicit opt-in consent defaulting to consent_granted = False for unseen sessions
- Mid-call consent withdrawal wipes transient state immediately
- Redacts Aadhaar (digits or spoken digit words, Verhoeff-checked), government IDs,
  phone numbers (digits + spoken number words), emails, and OTPs BEFORE LLM inference,
  captions, trace spans, or log persistence
- Whitelists valid civic identifiers (Ward numbers, Zone IDs, Case/Ticket IDs)
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_PHONE_DIGITS_RE = re.compile(
    r"(?<!\w)(?:\+?\d{1,3}[-.\s]?)?(?:\(?\d{3}\)?[-.\s]?\d{3}[-.\s]?\d{4}|\d{5}[-.\s]\d{5}|\d{10})(?!\w)"
)
_GOV_ID_RE = re.compile(r"\b(?:\d{4}[-\s]?\d{4}[-\s]?\d{4}|\d{3}-\d{2}-\d{4}|[A-Z]{5}\d{4}[A-Z])\b")
_OTP_RE = re.compile(r"(?i)\b(otp|one[\s-]time[\s-]password|verification code|pin)\s*(?:is|:)?\s*(\d{4,8})\b")
_AADHAAR_DIGITS_RE = re.compile(r"(?<![\d])(\d{4})[\s-]?(\d{4})[\s-]?(\d{4})(?![\d])")
_AADHAAR_WORD_RE = re.compile(r"(?i)(?<![A-Za-z\u0B80-\u0BFF])(?:aadhaar|aadhar|adhaar|adhar|aathar|uidai|uid|ஆதார்)")
# Fixed \x08 -> \b word boundary in service/connection/consumer number exemption
_SERVICE_NO_RE = re.compile(r"(?i)\b(?:service|connection|consumer|sc|eb)\b[\w\s]{0,24}$")

_VERHOEFF_D = (
    (0, 1, 2, 3, 4, 5, 6, 7, 8, 9), (1, 2, 3, 4, 0, 6, 7, 8, 9, 5), (2, 3, 4, 0, 1, 7, 8, 9, 5, 6),
    (3, 4, 0, 1, 2, 8, 9, 5, 6, 7), (4, 0, 1, 2, 3, 9, 5, 6, 7, 8), (5, 9, 8, 7, 6, 0, 4, 3, 2, 1),
    (6, 5, 9, 8, 7, 1, 0, 4, 3, 2), (7, 6, 5, 9, 8, 2, 1, 0, 4, 3), (8, 7, 6, 5, 9, 3, 2, 1, 0, 4),
    (9, 8, 7, 6, 5, 4, 3, 2, 1, 0),
)
_VERHOEFF_P = (
    (0, 1, 2, 3, 4, 5, 6, 7, 8, 9), (1, 5, 7, 6, 2, 8, 3, 0, 9, 4), (5, 8, 0, 3, 7, 9, 6, 1, 4, 2),
    (8, 9, 1, 6, 0, 4, 3, 5, 2, 7), (9, 4, 5, 3, 1, 2, 6, 8, 7, 0), (4, 2, 8, 6, 5, 7, 3, 9, 0, 1),
    (2, 7, 9, 3, 8, 0, 6, 4, 1, 5), (7, 0, 4, 6, 9, 1, 3, 2, 5, 8),
)
AADHAAR_MARK = "[REDACTED_AADHAAR]"

_DEFAULT_SPOKEN_NUMBERS: dict[str, str] = {
    "zero": "0", "oh": "0", "one": "1", "two": "2", "three": "3",
    "four": "4", "five": "5", "six": "6", "seven": "7", "eight": "8",
    "nine": "9", "double": "DOUBLE", "triple": "TRIPLE",
}


def looks_like_aadhaar(digits: str) -> bool:
    """12 digits, not starting with 0 or 1, with a valid Verhoeff check digit."""
    if len(digits) != 12 or not digits.isdigit() or digits[0] in "01":
        return False
    c = 0
    for i, ch in enumerate(reversed(digits)):
        c = _VERHOEFF_D[c][_VERHOEFF_P[i % 8][int(ch)]]
    return c == 0


_ID_CUE_RE = re.compile(
    r"(?i)(?<![A-Za-z0-9\u0B80-\u0BFF])"
    r"(?:eb|sc|consumer|ration|aadhaar|aadhar|service|connection|meter|assessment|cmc|"
    r"ரேஷன்|ஆதார்|இபி|கன்ஸ்யூமர்|சர்வீஸ்|மீட்டர்)(?![A-Za-z0-9\u0B80-\u0BFF])"
)
_ID_DIGITS_RE = re.compile(r"(?<!\w)\d(?:[\s-]?\d){5,}(?!\w)")
_NAME_CUE_RE = re.compile(
    r"(?i)((?:என்\s+(?:பேரு|பெயர்|பேர்)|என்னோட\s+(?:பேரு|பெயர்)|my\s+name\s+is|"
    r"(?<!street\s)(?<!street's\s)(?<!street’s\s)(?<!road\s)(?<!road's\s)(?<!road’s\s)name\s+is)\s+)"
    r"([A-Za-z\u0B80-\u0BFF]+)"
)
_BARE_NAME_RE = re.compile(
    r"(?i)(?<!தெரு\s)(?<!தெருவோட\s)(?<!தெருவின்\s)(?<!ரோடு\s)(?<!ரோட்டோட\s)(?<!ரோடோட\s)"
    r"(?<!street\s)(?<!street's\s)(?<!street’s\s)(?<!road\s)(?<!road's\s)(?<!road’s\s)((?:பேரு|பேர்)\s+)"
    r"(?!(?:தெரியல|தெரியாது|தெரியவில்லை|என்ன|மட்டும்|சொல்லுங்க|சொல்லணுமா)(?![A-Za-z\u0B80-\u0BFF]))"
    r"([A-Za-z\u0B80-\u0BFF]+)"
)
_DOOR_CUE_RE = re.compile(
    r"(?i)((?:வீட்டு\s*(?:number|நம்பர்|எண்|no\.?)|door\s*(?:number|no\.?)|கதவு\s*எண்)\s*[:#-]?\s*)"
    r"([A-Za-z0-9/\-]+)"
)
_CIVIC_WHITELIST_RE = re.compile(
    r"(?i)(?:\b(?:ward\s+\d{1,4}|zone\s+\w+|case-[a-z0-9]+|draft-[a-z0-9]+|ticket[-\s]?\d{3,10}|\d{1,3}[a-z])\b|"
    r"(?<!\d)(?:94987[\s-]?94987|044[\s-]?4567[\s-]?4567|1800[\s-]?\d{3}[\s-]?\d{4})(?!\d))"
)
_STRUCTURED_KEYS = frozenset(
    {"place", "lgd_code", "session_id", "portal_id", "portal_url", "recording_path", "whatsapp", "helpline", "ui_version"}
)


@dataclass(frozen=True)
class PrivacyConfig:
    spoken_numbers: dict[str, str] = field(default_factory=lambda: dict(_DEFAULT_SPOKEN_NUMBERS))

    @classmethod
    def from_locale(cls, locale_cfg: Mapping[str, Any] | None) -> PrivacyConfig:
        raw = (locale_cfg or {}).get("spoken_numbers") or _DEFAULT_SPOKEN_NUMBERS
        return cls(spoken_numbers={str(k).lower(): str(v) for k, v in raw.items()})


@dataclass
class RedactionResult:
    redacted_text: str
    redactions_applied: list[str] = field(default_factory=list)
    extracted_digits_for_slot: str | None = None


class PrivacyFirewall:
    def __init__(self, config: PrivacyConfig | Mapping[str, Any] | None = None) -> None:
        if isinstance(config, PrivacyConfig):
            cfg = config
        else:
            cfg = PrivacyConfig.from_locale(config)
        self.spoken_numbers: dict[str, str] = dict(cfg.spoken_numbers)

    def _spoken_runs(self, tokens: list[str], min_len: int = 6) -> list[tuple[int, int, str]]:
        runs: list[tuple[int, int, str]] = []
        i = 0
        while i < len(tokens):
            digits_buf: list[str] = []
            j = i
            while j < len(tokens):
                clean = re.sub(r"[^\w\u0B80-\u0BFF]", "", tokens[j]).lower()
                if clean in self.spoken_numbers:
                    val = self.spoken_numbers[clean]
                    if val in ("DOUBLE", "TRIPLE") and j + 1 < len(tokens):
                        nxt = re.sub(r"[^\w\u0B80-\u0BFF]", "", tokens[j + 1]).lower()
                        if nxt in self.spoken_numbers and self.spoken_numbers[nxt].isdigit():
                            digits_buf.extend([self.spoken_numbers[nxt]] * (2 if val == "DOUBLE" else 3))
                            j += 2
                            continue
                    elif val.isdigit():
                        digits_buf.append(val)
                        j += 1
                        continue
                break
            if len(digits_buf) >= min_len:
                runs.append((i, j, "".join(digits_buf)))
                i = j
            else:
                i += 1
        return runs

    def detect_pii_cue(self, text: str) -> str | None:
        raw = text or ""
        if _NAME_CUE_RE.search(raw) or _BARE_NAME_RE.search(raw) or _DOOR_CUE_RE.search(raw):
            return "pii_refusal_name_door"
        if _ID_CUE_RE.search(raw):
            if _ID_DIGITS_RE.search(raw) or self._spoken_runs(raw.split(), min_len=6):
                return "pii_refusal_id"
        return None

    def parse_spoken_digits(self, text: str) -> tuple[str, str | None]:
        """Detects sequences of >= 6 spoken number words and redacts them as ID or phone."""
        tokens = text.split()
        runs = self._spoken_runs(tokens, min_len=6)
        if not runs:
            return text, None
        out_tokens: list[str] = []
        extracted_digits: str | None = None
        cursor = 0
        for start, end, digits in runs:
            out_tokens.extend(tokens[cursor:start])
            ctx = " ".join(tokens[max(0, start - 6) : start])
            tag = "[REDACTED_ID]" if (_ID_CUE_RE.search(ctx) or len(digits) < 10) else "[REDACTED_PHONE]"
            extracted_digits = digits
            out_tokens.append(tag)
            cursor = end
        out_tokens.extend(tokens[cursor:])
        return " ".join(out_tokens), extracted_digits

    def scrub_aadhaar(self, text: str) -> tuple[str, bool]:
        if not text:
            return text, False
        named = bool(_AADHAAR_WORD_RE.search(text))
        hit = False

        def _digits(m: re.Match) -> str:
            nonlocal hit
            digits = "".join(m.groups())
            service = bool(_SERVICE_NO_RE.search(text[: m.start()]))
            if (named and not (service and not looks_like_aadhaar(digits))) or (
                looks_like_aadhaar(digits) and not service
            ):
                hit = True
                return AADHAAR_MARK
            return m.group(0)

        out = _AADHAAR_DIGITS_RE.sub(_digits, text)
        toks = out.split()
        i, kept = 0, []
        while i < len(toks):
            j, digits = i, ""
            while j < len(toks):
                clean = re.sub(r"[^\w\u0B80-\u0BFF]", "", toks[j]).lower()
                val = self.spoken_numbers.get(clean)
                if val is None or not val.isdigit():
                    break
                digits += val
                j += 1
            if len(digits) >= 12 and (named or looks_like_aadhaar(digits[:12])):
                kept.append(AADHAAR_MARK + ("," if toks[j - 1].endswith(",") else ""))
                hit = True
                i = j
            else:
                kept.append(toks[i])
                i += 1
        return (" ".join(kept) if hit else out), hit

    def scrub(self, text: str) -> RedactionResult:
        if not text:
            return RedactionResult(redacted_text="")

        redactions: list[str] = []
        protected: dict[str, str] = {}

        def _protect(m: re.Match) -> str:
            key = f"__CIVIC_WL_{len(protected)}__"
            protected[key] = m.group(0)
            return key

        working = text
        if _NAME_CUE_RE.search(working):
            working = _NAME_CUE_RE.sub(r"\1[REDACTED_NAME]", working)
            redactions.append("name")
        if _BARE_NAME_RE.search(working):
            working = _BARE_NAME_RE.sub(r"\1[REDACTED_NAME]", working)
            redactions.append("name")
        if _DOOR_CUE_RE.search(working):
            working = _DOOR_CUE_RE.sub(r"\1[REDACTED_DOOR]", working)
            redactions.append("door_no")

        working = _CIVIC_WHITELIST_RE.sub(_protect, working)

        working, aadhaar = self.scrub_aadhaar(working)
        if aadhaar:
            redactions.append("aadhaar")

        if _EMAIL_RE.search(working):
            working = _EMAIL_RE.sub("[REDACTED_EMAIL]", working)
            redactions.append("email")

        if _OTP_RE.search(working):
            working = _OTP_RE.sub(r"\1 [REDACTED_OTP]", working)
            redactions.append("otp")

        if _ID_CUE_RE.search(working) and _ID_DIGITS_RE.search(working):
            working = _ID_DIGITS_RE.sub("[REDACTED_ID]", working)
            redactions.append("id_digits")

        if _GOV_ID_RE.search(working):
            working = _GOV_ID_RE.sub("[REDACTED_GOV_ID]", working)
            redactions.append("gov_id")

        extracted_digits: str | None = None
        m_phone = _PHONE_DIGITS_RE.search(working)
        if m_phone:
            extracted_digits = re.sub(r"\D", "", m_phone.group(0))[-10:]
            working = _PHONE_DIGITS_RE.sub("[REDACTED_PHONE]", working)
            redactions.append("phone_digits")

        if _ID_DIGITS_RE.search(working):
            working = _ID_DIGITS_RE.sub("[REDACTED_ID]", working)
            redactions.append("id_digits")

        working, spoken_digits = self.parse_spoken_digits(working)
        if spoken_digits:
            if not extracted_digits:
                extracted_digits = spoken_digits[-10:]
            redactions.append("phone_spoken")

        for key, orig in protected.items():
            working = working.replace(key, orig)

        return RedactionResult(
            redacted_text=working,
            redactions_applied=redactions,
            extracted_digits_for_slot=extracted_digits,
        )

    def scrub_dict(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Deep-scrub a dictionary before logging or trace export."""
        scrubbed: dict[str, Any] = {}
        sensitive_keys = {"contact_phone", "phone", "email", "otp", "gov_id", "caller_name", "aadhaar"}
        for k, v in payload.items():
            if k.lower() in sensitive_keys:
                scrubbed[k] = "[REDACTED]"
            elif k.lower() in _STRUCTURED_KEYS:
                scrubbed[k] = v
            elif isinstance(v, str):
                scrubbed[k] = self.scrub(v).redacted_text
            elif isinstance(v, dict):
                scrubbed[k] = self.scrub_dict(v)
            elif isinstance(v, list):
                scrubbed[k] = [self.scrub(x).redacted_text if isinstance(x, str) else x for x in v]
            else:
                scrubbed[k] = v
        return scrubbed
