"""Emergency rules: deterministic word-boundary keyword rules, recall first.

- Keywords match on Tamil + Latin word boundaries, so 'தீ' never matches inside 'தீர்த்து' (resolve).
- A hit is suppressed as `negated` only when a negator sits right next to the hazard word.
  A doubled negator ("no no fire is spreading") is an interjection, not a negation.
- A hit is suppressed as `past` only when a past marker shares its clause and an over marker sits
  in that clause or the next, with no still-happening marker.
- A suppressed hit is reported, not dropped.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Coroutine, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

_DEFAULT_INTENT_ROUTING = Path(__file__).resolve().parent.parent / "data" / "intent_routing.json"

_WORD = r"A-Za-z0-9_\u0B80-\u0BFF"
_CLAUSE_SPLIT = re.compile(r"[,.;!?।]+|\s(?:but|aana|ஆனா|ஆனால்)\s", re.IGNORECASE)
_STRIP = ",.;:!?'\""


@dataclass(frozen=True)
class EmergencyRule:
    code: str
    keywords: tuple[str, ...]
    priority: str = "P0"
    emergency_number: str = "112"
    spoken_response: str = "உடனே 112 அவசர எண்ணுக்கு அழைக்கவும்."
    guidance_id: str = ""
    pairs: tuple[tuple[tuple[str, ...], tuple[str, ...]], ...] = ()
    pair_scope: str = "clause"


@dataclass(frozen=True)
class P0IfRule:
    intent: str
    intent_keywords: tuple[str, ...]
    tokens: tuple[str, ...]
    rule_code: str


def _load_p0_if_rules(path: Path | None) -> tuple[P0IfRule, ...]:
    p = path or _DEFAULT_INTENT_ROUTING
    if not p.is_file():
        return ()
    data = json.loads(p.read_text(encoding="utf-8"))
    out: list[P0IfRule] = []
    for it in data.get("intents") or []:
        kws = tuple(str(k) for k in (it.get("keywords") or []) if str(k).strip())
        for r in it.get("p0_if_rules") or []:
            toks = tuple(str(t) for t in (r.get("tokens") or []) if str(t).strip())
            code = str(r.get("rule_code") or "").strip()
            if kws and toks and code:
                out.append(P0IfRule(str(it.get("intent") or ""), kws, toks, code))
    return tuple(out)


@dataclass(frozen=True)
class SafetyConfig:
    rules: tuple[EmergencyRule, ...] = ()
    negation_after: frozenset[str] = frozenset()
    negation_before: frozenset[str] = frozenset()
    negation_skip: frozenset[str] = frozenset()
    past_markers: tuple[str, ...] = ()
    over_markers: tuple[str, ...] = ()
    still_markers: tuple[str, ...] = ()
    safety_norm: tuple[tuple[str, str], ...] = ()
    p0_if_rules: tuple[P0IfRule, ...] = ()

    @classmethod
    def from_locale(cls, locale_cfg: Mapping[str, Any], *, intent_routing_path: Path | None = None) -> SafetyConfig:
        rules = tuple(
            EmergencyRule(
                code=str(r.get("code", "P0_EMERGENCY")),
                keywords=tuple(str(k) for k in r.get("keywords", [])),
                priority=str(r.get("priority", "P0")),
                emergency_number=str(r.get("emergency_number", "112")),
                spoken_response=str(r.get("spoken_response", "உடனே 112 அவசர எண்ணுக்கு அழைக்கவும்.")),
                guidance_id=str(r.get("guidance_id") or f"guidance/{r.get('code', 'P0_EMERGENCY')}"),
                pairs=tuple(
                    (tuple(str(x) for x in pair[0]), tuple(str(x) for x in pair[1]))
                    for pair in (r.get("pairs") or [])
                    if isinstance(pair, (list, tuple)) and len(pair) == 2
                ),
                pair_scope=str(r.get("pair_scope", "clause")),
            )
            for r in locale_cfg.get("emergency_rules", [])
        )
        lang = locale_cfg.get("emergency_language") or {}
        norm_map = lang.get("safety_norm") or locale_cfg.get("safety_norm") or {}
        return cls(
            rules=rules,
            negation_after=frozenset(str(w).lower() for w in lang.get("negation_after", [])),
            negation_before=frozenset(str(w).lower() for w in lang.get("negation_before", [])),
            negation_skip=frozenset(str(w).lower() for w in lang.get("negation_skip", [])),
            past_markers=tuple(str(w) for w in lang.get("past_markers", [])),
            over_markers=tuple(str(w) for w in lang.get("over_markers", [])),
            still_markers=tuple(str(w) for w in lang.get("still_markers", [])),
            safety_norm=tuple((str(k), str(v)) for k, v in norm_map.items()),
            p0_if_rules=_load_p0_if_rules(intent_routing_path),
        )


@dataclass(frozen=True)
class SafetyVerdict:
    triggered: bool
    priority: str = "NONE"  # NONE | P0 | P1
    rule_code: str = ""
    emergency_number: str = ""
    spoken_response: str = ""
    matched_keyword: str = ""
    guidance_id: str = ""
    suppressed: str | None = None  # negated | past


def _find(keyword: str, text: str) -> re.Match[str] | None:
    kw = keyword.strip()
    if not kw:
        return None
    return re.search(rf"(?<![{_WORD}]){re.escape(kw)}(?![{_WORD}])", text, re.IGNORECASE)


def _has(phrases: tuple[str, ...] | list[str], text: str) -> bool:
    return any(_find(p, text) for p in phrases)


def _clauses(text: str) -> list[tuple[int, int]]:
    spans, start = [], 0
    for m in _CLAUSE_SPLIT.finditer(text):
        spans.append((start, m.start()))
        start = m.end()
    spans.append((start, len(text)))
    return spans


def _words(s: str) -> list[str]:
    return [w.strip(_STRIP).lower() for w in s.split() if w.strip(_STRIP)]


def _norm_script(text: str, mapping: tuple[tuple[str, str], ...]) -> str:
    out = text
    for src, dst in mapping:
        out = re.sub(rf"(?<![{_WORD}]){re.escape(src)}(?![{_WORD}])", dst, out, flags=re.IGNORECASE)
    return out


class SafetyGuard:
    def __init__(
        self,
        config: SafetyConfig | Mapping[str, Any],
        async_hazard_hook: Callable[[str], Coroutine[Any, Any, SafetyVerdict | None]] | None = None,
    ) -> None:
        cfg = config if isinstance(config, SafetyConfig) else SafetyConfig.from_locale(config)
        self.rules: tuple[EmergencyRule, ...] = cfg.rules
        self.neg_after = cfg.negation_after
        self.neg_before = cfg.negation_before
        self.neg_skip = cfg.negation_skip
        self.past = cfg.past_markers
        self.over = cfg.over_markers
        self.still = cfg.still_markers
        self.safety_norm = cfg.safety_norm
        self.p0_if_rules = cfg.p0_if_rules
        self._rule_by_code = {r.code: r for r in cfg.rules}
        self.async_hazard_hook = async_hazard_hook

    def _negated(self, clause: str, start: int, end: int) -> bool:
        after = _words(clause[end:])
        if after and after[0] in self.neg_after:
            return True
        before = _words(clause[:start])
        while before and before[-1] in self.neg_skip:
            before.pop()
        if not before or before[-1] not in self.neg_before:
            return False
        return not (len(before) >= 2 and before[-2] in self.neg_before)

    def _past(self, text: str, spans: list[tuple[int, int]], i: int) -> bool:
        here = text[spans[i][0] : spans[i][1]]
        nxt = text[spans[i + 1][0] : spans[i + 1][1]] if i + 1 < len(spans) else ""
        if _has(self.still, here) or _has(self.still, nxt):
            return False
        return _has(self.past, here) and (_has(self.over, here) or _has(self.over, nxt))

    def _eval_hit(
        self, rule: EmergencyRule, matched: str, text: str, spans: list[tuple[int, int]], i: int, st: int, en: int
    ) -> SafetyVerdict:
        clause = text[spans[i][0] : spans[i][1]]
        if self._negated(clause, st, en):
            reason: str | None = "negated"
        elif self._past(text, spans, i):
            reason = "past"
        else:
            reason = None
        return SafetyVerdict(
            triggered=reason is None,
            priority=rule.priority,
            rule_code=rule.code,
            emergency_number=rule.emergency_number,
            spoken_response=rule.spoken_response,
            matched_keyword=matched,
            guidance_id=rule.guidance_id or f"guidance/{rule.code}",
            suppressed=reason,
        )

    def _find_pair_in_clause(
        self, clause: str, g_a: tuple[str, ...], g_b: tuple[str, ...]
    ) -> tuple[int, int, str] | None:
        ma = next((m for t in g_a if (m := _find(t, clause))), None)
        if not ma:
            return None
        mb = next((m for t in g_b if (m := _find(t, clause))), None)
        if not mb:
            return None
        return min(ma.start(), mb.start()), max(ma.end(), mb.end()), f"{ma.group(0)}+{mb.group(0)}"

    def check_deterministic(self, text: str) -> SafetyVerdict:
        raw = text or ""
        normed = _norm_script(raw, self.safety_norm) if self.safety_norm else raw
        variants = [(raw, _clauses(raw))]
        if normed != raw:
            variants.append((normed, _clauses(normed)))
        suppressed: SafetyVerdict | None = None
        for rule in self.rules:
            for kw in rule.keywords:
                for txt, spans in variants:
                    m = _find(kw, txt)
                    if not m:
                        continue
                    i = next(k for k, (a, b) in enumerate(spans) if a <= m.start() <= b)
                    a, _ = spans[i]
                    verdict = self._eval_hit(rule, kw, txt, spans, i, m.start() - a, m.end() - a)
                    if verdict.triggered:
                        return verdict
                    suppressed = suppressed or verdict
                    break
            for g_a, g_b in rule.pairs:
                for txt, spans in variants:
                    if rule.pair_scope == "utterance":
                        mb = next((m for t in g_b if (m := _find(t, txt))), None)
                        if not mb:
                            continue
                        for i, (a, b) in enumerate(spans):
                            ma = next((m for t in g_a if (m := _find(t, txt[a:b]))), None)
                            if not ma:
                                continue
                            matched = f"{ma.group(0)}+{mb.group(0)}"
                            verdict = self._eval_hit(rule, matched, txt, spans, i, ma.start(), ma.end())
                            if verdict.triggered:
                                return verdict
                            suppressed = suppressed or verdict
                    else:
                        for i, (a, b) in enumerate(spans):
                            hit = self._find_pair_in_clause(txt[a:b], g_a, g_b)
                            if not hit:
                                continue
                            verdict = self._eval_hit(rule, hit[2], txt, spans, i, hit[0], hit[1])
                            if verdict.triggered:
                                return verdict
                            suppressed = suppressed or verdict
        for pr in self.p0_if_rules:
            rule = self._rule_by_code.get(pr.rule_code)
            if rule is None:
                continue
            for txt, spans in variants:
                if not any(_find(k, txt) for k in pr.intent_keywords):
                    continue
                mt = next((m for t in pr.tokens if (m := _find(t, txt))), None)
                if not mt:
                    continue
                i = next(k for k, (a, b) in enumerate(spans) if a <= mt.start() <= b)
                a, _ = spans[i]
                verdict = self._eval_hit(rule, f"{pr.intent}+{mt.group(0)}", txt, spans, i, mt.start() - a, mt.end() - a)
                if verdict.triggered:
                    return verdict
                suppressed = suppressed or verdict
        if suppressed is not None:
            return SafetyVerdict(
                triggered=False,
                priority=suppressed.priority,
                rule_code=suppressed.rule_code,
                emergency_number=suppressed.emergency_number,
                matched_keyword=suppressed.matched_keyword,
                guidance_id=suppressed.guidance_id,
                suppressed=suppressed.suppressed,
            )
        return SafetyVerdict(triggered=False)
