"""Draft store and call lifecycle (D025): one draft per call, revisions, and an idempotent finalize.

An unexpected disconnect starts a grace window (10 s). A reconnect inside it resumes the same draft
and cancels finalization; an explicit End call finalizes at once. Repeated disconnect events never
extend the window or create a second draft, and finalizing twice is a no-op. The lifecycle lives in
the store, so a new worker that picks the call up sees the same state.

`DraftStore` is the interface; `SQLiteDraftStore` backs it until Layer 4 brings Postgres.
"""

from __future__ import annotations

import json
import sqlite3
import threading
import time
import uuid
from dataclasses import dataclass
from typing import Any, Literal, Protocol

LifecycleState = Literal["none", "active", "grace", "finalized"]
Outcome = Literal["ready_for_review", "incomplete"]


class Clock(Protocol):
    def now(self) -> float: ...


class WallClock:
    """Wall-clock seconds: grace deadlines are stored, so another worker must be able to compare them."""

    def now(self) -> float:
        return time.time()


@dataclass(frozen=True)
class Lifecycle:
    state: LifecycleState = "none"
    outcome: Outcome | None = None
    grace_deadline: float | None = None


@dataclass(frozen=True)
class DraftRecord:
    draft_id: str
    call_id: str
    revision: int
    payload: dict[str, Any]
    sealed: bool
    lifecycle: Lifecycle


@dataclass(frozen=True)
class Finalization:
    draft_id: str
    outcome: Outcome
    at: float


class DraftStore(Protocol):
    clock: Clock

    def get_or_create(self, call_id: str) -> DraftRecord: ...
    def get(self, call_id: str) -> DraftRecord | None: ...
    def save_revision(self, draft_id: str, revision: int, payload: dict[str, Any], *, sealed: bool) -> None: ...
    def count_drafts(self, call_id: str) -> int: ...
    def start_grace(self, call_id: str, deadline: float) -> None: ...
    def cancel_grace(self, call_id: str) -> None: ...
    def finalize(self, draft_id: str) -> bool: ...
    def due(self, now: float) -> list[str]: ...
    def finalizations(self, draft_id: str) -> list[Finalization]: ...


_SCHEMA = """
CREATE TABLE IF NOT EXISTS l3_drafts (
    draft_id TEXT PRIMARY KEY,
    call_id TEXT NOT NULL UNIQUE,
    revision INTEGER NOT NULL DEFAULT 0,
    sealed INTEGER NOT NULL DEFAULT 0,
    state TEXT NOT NULL DEFAULT 'active',
    grace_deadline REAL,
    outcome TEXT
);
CREATE TABLE IF NOT EXISTS l3_revisions (
    draft_id TEXT NOT NULL REFERENCES l3_drafts(draft_id) ON DELETE CASCADE,
    revision INTEGER NOT NULL,
    payload TEXT NOT NULL,
    PRIMARY KEY (draft_id, revision)
);
CREATE TABLE IF NOT EXISTS l3_finalizations (
    draft_id TEXT PRIMARY KEY REFERENCES l3_drafts(draft_id) ON DELETE CASCADE,
    outcome TEXT NOT NULL,
    at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS l3_sealed_cards (
    call_id TEXT PRIMARY KEY,
    card TEXT NOT NULL,
    expires_at REAL NOT NULL
);
"""


def _new_draft_id() -> str:
    """Generate a DRAFT-<12 hex> ID guaranteed to contain at least one letter A-F."""
    while True:
        tok = uuid.uuid4().hex[:12].upper()
        if not tok.isdigit():
            return f"DRAFT-{tok}"


class SQLiteDraftStore:
    def __init__(self, path: str = ":memory:", *, clock: Clock | None = None) -> None:
        self.clock: Clock = clock or WallClock()
        self._lock = threading.Lock()
        self._db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self._db.row_factory = sqlite3.Row
        self._db.execute("PRAGMA foreign_keys = ON")
        self._db.executescript(_SCHEMA)

    def _record(self, row: sqlite3.Row) -> DraftRecord:
        rev = self._db.execute(
            "SELECT payload FROM l3_revisions WHERE draft_id = ? AND revision = ?", (row["draft_id"], row["revision"])
        ).fetchone()
        return DraftRecord(
            draft_id=row["draft_id"],
            call_id=row["call_id"],
            revision=row["revision"],
            payload=json.loads(rev["payload"]) if rev else {},
            sealed=bool(row["sealed"]),
            lifecycle=Lifecycle(row["state"], row["outcome"], row["grace_deadline"]),
        )

    def get(self, call_id: str) -> DraftRecord | None:
        row = self._db.execute("SELECT * FROM l3_drafts WHERE call_id = ?", (call_id,)).fetchone()
        return self._record(row) if row else None

    def get_or_create(self, call_id: str) -> DraftRecord:
        with self._lock:
            self._db.execute(
                "INSERT OR IGNORE INTO l3_drafts (draft_id, call_id) VALUES (?, ?)",
                (_new_draft_id(), call_id),
            )
        rec = self.get(call_id)
        assert rec is not None
        return rec

    def save_revision(self, draft_id: str, revision: int, payload: dict[str, Any], *, sealed: bool) -> None:
        body = json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str)
        with self._lock:
            self._db.execute("BEGIN IMMEDIATE")
            try:
                self._db.execute(
                    "INSERT INTO l3_revisions (draft_id, revision, payload) VALUES (?, ?, ?) "
                    "ON CONFLICT(draft_id, revision) DO UPDATE SET payload = excluded.payload",
                    (draft_id, revision, body),
                )
                self._db.execute(
                    "UPDATE l3_drafts SET revision = ?, sealed = ? WHERE draft_id = ? AND state != 'finalized'",
                    (revision, int(sealed), draft_id),
                )
                self._db.execute("COMMIT")
            except Exception:
                self._db.execute("ROLLBACK")
                raise

    def count_drafts(self, call_id: str) -> int:
        return self._db.execute("SELECT COUNT(*) FROM l3_drafts WHERE call_id = ?", (call_id,)).fetchone()[0]

    def start_grace(self, call_id: str, deadline: float) -> None:
        with self._lock:  # only an active draft enters grace; a repeated event keeps the first deadline
            self._db.execute(
                "UPDATE l3_drafts SET state = 'grace', grace_deadline = ? WHERE call_id = ? AND state = 'active'",
                (deadline, call_id),
            )

    def cancel_grace(self, call_id: str) -> None:
        with self._lock:
            self._db.execute(
                "UPDATE l3_drafts SET state = 'active', grace_deadline = NULL WHERE call_id = ? AND state = 'grace'",
                (call_id,),
            )

    def finalize(self, draft_id: str) -> bool:
        """Idempotent: the first call records the outcome; later calls change nothing."""
        with self._lock:
            self._db.execute("BEGIN IMMEDIATE")
            try:
                row = self._db.execute("SELECT state, sealed FROM l3_drafts WHERE draft_id = ?", (draft_id,)).fetchone()
                if row is None or row["state"] == "finalized":
                    self._db.execute("COMMIT")
                    return False
                outcome = "ready_for_review" if row["sealed"] else "incomplete"
                self._db.execute(
                    "UPDATE l3_drafts SET state = 'finalized', outcome = ?, grace_deadline = NULL WHERE draft_id = ?",
                    (outcome, draft_id),
                )
                self._db.execute(
                    "INSERT INTO l3_finalizations (draft_id, outcome, at) VALUES (?, ?, ?)",
                    (draft_id, outcome, self.clock.now()),
                )
                self._db.execute("COMMIT")
                return True
            except Exception:
                self._db.execute("ROLLBACK")
                raise

    def due(self, now: float) -> list[str]:
        rows = self._db.execute(
            "SELECT draft_id FROM l3_drafts WHERE state = 'grace' AND grace_deadline <= ? ORDER BY grace_deadline", (now,)
        )
        return [r["draft_id"] for r in rows]

    def finalizations(self, draft_id: str) -> list[Finalization]:
        rows = self._db.execute("SELECT draft_id, outcome, at FROM l3_finalizations WHERE draft_id = ?", (draft_id,))
        return [Finalization(r["draft_id"], r["outcome"], r["at"]) for r in rows]

    def save_sealed_card(self, call_id: str, card: dict[str, Any], *, ttl_s: float = 600.0) -> None:
        now = self.clock.now()
        body = json.dumps(card, ensure_ascii=False, default=str)
        with self._lock:
            self._db.execute("DELETE FROM l3_sealed_cards WHERE expires_at <= ?", (now,))
            self._db.execute(
                "INSERT INTO l3_sealed_cards (call_id, card, expires_at) VALUES (?, ?, ?) "
                "ON CONFLICT(call_id) DO UPDATE SET card = excluded.card, expires_at = excluded.expires_at",
                (call_id, body, now + ttl_s),
            )

    def get_sealed_card(self, call_id: str) -> dict[str, Any] | None:
        now = self.clock.now()
        with self._lock:
            self._db.execute("DELETE FROM l3_sealed_cards WHERE expires_at <= ?", (now,))
            row = self._db.execute(
                "SELECT card FROM l3_sealed_cards WHERE call_id = ? AND expires_at > ?", (call_id, now)
            ).fetchone()
        return json.loads(row["card"]) if row else None


class DraftLifecycle:
    """Disconnect, reconnect, End call, and the sweep that finalizes drafts whose grace window ran out."""

    def __init__(self, store: DraftStore, *, clock: Clock | None = None, grace_s: float = 10.0) -> None:
        self.store = store
        self.clock = clock or store.clock
        self.grace_s = grace_s

    def on_disconnect(self, call_id: str) -> None:
        self.store.start_grace(call_id, self.clock.now() + self.grace_s)

    def on_reconnect(self, call_id: str) -> None:
        self.store.cancel_grace(call_id)

    def end_call(self, call_id: str) -> None:
        rec = self.store.get(call_id)
        if rec is not None:
            self.store.finalize(rec.draft_id)

    def sweep(self) -> list[str]:
        return [d for d in self.store.due(self.clock.now()) if self.store.finalize(d)]
