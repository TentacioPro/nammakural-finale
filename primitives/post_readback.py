"""Post-readback correction & addition extraction + deterministic replay (Pass 5 A4)."""
from __future__ import annotations

import re
from typing import Any

_NUM_RE = re.compile(
    r"(?<![A-Za-z0-9\u0B80-\u0BFF])(\d{1,3})\s*(?:[-–]?\s*"
    r"(னு|ன்னு|நாள்|நாளா|நாட்கள்|days?|வாரம்|வாரமா|weeks?|மாசம்|மாசமா|months?))?"
    r"(?![A-Za-z0-9\u0B80-\u0BFF])",
    re.IGNORECASE,
)
_NON_DUR_CTX_RE = re.compile(
    r"(?:ward|வார்டு|door|வீட்டு|கதவு|eb|sc|consumer|ration|bus|பேருந்து|route|number|நம்பர்)\s*[:#-]?\s*$",
    re.IGNORECASE,
)
_ROAD_RE = re.compile(
    r"([A-Za-z0-9\u0B80-\u0BFF]+(?:\s+[A-Za-z0-9\u0B80-\u0BFF]+){0,3}\s+"
    r"(?:road|rd|street|st|salai|சாலை|ரோடு|தெரு))(?![A-Za-z0-9\u0B80-\u0BFF])",
    re.IGNORECASE,
)
_LEAD_SKIP = frozenset({
    "இல்ல", "இல்லை", "இல்லைங்க", "no", "wrong", "தப்பு", "சொன்னேனே",
    "landmark", "உங்க", "வரைவு", "update", "ஆகல", "அது", "இது", "தான்",
})


def _clean_road(raw: str) -> str:
    toks = raw.strip().split()
    while len(toks) > 2 and toks[0].lower().strip(",.;:-") in _LEAD_SKIP:
        toks.pop(0)
    return " ".join(toks).strip(",.;:- ")


_CONJ_SPLIT_RE = re.compile(r"(?:\bbut\b|ஆனால்|ஆனா)", re.IGNORECASE)
_REDACTED_RE = re.compile(r"\[REDACTED_[A-Z_]+\]")
_TRAIL_SKIP = frozenset({"இருக்கு", "இருக்கும்", "சேருங்க", "போடுங்க", "add"})


def _clean_scrubbed(text: str, firewall: Any = None) -> str:
    s = firewall.scrub(text).redacted_text if (firewall is not None and callable(getattr(firewall, "scrub", None))) else text
    return " ".join(_REDACTED_RE.sub(" ", s).split()).strip(" ,.;:-")


def _trim_words(text: str, limit: int) -> str:
    s = " ".join((text or "").split()).strip(" ,.;:-")
    if len(s) <= limit:
        return s
    head = s[:limit]
    if limit < len(s) and not s[limit].isspace() and " " in head:
        head = head.rsplit(" ", 1)[0]
    return head.rstrip(" ,.;:-")


def merge_landmark_addition(existing: str, addition: str, *, max_chars: int = 80) -> str | None:
    """Append a caller landmark addition to an already-filled landmark, capped at <= max_chars (P6-13)."""
    from primitives.routing import norm_text

    old = " ".join((existing or "").split()).strip(" ,.;:-")
    add = " ".join((addition or "").split()).strip(" ,.;:-")
    if not old or not add:
        return None
    n_old, n_add = norm_text(old), norm_text(add)
    if not n_add or n_add in n_old:
        return None
    if n_old in n_add:
        trimmed = _trim_words(add, max_chars)
        return trimmed if norm_text(trimmed) != n_old else None
    comb = f"{old}, {add}"
    if len(comb) <= max_chars:
        return comb
    if len(old) + 2 >= max_chars - 12:
        old = _trim_words(old, max(20, max_chars // 2))
    rem = max_chars - len(old) - 2
    add_fit = _trim_words(add, rem)
    if not add_fit or norm_text(add_fit) in norm_text(old):
        return None
    return f"{old}, {add_fit}"


def extract_landmark_addition(state: Any, text: str, locale: dict[str, Any]) -> str | None:
    """Extract a spatial/landmark addition clause when state.landmark_spoken is already filled (P6-13)."""
    from primitives.routing import norm_text

    existing = (getattr(state, "landmark_spoken", "") or "").strip()
    if not existing or not (text or "").strip():
        return None
    cues = [norm_text(c) for c in (locale.get("landmark_addition_cues") or []) if norm_text(c)]
    if not cues:
        return None
    lead_skip = {norm_text(x) for x in (locale.get("landmark_lead_skip") or []) if norm_text(x)} | _LEAD_SKIP
    dk_phrases = [norm_text(p) for p in (locale.get("dont_know_phrases") or []) if norm_text(p)]
    n_exist = norm_text(existing)
    for sent in re.split(r"[.,!?।]+", text):
        parts = [p.strip() for p in _CONJ_SPLIT_RE.split(sent) if p.strip()]
        for part in parts:
            np = f" {norm_text(part)} "
            if any(f" {dk} " in np for dk in dk_phrases):
                continue
            toks = part.split()
            while toks and norm_text(toks[0]) in lead_skip:
                toks.pop(0)
            while toks and norm_text(toks[-1]) in _TRAIL_SKIP:
                toks.pop()
            cand = " ".join(toks).strip(" ,.;:-")
            nc = norm_text(cand)
            if len(cand.split()) < 2 or not nc or nc in n_exist:
                continue
            padded = f" {nc} "
            if any(f" {c} " in padded or any(w.startswith(c) for w in nc.split()) for c in cues):
                return cand
    return None


async def apply_landmark_addition(agent: Any, text: str) -> bool:
    """Append any scrubbed landmark addition in text to agent.state, bump rev, persist, and publish card."""
    add = extract_landmark_addition(agent.state, _clean_scrubbed(text, getattr(agent, "firewall", None)), agent.locale)
    if not add:
        return False
    merged = merge_landmark_addition(agent.state.landmark_spoken, add)
    if not merged:
        return False
    prev_rev = agent.state.rev
    agent.state.apply_extraction(landmark_spoken=merged)
    if agent.state.rev > prev_rev:
        agent.verifier.persist_if_consented()
        await agent.publish_card(agent.state.to_card_payload(agent.locale, agent._req_conf()))
        return True
    return False


def lm_add(state: Any, ex: dict[str, Any], scrubbed_text: str) -> str | None:
    """Keep verifier landmark additions appended to an already-filled landmark (P6-13 / F60)."""
    from core.state import _default_locale
    from primitives.routing import norm_text

    loc = _default_locale()
    existing = (getattr(state, "landmark_spoken", "") or "").strip()
    ex_lm = _clean_scrubbed(ex.get("landmark_spoken") or "") if isinstance(ex.get("landmark_spoken"), str) else ""
    if not existing:
        return ex_lm or None
    if ex_lm and norm_text(ex_lm) != norm_text(existing):
        rel = [norm_text(c) for c in (loc.get("landmark_relative_cues") or []) if norm_text(c)]
        n_ex = norm_text(ex_lm)
        if any(f" {c} " in f" {n_ex} " or any(w.startswith(c) for w in n_ex.split()) for c in rel):
            return merge_landmark_addition(existing, ex_lm) or ex_lm
        return ex_lm
    if add := extract_landmark_addition(state, _clean_scrubbed(scrubbed_text), loc):
        return merge_landmark_addition(existing, add)
    return ex_lm or None


def extract_post_readback(state: Any, text: str, locale: dict[str, Any]) -> dict[str, Any]:
    """Deterministically extract duration corrections or road/street/landmark additions after a read-back."""
    if getattr(state, "readback_rev", None) is None or not (text or "").strip():
        return {}
    out: dict[str, Any] = {}
    if getattr(state, "duration", "").strip():
        for m in _NUM_RE.finditer(text):
            num, unit = m.group(1), (m.group(2) or "").lower()
            prefix = text[max(0, m.start() - 24) : m.start()]
            if _NON_DUR_CTX_RE.search(prefix):
                continue
            if unit in ("வாரம்", "வாரமா", "week", "weeks"):
                dur = f"{num} வாரம்"
            elif unit in ("மாசம்", "மாசமா", "month", "months"):
                dur = f"{num} மாசம்"
            else:
                dur = f"{num} நாள்"
            out["duration"] = dur
            break
    existing_lm = (getattr(state, "landmark_spoken", "") or "").strip()
    for seg in re.split(r"[.,!?।]+", text):
        if m := _ROAD_RE.search(seg.strip()):
            road = _clean_road(m.group(1))
            if road and len(road.split()) >= 2:
                out.setdefault("extra", {})["street"] = road
                if not existing_lm:
                    out["landmark_spoken"] = road
                elif merged := merge_landmark_addition(existing_lm, road):
                    out["landmark_spoken"] = merged
                break
    if "landmark_spoken" not in out and existing_lm:
        if add := extract_landmark_addition(state, text, locale):
            if merged := merge_landmark_addition(existing_lm, add):
                out["landmark_spoken"] = merged
    return out


async def handle_post_readback(agent: Any, text: str, new_message: Any) -> bool:
    """Process a confirming-stage correction/addition: re-extract, bump rev, ack from state, replay read_back."""
    prev_rev, prev_dur = agent.state.rev, agent.state.duration
    agent.verifier.enqueue(text)
    if not agent.verifier.is_idle():
        cap_s = float((agent.runtime.get("read_back") or {}).get("verifier_timeout_s", 2.0))
        await agent.verifier.wait_idle(timeout=cap_s)
    if agent.state.rev == prev_rev:
        clean_text = _clean_scrubbed(text, getattr(agent, "firewall", None))
        if patch := extract_post_readback(agent.state, clean_text, agent.locale):
            agent.state.apply_extraction(
                duration=patch.get("duration"),
                landmark_spoken=patch.get("landmark_spoken"),
                extra=patch.get("extra"),
            )
            if agent.state.rev > prev_rev:
                agent.verifier.persist_if_consented()
                await agent.publish_card(agent.state.to_card_payload(agent.locale, agent._req_conf()))
    if agent.state.rev > prev_rev:
        agent.metrics.log_user_message(new_message)
        if agent.state.duration != prev_dur and agent.state.duration:
            tmpl = (agent.locale.get("card_text") or {}).get("correction_duration_ack", "")
            if tmpl:
                ack = tmpl.format(duration=agent.state.duration)
                h = agent.session.say(ack, allow_interruptions=False)
                agent.metrics.expect_fixed_reply("fixed", cached_audio=False, handle=h)
                await h.wait_for_playout()
        await agent.read_back()
        return True
    return False


async def handle_pii_cue(agent: Any, text: str, new_message: Any) -> bool:
    """If caller volunteered a never-collect PII cue after consent, play fixed refusal and stop."""
    pii = getattr(agent, "_pending_pii", None)
    agent._pending_pii = None
    if pii is None:
        pii = agent.firewall.detect_pii_cue(text)
    if pii and agent.state.consent and (line := (agent.fixed or {}).get(pii)):
        agent.metrics.log_user_message(new_message)
        agent._say_fixed(pii, line, allow_interruptions=True)
        return True
    if agent.state.consent and (key := cue_line_key(agent, text)):
        agent.__dict__.setdefault("_cue_lines_said", set()).add(key)
        agent.metrics.log_user_message(new_message)
        if agent.state.stage == "collecting" and key != "off_scope":
            agent.verifier.enqueue(text)  # the rest of the turn is still drafted (X7: off-scope is never drafted)
        agent._say_fixed(key, agent.fixed[key], allow_interruptions=True)
        return True
    return False


def cue_line_key(agent: Any, text: str) -> str | None:
    """r2 X3: data-driven caller cue (locale `cue_lines`) -> fixed line key, at most once per call."""
    from primitives.routing import norm_text, off_scope_hit

    said, c = getattr(agent, "_cue_lines_said", set()), f" {norm_text(text)} "
    if "off_scope" not in said and (agent.fixed or {}).get("off_scope") and off_scope_hit(text):
        return "off_scope"
    for key, phrases in ((agent.locale or {}).get("cue_lines") or {}).items():
        if key not in said and (agent.fixed or {}).get(key) and any(f" {norm_text(p)} " in c for p in phrases or []):
            return key
    return None


async def publish_and_cache_sealed(agent: Any) -> None:
    """Publish the sealed card and cache it for 10 min so a reconnecting caller can retrieve it."""
    cards = getattr(getattr(agent.verifier, "router", None), "cards", None)
    card = agent.state.to_card_payload(agent.locale, agent._req_conf(), cards)
    store = getattr(agent.verifier, "store", None)
    if callable(save_fn := getattr(store, "save_sealed_card", None)):
        ttl_s = float((agent.runtime.get("seal") or {}).get("card_cache_ttl_s", 600.0))
        save_fn(agent.state.call_id, card, ttl_s=ttl_s)
    await agent.publish_card(card)


async def handle_extra_rpc(agent: Any, action: str, payload: dict[str, Any]) -> dict[str, Any]:
    """Handle Pass 5 extra nk.control RPC actions (rejoin / mute) without growing core/talker.py."""
    if action == "mute":
        agent._caller_muted = bool(payload.get("on"))
        return {"ok": True, "muted": agent._caller_muted}
    if action in ("rejoin", "sync"):
        store = getattr(agent.verifier, "store", None)
        cached = store.get_sealed_card(agent.state.call_id) if callable(getattr(store, "get_sealed_card", None)) else None
        cards = getattr(getattr(agent.verifier, "router", None), "cards", None)
        card = cached or agent.state.to_card_payload(agent.locale, agent._req_conf(), cards)
        await agent.publish_card(card)
        arm_rejoin_watchdog(agent)
        return {"ok": True, "stage": agent.state.stage}
    return {"ok": False, "stage": agent.state.stage}


def _strip_intent_clauses(issue: str, keywords: list[str]) -> str:
    from primitives.routing import norm_text

    kws = [norm_text(k) for k in keywords if norm_text(k)]
    parts = [p.strip() for p in re.split(r"[.!?।]+", issue or "") if p.strip()]
    kept = [p for p in parts if not any(k in norm_text(p) for k in kws)]
    return ". ".join(kept) if kept else issue


def resolve_multi_issue(state: Any, router: Any, text: str, ex: dict[str, Any]) -> str | None:
    """Detect two problems in one breath (B4) and narrow to the chosen one without unchosen text."""
    from primitives.routing import norm_text

    if state.hazard_type:
        haz_map = (getattr(router, "_cfg", None) or {}).get("hazard_default_intent") or {}
        haz_intent = haz_map.get(state.hazard_type)
        return ex.get("intent_id") or state.route.intent_id or haz_intent
    valid = set(router.intents.keys())
    low = f" {norm_text(text)} "
    for lm in (ex.get("landmark_spoken"), state.landmark_spoken):  # bug O: place words ("... சாலை", "bus stand") are not issues
        if (nl := norm_text(str(lm or ""))) and len(nl) > 2:
            low = low.replace(f" {nl} ", " ")
    hit = lambda k: f" {k} " in low if k.isascii() else f" {k}" in low  # whole word ("cabin" is not "bin")
    raw_issues = [str(x) for x in (ex.get("issues") or []) if str(x) in valid]
    kw_hits = [
        iid for iid, row in router.intents.items()
        if any(norm_text(k) and hit(norm_text(k)) for k in (row.get("keywords") or []))
    ]
    matched = list(dict.fromkeys(raw_issues + kw_hits))
    if state.form.multi_issues:
        cur_m = list(state.form.multi_issues)
        picked = [iid for iid in cur_m if iid in kw_hits]
        if not picked and ex.get("intent_id") in cur_m:
            picked = [str(ex["intent_id"])]
        if len(picked) == 1:
            chosen = picked[0]
            other = next((x for x in cur_m if x != chosen), "")
            state.form.multi_issues = []
            state.form.deferred_issue = other
            other_kws = list((router.intents.get(other) or {}).get("keywords") or [])
            cleaned_prev = _strip_intent_clauses(state.issue_spoken, other_kws)
            state.issue_spoken = cleaned_prev
            if ex.get("issue"):
                ex["issue"] = cleaned_prev
            return chosen
    elif len(matched) >= 2:
        state.form.multi_issues = matched[:2]
    return ex.get("intent_id") or state.route.intent_id


async def handle_confirm_tap(agent: Any, *, allow_multi_tap: bool = True) -> dict[str, Any] | None:
    """Handle on-screen confirm tap (C1/C2): log confirm_tap, play fixed ack, reset nudge timer."""
    st = agent.state
    if st.stage != "confirming" or st.readback_rev != st.rev:
        return None
    if st.rev == 0 and not (st.issue_spoken or "").strip() and not (st.landmark_spoken or "").strip():
        return None
    if not allow_multi_tap and st.screen_confirm_used:
        return None
    req = agent._req_conf()
    st.screen_confirm_used, st.confirmations, st.confirmed_rev = True, st.confirmations + 1, st.rev
    agent._event("confirm_tap", confirmations=st.confirmations)
    agent._away_count = 0
    if hasattr(agent.session, "reset_away_timer"):
        agent.session.reset_away_timer()
    await agent.publish_card(st.to_card_payload(agent.locale, req))
    if st.confirmations >= req:
        await agent._fast_seal_and_finish()
    elif line := (agent.fixed or {}).get("confirm_tap_ack"):
        agent._say_fixed("confirm_tap_ack", line, allow_interruptions=True)
    return {"ok": True, "confirmations": st.confirmations}


def is_confirm_turn(text: str, locale: dict[str, Any], pure_fn: Any) -> bool:
    """True for pure yes or a turn with no reject/defer words ending in a yes phrase (C3)."""
    if pure_fn(text, locale):
        return True
    from primitives.routing import norm_text

    c = norm_text(text)
    if not c:
        return False
    padded = f" {c} "
    for bad_key in ("readback_reject_words", "defer_phrases"):
        for p in locale.get(bad_key) or []:
            np = norm_text(p)
            if np and f" {np} " in padded:
                return False
    for p in locale.get("readback_accept_phrases") or []:
        np = norm_text(p)
        if np and (c == np or c.endswith(" " + np)):
            return True
    return False


async def finish_confirm_step(agent: Any, req: int, new_message: Any) -> None:
    """Log confirming turn, seal when count reaches req, else play fixed second_confirm_ask (C3)."""
    agent.metrics.log_user_message(new_message)
    if agent.state.confirmations >= req:
        await agent._fast_seal_and_finish()
    elif line := (agent.fixed or {}).get("second_confirm_ask"):
        agent._say_fixed("second_confirm_ask", line, allow_interruptions=True)


async def wait_verifier_before_llm(agent: Any) -> None:
    """Wait briefly (<=350 ms) for an in-flight verifier turn before injecting LIVE STATE (C5)."""
    if agent.state.stage == "collecting" and not agent.verifier.is_idle():
        wait_ms = float((agent.runtime.get("verifier") or {}).get("talker_wait_ms", 350))
        if wait_ms > 0:
            await agent.verifier.wait_idle(timeout=wait_ms / 1000.0)


async def grant_spoken_consent(
    agent: Any, rem: str, matched: str, n_tokens: int, feats: dict[str, str], new_message: Any
) -> bool:
    """Grant spoken consent; when there is no remainder text, play fixed after_consent and return True to stop LLM (C8)."""
    has_rem = await agent._grant_consent(
        source="yes", rem=rem, matched=matched, n_tokens=n_tokens, features=feats, keep_id=new_message.id
    )
    if not has_rem:
        agent.metrics.log_user_message(new_message)
        if line := (agent.fixed or {}).get("after_consent"):
            agent._say_fixed("after_consent", line, allow_interruptions=True)
        return True
    return False


def is_stale_stt_final(agent: Any, now: float, wall_end: Any) -> bool:
    """Drop a flushed stale STT final (delay < 0.15 s within 300 ms of previous final) (C8)."""
    stt_cfg = agent.runtime.get("stt") or {}
    max_delay = float(stt_cfg.get("stale_final_delay_s", 0.15))
    max_gap = float(stt_cfg.get("stale_final_gap_s", 0.30))
    prev = getattr(agent, "_last_stt_final_at", None)
    agent._last_stt_final_at = now
    if prev is None or (now - prev) > max_gap:
        return False
    end_ts = float(wall_end) if isinstance(wall_end, (int, float)) else getattr(agent, "_last_eos_wall", None)
    if end_ts is None:
        return False
    return max(0.0, now - float(end_ts)) < max_delay


def refuse_tool(
    agent: Any, name: str, err: str, *, reply_required: bool = True, reason: str | None = None
) -> Any:
    """Log a refused tool_call event with result=refused:<why> and return ToolResult (E3)."""
    from livekit.agents.llm import ToolResult

    kw = {"name": name, "result": f"refused:{err[:48]}"}
    if reason is not None:
        kw["reason"] = reason
    agent._event("tool_call", **kw)
    return ToolResult(err, reply_required=reply_required)


def _rb_turn_key(agent: Any) -> tuple[int, int, bool, bool]:
    st = agent.state
    return (
        len(getattr(st, "turns", None) or ()),
        getattr(st, "rev", 0),
        bool((getattr(st, "issue_spoken", "") or "").strip()),
        bool((getattr(st, "landmark_spoken", "") or "").strip()),
    )


def turn_tools(agent: Any, tools: list[Any]) -> list[Any]:
    """Strip tool list for the remainder of a turn after a read_back refusal (P6-14 / F62)."""
    return [] if getattr(agent, "_rb_refused_key", None) == _rb_turn_key(agent) else tools


async def refuse_read_back(agent: Any, err: str) -> Any:
    """Allow at most one read_back refusal per turn; on post-readback refusal speak fixed ack then apply P6-13."""
    from livekit.agents.llm import ToolResult

    turns = getattr(agent.state, "turns", None) or ()
    key = _rb_turn_key(agent)
    if getattr(agent, "_rb_refused_key", None) == key:
        return ToolResult("done", reply_required=False)
    agent._rb_refused_key = key
    post_rb = getattr(agent.state, "readback_rev", None) is not None and "last turn was a no" in err
    if post_rb:
        res = refuse_tool(agent, "read_back", err, reply_required=False)
        line = (getattr(agent, "fixed", None) or {}).get("readback_correct_ack")
        if line:
            h = agent._say_fixed("readback_correct_ack", line, allow_interruptions=True)
            if turns and await apply_landmark_addition(agent, str(turns[-1].get("text") or "")):
                await h.wait_for_playout()
                await agent.read_back()
        elif turns and await apply_landmark_addition(agent, str(turns[-1].get("text") or "")):
            await agent.read_back()
        return res
    return refuse_tool(agent, "read_back", err, reply_required=True)


def apply_gps_logged(agent: Any, payload: dict[str, Any], apply_fn: Any) -> dict[str, Any] | None:
    """Call apply_gps with a geocode metrics callback carrying result and place name only (E4)."""
    from primitives.routing import CivicRouter

    router = getattr(agent.verifier, "router", None) or CivicRouter()

    def _on_geocode(result: str, place: str | None = None, reason: str | None = None) -> None:
        agent._event("geocode", result=result, place=place, **({"reason": reason} if reason else {}))  # X10: non-secret code

    return apply_fn(agent.state, payload, router, agent.runtime, on_geocode=_on_geocode)


def _has_locale_phrase(text: str, locale: dict[str, Any], key: str) -> bool:
    from primitives.routing import norm_text

    nr = f" {norm_text(text)} "
    return any((np := norm_text(p)) and f" {np} " in nr for p in (locale.get(key) or []))


async def collect_or_readback_waived(agent: Any, text: str, new_message: Any) -> bool:
    """Handle waived-detail read_back (P6-3), P0 missing-details ask (P6-10), and post-P0 safe turn (P6-11)."""
    from primitives.forms import readback_block_reason

    if await handle_no_problem(agent, text, new_message):
        return True
    if getattr(agent, "_waived_turn", False):
        agent._waived_turn = False
        await apply_landmark_addition(agent, text)
        if not agent.state.missing_slots(agent.locale) and readback_block_reason(agent.state, agent.locale) is None:
            agent.metrics.log_user_message(new_message)
            await agent.read_back()
            return True
    if (agent.state.landmark_spoken or "").strip():
        await apply_landmark_addition(agent, text)
    agent.verifier.enqueue(text)
    if agent.state.hazard_type:
        if not agent.verifier.is_idle():
            wait_ms = float((agent.runtime.get("verifier") or {}).get("talker_wait_ms", 350))
            await agent.verifier.wait_idle(timeout=max(0.0, wait_ms / 1000.0))
        is_safe = _has_locale_phrase(text, agent.locale, "p0_safe_phrases")
        if is_safe:
            info = (
                agent.state.hazard_info
                if isinstance(agent.state.hazard_info, dict)
                else {"code": agent.state.hazard_type}
            )
            if not info.get("safe_ack"):
                info["safe_ack"] = True
                agent.state.hazard_info = info
                agent.verifier.persist_if_consented()
                await agent.publish_card(agent.state.to_card_payload(agent.locale, agent._req_conf()))
        if is_safe and readback_block_reason(agent.state, agent.locale) is None and not agent.state.missing_slots(agent.locale):
            agent.metrics.log_user_message(new_message)
            await agent.read_back()
            return True
        if readback_block_reason(agent.state, agent.locale) is not None and (is_safe or not getattr(agent, "_p0_details_asked", False)):
            if line := (agent.fixed or {}).get("p0_ask_details"):
                agent._p0_details_asked = True
                agent.metrics.log_user_message(new_message)
                agent._say_fixed("p0_ask_details", line, allow_interruptions=True)
                return True
    return False


def should_hold_llm(agent: Any) -> bool:
    """Hold LLM text while collecting when read_back may run or a premature confirm/consent-ask could occur (P6-3/P6-11)."""
    if agent.state.stage == "confirming":  # X4: the code owns the read-back and both confirmations
        return agent.state.readback_rev == agent.state.rev
    if agent.state.stage != "collecting":
        return False
    if agent.state.hazard_type or not agent.state.missing_slots() or not agent.verifier.is_idle():
        return True
    return bool((agent.state.issue_spoken or "").strip() and (agent.state.landmark_spoken or "").strip())


async def check_confirm_ask_or_flush(agent: Any, held: list[Any], collected: list[str]) -> list[Any]:
    """In collecting stage, drop LLM confirm-ask (P6-3) or post-consent consent-ask (P6-11) and run fixed action."""
    from primitives.forms import readback_block_reason

    reply = "".join(collected).strip()
    if (
        agent.state.stage == "collecting"
        and reply
        and agent.state.consent
        and _has_locale_phrase(reply, agent.locale, "consent_ask_phrases")
    ):
        collected.clear()
        if not agent.state.missing_slots(agent.locale) and readback_block_reason(agent.state, agent.locale) is None:
            await agent.read_back()
        else:
            key = "p0_ask_details" if agent.state.hazard_type else "after_consent"
            if line := (agent.fixed or {}).get(key):
                agent._say_fixed(key, line, allow_interruptions=True)
        return []
    if agent.state.stage == "collecting" and reply and _has_locale_phrase(reply, agent.locale, "confirm_ask_phrases"):
        missing = agent.state.missing_slots(agent.locale)
        core_missing = any(m["key"] in ("issue", "landmark") for m in missing)
        if not core_missing and (agent.state.issue_spoken or "").strip() and readback_block_reason(agent.state, agent.locale) is None:
            for m in missing:
                agent.state.needs_review.add(m["key"])
            collected.clear()
            await agent.read_back()
            return []
    if agent.state.stage == "confirming" and reply and _has_locale_phrase(reply, agent.locale, "confirm_ask_phrases"):
        parts = re.split(r"(?<=[.?!।])\s+", reply)
        keep = " ".join(x for x in parts if x and not _has_locale_phrase(x, agent.locale, "confirm_ask_phrases"))
        collected[:] = [keep] if keep else []
        if keep:
            return [keep]
        key = "second_confirm_ask" if agent.state.confirmations >= 1 else "confirm_ask"
        if line := (agent.fixed or {}).get(key):
            agent._say_fixed(key, line, allow_interruptions=True)
        return []
    return list(held)


async def handle_p0_turn(agent: Any, verdict: Any, text: str, new_message: Any) -> None:
    """Record hazard, enqueue scrubbed triggering utterance when consented, and play P0 guidance (P6-9)."""
    agent.state.hazard_type = verdict.rule_code
    if agent.state.consent:
        agent.verifier.enqueue(agent.firewall.scrub(text).redacted_text)
    agent.metrics.log_user_message(new_message)
    await agent._play_p0_emergency(verdict)


def issue_label_en(route: Any) -> str | None:
    """Delegate to primitives.drafts.issue_label_en for verifier_result metrics (P6-8)."""
    from primitives.drafts import issue_label_en as _lbl

    return _lbl(route)


def detect_asked_slot(raw_text: str, state: Any, reply_kind: str) -> str | None:
    """Tag assistant_message with asked_slot when an LLM collecting reply asks for a detail (P6-8)."""
    if getattr(state, "stage", "") != "collecting" or reply_kind not in ("llm", "llm_after_tool"):
        return None
    if not (raw_text or "").strip():
        return None
    from core.state import _default_locale
    from primitives.routing import norm_text

    cues = (_default_locale().get("slot_ask_cues") or {})
    nt = f" {norm_text(raw_text)} "
    miss = [m["key"] for m in state.missing_slots()] if callable(getattr(state, "missing_slots", None)) else []
    order = list(dict.fromkeys([k for k in miss if k in cues] + list(cues.keys())))
    for slot in order:
        if any((nc := norm_text(c)) and f" {nc} " in nt for c in (cues.get(slot) or [])):
            return slot
    return None









def _negated_landmark(text: str, locale: dict[str, Any]) -> tuple[str, str] | None:
    from primitives.routing import norm_text

    for pattern in locale.get("landmark_negation_patterns", []):
        if match := re.fullmatch(pattern, text.strip(" .?!।")):
            old = norm_text(match["old"])
            replacement = _trim_words(match["new"] or "", 80)
            if old:
                return old, replacement if norm_text(replacement) != old else ""
    return None


async def handle_landmark_negation(agent: Any, text: str, new_message: Any) -> bool | None:
    """Apply explicit corrections before open-ended extraction or confirmation."""
    from primitives.routing import CivicRouter, norm_text

    state = agent.state
    if state.stage not in ("collecting", "confirming") or not state.consent or state.hazard_type:
        return None
    match = _negated_landmark(_clean_scrubbed(text, agent.firewall), agent.locale)
    if not match:
        return None

    if not agent.verifier.is_idle():
        await agent.verifier.wait_idle(timeout=None)
    rejected, replacement = match
    current = {norm_text(state.landmark_spoken), norm_text(state.route.canonical_landmark or "")}
    if rejected not in current:
        previous = state.turns[-2].get("text", "") if len(state.turns) > 1 else ""
        prior = _negated_landmark(_clean_scrubbed(previous, agent.firewall), agent.locale)
        if current != {""} or not prior or rejected != prior[0]:
            return None
        if not replacement:
            agent.metrics.log_user_message(new_message)
            return True

    for slot in ("landmark", "area", "street"):
        state.form.values.pop(slot, None)
        state.needs_review.discard(slot)
    router = getattr(agent.verifier, "router", None) or CivicRouter()
    route = router.route(state.route.intent_id, replacement)
    if not state.apply_extraction(landmark_spoken=replacement, route=route):
        state._bump_rev()
    agent.verifier.persist_if_consented()
    await agent.publish_card(state.to_card_payload(agent.locale, agent._req_conf()))
    if not state.missing_slots(agent.locale):
        agent.metrics.log_user_message(new_message)
        await agent.read_back()
        return True
    return False


def caller_heard(agent: Any) -> bool:
    """True once any spoken or typed caller turn reached the agent (N1)."""
    return bool(getattr(agent, "_heard", False) or agent.state.turns)


def nudge_line(agent: Any) -> tuple[str, str]:
    """Pick the away nudge: last nudge to a never-heard caller says we can't hear them (N1)."""
    import time

    sil = agent.runtime.get("silence") or {}
    if getattr(agent, "_silence_t0", None) is None:
        agent._silence_t0 = time.monotonic() - float(sil.get("user_away_timeout_s", 15.0))
    line = (agent.fixed or {}).get("nudge_cant_hear")
    if line and not caller_heard(agent) and agent._away_count >= int(sil.get("max_nudges", 2)):
        return "nudge_cant_hear", line
    return "nudge", agent.fixed["nudge"]


def zero_turn_hold(agent: Any, path: str) -> bool:
    """Keep a never-heard caller's line open until silence.zero_turn_close_s instead of closing now (N1)."""
    import asyncio
    import time

    sil = agent.runtime.get("silence") or {}
    limit = float(sil.get("zero_turn_close_s", 0.0))
    if path not in ("away", "consent_backstop") or limit <= 0 or caller_heard(agent):
        return False
    if (t := getattr(agent, "_zero_hold_task", None)) is not None and not t.done():
        return True
    if path == "consent_backstop":
        elapsed = float((agent.runtime.get("consent") or {}).get("backstop_s", 90.0))
    else:
        elapsed = time.monotonic() - (getattr(agent, "_silence_t0", None) or time.monotonic())
    agent._zero_hold_task = asyncio.create_task(_zero_turn_close(agent, max(0.0, limit - elapsed), path))
    return True


async def _zero_turn_close(agent: Any, wait_s: float, path: str) -> None:
    import asyncio

    await asyncio.sleep(wait_s)
    if agent._closing or caller_heard(agent):
        return
    if path == "consent_backstop" and agent.state.stage == "consent" and not agent.state.consent:
        await agent._close_call("goodbye_declined", "declined", path)
        return
    c = agent.state.consent
    await agent._close_call("goodbye_incomplete" if c else "goodbye_declined", "incomplete" if c else "dropped", "away")


def arm_rejoin_watchdog(agent: Any) -> None:
    """After a rejoin, re-speak the last prompt if the next user turn gets no reply in time (N2 safety net)."""
    import asyncio

    wait_s = float((agent.runtime.get("reconnect") or {}).get("reply_watchdog_s", 0.0))
    if wait_s <= 0 or agent._closing or agent.state.stage in ("sealed", "closed"):
        return
    agent._rejoin_armed = True
    if getattr(agent, "_rejoin_hooked", False) or not callable(getattr(agent.session, "on", None)):
        return
    agent._rejoin_hooked = True

    def _on_item(ev: Any) -> None:
        role = getattr(getattr(ev, "item", None), "role", "")
        if role == "assistant":
            agent._rejoin_replied = True
        elif role == "user" and getattr(agent, "_rejoin_armed", False):
            agent._rejoin_armed, agent._rejoin_replied = False, False
            agent._rejoin_task = asyncio.create_task(_rejoin_watch(agent, wait_s))

    def _on_state(ev: Any) -> None:
        if str(getattr(ev, "new_state", "")) == "speaking":
            agent._rejoin_replied = True

    agent.session.on("conversation_item_added", _on_item)
    agent.session.on("agent_state_changed", _on_state)


def rejoin_prompt(agent: Any) -> tuple[str, str]:
    st, fx = agent.state, agent.fixed or {}
    if st.stage == "consent":
        return ("consent_reask", fx["consent_reask"]) if fx.get("consent_reask") else ("consent", fx["consent"])
    if st.stage == "confirming":
        return "rejoin_readback", st.build_readback_text(agent.locale)
    if st.previous_agent_replies:
        return "rejoin_last_reply", st.previous_agent_replies[-1]
    return "after_consent", fx["after_consent"]


async def _rejoin_watch(agent: Any, wait_s: float) -> None:
    import asyncio
    import logging

    await asyncio.sleep(wait_s)
    if agent._closing or getattr(agent, "_rejoin_replied", False) or agent.state.stage in ("sealed", "closed"):
        return
    logging.getLogger("nammakural.post_readback").warning("rejoin watchdog: no reply %.1fs after user turn; re-speaking", wait_s)
    cur = getattr(agent.session, "current_speech", None)
    if cur is not None and not (callable(getattr(cur, "done", None)) and cur.done()):
        try:
            res = agent.session.interrupt(force=True)
        except TypeError:
            res = agent.session.interrupt()
        if res is not None and hasattr(res, "__await__"):
            try:
                await asyncio.wait_for(res, timeout=1.0)
            except Exception:
                pass
    agent._say_fixed(*rejoin_prompt(agent), allow_interruptions=True)


async def handle_no_problem(agent: Any, text: str, new_message: Any) -> bool:
    """'Nothing' / 'no problem' to the issue question: say no_problem once, close politely if they confirm (N3)."""
    from core.state import has_phrase, is_pure_confirmation

    st, line = agent.state, (agent.fixed or {}).get("no_problem")
    if not line or (st.issue_spoken or "").strip() or st.route.intent_id or st.hazard_type:
        return False
    is_np = has_phrase(text, agent.locale, "no_problem_phrases", whole=True)
    if getattr(agent, "_no_problem_said", False):
        agent._no_problem_said = False
        if is_np or is_pure_confirmation(text, agent.locale) or has_phrase(text, agent.locale, "defer_phrases", whole=True):
            agent.metrics.log_user_message(new_message)
            await agent._close_call("goodbye_declined", "declined", "no_problem", await_playout=False)
            return True
        return False
    if not is_np:
        return False
    agent._no_problem_said = True
    agent.metrics.log_user_message(new_message)
    agent._say_fixed("no_problem", line, allow_interruptions=True)
    return True
