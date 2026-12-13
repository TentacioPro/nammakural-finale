"""Copy card and details text built from data: rows follow the portal form's own order."""
from __future__ import annotations
import functools, json, re, yaml
from typing import Any
from primitives.forms import load_forms, load_slots, parse_duration_days, portal_form
from primitives.routing import DATA_DIR, norm_text
@functools.lru_cache(maxsize=1)
def _subtypes(d: Any = DATA_DIR) -> dict[str, dict[str, str]]: return json.loads((d / "gcc_subtypes.json").read_text(encoding="utf-8"))
@functools.lru_cache(maxsize=1)
def _intent_meta(d: Any = DATA_DIR) -> dict[str, dict[str, str]]:
    rows = json.loads((d / "intent_routing.json").read_text(encoding="utf-8")).get("intents") or []
    return {r["intent"]: {"issue_en": r.get("issue_en") or "", "request_en": r.get("request_en") or ""} for r in rows}


def issue_label_en(route: Any) -> str | None:
    """Human-readable English issue label for verifier_result metrics (P6-8 / F52b)."""
    sub = _subtypes().get("subtypes") or {}
    imeta = _intent_meta().get(getattr(route, "intent_id", None) or "") or {}
    return sub.get(str(getattr(route, "gcc_subtype_id", None) or "")) or imeta.get("issue_en") or None
@functools.lru_cache(maxsize=1)
def load_cards(d: Any = DATA_DIR) -> dict[str, Any]: return yaml.safe_load((d / "cards.yaml").read_text(encoding="utf-8")) or {}
def _bmp(s: str) -> str: return "".join(c for c in (s or "") if ord(c) <= 0xFFFF).strip()
def _ward(r: Any, ct: dict[str, Any]) -> str: return r.ward if (r.place and r.place.ward_verified and r.ward) else ct.get("ward_unverified_ta", "")
def pin_readback(pin: Any, ct: dict[str, Any]) -> str:
    n = pin.place.spoken if (pin and pin.place) else ""
    return f" ({ct['pin_readback_near_ta'].format(near=n) if n else ct.get('pin_readback_ta', '')})" if pin else ""


def readback_zp(route: Any, landmark: str, office: str) -> str:
    """Zone for GCC, or local body name for municipality/town/village panchayat in read-back (D4)."""
    if not getattr(route, "resolved", False):
        return ""
    if getattr(route, "zone", None):
        return f", {route.zone}"
    pl = getattr(route, "place", None)
    if pl and pl.kind in ("municipality", "town_panchayat", "village_panchayat"):
        name = (pl.name_ta or pl.name_en or "").strip()
        if name and norm_text(name) not in norm_text(f"{office} {landmark}"):
            return f", {name}"
    return ""


def readback_location(state: Any, ct: dict[str, Any], landmark: str, office: str) -> tuple[str, dict[str, str]]:
    pin = state.form.pin
    street = state.form.values.get("street", "").strip()
    if pin and pin.fills_place:
        candidates = (landmark, state.form.values.get("area", "").strip(), street)
        for turn in reversed(state.turns):
            spoken = f" {norm_text(turn.get('text', ''))} "
            for place in candidates:
                if norm_text(place) and f" {norm_text(place)} " in spoken:
                    return ct["readback_pin_template"], {"pin": ct["pin_readback_ta"], "spoken_place": f" ({place})"}
        return ct["readback_pin_template"], {"pin": ct["pin_readback_ta"], "spoken_place": ""}

    return ct["readback_template"], {
        "zone_part": readback_zp(state.route, landmark, office),
        "landmark": landmark,
        "street_part": f", {street}" if street else "",
        "pin_part": pin_readback(pin, ct),
    }


def state_tags(state: Any) -> str:
    parts: list[str] = []
    if getattr(state, "hazard_type", None):
        parts.append(f"p0_active={state.hazard_type}")
    fm = getattr(state, "form", None)
    if fm and getattr(fm, "multi_issues", None):
        parts.append(f"multi_issue={fm.multi_issues}")
    if fm and getattr(fm, "deferred_issue", ""):
        parts.append(f"deferred_issue={fm.deferred_issue}")
    if getattr(state, "readback_rev", None) is not None and state.readback_rev == getattr(state, "rev", None):
        parts.append("readback_played=True")
    if fm and getattr(fm, "readback_interrupted", False):
        parts.append("readback_interrupted=True")
    return (" " + " ".join(parts)) if parts else ""
def spoken_place(state: Any) -> str:
    v = getattr(getattr(state, "form", None), "values", None) or {}
    pin = getattr(getattr(state, "form", None), "pin", None)
    pl = getattr(getattr(state, "route", None), "place", None)
    cands = (
        getattr(state, "landmark_spoken", ""),
        v.get("area", ""),
        v.get("street", ""),
        (pin.place.spoken if pin and pin.place else ""),
        ((pl.name_ta or pl.name_en) if pl else ""),
    )
    return next((str(c).strip() for c in cands if str(c or "").strip()), "")


_NEAR_LOCS = frozenset({"பக்கத்துல", "பக்கத்தில்", "பக்கம்", "கிட்ட", "அருகில்", "அருகே", "near"})


def strip_near_locatives(text: str) -> str:
    toks = (text or "").strip().split()
    while len(toks) > 1 and norm_text(toks[-1]) in _NEAR_LOCS:
        toks.pop()
    return " ".join(toks).strip()


def trim_clause(iss: str, cap: int) -> str:
    if not cap or len(iss) <= cap:
        return iss
    head = iss[:cap]
    cut = max((head.rfind(ch) for ch in (",", ".", ";", "।", "—")), default=-1)
    if cut >= cap // 3:
        return head[:cut].rstrip(" ,.;—")
    return (head.rsplit(" ", 1)[0] or head).rstrip(" ,.;—")


def duration_already_in_issue(issue: str, duration: str) -> bool:
    ni, nd = norm_text(issue), norm_text(duration)
    if not nd:
        return True
    if nd in ni:
        return True
    dtoks = nd.split()
    if len(dtoks) >= 2 and dtoks[0].isdigit() and len(dtoks[1]) >= 3:
        if f"{dtoks[0]} {dtoks[1][:3]}" in ni:
            return True
    return False


def format_since_en(duration: str, issue: str = "") -> str:
    d_low, i_low = norm_text(duration), norm_text(issue)
    if any(k in d_low for k in ("ராத்திரி", "இரவு", "last night")):
        return "since last night"
    days = parse_duration_days(duration)
    if days == 1:
        return "for 1 day"
    if days and days > 1:
        return f"for {days} days"
    if any(k in d_low or k in i_low for k in ("தினமும்", "daily", "every day", "everyday")):
        return "daily"
    return _bmp(duration)


def _dedup_parts(parts: list[str]) -> list[str]:
    out, seen = [], set()
    for p in parts:
        c = _bmp(p)
        k = norm_text(c)
        if c and k and k not in seen and not any(k in s for s in seen):
            out.append(c)
            seen.add(k)
    return out


def _caller_words_verbatim(state: Any, locale: dict[str, Any]) -> str:
    """Return verbatim (already scrubbed) caller STT words, never verifier paraphrase (P6-6 / F48)."""
    turns = getattr(state, "turns", None) or []
    deferred = getattr(getattr(state, "form", None), "deferred_issue", "")
    if turns and not deferred:
        cw = locale.get("consent_words") or {}
        fillers = {
            norm_text(x)
            for k in ("fillers", "silent_fillers")
            for x in (locale.get(k) or [])
            if norm_text(x)
        }
        skip = set(fillers)
        for k in (
            "backchannels", "readback_accept_phrases", "defer_phrases",
            "dont_know_phrases", "clarification_words", "soft_no_words",
        ):
            skip.update(norm_text(x) for x in (locale.get(k) or []) if norm_text(x))
        for side in ("yes", "no", True, False):
            skip.update(norm_text(x) for x in (cw.get(side) or []) if norm_text(x))
        kept: list[str] = []
        for t in turns:
            raw = _bmp(str(t.get("text") or ""))
            nt = norm_text(raw)
            if not nt or nt in skip or all(w in fillers for w in nt.split()):
                continue
            kept.append(raw)
        if kept:
            return " / ".join(kept)
    return _bmp(getattr(state, "issue_spoken", "") or "")


def _cut_at_word(text: str, limit: int) -> str:
    """Truncate text to <= limit chars at a word boundary with trailing ellipsis (P6-15 / F61)."""
    if len(text) <= limit:
        return text
    if limit <= 1:
        return ""
    head = text[: limit - 1]
    if limit - 1 < len(text) and not text[limit - 1].isspace():
        if " " not in head:
            return ""
        head = head.rsplit(" ", 1)[0]
    cleaned = head.rstrip(" ,.;:/—-")
    return f"{cleaned}…" if cleaned else ""


def details_text(state: Any, route: Any, locale: dict[str, Any], cap: int) -> str:
    ct, sub, v = locale.get("card_text") or {}, _subtypes().get("subtypes") or {}, state.form.values
    imeta = _intent_meta().get(route.intent_id or "") or {}
    issue_en = sub.get(str(route.gcc_subtype_id or "")) or imeta.get("issue_en") or "Civic grievance"
    req_en = imeta.get("request_en") or ""
    lm, quote = _bmp(strip_near_locatives(spoken_place(state))), _caller_words_verbatim(state, locale)
    pl = route.place if route.resolved else None
    lb = (pl.name_en or "") if pl else ""
    dist = (route.district or "") if route.resolved else ""
    ward = route.ward if (route.place and route.place.ward_verified and route.ward) else ""
    short_parts = _dedup_parts([lm, v.get("street", ""), v.get("area", ""), lb])[:3]
    full_parts = _dedup_parts([lm, v.get("street", ""), v.get("area", ""), lb, dist, ward])
    short_keys = {norm_text(x) for x in short_parts}
    extra_parts = [x for x in full_parts if norm_text(x) not in short_keys]
    place_short = ", ".join(short_parts) or "reported location"
    place_full = ", ".join(full_parts)
    near_part = f" near {place_full}" if place_full else ""
    since = format_since_en(state.duration, state.issue_spoken)
    since_part = f", {since}" if since else ""
    p = state.form.pin
    pin_part = (
        f" near {p.place.name_en}, Google Maps"
        if p and p.place and p.place.name_en
        else (f" ({p.lat3}, {p.lon3})" if p else "")
    )
    tmpl = (ct.get("details_template") or {}).get(route.portal_id) or ct["gcc_details_template"]
    extra_loc = f"in {', '.join(extra_parts)}" if extra_parts else ""
    fold_since = bool(since and not extra_loc and "{since_part}" not in tmpl)
    subj_place = f"{place_short}{since_part}" if fold_since else place_short
    body_clauses = [c for c in (extra_loc, "" if fold_since else since) if c]
    body_part = f" Reported {', '.join(body_clauses)}." if body_clauses else ""
    pin_loc = (extra_loc + pin_part).strip()
    fold_pin_since = bool(since and not pin_loc and "{since_part}" not in tmpl)
    if "{body_pin_part}" in tmpl:
        subj_place = f"{place_short}{since_part}" if fold_pin_since else place_short
    body_pin_clauses = [c for c in (pin_loc, "" if fold_pin_since else since) if c]
    body_pin_part = f" Reported {', '.join(body_pin_clauses)}." if body_pin_clauses else ""
    p0_map = ct.get("p0_urgent_prefixes") or {}
    urg = (
        (p0_map.get(state.hazard_type) or p0_map.get("default") or "URGENT: ")
        if getattr(state, "hazard_type", None)
        else ""
    )
    req_part = f" Request: {req_en}" if (req_en and cap > 220) else ""
    fields = dict(
        urg=urg, issue_en=issue_en, place_short=subj_place, near_part=near_part,
        pin_part=pin_part, since_part=since_part, body_part=body_part,
        body_pin_part=body_pin_part, req_part=req_part, issue="",
    )
    head = tmpl.format(**fields)
    if len(head) > cap - 12:
        compact = "{urg}Subject: {issue_en} – {place_short}{pin_part}{since_part}. Caller's words (Tamil): "
        head = compact.format(**{**fields, "place_short": place_short})
    head = re.sub(r"(\.\s+)([a-z])", lambda m: m.group(1) + m.group(2).upper(), head)
    rem = cap - len(head)
    cut_q = _cut_at_word(quote, rem) if (quote and rem >= 1) else ""
    if not cut_q:
        clean_head = head.split(" Caller's words (Tamil):", 1)[0].strip()
        return _cut_at_word(clean_head, cap) if len(clean_head) > cap else clean_head
    return head + cut_q
def _derived(r: Any, ct: dict[str, Any]) -> dict[str, str]:
    pl, sub = r.place, _subtypes()
    hit = lambda v: v if r.resolved else ""
    return {
        "gcc_group": (sub.get("groups") or {}).get(str(r.gcc_group_id or ""), ""),
        "gcc_subtype": (sub.get("subtypes") or {}).get(str(r.gcc_subtype_id or ""), ""),
        "department": r.department, "zone": hit(r.zone or ""), "ward": hit(_ward(r, ct)),
        "district": hit(r.district or ""), "local_body_name": hit(pl.name_en if pl else ""),
        "local_body_kind": (pl.kind or "") if pl else "",
    }
def _rows(state: Any, route: Any, ct: dict[str, Any], form: dict[str, Any], det: str) -> list[dict[str, Any]]:
    agent, kinds, pin, v = form["agent"], load_slots()["field_kinds"], state.form.pin, state.form.values
    fhint, hvals = agent.get("fill_hint") or {}, (pin.place.to_hint() if pin and pin.place else {})
    fill = {**(agent.get("fill") or {}), **(agent.get("derive") or {})}
    imap = (agent.get("intent_map") or {}).get(route.intent_id or "") or {}
    lb = (route.place.name_en if (route.resolved and route.place) else "") or ""
    addr = ", ".join(dict.fromkeys(x for x in (_bmp(v.get("street", "")), _bmp(state.landmark_spoken), lb) if x))
    vals = {
        **_derived(route, ct), **{f"intent_map.{k}": str(iv) for k, iv in imap.items()},
        "landmark": _bmp(state.landmark_spoken), "street": v.get("street", ""), "area": v.get("area", ""),
        "address_line": addr, "issue": state.issue_spoken, "duration": state.duration, "details": det,
        "duration_days": str(parse_duration_days(state.duration) or ""),
    }
    rows: list[dict[str, Any]] = []
    for f in form["fields"]:
        src = fill.get(f["label_en"]) or fill.get(f["id"])
        if f.get("personal") or not src: continue
        kind = kinds[f["type"]]
        key, lbl = ("pin", ct.get("pin_label_ta", "Map pin")) if kind == "pin" else ("details" if src == "details" else f["id"], f["label_en"])
        val = (f"{pin.lat3}, {pin.lon3}" if pin else "") if kind == "pin" else vals.get(src, "")
        if not val and (hv := hvals.get((fhint.get(f["label_en"]) or fhint.get(f["id"]) or "").removeprefix("place."))):
            val = f"{hv} — pick the closest one on the portal list" if kind == "pick" else hv
            if kind == "pick": lbl = f"{lbl.rstrip(':')} (hint from map)"
        if val and key not in {r["key"] for r in rows}: rows.append({"key": key, "label": lbl, "value": val, "kind": kind})
    return [{**r, "n": i, "of": len(rows)} for i, r in enumerate(rows, 1)]
def _p0(cfg: dict[str, Any], state: Any, locale: dict[str, Any]) -> list[str]:
    p0s, rules = cfg.get("p0_first") or [], locale.get("emergency_rules") or []
    ok = p0s and any(r.get("code") == state.hazard_type and r.get("priority") == "P0" and p0s[0] in str(r.get("emergency_number", "")) for r in rules)
    return list(p0s) if ok else []
def copy_card(state: Any, route: Any, locale: dict[str, Any], cards: dict[str, Any] | None = None) -> dict[str, Any] | None:
    if state.stage != "sealed": return None
    ct, cm = locale.get("card_text") or {}, (cards if cards is not None else load_cards())
    cfg = cm.get(route.portal_id) or {"details_cap": 400}; cfg = cm.get(cfg["same_as"], cfg) if "same_as" in cfg else cfg
    form = portal_form(route.portal_id) or portal_form(load_forms()["fallback_portal"])
    agent, cap, pin = form["agent"], int(cfg.get("details_cap", 400)), state.form.pin
    det = details_text(state, route, locale, cap); rows, att = _rows(state, route, ct, form, det), agent.get("attach") or {}
    if cfg.get("route_only"):
        extra_r = [
            {"key": k, "label": lbl, "value": val, "kind": "text"}
            for k, lbl, val in (("place", "Place", _bmp(spoken_place(state))), ("duration", "Since when", _bmp(state.duration)))
            if val
        ]
        rows = [{**r, "n": i, "of": len(extra_r) + len(rows)} for i, r in enumerate(extra_r + rows, 1)]
    pin_c = {"lat3": pin.lat3, "lon3": pin.lon3, "map_url": load_slots()["map_url"].format(lat=pin.lat3, lon=pin.lon3)} if pin else None
    nph_key = cfg.get("no_pin_hint_key", "")
    lm_clean = _bmp(strip_near_locatives(spoken_place(state)))
    no_pin_hint = (
        {
            "ta": ct[f"{nph_key}_ta"].format(landmark=lm_clean),
            "en": ct[f"{nph_key}_en"].format(landmark=lm_clean),
        }
        if (not pin and nph_key and lm_clean and f"{nph_key}_ta" in ct and f"{nph_key}_en" in ct)
        else None
    )
    return {
        "headline": ct.get("card_headline", ""), "portal_id": route.portal_id, "details_cap": cap, "details": det,
        "fields": rows, "copy_all": "\n".join(f"{r['label'].rstrip(':')}: {r['value']}" for r in rows if r["kind"] in ("text", "pick")),
        "pin": pin_c, "no_pin_hint": no_pin_hint, "place_hint": pin.place.to_hint() if pin and pin.place else None,
        "citizen_fields": list(agent.get("citizen") or []),
        "attach": {**{k: att.get(k) for k in ("types", "max_mb", "max_count")}, "have": dict(state.form.attachments)} if att else None,
        "call": list(cfg.get("call") or ([route.helpline] if route.helpline else [])), "p0_first": _p0(cfg, state, locale),
        "keep_ready": ct.get(cfg.get("keep_ready_key", ""), ""), "whatsapp": None if cfg.get("whatsapp_hidden") else cfg.get("whatsapp"),
        "whatsapp_menu_hint": ct.get("whatsapp_menu_hint_ta", "") if cfg.get("whatsapp_menu_hint") else "",
        "portal_url": cfg.get("portal_url") or route.portal_url, "no_otp_hint": bool(cfg.get("no_otp_hint", False)),
        "buttons": {k: ct.get(k, "") for k in ("btn_whatsapp_ta", "btn_portal_ta", "btn_call_ta", "btn_copy_ta")},
    }
