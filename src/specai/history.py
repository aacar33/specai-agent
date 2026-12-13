"""Live run history in the same database the dashboard already polls."""

from __future__ import annotations

import json
import sqlite3
import sys
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from .results import case_log

SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
    id TEXT PRIMARY KEY, target TEXT NOT NULL, command TEXT NOT NULL, mode TEXT NOT NULL,
    output TEXT NOT NULL, started_at TEXT NOT NULL, ended_at TEXT,
    status TEXT NOT NULL, summary TEXT, error TEXT, fault TEXT
);
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY, run_id TEXT NOT NULL REFERENCES runs(id), at TEXT NOT NULL,
    kind TEXT NOT NULL, phase TEXT NOT NULL, case_id TEXT NOT NULL,
    message TEXT NOT NULL, detail TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS events_run ON events(run_id, id);
CREATE TABLE IF NOT EXISTS cases (
    run_id TEXT NOT NULL REFERENCES runs(id), phase TEXT NOT NULL, case_id TEXT NOT NULL,
    requirement TEXT NOT NULL, status TEXT NOT NULL, started_at TEXT NOT NULL,
    ended_at TEXT, detail TEXT NOT NULL, log TEXT NOT NULL,
    PRIMARY KEY (run_id, phase, case_id)
);
CREATE TABLE IF NOT EXISTS artifacts (
    id INTEGER PRIMARY KEY, run_id TEXT NOT NULL REFERENCES runs(id),
    path TEXT NOT NULL, size INTEGER NOT NULL, UNIQUE(run_id, path)
);
CREATE TABLE IF NOT EXISTS failure_analyses (
    run_id TEXT PRIMARY KEY REFERENCES runs(id), report TEXT NOT NULL
);
"""


def now():
    return datetime.now(UTC).isoformat(timespec="milliseconds")


def connect(path):
    db = sqlite3.connect(path, timeout=15)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys=ON")
    return db


def initialize(path: Path):
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(connect(path)) as db, db:
        db.execute("PRAGMA journal_mode=WAL")
        db.executescript(SCHEMA)


class Journal:
    """Append each decision as it happens so a dashboard poll can show it."""

    def __init__(self, db_path, target, command, output, *, started_at=None):
        self.db_path = Path(db_path)
        self.output = Path(output)
        self.id = uuid4().hex
        self.closed = False
        initialize(self.db_path)
        self.output.mkdir(parents=True, exist_ok=True)
        with closing(connect(self.db_path)) as db, db:
            db.execute(
                "INSERT INTO runs(id, target, command, mode, output, started_at, status) "
                "VALUES (?, ?, ?, 'agent', ?, ?, 'RUNNING')",
                (self.id, target, command, str(self.output), started_at or now()),
            )

    def progress(self, message, *, phase="model"):
        print(f"[{phase}] {message}", file=sys.stderr, flush=True)
        self.event("progress", phase, message)

    def event(self, kind, phase, message, case_id="", detail=None):
        at = now()
        payload = detail or {}
        record = {"at": at, "kind": kind, "phase": phase, "case_id": case_id, "message": message, "detail": payload}
        with closing(connect(self.db_path)) as db, db:
            db.execute(
                """INSERT INTO events(run_id, at, kind, phase, case_id, message, detail)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (self.id, at, kind, phase, case_id, message, json.dumps(payload, ensure_ascii=False, default=str)),
            )
            if case_id and kind == "case_start":
                db.execute(
                    """INSERT INTO cases VALUES (?, ?, ?, ?, 'RUNNING', ?, NULL, ?, ?)
                       ON CONFLICT(run_id, phase, case_id) DO NOTHING""",
                    (
                        self.id,
                        phase,
                        case_id,
                        payload.get("requirement", case_id),
                        at,
                        json.dumps(payload, ensure_ascii=False, default=str),
                        case_log(phase, case_id),
                    ),
                )
            elif case_id and kind == "case_end":
                status = payload.get("status", "ERROR")
                updated = db.execute(
                    """UPDATE cases SET status=?, ended_at=?, detail=?
                       WHERE run_id=? AND phase=? AND case_id=?""",
                    (status, at, json.dumps(payload, ensure_ascii=False, default=str), self.id, phase, case_id),
                )
                if updated.rowcount == 0:
                    db.execute(
                        "INSERT INTO cases VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (
                            self.id,
                            phase,
                            case_id,
                            payload.get("requirement", case_id),
                            status,
                            at,
                            at,
                            json.dumps(payload, ensure_ascii=False, default=str),
                            case_log(phase, case_id),
                        ),
                    )
        line = json.dumps(record, ensure_ascii=False, default=str) + "\n"
        with (self.output / "run.jsonl").open("a", encoding="utf-8") as stream:
            stream.write(line)
        if case_id:
            path = self.output / case_log(phase, case_id)
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("a", encoding="utf-8") as stream:
                stream.write(line)

    def trace(self, kind, phase, message, case_id, detail):
        self.event(kind, phase, message, case_id, detail)

    def finish(self, status, summary=None, error=None):
        if self.closed:
            return
        self.closed = True
        self.event("run_end", "run", f"Run ended with {status}", detail={"status": status, "error": error})
        with closing(connect(self.db_path)) as db, db:
            ended = now()
            db.execute(
                "UPDATE runs SET status=?, ended_at=?, summary=?, error=? WHERE id=?",
                (status, ended, json.dumps(summary) if summary is not None else None, error, self.id),
            )
            db.execute(
                """UPDATE cases SET status='ERROR', ended_at=?
                   WHERE run_id=? AND status='RUNNING'""",
                (ended, self.id),
            )
            files = []
            for path in self.output.rglob("*"):
                if path.is_file():
                    files.append((self.id, path.relative_to(self.output).as_posix(), path.stat().st_size))
            db.executemany(
                "INSERT INTO artifacts(run_id, path, size) VALUES (?, ?, ?) ON CONFLICT(run_id, path) DO UPDATE SET size=excluded.size",
                files,
            )
