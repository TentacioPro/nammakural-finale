"""Data-driven place resolver backed by data/place_index.json (no route/geo ids or Tamil literals)."""
from __future__ import annotations

import functools
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any
import yaml

_DATA_DIR = Path(__file__).resolve().parent.parent / "data"


@functools.lru_cache(maxsize=1)
def _place_rules() -> dict[str, Any]:
    loc = yaml.safe_load((_DATA_DIR / "locale.yaml").read_text(encoding="utf-8")) or {}
    return loc.get("place_rules") or {}


@dataclass(frozen=True)
class Place:
    lgd_code: str | None = None; kind: str | None = None; area_type: str | None = None
    name_en: str | None = None; name_ta: str | None = None; district: str | None = None
    zone_name: str | None = None; ward: str | None = None; ward_verified: bool = False
    canonical_landmark: str | None = None; choices: tuple[str, ...] = ()


def _expand_locatives(low: str, rules: dict[str, Any]) -> str:
    """Append suffix-stripped token variants from locale place_rules so inflected names match base aliases."""
    sufs = tuple(rules.get("locative_suffixes") or ())
    am_prefs = tuple(rules.get("am_suffix_prefixes") or ())
    am_char = str(rules.get("am_restore") or "")
    toks = low.split()
    out: list[str] = list(toks)
    for tok in toks:
        for suf in sufs:
            if len(tok) > len(suf) + 2 and tok.endswith(suf):
                stem = tok[: -len(suf)]
                out.append(stem)
                if am_char and any(suf.startswith(p) for p in am_prefs):
                    out.append(stem + am_char)
                break
    for i in range(len(toks) - 1):
        t2 = toks[i + 1]
        for suf in sufs:
            if len(t2) > len(suf) + 1 and t2.endswith(suf):
                out.append(f"{toks[i]} {t2[: -len(suf)]}")
                break
    return " ".join(out)


def _extract_district_phrase(text: str, rules: dict[str, Any]) -> tuple[str, str]:
    markers = [re.escape(str(m)) for m in (rules.get("district_markers") or ("district",))]
    pat = re.compile(r"([A-Za-z\u0B80-\u0BFF]+)\s+(?:" + "|".join(markers) + r")(?![A-Za-z\u0B80-\u0BFF])", re.IGNORECASE)
    if m := pat.search(text or ""):
        stripped = (text[: m.start()] + " " + text[m.end() :]).strip()
        return m.group(1), stripped
    return "", text or ""


def _edit_dist(a: str, b: str, limit: int = 2) -> int:
    if abs(len(a) - len(b)) > limit:
        return limit + 1
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i] + [0] * len(b)
        row_min = i
        for j, cb in enumerate(b, 1):
            cost = 0 if ca == cb else 1
            cur[j] = min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + cost)
            if cur[j] < row_min:
                row_min = cur[j]
        if row_min > limit:
            return limit + 1
        prev = cur
    return prev[-1]


def _fold_table(rules: dict[str, Any]) -> dict[int, str]:
    folds = rules.get("tamil_folds") or {}
    return str.maketrans({str(k): str(v) for k, v in folds.items()}) if folds else {}


def _fold(text: str, tbl: dict[int, str]) -> str:
    return text.translate(tbl) if (tbl and text) else text


def _fuzzy_in_district(
    index: dict[str, Any], tokens: list[str], d_lgd: str, tbl: dict[int, str] | None = None
) -> list[dict[str, Any]]:
    cands = [(_fold(t, tbl or {}), t.isascii()) for t in tokens if len(t) >= 4]
    if not cands:
        return []
    best_d, best_rows = 3, []
    for alias, cs in index["aliases"].items():
        if len(alias) < 4 or " " in alias:
            continue
        in_dist = [c for c in cs if c.get("tier") == 2 and c.get("district_lgd") == d_lgd]
        if not in_dist:
            continue
        a_ascii = alias.isascii()
        f_alias = _fold(alias, tbl or {})
        for f_tok, t_ascii in cands:
            if t_ascii != a_ascii:
                continue
            d = _edit_dist(f_tok, f_alias, limit=2)
            if d < best_d:
                best_d, best_rows = d, list(in_dist)
            elif d == best_d and d <= 2:
                best_rows.extend(in_dist)
    seen: set[str] = set()
    uniq: list[dict[str, Any]] = []
    for c in best_rows:
        code = str(c.get("lgd_code") or "")
        if code and code not in seen:
            seen.add(code)
            uniq.append(c)
    return uniq


def _dedup_candidates(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    seen: set[tuple[Any, ...]] = set()
    out: list[dict[str, Any]] = []
    for c in rows:
        key = (c.get("lgd_code"), c.get("label"), c.get("ward"), c.get("canonical_landmark"))
        if key not in seen:
            seen.add(key)
            out.append(c)
    return out


def resolve(
    index: dict[str, Any],
    norm_fn: Any,
    text: str,
    district_hint: str | None = None,
    prev_choices: tuple[str, ...] = (),
    explicit_ward: str | None = None,
    max_choices: int = 3,
) -> Place | None:
    rules = _place_rules()
    tbl = _fold_table(rules)
    dist_word, body_text = _extract_district_phrase(text or "", rules)
    eff_hint = district_hint or dist_word
    low = _expand_locatives(norm_fn(body_text if dist_word else (text or "")), rules)
    probe = _expand_locatives(norm_fn(f"{text} {eff_hint}"), rules)
    f_low, f_probe = _fold(low, tbl), _fold(probe, tbl)
    hit_in = lambda a, s: (f" {a} " in f" {s} ") if a.isascii() else (f" {a}" in f" {s}")
    d_lgd = next((v for k, v in index["districts"].items() if hit_in(k, probe)), None)
    if d_lgd is None and tbl:
        d_lgd = next((v for k, v in index["districts"].items() if hit_in(_fold(k, tbl), f_probe)), None)
    hits = [(c["tier"], -len(a), c) for a, cs in index["aliases"].items() if hit_in(a, low) for c in cs]
    if not hits and tbl:
        hits = [
            (c["tier"], -len(a), c)
            for a, cs in index["aliases"].items()
            if not a.isascii() and hit_in(_fold(a, tbl), f_low)
            for c in cs
        ]
    if d_lgd and (not hits or min(t for t, _, _ in hits) >= 3):
        if fz := _fuzzy_in_district(index, low.split(), d_lgd, tbl):
            hits = [(2, -len(c.get("name_en") or ""), c) for c in fz]
    if not hits and d_lgd:
        hits = [(c["tier"], -len(a), c) for a, cs in index["aliases"].items() if hit_in(a, probe) for c in cs]
        if not hits and tbl:
            hits = [
                (c["tier"], -len(a), c)
                for a, cs in index["aliases"].items()
                if not a.isascii() and hit_in(_fold(a, tbl), f_probe)
                for c in cs
            ]
    if not hits:
        return Place(ward=explicit_ward) if explicit_ward else None
    hits.sort(key=lambda t: (t[0], t[1]))
    top = _dedup_candidates([c for t, l, c in hits if t == hits[0][0] and l == hits[0][1]])
    if d_lgd and (narrow := [c for c in top if c.get("district_lgd") == d_lgd]):
        top = narrow
    if len(top) == 1:
        c = top[0]
        ch = () if explicit_ward else tuple(c.get("choices") or ())[:max_choices]
        same_ch = bool(ch and prev_choices and set(ch) == set(prev_choices))
        return Place(
            c.get("lgd_code"), c.get("kind"), c.get("area_type"), c.get("name_en"), c.get("name_ta"),
            c.get("district"), c.get("zone_name"), explicit_ward or c.get("ward"),
            bool(c.get("ward_verified")) and not explicit_ward, c.get("canonical_landmark"),
            () if same_ch else ch,
        )
    ch = tuple(dict.fromkeys(c["label"] for c in top))[:max_choices]
    if prev_choices and set(ch) == set(prev_choices):
        if len({c.get("lgd_code") for c in top if c.get("lgd_code")}) == 1:
            return Place(top[0]["lgd_code"], top[0]["kind"], top[0]["area_type"], top[0]["name_en"], top[0]["name_ta"], top[0]["district"])
        return None
    return Place(choices=ch)
