"""Parse a saved Milestone 1 harness report and compute verdict with LLM-worded share report-only.

Usage:
    python scripts/harness_verdict.py reports/run-<hash>-<n>.txt

Applies every hard bar from harness/scripted_call.py EXCEPT LLM-Worded Reply Share,
which is printed as report-only (D26 item 2; zero exact repeats covers the F8 bar).
Exits 0 if all hard bars pass, 1 otherwise.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path
from typing import Any


def parse_harness_report(text: str) -> dict[str, Any]:
    out: dict[str, Any] = {}
    if m := re.search(r"Scenarios Passed\s*:\s*(\d+)/(\d+)", text):
        out["scenarios_passed"], out["scenarios_total"] = int(m.group(1)), int(m.group(2))
    if m := re.search(r"Human Audio Turns Used\s*:\s*(\d+)", text):
        out["human_turns"] = int(m.group(1))
    if m := re.search(r"LLM-Worded Reply Share\s*:\s*([0-9.]+)%\s*\((\d+)/(\d+)", text):
        out["llm_share_pct"] = float(m.group(1))
        out["llm_replies"] = int(m.group(2))
        out["total_replies"] = int(m.group(3))
    if m := re.search(r"Exact LLM Repeats\s*:\s*(\d+)", text):
        out["exact_repeats"] = int(m.group(1))
    if m := re.search(r"TTS 400 Errors\s*:\s*(\d+)", text):
        out["tts_400s"] = int(m.group(1))
    if m := re.search(r"Max Silent Run In Reply\s*:\s*([0-9.]+)\s*ms", text):
        out["max_gap_ms"] = float(m.group(1))
    if m := re.search(
        r"Barge-In \(gated <=500\)\s*:\s*after_interruption_confirmed_ms=([0-9.]+|None)\s*ms\s*\(backchannel_interrupted=(True|False)\)",
        text,
    ):
        out["after_interruption_confirmed_ms"] = None if m.group(1) == "None" else float(m.group(1))
        out["backchannel_interrupted"] = m.group(2) == "True"
    if m := re.search(r"Post-Readback Extra Sp\s*:\s*(True|False)", text):
        out["post_readback_extra_speech"] = m.group(1) == "True"
    if m := re.search(r"Post-End Extra Speech\s*:\s*(True|False)", text):
        out["post_end_extra_speech"] = m.group(1) == "True"
    if m := re.search(r"Metrics Summaries\s*:\s*(\d+)/(\d+)\s*\|\s*Null-Field Errors:\s*(\d+)", text):
        out["summaries_found"] = int(m.group(1))
        out["summaries_total"] = int(m.group(2))
        out["null_errors"] = int(m.group(3))
    return out


def evaluate_report(text: str) -> dict[str, Any]:
    parsed = parse_harness_report(text)
    required_keys = [
        "scenarios_passed",
        "scenarios_total",
        "human_turns",
        "llm_share_pct",
        "exact_repeats",
        "tts_400s",
        "max_gap_ms",
        "after_interruption_confirmed_ms",
        "backchannel_interrupted",
        "post_readback_extra_speech",
        "post_end_extra_speech",
        "summaries_found",
        "summaries_total",
        "null_errors",
    ]
    failures: list[str] = []
    missing = [k for k in required_keys if k not in parsed]
    if missing:
        failures.append(f"missing_fields: {missing}")
    else:
        if not (parsed["scenarios_total"] > 0 and parsed["scenarios_passed"] == parsed["scenarios_total"]):
            failures.append(f"scenarios_passed={parsed['scenarios_passed']}/{parsed['scenarios_total']}")
        if parsed["human_turns"] < 2:
            failures.append(f"human_turns={parsed['human_turns']} < 2")
        if parsed["exact_repeats"] != 0:
            failures.append(f"exact_repeats={parsed['exact_repeats']} != 0")
        if parsed["tts_400s"] != 0:
            failures.append(f"tts_400s={parsed['tts_400s']} != 0")
        if not (parsed["max_gap_ms"] < 300.0):
            failures.append(f"max_gap_ms={parsed['max_gap_ms']} >= 300.0")
        barge = parsed["after_interruption_confirmed_ms"]
        if barge is None or barge > 500.0:
            failures.append(f"after_interruption_confirmed_ms={barge} > 500.0")
        if parsed["backchannel_interrupted"] is not False:
            failures.append("backchannel_interrupted=True")
        if parsed["post_readback_extra_speech"] is not False:
            failures.append("post_readback_extra_speech=True")
        if parsed["post_end_extra_speech"] is not False:
            failures.append("post_end_extra_speech=True")
        if parsed["null_errors"] != 0:
            failures.append(f"null_errors={parsed['null_errors']} != 0")
        if parsed["summaries_found"] != parsed["summaries_total"] or parsed["summaries_total"] != parsed["scenarios_total"]:
            failures.append(f"summaries={parsed['summaries_found']}/{parsed['summaries_total']}")
    return {
        "ok": len(failures) == 0,
        "parsed": parsed,
        "failures": failures,
    }


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 1:
        print("Usage: python scripts/harness_verdict.py <report.txt>", file=sys.stderr)
        return 2
    path = Path(args[0])
    if not path.is_file():
        print(f"Report not found: {path}", file=sys.stderr)
        return 2
    res = evaluate_report(path.read_text(encoding="utf-8"))
    p = res["parsed"]
    share = f"{p['llm_share_pct']:.1f}% ({p['llm_replies']}/{p['total_replies']})" if "llm_share_pct" in p else "missing"
    print(f"HARNESS VERDICT ({path.name}): {'PASS' if res['ok'] else 'FAIL'}")
    print(f"  LLM-Worded Reply Share : {share} [report-only]")
    if res["failures"]:
        for f in res["failures"]:
            print(f"  FAIL: {f}")
    return 0 if res["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
