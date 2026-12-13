"""Phase 1A static drift-guardrail checks (26-DRIFT-GUARDRAILS.md §5 1A, D19).

All checks run offline with zero Sarvam credits. Today's offenders are allow-listed by
file:line in tests/framework/allowlist.yaml so they pass on aa4de24 while any new
offender fails immediately. Allow-lists only shrink.
"""
from __future__ import annotations

from pathlib import Path

from core.state import load_locale, load_runtime, norm_text
from tests.framework.static_checks import (
    DATA_DIR,
    REPO_ROOT,
    count_core_lines,
    count_long_lines,
    load_allowlist,
    scan_config_key_refs,
    scan_directives,
    scan_magic_numbers,
    scan_route_ids,
    scan_stage_literals,
    scan_tamil,
)

CORE_DIR = REPO_ROOT / "core"
PRIMITIVES_DIR = REPO_ROOT / "primitives"


def check_core_budget_ratchet(core_dir: Path = CORE_DIR) -> None:
    al = load_allowlist()
    budget = al["core_budget"]
    per_file = count_core_lines(core_dir)
    total = sum(per_file.values())
    max_lines = int(budget["max_core_lines"])
    assert total <= max_lines, f"core/ line ratchet exceeded: {total} > {max_lines} ({per_file})"

    long_lines = count_long_lines(core_dir, max_len=140)
    max_long = int(budget["max_long_lines_over_140"])
    assert len(long_lines) <= max_long, (
        f"core/ lines >140 chars grew: {len(long_lines)} > {max_long} (do not pack code onto long lines)"
    )


def check_stage_set_frozen(core_dir: Path = CORE_DIR) -> None:
    expected = set(load_allowlist()["core_budget"]["stage_set"])
    actual = scan_stage_literals(core_dir)
    assert actual == expected, f"Stage set drifted: actual={sorted(actual)} != frozen={sorted(expected)}"


def check_no_directives_in_code(core_dir: Path = CORE_DIR) -> None:
    allowed = set((load_allowlist().get("directives") or {}).keys())
    found = scan_directives(core_dir)
    unexpected = {k: v for k, v in found.items() if k not in allowed}
    assert not unexpected, f"New LLM directive literal(s) in core/: {unexpected}"


def check_no_magic_numbers_in_core(core_dir: Path = CORE_DIR) -> None:
    allowed = load_allowlist().get("magic_numbers") or {}
    found = scan_magic_numbers(core_dir)
    unexpected: dict[str, list[int | float]] = {}
    for loc, vals in found.items():
        if loc not in allowed:
            unexpected[loc] = vals
        else:
            extra = [v for v in vals if v not in allowed[loc]]
            if extra:
                unexpected[loc] = extra
    assert not unexpected, f"New magic number literal(s) in core/: {unexpected}"


def check_no_tamil_in_core(core_dir: Path = CORE_DIR) -> None:
    found = scan_tamil(core_dir)
    assert not found, f"Tamil literal(s) found in core/: {found}"


def check_no_route_ids_in_core(core_dir: Path = CORE_DIR, data_dir: Path = DATA_DIR) -> None:
    allowed = load_allowlist().get("route_ids") or {}
    found = scan_route_ids(core_dir, data_dir=data_dir)
    unexpected: dict[str, list[str]] = {}
    for loc, vals in found.items():
        if loc not in allowed:
            unexpected[loc] = vals
        else:
            extra = [v for v in vals if v not in allowed[loc]]
            if extra:
                unexpected[loc] = extra
    assert not unexpected, f"New hardcoded route/portal/intent ID(s) in core/: {unexpected}"


def check_config_keys_exist(core_dir: Path = CORE_DIR, data_dir: Path = DATA_DIR) -> None:
    refs = scan_config_key_refs(core_dir)
    locale = load_locale(data_dir / "locale.yaml")
    runtime = load_runtime(data_dir / "runtime.yaml")
    fixed_keys = set((locale.get("fixed_lines") or {}).keys())
    card_keys = set((locale.get("card_text") or {}).keys())

    missing_fixed = sorted(refs["fixed_lines"] - fixed_keys)
    missing_card = sorted(refs["card_text"] - card_keys)
    missing_rt_sec = sorted(k for k in refs["runtime_sections"] if k not in runtime)
    missing_rt_pair = sorted(
        pair
        for pair in refs["runtime_pairs"]
        if (sec := pair.split(".", 1)[0]) not in runtime
        or not isinstance(runtime[sec], dict)
        or pair.split(".", 1)[1] not in runtime[sec]
    )
    assert not missing_fixed, f"Missing fixed_lines key(s) in data/locale.yaml: {missing_fixed}"
    assert not missing_card, f"Missing card_text key(s) in data/locale.yaml: {missing_card}"
    assert not missing_rt_sec, f"Missing top-level section(s) in data/runtime.yaml: {missing_rt_sec}"
    assert not missing_rt_pair, f"Missing section.key(s) in data/runtime.yaml: {missing_rt_pair}"


def check_locale_lists_disjoint(data_dir: Path = DATA_DIR) -> None:
    locale = load_locale(data_dir / "locale.yaml")
    cw = locale.get("consent_words") or {}
    lists = {
        "consent_yes": {norm_text(x) for x in (cw.get("yes") or cw.get(True) or []) if norm_text(x)},
        "consent_no": {norm_text(x) for x in (cw.get("no") or cw.get(False) or []) if norm_text(x)},
        "soft_no": {norm_text(x) for x in (locale.get("soft_no_words") or []) if norm_text(x)},
        "stop_cues": {norm_text(x) for x in (locale.get("stop_cues") or []) if norm_text(x)},
        "accept": {norm_text(x) for x in (locale.get("readback_accept_phrases") or []) if norm_text(x)},
        "reject": {norm_text(x) for x in (locale.get("readback_reject_words") or []) if norm_text(x)},
        "backchannels": {norm_text(x) for x in (locale.get("backchannels") or []) if norm_text(x)},
    }
    disjoint_pairs = [
        ("consent_yes", "consent_no"),
        ("consent_yes", "stop_cues"),
        ("consent_yes", "soft_no"),
        ("accept", "consent_no"),
        ("accept", "stop_cues"),
        ("accept", "soft_no"),
        ("accept", "reject"),
        ("backchannels", "consent_no"),
        ("backchannels", "stop_cues"),
        ("backchannels", "soft_no"),
    ]
    collisions = {
        f"{a}&{b}": sorted(lists[a] & lists[b])
        for a, b in disjoint_pairs
        if lists[a] & lists[b]
    }
    assert not collisions, f"Locale word-list collisions detected: {collisions}"


def check_primitives_long_lines_ratchet(primitives_dir: Path = PRIMITIVES_DIR) -> None:
    max_long = int(load_allowlist()["core_budget"]["max_primitives_long_lines_over_140"])
    long_lines = count_long_lines(primitives_dir, max_len=140)
    assert len(long_lines) <= max_long, (
        f"primitives/ lines >140 chars grew: {len(long_lines)} > {max_long} ({long_lines})"
    )


def test_core_budget_ratchet() -> None:
    check_core_budget_ratchet()


def test_primitives_long_lines_ratchet() -> None:
    check_primitives_long_lines_ratchet()


def test_primitives_long_lines_ratchet_catches_growth(tmp_path: Path) -> None:
    import shutil, pytest

    tmp_prim = tmp_path / "primitives"
    shutil.copytree(PRIMITIVES_DIR, tmp_prim)
    (tmp_prim / "__init__.py").write_text("# " + ("x" * 150) + "\n", encoding="utf-8")
    with pytest.raises(AssertionError, match="primitives/ lines >140 chars grew"):
        check_primitives_long_lines_ratchet(tmp_prim)


def test_stage_set_frozen() -> None:
    check_stage_set_frozen()


def test_no_directives_in_code() -> None:
    check_no_directives_in_code()


def test_no_magic_numbers_in_core() -> None:
    check_no_magic_numbers_in_core()


def test_no_tamil_in_core() -> None:
    check_no_tamil_in_core()


def test_no_route_ids_in_core() -> None:
    check_no_route_ids_in_core()


def test_config_keys_exist() -> None:
    check_config_keys_exist()


def test_locale_lists_disjoint() -> None:
    check_locale_lists_disjoint()
