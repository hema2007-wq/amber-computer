"""The only code that opens agent.db (AD-2)."""

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from core.contracts import canonical, digest

SCHEMA = """
CREATE TABLE IF NOT EXISTS settings (name TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS jobs (
    job_id TEXT PRIMARY KEY,
    goal   TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'running',
    constraints TEXT NOT NULL DEFAULT '{}'
);
CREATE TABLE IF NOT EXISTS records (
    type TEXT NOT NULL, id TEXT NOT NULL, data TEXT NOT NULL,
    PRIMARY KEY (type, id)
);
CREATE TABLE IF NOT EXISTS quotes (
    ref          INTEGER PRIMARY KEY AUTOINCREMENT,
    data         TEXT NOT NULL,
    content_hash TEXT NOT NULL,
    source       TEXT NOT NULL,
    status       TEXT NOT NULL CHECK (status IN ('received','accepted','superseded','dismissed'))
);
CREATE TABLE IF NOT EXISTS events (
    seq       INTEGER PRIMARY KEY AUTOINCREMENT,
    origin    TEXT NOT NULL,
    source_id TEXT NOT NULL,
    job_id    TEXT NOT NULL REFERENCES jobs(job_id),
    kind      TEXT NOT NULL,
    payload   TEXT NOT NULL,
    status    TEXT NOT NULL DEFAULT 'pending'
              CHECK (status IN ('pending','processed','failed')),
    UNIQUE (origin, source_id)
);
CREATE TABLE IF NOT EXISTS actions (
    key                TEXT PRIMARY KEY,
    job_id             TEXT NOT NULL REFERENCES jobs(job_id),
    kind               TEXT NOT NULL,
    subject            TEXT NOT NULL,
    payload            TEXT NOT NULL,
    content_hash       TEXT NOT NULL,
    status             TEXT NOT NULL CHECK (status IN
        ('proposed','approved','executing','executed','verified',
         'verification_failed','rejected','unknown','failed','superseded')),
    approved_by        TEXT,
    approved_hash      TEXT,
    attempts           INTEGER NOT NULL DEFAULT 0,
    receipt            TEXT,
    note               TEXT,
    rejections         INTEGER NOT NULL DEFAULT 0,
    rejected_materials TEXT NOT NULL DEFAULT '[]'
);
CREATE TABLE IF NOT EXISTS audit (
    seq      INTEGER PRIMARY KEY AUTOINCREMENT,
    at_utc   TEXT NOT NULL,
    sim_date TEXT,
    job_id   TEXT,
    what     TEXT NOT NULL,
    detail   TEXT NOT NULL
);
CREATE TRIGGER IF NOT EXISTS audit_no_update BEFORE UPDATE ON audit
BEGIN SELECT RAISE(ABORT, 'audit is append-only'); END;
CREATE TRIGGER IF NOT EXISTS audit_no_delete BEFORE DELETE ON audit
BEGIN SELECT RAISE(ABORT, 'audit is append-only'); END;
INSERT OR IGNORE INTO settings (name, value) VALUES ('version', '0');
"""


def _no_checkpoint(name: str) -> None:
    pass


class Store:
    def __init__(self, path: str | Path, checkpoint: Callable[[str], None] = _no_checkpoint):
        """checkpoint is for in-process test wiring only."""
        self.path = Path(path).resolve()
        self.checkpoint = checkpoint
        self.db = sqlite3.connect(self.path, timeout=10, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        # Not WAL: the bundled SQLite is in the range reported for the WAL-reset bug.
        self.db.execute("PRAGMA journal_mode=DELETE")
        self.db.execute("PRAGMA synchronous=FULL")
        self.db.execute("PRAGMA foreign_keys=ON")
        # Without this, INSERT OR REPLACE silently gets past the delete trigger.
        self.db.execute("PRAGMA recursive_triggers=ON")
        self.db.executescript(SCHEMA)

    def close(self) -> None:
        self.db.close()

    @contextmanager
    def transaction(self):
        """A state change and its audit entry are saved together or not at all."""
        self.db.execute("BEGIN IMMEDIATE")
        try:
            yield self.db
            self.checkpoint("before_commit")
        except BaseException:
            self.db.execute("ROLLBACK")
            raise
        self.db.execute("COMMIT")

    def setting(self, name: str) -> str | None:
        row = self.db.execute("SELECT value FROM settings WHERE name=?", (name,)).fetchone()
        return row["value"] if row else None

    def bump_version(self) -> None:
        """One project-wide version. Call inside transaction()."""
        self.db.execute(
            "UPDATE settings SET value = CAST(value AS INTEGER) + 1 WHERE name='version'"
        )

    def version(self) -> int:
        return int(self.setting("version"))

    def audit(self, job_id: str | None, what: str, **detail) -> None:
        """Call inside transaction()."""
        self.db.execute(
            "INSERT INTO audit (at_utc, sim_date, job_id, what, detail) VALUES (?,?,?,?,?)",
            (
                datetime.now(timezone.utc).isoformat(),
                self.setting("sim_date"),
                job_id,
                what,
                canonical(detail),
            ),
        )

    def log(self, job_id: str | None, what: str, **detail) -> None:
        """Record something that changes no state, such as a refusal or a failed call."""
        with self.transaction():
            self.audit(job_id, what, **detail)

    def audit_log(self, job_id: str | None = None) -> list[dict]:
        sql = "SELECT at_utc, sim_date, job_id, what, detail FROM audit"
        args: tuple = ()
        if job_id:
            sql, args = sql + " WHERE job_id=?", (job_id,)
        rows = self.db.execute(sql + " ORDER BY seq", args)
        return [{**dict(r), "detail": json.loads(r["detail"])} for r in rows]

    def create_job(self, job_id: str, goal: str, constraints: dict | None = None) -> None:
        """Constraints are fixed once the job exists."""
        with self.transaction() as db:
            db.execute(
                "INSERT INTO jobs (job_id, goal, constraints) VALUES (?,?,?)",
                (job_id, goal, canonical(constraints or {})),
            )
            self.bump_version()
            self.audit(job_id, "job_created", goal=goal, constraints=constraints or {})

    def constraints(self, job_id: str) -> dict:
        row = self.db.execute(
            "SELECT constraints FROM jobs WHERE job_id=?", (job_id,)
        ).fetchone()
        return json.loads(row["constraints"])

    def record(self, type_: str, id_: str) -> dict | None:
        row = self.db.execute(
            "SELECT data FROM records WHERE type=? AND id=?", (type_, id_)
        ).fetchone()
        return json.loads(row["data"]) if row else None

    def records(self, type_: str) -> dict[str, dict]:
        rows = self.db.execute("SELECT id, data FROM records WHERE type=?", (type_,))
        return {r["id"]: json.loads(r["data"]) for r in rows}

    def put_record(self, type_: str, id_: str, data: dict) -> None:
        """Call inside transaction()."""
        self.db.execute(
            "INSERT INTO records (type, id, data) VALUES (?,?,?) "
            "ON CONFLICT (type, id) DO UPDATE SET data=excluded.data",
            (type_, id_, canonical(data)),
        )

    def event(self, seq: int) -> dict | None:
        row = self.db.execute("SELECT * FROM events WHERE seq=?", (seq,)).fetchone()
        return {**dict(row), "payload": json.loads(row["payload"])} if row else None

    def events_with_status(self, status: str) -> list[dict]:
        rows = self.db.execute(
            "SELECT seq FROM events WHERE status=? ORDER BY seq", (status,)
        ).fetchall()
        return [self.event(r["seq"]) for r in rows]

    def job_status(self, job_id: str) -> str | None:
        row = self.db.execute("SELECT status FROM jobs WHERE job_id=?", (job_id,)).fetchone()
        return row["status"] if row else None

    def add_event(
        self, origin: str, source_id: str, job_id: str, kind: str, payload: dict
    ) -> str:
        """origin is set by the ingress that calls this, never by the outside caller.

        Returns 'accepted', 'duplicate', or 'conflicting_duplicate'.
        """
        body = canonical(payload)
        with self.transaction() as db:
            row = db.execute(
                "SELECT kind, payload FROM events WHERE origin=? AND source_id=?",
                (origin, source_id),
            ).fetchone()
            if row is None:
                db.execute(
                    "INSERT INTO events (origin, source_id, job_id, kind, payload) "
                    "VALUES (?,?,?,?,?)",
                    (origin, source_id, job_id, kind, body),
                )
                self.bump_version()
                result = "accepted"
            elif (row["kind"], row["payload"]) == (kind, body):
                result = "duplicate"
            else:
                result = "conflicting_duplicate"
            self.audit(
                job_id,
                f"event_{result}",
                origin=origin,
                source_id=source_id,
                kind=kind,
                payload_hash=digest(payload),
                payload=payload,
            )
        return result

    def unsettled_events(self) -> int:
        """Events anywhere in the project that are pending or failed."""
        return self.db.execute(
            "SELECT COUNT(*) FROM events WHERE status != 'processed'"
        ).fetchone()[0]

    def finish_event(
        self, seq: int, apply: Callable[[sqlite3.Connection], None] | None = None
    ) -> None:
        """Mark processed in the same transaction that saves what the event changed."""
        with self.transaction() as db:
            row = db.execute("SELECT job_id FROM events WHERE seq=?", (seq,)).fetchone()
            if apply:
                apply(db)
            db.execute("UPDATE events SET status='processed' WHERE seq=?", (seq,))
            self.bump_version()
            self.audit(row["job_id"], "event_processed", seq=seq)

    def fail_event(self, seq: int, reason: str) -> None:
        with self.transaction() as db:
            row = db.execute("SELECT job_id FROM events WHERE seq=?", (seq,)).fetchone()
            db.execute("UPDATE events SET status='failed' WHERE seq=?", (seq,))
            self.audit(row["job_id"], "event_failed", seq=seq, reason=reason)
