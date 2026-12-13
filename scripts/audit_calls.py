"""Call invariant auditor & quality gate scoreboard over metrics.jsonl (item 14C)."""
from __future__ import annotations

import argparse
import datetime as dt
import json
import statistics
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.metrics import validate_metrics_rows
from core.state import DATA_DIR, is_trailing_hesitation, load_locale, load_runtime


def _parse_since(raw: str | None) -> float | None:
    if not raw:
        return None
    try:
        return float(raw)
    except ValueError:
        ts = raw.replace("Z", "+00:00")
        parsed = dt.datetime.fromisoformat(ts)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=dt.timezone.utc)
        return parsed.timestamp()


def _row_ts(row: dict[str, Any]) -> float:
    return float(row.get("ts") or row.get("start_ts") or row.get("end_ts") or 0.0)


def audit_sessions(
    rows: list[dict[str, Any]],
    *,
    since: float | None = None,
    sessions: set[str] | None = None,
    session_prefix: str | None = None,
    gates: dict[str, Any] | None = None,
) -> dict[str, Any]:
    gates = gates or yaml.safe_load((DATA_DIR / "gates.yaml").read_text(encoding="utf-8"))
    locale, runtime = load_locale(), load_runtime()
    hes_max = int((runtime.get("hesitation") or {}).get("max_words", 4))
    hes_wait = float((runtime.get("hesitation") or {}).get("wait_s", 1.5))
    vad_sil_s = float((runtime.get("stt") or {}).get("vad_min_silence_ms", 800)) / 1000.0
    req_conf = int(gates.get("required_confirmations", 2))
    max_gap_gate = float(gates.get("max_intra_reply_gap_ms", 300.0))

    skipped_legacy = 0
    by_sid: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        if int(row.get("schema_version") or 1) < 2:
            skipped_legacy += 1
            continue
        sid = str(row.get("session_id") or "")
        if not sid:
            continue
        if sessions and sid not in sessions:
            continue
        if session_prefix and not sid.startswith(session_prefix):
            continue
        if since is not None and _row_ts(row) < since:
            continue
        by_sid[sid].append(row)

    invariants: dict[str, list[str]] = defaultdict(list)
    e2e_samples: list[float] = []
    caller_lat_samples: list[float] = []
    costs: list[float] = []
    consented_calls = 0
    sealed_calls = 0
    p0_triggers = 0
    p0_guided_first = 0
    max_gap_seen = 0.0

    for sid, srows in sorted(by_sid.items()):
        # 1. validate_metrics_rows
        for err in validate_metrics_rows(srows):
            invariants[sid].append(f"null_check: {err}")

        # 2. Every call has a close event and a call_summary (F9)
        summaries = [r for r in srows if r.get("type") == "call_summary"]
        closes = [r for r in srows if r.get("type") == "event" and r.get("name") == "close"]
        if len(summaries) != 1:
            invariants[sid].append(f"call_summary_count={len(summaries)} (expected 1)")
        if len(closes) < 1:
            invariants[sid].append("missing close event (F9)")

        # 3. No caller text, draft or recording before consent event (I4)
        consent_idx = next(
            (i for i, r in enumerate(srows) if r.get("type") == "event" and r.get("name") == "consent_decision" and r.get("result") in ("yes", "screen")),
            None,
        )
        pre_limit = len(srows) if consent_idx is None else consent_idx
        for i, r in enumerate(srows[:pre_limit]):
            if r.get("type") in ("user_message", "assistant_message", "event") and "text" in r and r.get("reply_kind") != "fixed_greeting":
                invariants[sid].append(f"pre_consent_text at row {i} ({r.get('type')})")
        if summaries:
            sm = summaries[0]
            if consent_idx is None:
                if sm.get("draft_id") is not None:
                    invariants[sid].append("draft_id present without consent")
                if sm.get("recording_path") is not None or float(sm.get("recording_s") or 0.0) > 0.0:
                    invariants[sid].append("recording written without consent")
            else:
                consented_calls += 1
                if sm.get("outcome") == "sealed":
                    sealed_calls += 1
            gap = float(sm.get("max_intra_reply_gap_ms") or 0.0)
            max_gap_seen = max(max_gap_seen, gap)
            if gap >= max_gap_gate:
                invariants[sid].append(f"max_intra_reply_gap_ms={gap} >= {max_gap_gate} (F1)")
            if sm.get("cost_inr") is not None:
                costs.append(float(sm["cost_inr"]))

            # 4. Seal only after required distinct caller confirmation turns on same rev (Deck rule 01; gates.yaml)
            if sm.get("outcome") == "sealed":
                frev = sm.get("final_rev")
                close_idx = next((i for i, r in enumerate(srows) if r.get("type") == "event" and r.get("name") == "close"), len(srows))
                distinct_conf: list[dict[str, Any]] = []
                for r in srows[:close_idx]:
                    if r.get("type") == "user_message" and r.get("stage") == "confirming" and r.get("rev") == frev:
                        if distinct_conf and (float(r.get("ts") or 0.0) - float(distinct_conf[-1].get("ts") or 0.0)) < 0.25 and (r.get("text") or "") == (distinct_conf[-1].get("text") or ""):
                            continue
                        distinct_conf.append(r)
                if frev is None or len(distinct_conf) < req_conf:
                    invariants[sid].append(f"sealed after {len(distinct_conf)} distinct confirming user_message turns on rev={frev} (required >= {req_conf}, Deck rule 01)")

        # 5. No two identical consecutive agent replies (F5) + caller-perceived stop-to-speak latency
        prev_reply: str | None = None
        last_user_is_voice = False
        for r in srows:
            if r.get("type") == "user_message":
                last_user_is_voice = bool(r.get("language")) or float(r.get("transcription_delay") or 0.0) > 0.0
            elif r.get("type") == "assistant_message":
                txt = (r.get("text") or "").strip()
                if txt and prev_reply is not None and txt == prev_reply:
                    invariants[sid].append(f"consecutive identical agent reply: {txt[:40]!r} (F5)")
                if txt:
                    prev_reply = txt
                if not r.get("interrupted") and r.get("has_prior_user_turn") and r.get("e2e_latency") is not None:
                    e2e = float(r["e2e_latency"])
                    e2e_samples.append(e2e)
                    caller_lat_samples.append(e2e + (vad_sil_s if last_user_is_voice else 0.0))

        # 6. No immediate reply (< hes_wait) to a short hesitation fragment (F4)
        for i in range(len(srows) - 1):
            cur, nxt = srows[i], srows[i + 1]
            if cur.get("type") == "user_message" and nxt.get("type") == "assistant_message":
                utxt = cur.get("text") or ""
                if utxt and is_trailing_hesitation(utxt, locale, max_words=hes_max):
                    dt_s = float(nxt.get("ts") or 0.0) - float(cur.get("ts") or 0.0)
                    if dt_s < hes_wait * 0.75:
                        invariants[sid].append(f"replied to short hesitation fragment {utxt!r} in {dt_s:.2f}s (F4)")

        # 7. P0 guidance before any other reply (Deck rule 02)
        for i, r in enumerate(srows):
            if r.get("type") == "event" and r.get("name") == "p0_trigger":
                p0_triggers += 1
                next_asst = next((x for x in srows[i + 1 :] if x.get("type") == "assistant_message"), None)
                if next_asst is None or next_asst.get("reply_kind") != "fixed":
                    invariants[sid].append("p0_trigger not immediately followed by fixed guidance reply (Deck rule 02)")
                else:
                    p0_guided_first += 1

    med_raw_e2e = round(statistics.median(e2e_samples), 3) if e2e_samples else None
    med_lat = round(statistics.median(caller_lat_samples), 3) if caller_lat_samples else None
    sealed_rate = round(sealed_calls / consented_calls, 4) if consented_calls else None
    avg_cost = round(statistics.mean(costs), 4) if costs else None
    p0_rate = round(p0_guided_first / p0_triggers, 4) if p0_triggers else None

    scoreboard = {
        "sessions_audited": len(by_sid),
        "skipped_legacy_rows": skipped_legacy,
        "invariant_failures": dict(invariants),
        "all_invariants_passed": len(invariants) == 0,
        "metrics": {
            "median_caller_stop_to_speak_s": med_lat,
            "median_livekit_e2e_s": med_raw_e2e,
            "vad_silence_offset_s": vad_sil_s,
            "sealed_rate": sealed_rate,
            "consented_calls": consented_calls,
            "sealed_calls": sealed_calls,
            "p0_triggers": p0_triggers,
            "p0_guided_first_rate": p0_rate,
            "mean_cost_inr": avg_cost,
            "max_intra_reply_gap_ms": round(max_gap_seen, 2),
        },
        "gates": {
            "median_stop_to_speak_s": {"target": f"<= {gates['median_stop_to_speak_s_max']}s", "actual": med_lat, "pass": (med_lat <= gates["median_stop_to_speak_s_max"]) if med_lat is not None else None},
            "sealed_rate": {"target": f">= {gates['sealed_rate_min']:.0%}", "actual": sealed_rate, "pass": (sealed_rate >= gates["sealed_rate_min"]) if sealed_rate is not None else None},
            "p0_caught": {"target": f">= {gates['p0_recall_min']:.0%}", "actual": p0_rate, "pass": (p0_rate >= gates["p0_recall_min"]) if p0_rate is not None else None},
            "cost_inr_per_call": {"target": f"<= INR {gates['cost_inr_per_call_max']:.2f}", "actual": avg_cost, "pass": (avg_cost <= gates["cost_inr_per_call_max"]) if avg_cost is not None else None},
            "max_intra_reply_gap_ms": {"target": f"< {max_gap_gate}ms", "actual": round(max_gap_seen, 2), "pass": max_gap_seen < max_gap_gate},
        },
    }
    return scoreboard


def main() -> int:
    ap = argparse.ArgumentParser(description="Audit NammaKural v2 metrics.jsonl rows and print gate scoreboard.")
    ap.add_argument("--metrics", type=Path, default=ROOT / "logs" / "metrics.jsonl")
    ap.add_argument("--since", type=str, default=None, help="ISO-8601 timestamp or Unix epoch seconds")
    ap.add_argument("--sessions", type=str, default=None, help="Comma-separated session IDs")
    ap.add_argument("--session-prefix", type=str, default=None, help="Session ID prefix filter")
    ap.add_argument("--gates", type=Path, default=DATA_DIR / "gates.yaml")
    ap.add_argument("--json-out", type=Path, default=None)
    args = ap.parse_args()

    if not args.metrics.is_file():
        print(f"ERROR: metrics file not found: {args.metrics}", file=sys.stderr)
        return 2
    rows = [json.loads(l) for l in args.metrics.read_text(encoding="utf-8").splitlines() if l.strip()]
    gates = yaml.safe_load(args.gates.read_text(encoding="utf-8"))
    sids = {s.strip() for s in args.sessions.split(",") if s.strip()} if args.sessions else None
    report = audit_sessions(rows, since=_parse_since(args.since), sessions=sids, session_prefix=args.session_prefix, gates=gates)

    print(f"=== NammaKural v2 Call Audit ({args.metrics}) ===")
    print(f"Sessions audited : {report['sessions_audited']} (skipped {report['skipped_legacy_rows']} pre-v2 rows)")
    if report["invariant_failures"]:
        print("Invariant failures:")
        for sid, errs in report["invariant_failures"].items():
            for e in errs:
                print(f"  [FAIL] {sid}: {e}")
    else:
        print("Invariants       : ALL PASSED")
    print("\n--- Gate Scoreboard (deck slide 13) ---")
    for name, info in report["gates"].items():
        status = "N/A" if info["pass"] is None else ("PASS" if info["pass"] else "FAIL")
        print(f"  {name:24s} | actual={str(info['actual']):10s} | target={info['target']:14s} | {status}")

    if args.json_out:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        args.json_out.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return 0 if report["all_invariants_passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
