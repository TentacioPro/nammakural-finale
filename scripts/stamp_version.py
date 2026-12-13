"""Stamp git build metadata into data/build_version.json so /healthz exposes the served build (F-3)."""
from __future__ import annotations

import json
import subprocess
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_OUT = ROOT / "data" / "build_version.json"


def _git(*args: str) -> str:
    try:
        out = subprocess.check_output(["git", "-C", str(ROOT), *args], stderr=subprocess.DEVNULL, text=True)
        return out.strip()
    except Exception:
        return ""


def stamp_version(out_path: Path = DEFAULT_OUT) -> dict[str, Any]:
    sha = _git("rev-parse", "--short", "HEAD") or "unknown"
    commit_time = _git("show", "-s", "--format=%cI", "HEAD") or ""
    dirty = bool(_git("status", "--porcelain"))
    payload = {
        "sha": sha,
        "commit_time": commit_time,
        "dirty": dirty,
        "stamped_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    return payload


if __name__ == "__main__":
    info = stamp_version()
    print(json.dumps(info))
