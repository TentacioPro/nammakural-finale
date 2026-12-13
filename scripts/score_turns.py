"""Turn-taking scorer for a call-review folder (D26 item 2, D18).

Usage:
    python scripts/score_turns.py <review_folder>

Reads <review_folder>/metrics-batch.jsonl and optional recordings/<session>/{caller,agent}.wav.
Writes <review_folder>/scores.json and prints a numeric summary table.
Never prints or writes any caller or agent transcript text.
"""
from __future__ import annotations

import json
import statistics
import sys
import wave
from pathlib import Path
from typing import Any

import numpy as np

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from core.state import load_runtime


def _fl(x: Any) -> float | None:
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def _segments(path: Path, cfg: dict[str, Any]) -> tuple[list[list[float]], float]:
    frame = float(cfg.get("frame_s", 0.02))
    floor_pct = float(cfg.get("floor_percentile", 20))
    floor_off = float(cfg.get("floor_offset_db", 15.0))
    min_thr = float(cfg.get("min_threshold_db", -50.0))
    min_on = float(cfg.get("min_segment_s", 0.15))
    merge = float(cfg.get("merge_gap_s", 0.35))

    with wave.open(str(path), "rb") as w:
        sr = w.getframerate()
        raw = w.readframes(w.getnframes())
    a = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
    n = int(frame * sr)
    if n <= 0:
        return [], 0.0
    k = len(a) // n
    if k == 0:
        return [], len(a) / float(sr) if sr else 0.0
    rms = np.sqrt((a[: k * n].reshape(k, n) ** 2).mean(1) + 1e-12)
    db = 20.0 * np.log10(rms)
    floor = float(np.percentile(db, floor_pct))
    thr = max(floor + floor_off, min_thr)
    on = db > thr

    segs: list[list[float]] = []
    start: float | None = None
    for idx, val in enumerate(on):
        t = idx * frame
        if val and start is None:
            start = t
        elif not val and start is not None:
            segs.append([start, t])
            start = None
    if start is not None:
        segs.append([start, k * frame])

    merged: list[list[float]] = []
    for s0, s1 in segs:
        if merged and s0 - merged[-1][1] < merge:
            merged[-1][1] = s1
        else:
            merged.append([s0, s1])
    return [m for m in merged if m[1] - m[0] >= min_on], len(a) / float(sr)


def _wait_stats(gaps: list[float]) -> dict[str, Any]:
    if not gaps:
        return {"wait_n": 0, "wait_p50_s": None, "wait_p95_s": None, "wait_worst_s": None}
    return {
        "wait_n": len(gaps),
        "wait_p50_s": round(float(statistics.median(gaps)), 2),
        "wait_p95_s": round(float(np.percentile(gaps, 95)), 2),
        "wait_worst_s": round(float(max(gaps)), 2),
    }


def score_folder(folder: Path, *, runtime: dict[str, Any] | None = None) -> dict[str, Any]:
    cfg = ((runtime if runtime is not None else load_runtime()).get("scorer")) or {}
    barge_win = float(cfg.get("barge_in_window_s", 4.0))
    missed_win = float(cfg.get("missed_reply_window_s", 6.0))
    min_caller_seg = float(cfg.get("min_caller_segment_s", 0.6))
    max_gap = float(cfg.get("max_gap_s", 15.0))
    match_before = float(cfg.get("audio_user_match_before_s", 0.5))
    match_after = float(cfg.get("audio_user_match_after_s", 5.0))
    close_win = float(cfg.get("close_window_s", 1.0))
    rec_offset = float(cfg.get("recorder_offset_s", 0.1))

    metrics_path = folder / "metrics-batch.jsonl"
    rows = [json.loads(line) for line in metrics_path.read_text(encoding="utf-8").splitlines() if line.strip()]
    by_session: dict[str, list[dict[str, Any]]] = {}
    for r in rows:
        sid = r.get("session_id")
        if sid:
            by_session.setdefault(str(sid), []).append(r)

    order = sorted(
        by_session,
        key=lambda s: min((_fl(r.get("ts") or r.get("start_ts")) or 9e18) for r in by_session[s]),
    )

    calls: list[dict[str, Any]] = []
    pooled_gaps: list[float] = []

    for sid in order:
        sess_rows = by_session[sid]
        summ = next((r for r in sess_rows if r.get("type") == "call_summary"), {})
        ams = sorted(
            [r for r in sess_rows if r.get("type") == "assistant_message"],
            key=lambda r: _fl(r.get("started_speaking_at")) or _fl(r.get("ts")) or 0.0,
        )
        ums = sorted(
            [r for r in sess_rows if r.get("type") == "user_message"],
            key=lambda r: _fl(r.get("ts")) or 0.0,
        )
        close = next((r for r in sess_rows if r.get("type") == "event" and r.get("name") == "close"), None)
        close_ts = _fl(close.get("ts")) if close else _fl(summ.get("end_ts"))

        intr = [a for a in ams if a.get("interrupted") is True or str(a.get("interrupted")) == "True"]
        cut_close, barge = 0, 0
        for a in intr:
            st_ = _fl(a.get("started_speaking_at")) or _fl(a.get("ts")) or 0.0
            stop_ = _fl(a.get("stopped_speaking_at")) or _fl(a.get("ts")) or st_
            nxt = [u for u in ums if (_fl(u.get("ts")) or 0.0) > st_]
            if close_ts is not None and abs(st_ - close_ts) < close_win and a.get("stage") in ("sealed", "closed"):
                cut_close += 1
            elif nxt and ((_fl(nxt[0].get("ts")) or 0.0) - stop_) < barge_win:
                barge += 1

        missed_log = 0
        for j, u in enumerate(ums):
            t = _fl(u.get("ts"))
            if t is None:
                continue
            tn = _fl(ums[j + 1].get("ts")) if j + 1 < len(ums) else 9e18
            if tn is None:
                tn = 9e18
            if close_ts is not None and t >= close_ts - 0.05:
                continue
            if not any(
                t - 0.2 <= (_fl(a.get("started_speaking_at")) or _fl(a.get("ts")) or -1.0) <= min(t + missed_win, tn)
                for a in ams
            ):
                missed_log += 1

        caller_wav = folder / "recordings" / sid / "caller.wav"
        if caller_wav.is_file():
            cs, cdur = _segments(caller_wav, cfg)
            cons = next(
                (
                    r
                    for r in sess_rows
                    if r.get("type") == "event"
                    and r.get("name") == "consent_decision"
                    and r.get("result") in ("yes", "screen")
                ),
                None,
            )
            cons_ts = _fl(cons.get("ts")) if cons else None
            if cons_ts is not None:
                t0 = cons_ts - rec_offset
            elif close_ts is not None:
                t0 = close_ts - cdur
            else:
                t0 = (_fl(summ.get("start_ts")) or 0.0)

            play = [
                (sp - t0, stp - t0)
                for a in ams
                if (sp := _fl(a.get("started_speaking_at"))) is not None
                and (stp := _fl(a.get("stopped_speaking_at"))) is not None
                and (stp - t0) > 0.0
            ]
            talk_over: int | None = 0
            for p0, _p1 in play:
                if any(s0 < p0 + 0.3 and s1 > p0 + 0.05 for s0, s1 in cs):
                    talk_over += 1

            utimes = [ut - t0 for u in ums if (ut := _fl(u.get("ts"))) is not None]
            missed_audio: int | None = 0
            for s0, s1 in cs:
                if s1 - s0 < min_caller_seg:
                    continue
                if any(p0 - 0.2 < s0 < p1 for p0, p1 in play):
                    continue
                if not any(s0 - match_before <= ut <= s1 + match_after for ut in utimes):
                    missed_audio += 1

            gaps: list[float] = []
            for s0, s1 in cs:
                if not any(s0 - match_before <= ut <= s1 + match_after for ut in utimes):
                    continue
                nxt_p = [p0 for p0, _ in play if p0 > s1 - 0.1]
                if nxt_p and (nxt_p[0] - s1) < max_gap:
                    gap = nxt_p[0] - s1
                    gaps.append(gap)
                    pooled_gaps.append(gap)
            wstats = _wait_stats(gaps)
        else:
            talk_over = None
            missed_audio = None
            wstats = {"wait_n": None, "wait_p50_s": None, "wait_p95_s": None, "wait_worst_s": None}

        calls.append(
            {
                "session": sid,
                "agent_replies": len(ams),
                "interrupted_total": len(intr),
                "caller_barge_ins": barge,
                "cut_at_close": cut_close,
                "agent_talked_over_caller": talk_over,
                "missed_responses_log": missed_log,
                "missed_responses_audio": missed_audio,
                **wstats,
            }
        )

    result = {
        "folder": folder.name,
        "calls": calls,
        "batch": _wait_stats(pooled_gaps),
    }
    (folder / "scores.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    return result


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 1:
        print("Usage: python scripts/score_turns.py <review_folder>", file=sys.stderr)
        return 2
    folder = Path(args[0])
    if not (folder / "metrics-batch.jsonl").is_file():
        print(f"metrics-batch.jsonl not found in {folder}", file=sys.stderr)
        return 2
    res = score_folder(folder)
    print(f"SCORES ({res['folder']}):")
    print("session | replies | intr | barge | cut | talk_over | miss_log | miss_aud | wait_n | p50 | p95 | worst")
    for c in res["calls"]:
        def _fmt(v: Any) -> str:
            return "-" if v is None else (f"{v:.2f}" if isinstance(v, float) else str(v))
        print(
            f"{c['session']} | {c['agent_replies']} | {c['interrupted_total']} | {c['caller_barge_ins']} | "
            f"{c['cut_at_close']} | {_fmt(c['agent_talked_over_caller'])} | {c['missed_responses_log']} | "
            f"{_fmt(c['missed_responses_audio'])} | {_fmt(c['wait_n'])} | {_fmt(c['wait_p50_s'])} | "
            f"{_fmt(c['wait_p95_s'])} | {_fmt(c['wait_worst_s'])}"
        )
    b = res["batch"]
    print(f"batch: wait_n={b['wait_n']} p50={b['wait_p50_s']} p95={b['wait_p95_s']} worst={b['wait_worst_s']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
