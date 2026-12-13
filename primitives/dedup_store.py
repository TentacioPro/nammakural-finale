"""24-hour dedup store (1 complaint per ward + department every 24h; bypassed for hazards or test runs).

Lives next to unmutated `primitives/draft_store.py` on its own table.
"""

from __future__ import annotations

import sqlite3
import threading
from dataclasses import dataclass

from primitives.draft_store import Clock, WallClock

_SCHEMA = """
CREATE TABLE IF NOT EXISTS nk_dedup_window (
    ward_key TEXT NOT NULL,
    department_key TEXT NOT NULL,
    draft_id TEXT NOT NULL,
    created_at REAL NOT NULL,
    PRIMARY KEY (ward_key, department_key, draft_id)
);
CREATE INDEX IF NOT EXISTS idx_nk_dedup_lookup
    ON nk_dedup_window (ward_key, department_key, created_at DESC);
"""


@dataclass(frozen=True)
class DedupCheck:
    duplicate: bool
    existing_draft_id: str | None = None
    bypassed_reason: str | None = None


class DedupStore:
    def __init__(
        self,
        path: str = ":memory:",
        *,
        clock: Clock | None = None,
        window_s: float = 86400.0,
    ) -> None:
        self.clock: Clock = clock or WallClock()
        self.window_s = window_s
        self._lock = threading.Lock()
        self._db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self._db.row_factory = sqlite3.Row
        self._db.executescript(_SCHEMA)

    @staticmethod
    def _norm(value: str | None) -> str:
        return " ".join((value or "").strip().lower().split())

    def check(
        self,
        ward: str | None,
        department: str | None,
        *,
        is_hazard: bool = False,
        is_test: bool = False,
    ) -> DedupCheck:
        if is_test:
            return DedupCheck(duplicate=False, bypassed_reason="test_run")
        if is_hazard:
            return DedupCheck(duplicate=False, bypassed_reason="safety_hazard")
        w, d = self._norm(ward), self._norm(department)
        if not w or not d:
            return DedupCheck(duplicate=False, bypassed_reason="unresolved_scope")
        cutoff = self.clock.now() - self.window_s
        row = self._db.execute(
            "SELECT draft_id FROM nk_dedup_window WHERE ward_key = ? AND department_key = ? "
            "AND created_at >= ? ORDER BY created_at DESC LIMIT 1",
            (w, d, cutoff),
        ).fetchone()
        if row:
            return DedupCheck(duplicate=True, existing_draft_id=str(row["draft_id"]))
        return DedupCheck(duplicate=False)

    def record(
        self,
        ward: str | None,
        department: str | None,
        draft_id: str,
        *,
        is_hazard: bool = False,
        is_test: bool = False,
    ) -> bool:
        if is_test or is_hazard:
            return False
        w, d = self._norm(ward), self._norm(department)
        if not w or not d:
            return False
        with self._lock:
            self._db.execute(
                "INSERT OR REPLACE INTO nk_dedup_window (ward_key, department_key, draft_id, created_at) "
                "VALUES (?, ?, ?, ?)",
                (w, d, draft_id, self.clock.now()),
            )
        return True
