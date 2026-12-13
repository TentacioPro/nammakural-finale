"""Data-driven portal form slots, missing-slot rules, and duration parser."""
from __future__ import annotations
import functools
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any
import yaml
from primitives import post_readback as p5  # noqa: F401
from primitives.routing import DATA_DIR, norm_text
@dataclass(frozen=True)
class Pin:
    lat3: float
    lon3: float
    source: str
    acc_bucket: str | None = None
    near: str | None = None
    place: GeoHint | None = None

    @property
    def fills_place(self) -> bool:
        cfg = load_slots()["pin_place"]
        if self.source in cfg["map_sources"]:
            return True
        eligible = {f"<={bucket}" for bucket in cfg["accuracy_buckets_m"] if bucket <= cfg["max_gps_accuracy_m"]}
        return self.source in cfg["device_sources"] and self.acc_bucket in eligible


@dataclass
class FormSlots:
    values: dict[str, str] = field(default_factory=dict)
    pin: Pin | None = None
    attachments: dict[str, int] = field(default_factory=dict)
    multi_issues: list[str] = field(default_factory=list)
    deferred_issue: str = ""
    readback_interrupted: bool = False
@functools.lru_cache(maxsize=1)
def load_slots(d: Path = DATA_DIR) -> dict[str, Any]: return yaml.safe_load((d / "form_slots.yaml").read_text(encoding="utf-8")) or {}
@functools.lru_cache(maxsize=1)
def load_forms(d: Path = DATA_DIR) -> dict[str, Any]: return yaml.safe_load((d / "portal_forms.yaml").read_text(encoding="utf-8")) or {}
def portal_form(pid: str, forms: dict[str, Any] | None = None) -> dict[str, Any] | None:
    p = (forms if forms is not None else load_forms()).get("portals") or {}; c = p.get(pid)
    return p.get(c["same_as"]) if c and "same_as" in c else c
def ask_groups(pid: str, forms: dict[str, Any] | None = None) -> list[list[str]]:
    return [list(g) for g in (((portal_form(pid, forms) or {}).get("agent") or {}).get("ask") or load_slots().get("default_ask") or [])]
def missing(
    values: dict[str, str], pin: Pin | None, pid: str, nr: set[str], forms: dict[str, Any] | None = None, *, p0: bool = False
) -> list[str]:
    slots, out = load_slots().get("slots") or {}, []
    pin_fills_place = bool(pin and pin.fills_place)
    groups = [["issue"], ["landmark", "location_pin"]] if p0 else ask_groups(pid, forms)
    for grp in groups:
        ok = any(
            ((k in nr) and not p0) or (pin_fills_place and (slots.get(k) or {}).get("pin_satisfies")) or (values.get(k) or "").strip()
            for k in grp
        )
        if not ok and grp: out.append(next((k for k in grp if not (slots.get(k) or {}).get("offer")), grp[0]))
    return out
def default_asks() -> dict[str, int]: return {k: 0 for k in (load_slots().get("slots") or {})}
def missing_items(
    values: dict[str, str], pin: Pin | None, pid: str, nr: set[str], ct: dict[str, Any], *, p0: bool = False
) -> list[dict[str, str]]:
    slots, out = load_slots().get("slots") or {}, []
    for k in missing(values, pin, pid, nr, p0=p0):
        m = slots.get(k) or {}
        out.append({"key": k, "label_ta": ct.get(m.get("label_ta_key", ""), m.get("label_en", k)), "label_en": m.get("label_en", k)})
    return out
def apply_extra(form: FormSlots, extra: dict[str, Any] | None, norm_fn: Any) -> bool:
    if not extra: return False
    doc = load_slots(); never, allowed, changed = set(doc.get("never_collect") or ()), set((doc.get("slots") or {}).keys()), False
    for k, v in extra.items():
        if k in never or k not in allowed or v is None: continue
        if (clean := str(v).strip()) and norm_fn(clean) != norm_fn(form.values.get(k, "")): form.values[k], changed = clean, True
    return changed
def form_payload(form: FormSlots) -> dict[str, Any]:
    p, pl = form.pin, (asdict(form.pin.place) if form.pin and form.pin.place else None)
    pin = {"lat3": p.lat3, "lon3": p.lon3, "source": p.source, "acc_bucket": p.acc_bucket, **({"place": pl} if pl else {})} if p else None
    return {"values": dict(form.values), "pin": pin, "attachments": dict(form.attachments)}
def offer_gps(state: Any, runtime: dict[str, Any] | None = None) -> bool:
    if not state.consent or state.stage != "collecting" or (state.form.pin and state.form.pin.fills_place): return False
    rt = runtime if runtime is not None else (yaml.safe_load((DATA_DIR / "runtime.yaml").read_text(encoding="utf-8")) or {})
    fill = ((portal_form(state.route.portal_id) or {}).get("agent") or {}).get("fill") or {}
    pins = [k for g in ask_groups(state.route.portal_id) for k in g] + [str(s).split(".")[0] for s in fill.values()]
    slots = load_slots().get("slots") or {}
    return bool((rt.get("geo") or {}).get("offer_pin", True)) and any(slots.get(k, {}).get("pin_satisfies") for k in pins)
def gps_card(state: Any, runtime: dict[str, Any] | None = None) -> dict[str, Any]:
    p = state.form.pin
    return {"ask": offer_gps(state, runtime), "place": p.place.to_hint() if p and p.place else None}
_CORE_VKEYS = frozenset({"issue", "landmark_spoken", "duration"})
def extra_verifier_slots() -> list[tuple[str, str]]:
    ok = lambda m: isinstance(m, dict) and m.get("verifier_key") not in (None, *_CORE_VKEYS)
    return [(k, str(m["verifier_key"])) for k, m in (load_slots().get("slots") or {}).items() if ok(m)]
def extra_slots_prompt() -> str:
    slots = load_slots().get("slots") or {}
    parts = [f'"{vk}" ({(slots.get(k) or {}).get("label_en", k)} only if explicitly spoken, else null)' for k, vk in extra_verifier_slots()]
    return (", " + ", ".join(parts)) if parts else ""
def parse_duration_days(text: str) -> int | None:
    toks = norm_text(text).split()
    if not toks: return None
    r = load_slots().get("duration_rules") or {}
    st, nums, units = r.get("standalone") or {}, r.get("numbers") or {}, r.get("units") or {}
    if (hit := next((int(st[t]) for t in toks if t in st), None)) is not None: return hit
    qty, mult = None, None
    for t in toks:
        if t.isdigit(): qty = int(t)
        elif t in nums: qty = int(nums[t])
        elif t in units: mult = int(units[t])
    return (qty * mult) if (qty is not None and mult is not None) else None
def _has_any(text: str, phrases: list[str]) -> bool:
    nt = f" {norm_text(text)} "
    return any(f" {norm_text(p)} " in nt for p in phrases if norm_text(p))
def slot_unknown_ok(state: Any, slot: str, text: str, locale: dict[str, Any]) -> bool:
    if slot == "issue" or not (state.landmark_spoken or "").strip(): return False
    return _has_any(text, locale.get("dont_know_phrases") or []) and not _has_any(text, locale.get("pin_request_phrases") or [])
def readback_block_reason(st: Any, locale: dict[str, Any] | None = None) -> str | None:
    if st.stage not in ("collecting", "confirming"): return f"No read_back in {st.stage}."
    if st.stage == "confirming" and st.readback_rev == st.rev:
        return "Already read back this draft; do not read back again—ask once to confirm."
    if getattr(getattr(st, "form", None), "multi_issues", None):
        return "Multiple issues detected; ask once which issue matters most before read_back."
    from primitives.routing import off_scope_hit
    if off_scope_hit(getattr(st, "issue_spoken", "") or ""):
        return "Not a civic complaint: say in one sentence that NammaKural drafts only local civic complaints; never read back."
    turns = getattr(st, "turns", None) or []
    if locale and turns and turns[-1].get("rev") == getattr(st, "rev", None):
        no_words = (locale.get("readback_reject_words") or []) + (locale.get("soft_no_words") or [])
        if _has_any(str(turns[-1].get("text") or ""), no_words):
            return "Caller's last turn was a no; respond to them instead of calling read_back."
    v = getattr(getattr(st, "form", None), "values", None) or {}
    has_issue = bool((getattr(st, "issue_spoken", "") or "").strip())
    pin = getattr(getattr(st, "form", None), "pin", None)
    has_place = bool(
        (getattr(st, "landmark_spoken", "") or "").strip()
        or (v.get("area") or "").strip()
        or (v.get("street") or "").strip()
        or (pin and pin.fills_place)
        or (getattr(getattr(st, "route", None), "place", None) and st.route.place.lgd_code)
    )
    miss = [k for k, ok in (("issue", has_issue), ("place", has_place)) if not ok]
    if miss:
        return f"Still missing: {miss}. Ask for the missing details before read_back."
    return None
