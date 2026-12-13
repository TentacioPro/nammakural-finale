"""Two-layer civic state, Chennai GCC/CMWSSB + Ward 103 router, consent & seal helpers."""
from __future__ import annotations

import functools, re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal
import yaml

from primitives.drafts import copy_card, duration_already_in_issue, readback_location, spoken_place, state_tags, trim_clause
from primitives.forms import FormSlots, apply_extra, default_asks, form_payload, gps_card, missing_items
from primitives.routing import DATA_DIR, CivicRouter, RouteDecision, default_route, load_locale, norm_text

Stage = Literal["consent", "collecting", "confirming", "sealed", "closed"]
Register = Literal["ta", "en", "tanglish"]
_TAMIL_RE, _LATIN_RE = re.compile(r"[\u0B80-\u0BFF]"), re.compile(r"[A-Za-z]")

def load_runtime(path: Path = DATA_DIR / "runtime.yaml") -> dict[str, Any]:
    return yaml.safe_load(path.read_text(encoding="utf-8")) or {}

@functools.lru_cache(maxsize=1)
def _default_locale() -> dict[str, Any]:
    return load_locale()

def select_consent_line(locale: dict[str, Any], *, recording_enabled: bool) -> str:
    fl = locale.get("fixed_lines") or {}
    return str(fl["consent_with_recording"] if recording_enabled and fl.get("consent_with_recording") else fl.get("consent", ""))

def detect_register(text: str, current: Register) -> Register:
    if len(norm_text(text).split()) < 3:
        return current
    ta, en = bool(_TAMIL_RE.search(text)), bool(_LATIN_RE.search(text))
    return "tanglish" if (ta and en) else ("ta" if ta else ("en" if en else current))

def _pset(items: list[str]) -> set[str]:
    return {norm_text(x) for x in items if norm_text(x)}

def _strip_edge_fillers(raw: str, locale: dict[str, Any]) -> tuple[str, str]:
    fillers, tokens = _pset(locale.get("fillers", [])), raw.strip().split()
    while len(tokens) > 1 and norm_text(tokens[0]) in fillers:
        tokens.pop(0)
    while len(tokens) > 1 and norm_text(tokens[-1]) in fillers:
        tokens.pop()
    rem_raw = " ".join(tokens).strip(",.;:!- ")
    return norm_text(rem_raw), rem_raw

def detect_consent_detail(text: str, locale: dict[str, Any], *, max_no_words: int = 3) -> tuple[Literal["yes", "no", "unclear"], str, str, int]:
    cw, n_tokens = locale.get("consent_words") or {}, len(norm_text(text).split())
    cleaned, raw = _strip_edge_fillers(text, locale)
    if not cleaned:
        return "unclear", "", ("empty" if n_tokens == 0 else "filler_only"), n_tokens
    words, clar = cleaned.split(), _pset(locale.get("clarification_words", []))
    if any(cleaned == p or cleaned.startswith(p + " ") for p in sorted(_pset(cw.get("no") or cw.get(False) or []), key=len, reverse=True)):
        if set(words) & clar:
            return "unclear", "", "clarification_guard", n_tokens
        if len(words) > max_no_words:
            return "unclear", "", "too_long_for_no", n_tokens
        return "no", "", "no_phrase", n_tokens
    no_set = _pset(cw.get("no") or cw.get(False) or []) | _pset(locale.get("soft_no_words", []))
    for p in sorted(_pset(cw.get("yes") or cw.get(True) or []), key=len, reverse=True):
        if cleaned == p:
            return "yes", "", "yes_phrase", n_tokens
        if cleaned.startswith(p + " "):
            rem_norm = cleaned[len(p) + 1 :].strip()
            if any(rem_norm == n or rem_norm.startswith(n + " ") for n in no_set):
                return "unclear", "", "yes_then_no", n_tokens
            rem = re.sub(rf"^\s*{re.escape(p)}[\s,.;:!\-]*", "", raw, flags=re.IGNORECASE).strip()
            if rem == raw:
                parts = raw.split(None, len(p.split()))
                rem = parts[-1].lstrip(",.;:!- ") if len(parts) > len(p.split()) else ""
            return "yes", rem, "yes_phrase_with_text", n_tokens
    if is_filler_only(text, locale):
        return "unclear", "", "filler_only", n_tokens
    if set(words) & clar:
        return "unclear", "", "clarification_word", n_tokens
    return "unclear", "", "no_list_hit", n_tokens

def consent_features(text: str, locale: dict[str, Any]) -> dict[str, str]:
    ta, en = bool(_TAMIL_RE.search(text or "")), bool(_LATIN_RE.search(text or ""))
    script = "mixed" if (ta and en) else ("ta" if ta else ("latin" if en else "other"))
    tail, cw = " ".join(_strip_edge_fillers(text, locale)[0].split()[1:]), locale.get("consent_words") or {}
    padded = f" {tail} " if tail else ""
    hit = "no" if (padded and any(f" {p} " in padded for p in _pset(cw.get("no") or cw.get(False) or []))) else ("yes" if (padded and any(f" {p} " in padded for p in _pset(cw.get("yes") or cw.get(True) or []))) else "none")
    return {"script": script, "hit_inside": hit}

def is_pure_confirmation(text: str, locale: dict[str, Any]) -> bool:
    return has_phrase(text, locale, "readback_accept_phrases", whole=True)

def is_filler_only(text: str, locale: dict[str, Any]) -> bool:
    words = norm_text(text).split()
    return bool(words) and all(w in (_pset(locale.get("silent_fillers", [])) | _pset(locale.get("fillers", []))) for w in words)

def is_trailing_hesitation(text: str, locale: dict[str, Any], *, max_words: int = 4) -> bool:
    words = norm_text(text).split()
    return bool(words) and len(words) <= max_words and words[-1] in _pset(locale.get("hesitation_words", []))

def is_backchannel(text: str, locale: dict[str, Any], *, silent_only: bool = False) -> bool:
    c = norm_text(text)
    return bool(c) and len(c.split()) <= 2 and c in _pset(locale.get("silent_fillers", []) if silent_only else locale.get("backchannels", []))

def has_phrase(text: str, locale: dict[str, Any], key: str = "stop_cues", *, whole: bool = False) -> bool:
    if whole:
        rem, _ = _strip_edge_fillers(text, locale)
        phrases, matched = sorted(_pset(locale.get(key, [])), key=len, reverse=True), False
        while rem:
            if not (hit := next((p for p in phrases if rem == p or rem.startswith(p + " ")), None)):
                return False
            matched, rem = True, rem[len(hit) :].strip()
        return matched
    c = norm_text(text)
    return bool(c) and any(c == p or f" {p} " in f" {c} " for p in _pset(locale.get(key, [])))

@dataclass
class DraftState:
    call_id: str
    is_test: bool = False
    stage: Stage = "consent"
    rev: int = 0
    draft_id: str | None = None
    consent: bool = False
    consent_declined: bool = False
    register: Register = "ta"
    hazard_type: str | None = None
    hazard_info: dict[str, Any] | None = None
    issue_spoken: str = ""
    landmark_spoken: str = ""
    duration: str = ""
    route: RouteDecision = field(default_factory=default_route)
    readback_rev: int | None = None
    confirmations: int = 0
    confirmed_rev: int | None = None
    screen_confirm_used: bool = False
    asks: dict[str, int] = field(default_factory=default_asks)
    needs_review: set[str] = field(default_factory=set)
    dedup_duplicate_of: str | None = None
    last_turn_extraction_pending: bool = False
    held_pre_consent: list[str] = field(default_factory=list)
    turns: list[dict[str, Any]] = field(default_factory=list)
    previous_agent_replies: list[str] = field(default_factory=list)
    form: FormSlots = field(default_factory=FormSlots)

    def clear_pre_consent(self) -> None:
        self.held_pre_consent.clear()
        if not self.consent: self.turns.clear(); self.previous_agent_replies.clear()

    def _bump_rev(self) -> None:
        self.rev += 1
        self.confirmations, self.confirmed_rev, self.screen_confirm_used = 0, None, False
        if self.stage == "confirming": self.stage = "collecting"

    def slot_values(self) -> dict[str, str]:
        return {"issue": self.issue_spoken, "landmark": self.landmark_spoken, "duration": self.duration, **self.form.values}

    def apply_extraction(self, *, issue: str | None = None, issue_delta: str | None = None, landmark_spoken: str | None = None, duration: str | None = None, route: RouteDecision | None = None, extra: dict[str, Any] | None = None) -> bool:
        changed = False
        if issue and (clean := issue.strip()):
            if norm_text(clean) != norm_text(self.issue_spoken): self.issue_spoken, changed = clean, True
        elif issue_delta and (clean := issue_delta.strip()):
            if not self.issue_spoken: self.issue_spoken, changed = clean, True
            elif norm_text(clean) not in norm_text(self.issue_spoken): self.issue_spoken, changed = f"{self.issue_spoken}; {clean}", True
        if landmark_spoken is not None and norm_text(landmark_spoken) != norm_text(self.landmark_spoken):
            self.landmark_spoken, changed = landmark_spoken.strip(), True
        if duration and (c := duration.strip()) and norm_text(c) != norm_text(self.duration): self.duration, changed = c, True
        if apply_extra(self.form, extra, norm_text): changed = True
        if route is not None and route != self.route: self.route = route
        if changed: self._bump_rev()
        return changed
    def missing_slots(self, locale: dict[str, Any] | None = None) -> list[dict[str, str]]:
        ct = (locale or _default_locale()).get("card_text") or {}
        return missing_items(self.slot_values(), self.form.pin, self.route.portal_id, self.needs_review, ct, p0=bool(self.hazard_type))

    def build_readback_text(self, locale: dict[str, Any] | None = None) -> str:
        loc = locale or _default_locale()
        ct, rc = loc.get("card_text") or {}, loc.get("readback_clean") or {}
        locs, lm_t = _pset(rc.get("locatives", [])), (self.landmark_spoken or "").split()
        while len(lm_t) > 1 and norm_text(lm_t[-1]) in locs: lm_t.pop()
        lm, iss = " ".join(lm_t) or spoken_place(self), (self.issue_spoken or "").strip()
        if (lm_n := norm_text(lm)) and (norm_text(iss) == lm_n or norm_text(iss).startswith(lm_n + " ")):
            iss = iss[len(lm) :].lstrip(" ,.-—") or iss
        toks, lim = iss.split(), int(rc.get("max_prefix_words") or 0)
        hit = next((i for i, t in enumerate(toks[: lim + 1]) if norm_text(t) in locs), -1) if lim else -1
        if hit >= 0 and hit + 1 < len(toks): iss = " ".join(toks[hit + 1 :])
        cap = int(rc.get("max_issue_chars") or 0)
        iss = trim_clause(iss, cap)
        office = (loc.get("portal_names_ta") or {}).get(self.route.portal_id, self.route.portal_name)
        template, details = readback_location(self, ct, lm, office)
        duration = "" if duration_already_in_issue(iss, self.duration) else f", {self.duration}"
        return template.format(office=office, **details, issue=iss, duration=duration, rev=self.rev)

    def to_talker_state_block(self, required_confirmations: int = 2, include_history: bool = True, pre: bool = False) -> str:
        if self.stage == "consent":
            return (f"stage=consent consent=False register={self.register} pre_consent_speech={pre}\n"
                    "awaiting_consent=True (answer briefly if asked; ask yes/no consent before noting any details)")
        asks, r, pl = ", ".join(f"{k} asked {v}x" for k, v in self.asks.items() if v > 0) or "none", self.route, self.route.place
        w_str = r.ward if (pl and pl.ward_verified and r.ward) else "to be confirmed by the portal pin"
        loc_str = f"{pl.name_en} / {pl.name_ta or 'none'} ({pl.kind or 'none'}) zone={r.zone or 'none'} ward={w_str}" if (pl and pl.lgd_code) else (f"unresolved ({self.landmark_spoken})" if (not r.resolved and self.landmark_spoken) else (f"{r.district} (ward to be confirmed by the portal pin)" if r.district else "unresolved"))
        lines = [
            f"stage={self.stage} rev={self.rev} register={self.register}{state_tags(self)}",
            f"issue_spoken={self.issue_spoken or 'MISSING'} | landmark_spoken={self.landmark_spoken or 'MISSING'} | duration={self.duration or 'none'} | extra={self.form.values or 'none'}" + (f" | pin={'shared' if self.form.pin.fills_place else 'approximate'} near={self.form.pin.near or 'none'} google_place={(self.form.pin.place.spoken or 'none') if self.form.pin.place else 'none'}" if self.form.pin else ""),
            f"missing={[m['key'] for m in self.missing_slots()]} | needs_review={sorted(self.needs_review)} | asks={asks}",
            f"place: {loc_str} | choices={list(pl.choices) if pl and pl.choices else 'none'} | route={r.portal_id} office={(_default_locale().get('portal_names_ta') or {}).get(r.portal_id, r.portal_id)} helpline={r.helpline}",
            f"confirmations={self.confirmations}/{required_confirmations} (readback_rev={self.readback_rev})",
        ]
        if self.last_turn_extraction_pending: lines.append("last_turn: extraction_pending (do NOT re-ask a slot the caller just spoke)")
        if self.needs_review and self.stage == "collecting":
            lines.append(f"slots_in_needs_review={sorted(self.needs_review)} (do NOT ask for these again; move on)")
        if self.stage == "collecting" and not self.missing_slots():
            lines.append("ready_for_readback=True (MUST call read_back() now — do NOT summarise in text)")
        elif self.stage == "collecting" and self.last_turn_extraction_pending:
            lines.append("ready_for_readback=pending_extraction (call read_back() if caller gave both slots)")
        if self.stage == "sealed":
            lines.append("draft_already_sealed=True (draft is already finalized; NEVER offer to draft or file it again; answer caller's question in 1 short sentence)")
        if self.stage == "confirming" and self.confirmations == required_confirmations - 1: lines.append("awaiting_final_confirmation=True")
        if self.dedup_duplicate_of: lines.append(f"dedup_note: similar draft {self.dedup_duplicate_of} exists in last 24h")
        if include_history and self.previous_agent_replies: lines.append(f"never_repeat_exact={self.previous_agent_replies[-3:]}")
        return "\n".join(lines)

    def to_draft_payload(self) -> dict[str, Any]:
        r, w_ok = self.route, bool(self.route.place and self.route.place.ward_verified and self.route.ward)
        return {
            "call_id": self.call_id, "draft_id": self.draft_id, "stage": self.stage, "rev": self.rev, "consent": self.consent,
            "hazard_type": self.hazard_type, "issue_spoken": self.issue_spoken, "landmark_spoken": self.landmark_spoken,
            "duration": self.duration, "confirmations": self.confirmations, "confirmed_rev": self.confirmed_rev,
            "needs_review": sorted(self.needs_review), "dedup_duplicate_of": self.dedup_duplicate_of,
            "route": {"label": r.route_label, "intent_id": r.intent_id, "portal_id": r.portal_id, "portal_name": r.portal_name, "portal_url": r.portal_url, "helpline": r.helpline, "department": r.department, "district": r.district, "zone": r.zone, "ward": r.ward, "ward_verified": w_ok, "canonical_landmark": r.canonical_landmark, "resolved": r.resolved},
            "form": form_payload(self.form),
            "turns": self.turns,
        }

    def to_card_payload(self, locale: dict[str, Any] | None = None, required_confirmations: int = 2, cards: dict[str, Any] | None = None) -> dict[str, Any]:
        loc = locale or _default_locale()
        ct, il = loc.get("card_text") or {}, loc.get("intent_labels_ta") or {}
        smap = {"consent": "consent", "collecting": "collecting", "confirming": "confirm", "sealed": "sealed", "closed": "ended"}
        route_val, pl, office = "", self.route.place, (loc.get("portal_names_ta") or {}).get(self.route.portal_id, self.route.portal_name)
        w_ok = bool(pl and pl.ward_verified and self.route.ward)
        if self.route.intent_id or self.route.ward or (self.landmark_spoken and not self.route.resolved):
            suffix = (f" · {self.route.zone} · {self.route.ward}" if self.route.zone else f" · {self.route.ward}") if w_ok else (f" · {ct.get('unresolved_location_ta', '')}" if not self.route.resolved else f" · {ct.get('ward_unverified_ta', '')}")
            route_val = f"{office}{suffix}"
        facts = [
            {"label_ta": ct.get(tk, en), "label_en": en, "value": val}
            for tk, en, val in (
                ("issue_label_ta", "Issue", self.issue_spoken), ("landmark_label_ta", "Landmark", self.landmark_spoken),
                ("area_label_ta", "Area", self.form.values.get("area", "")), ("street_label_ta", "Street", self.form.values.get("street", "")),
                ("duration_label_ta", "Duration", self.duration), ("draft_route_label_ta", "Office", route_val),
            ) if val
        ]
        return {
            "stage": smap[self.stage], "revision": self.rev, "case_id": self.draft_id,
            "subject_ta": il.get(self.route.intent_id or "", ct.get("default_subject_ta", "Complaint")), "facts": facts,
            "missing": self.missing_slots(loc), "required": required_confirmations, "confirmations": self.confirmations,
            "can_confirm": self.stage == "confirming" and self.confirmations < required_confirmations,
            "screen_confirm_used": self.screen_confirm_used, "hazard": self.hazard_info,
            "draft_route": {"label": "draft route", "portal_id": self.route.portal_id, "intent_id": self.route.intent_id, "department": self.route.department, "district": self.route.district, "zone": self.route.zone, "ward": self.route.ward if w_ok else None, "ward_verified": w_ok, "resolved": self.route.resolved},
            "gps": gps_card(self), "copy": copy_card(self, self.route, loc, cards),
            "submission": {"portal": self.route.portal_url, "helpline": self.route.helpline, "note_ta": ct["submission_note_template" if self.route.helpline else "submission_note_portal_only"].format(office=office, helpline=self.route.helpline)} if self.stage == "sealed" else None,
        }
