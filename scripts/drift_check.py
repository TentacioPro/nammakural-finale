"""Gate drift-check CLI for NammaKural v2 (26-DRIFT-GUARDRAILS.md §7, D19).

Run at every gate:
    python scripts/drift_check.py [--core-dir core] [--since <ref>] [--status <STATUS.md>] [--json]

Exits 0 when all hard guardrails pass (budget ratchet, long-line cap, frozen stage set,
shape growth, directives, magic numbers, Tamil in core/, route IDs, config keys, locale disjointness).
Exits 1 on any hard guardrail violation.
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from core.state import load_locale, load_runtime, norm_text
from tests.framework.static_checks import (
    ALLOWLIST_PATH,
    DATA_DIR,
    count_core_lines,
    count_long_lines,
    load_allowlist,
    scan_config_key_refs,
    scan_directives,
    scan_magic_numbers,
    scan_route_ids,
    scan_shape_metrics,
    scan_stage_literals,
    scan_tamil,
)


def _git(*args: str, cwd: Path = REPO_ROOT) -> str:
    try:
        res = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, check=False)
        return res.stdout.strip() if res.returncode == 0 else ""
    except OSError:
        return ""


def _diff_allowlist_map(found: dict[str, list[Any]], allowed: dict[str, list[Any]]) -> tuple[dict[str, list[Any]], list[str]]:
    unexpected: dict[str, list[Any]] = {}
    for loc, vals in found.items():
        if loc not in allowed:
            unexpected[loc] = vals
        else:
            extra = [v for v in vals if v not in allowed[loc]]
            if extra:
                unexpected[loc] = extra
    stale = sorted(loc for loc in allowed if loc not in found)
    return unexpected, stale


def run_drift_check(
    *,
    core_dir: Path = REPO_ROOT / "core",
    primitives_dir: Path = REPO_ROOT / "primitives",
    data_dir: Path = DATA_DIR,
    allowlist_path: Path = ALLOWLIST_PATH,
    since: str | None = None,
    status_path: Path | None = None,
) -> dict[str, Any]:
    al = load_allowlist(allowlist_path)
    budget = al["core_budget"]
    failures: list[str] = []
    warnings: list[str] = []

    # 1. Budget ratchet & line-packing guard
    per_file = count_core_lines(core_dir)
    total_lines = sum(per_file.values())
    max_lines = int(budget["max_core_lines"])
    if total_lines > max_lines:
        failures.append(f"budget: core/ has {total_lines} lines > ratchet {max_lines}")

    long_lines = count_long_lines(core_dir, max_len=140)
    max_long = int(budget["max_long_lines_over_140"])
    if len(long_lines) > max_long:
        failures.append(f"packing: core/ has {len(long_lines)} lines >140 chars > cap {max_long}")

    prim_long = count_long_lines(primitives_dir, max_len=140) if primitives_dir.is_dir() else []
    max_prim_long = int(budget.get("max_primitives_long_lines_over_140", len(prim_long)))
    if len(prim_long) > max_prim_long:
        failures.append(f"packing: primitives/ has {len(prim_long)} lines >140 chars > cap {max_prim_long}")

    # 2. Frozen stage set
    expected_stages = set(budget["stage_set"])
    actual_stages = scan_stage_literals(core_dir)
    if actual_stages != expected_stages:
        failures.append(f"stage_set: {sorted(actual_stages)} != {sorted(expected_stages)}")

    # 3. Shape growth
    shape = scan_shape_metrics(core_dir)
    shape_base = al.get("shape_baseline") or {}
    for k, base_val in shape_base.items():
        if shape.get(k, 0) > int(base_val):
            failures.append(f"shape_growth: {k}={shape[k]} > baseline {base_val}")

    # 4. Directives, magic numbers, Tamil, route IDs
    dir_found = scan_directives(core_dir)
    dir_allowed = al.get("directives") or {}
    dir_unexpected = {k: v for k, v in dir_found.items() if k not in dir_allowed}
    dir_stale = sorted(k for k in dir_allowed if k not in dir_found)
    if dir_unexpected:
        failures.append(f"directives: unexpected offenders {dir_unexpected}")

    magic_found = scan_magic_numbers(core_dir)
    magic_unexpected, magic_stale = _diff_allowlist_map(magic_found, al.get("magic_numbers") or {})
    if magic_unexpected:
        failures.append(f"magic_numbers: unexpected offenders {magic_unexpected}")

    tamil_found = scan_tamil(core_dir)
    if tamil_found:
        failures.append(f"tamil_in_core: {tamil_found}")

    route_found = scan_route_ids(core_dir, data_dir=data_dir)
    route_unexpected, route_stale = _diff_allowlist_map(route_found, al.get("route_ids") or {})
    if route_unexpected:
        failures.append(f"route_ids: unexpected offenders {route_unexpected}")

    # 5. Config keys exist
    refs = scan_config_key_refs(core_dir)
    locale = load_locale(data_dir / "locale.yaml")
    runtime = load_runtime(data_dir / "runtime.yaml")
    if miss := sorted(refs["fixed_lines"] - set((locale.get("fixed_lines") or {}).keys())):
        failures.append(f"config_keys: missing fixed_lines {miss}")
    if miss := sorted(refs["card_text"] - set((locale.get("card_text") or {}).keys())):
        failures.append(f"config_keys: missing card_text {miss}")
    if miss := sorted(k for k in refs["runtime_sections"] if k not in runtime):
        failures.append(f"config_keys: missing runtime sections {miss}")
    if miss := sorted(
        p for p in refs["runtime_pairs"]
        if p.split(".", 1)[0] not in runtime
        or not isinstance(runtime[p.split(".", 1)[0]], dict)
        or p.split(".", 1)[1] not in runtime[p.split(".", 1)[0]]
    ):
        failures.append(f"config_keys: missing runtime keys {miss}")

    # 6. Locale lists disjoint
    cw = locale.get("consent_words") or {}
    wsets = {
        "consent_yes": {norm_text(x) for x in (cw.get("yes") or cw.get(True) or []) if norm_text(x)},
        "consent_no": {norm_text(x) for x in (cw.get("no") or cw.get(False) or []) if norm_text(x)},
        "soft_no": {norm_text(x) for x in (locale.get("soft_no_words") or []) if norm_text(x)},
        "stop_cues": {norm_text(x) for x in (locale.get("stop_cues") or []) if norm_text(x)},
        "accept": {norm_text(x) for x in (locale.get("readback_accept_phrases") or []) if norm_text(x)},
        "backchannels": {norm_text(x) for x in (locale.get("backchannels") or []) if norm_text(x)},
    }
    for a, b in [
        ("consent_yes", "consent_no"), ("consent_yes", "stop_cues"), ("consent_yes", "soft_no"),
        ("accept", "consent_no"), ("accept", "stop_cues"), ("accept", "soft_no"),
        ("backchannels", "consent_no"), ("backchannels", "stop_cues"), ("backchannels", "soft_no"),
    ]:
        if inter := sorted(wsets[a] & wsets[b]):
            failures.append(f"locale_disjoint: {a}&{b}={inter}")

    # 7. Advisory drift triggers (evidence, stale allow-lists, name drift, board sync)
    stale_total = len(dir_stale) + len(magic_stale) + len(route_stale)
    if stale_total:
        warnings.append(
            f"shrink_allowlist: {stale_total} stale entry(s) can be removed "
            f"(directives={len(dir_stale)}, magic={len(magic_stale)}, route_ids={len(route_stale)})"
        )

    head = _git("rev-parse", "--short", "HEAD")
    reports_dir = REPO_ROOT / "reports"
    report_hashes = []
    if reports_dir.is_dir():
        for rp in sorted(reports_dir.glob("run-*.txt")):
            if m := re.match(r"run-([0-9a-f]{7,})-(\d+)", rp.name):
                report_hashes.append((int(m.group(2)), rp.name, m.group(1)))
    report_hashes.sort(key=lambda t: t[0])
    latest_report = (report_hashes[-1][1], report_hashes[-1][2]) if report_hashes else None
    if latest_report and head:
        ahead = _git("rev-list", "--count", f"{latest_report[1]}..HEAD")
        if ahead.isdigit() and int(ahead) > 0:
            warnings.append(f"evidence_gap: {ahead} commit(s) since latest harness report {latest_report[0]}")

    pass_named_tests = sorted(p.name for p in (REPO_ROOT / "tests").glob("test_pass*.py"))
    if pass_named_tests:
        warnings.append(f"name_drift: pass-named test file(s) present (Phase 2 split): {pass_named_tests}")

    if since:
        raw_log = _git("log", "--name-only", "--pretty=format:__COMMIT__%h", f"{since}..HEAD")
        file_touches: dict[str, int] = {}
        for line in raw_log.splitlines():
            if line and not line.startswith("__COMMIT__") and line.startswith("core/"):
                file_touches[line] = file_touches.get(line, 0) + 1
        hot = {k: v for k, v in file_touches.items() if v >= 3}
        if hot:
            warnings.append(f"same_spot_patching: core/ files touched >=3x since {since}: {hot}")

    if status_path and status_path.is_file() and head:
        txt = status_path.read_text(encoding="utf-8")
        if head not in txt:
            warnings.append(f"board_vs_repo: HEAD {head} not mentioned in {status_path.name}")

    return {
        "ok": len(failures) == 0,
        "head": head,
        "core_lines": {"total": total_lines, "ratchet": max_lines, "per_file": per_file},
        "long_lines_over_140": {"count": len(long_lines), "cap": max_long},
        "primitives_long_lines_over_140": {"count": len(prim_long), "cap": max_prim_long},
        "shape": shape,
        "allowlist_counts": {
            "directives": len(dir_found),
            "magic_numbers": len(magic_found),
            "route_ids": len(route_found),
            "tamil": len(tamil_found),
        },
        "failures": failures,
        "warnings": warnings,
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="NammaKural v2 drift guardrails check")
    ap.add_argument("--core-dir", type=Path, default=REPO_ROOT / "core")
    ap.add_argument("--data-dir", type=Path, default=DATA_DIR)
    ap.add_argument("--allowlist", type=Path, default=ALLOWLIST_PATH)
    ap.add_argument("--since", type=str, default=None)
    ap.add_argument("--status", type=Path, default=None)
    ap.add_argument("--json", action="store_true", dest="as_json")
    args = ap.parse_args(argv)

    res = run_drift_check(
        core_dir=args.core_dir,
        data_dir=args.data_dir,
        allowlist_path=args.allowlist,
        since=args.since,
        status_path=args.status,
    )
    if args.as_json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
    else:
        cl = res["core_lines"]
        ll = res["long_lines_over_140"]
        pll = res["primitives_long_lines_over_140"]
        print(f"DRIFT CHECK @ {res['head'] or 'unknown'}: {'PASS' if res['ok'] else 'FAIL'}")
        print(f"  core/ lines     : {cl['total']} / {cl['ratchet']} {cl['per_file']}")
        print(f"  lines >140 chars: core {ll['count']} / {ll['cap']} | primitives {pll['count']} / {pll['cap']}")
        print(f"  shape           : {res['shape']}")
        print(f"  allowlist hits  : {res['allowlist_counts']}")
        for f in res["failures"]:
            print(f"  FAIL: {f}")
        for w in res["warnings"]:
            print(f"  WARN: {w}")
    return 0 if res["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
