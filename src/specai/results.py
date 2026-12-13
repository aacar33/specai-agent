"""SQLite run history and append-only run and case logs."""

from __future__ import annotations

import hashlib
import json
import sqlite3
import sys
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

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
CREATE INDEX IF NOT EXISTS events_case ON events(run_id, phase, case_id, id);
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
CREATE INDEX IF NOT EXISTS runs_started ON runs(started_at DESC, id DESC);
"""


def now():
    return datetime.now(UTC).isoformat(timespec="milliseconds")


def connect(path):
    db = sqlite3.connect(path, timeout=15)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys=ON")
    return db


def has_fault_column(db):
    return any(column[1] == "fault" for column in db.execute("PRAGMA table_info(runs)"))


def initialize(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(connect(path)) as db, db:
        db.execute("PRAGMA journal_mode=WAL")
        db.executescript(SCHEMA)
        if not has_fault_column(db):
            db.execute("BEGIN IMMEDIATE")
            if not has_fault_column(db):
                db.execute("ALTER TABLE runs ADD COLUMN fault TEXT")


def import_runs(destination, source):
    """Publish completed runs from a separate history, retaining their original artifacts."""
    source = source.resolve(strict=True)
    if source == destination.resolve():
        raise ValueError("Choose a source database different from the dashboard database.")
    initialize(destination)
    with (
        closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)) as origin,
        closing(connect(destination)) as db,
        db,
    ):
        origin.execute("BEGIN")
        db.execute("BEGIN IMMEDIATE")
        has_analyses = origin.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='failure_analyses'"
        ).fetchone()
        imported = 0
        columns = "id, target, command, mode, output, started_at, ended_at, status, summary, error"
        fault_column = "fault" if has_fault_column(origin) else "NULL"
        for row in origin.execute(
            f"SELECT {columns}, {fault_column} FROM runs WHERE ended_at IS NOT NULL ORDER BY started_at, id"
        ):
            inserted = db.execute(
                f"INSERT INTO runs ({columns}, fault) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(id) DO NOTHING",
                row,
            )
            if not inserted.rowcount:
                continue
            run_id = row[0]
            db.executemany(
                "INSERT INTO cases VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                origin.execute("SELECT * FROM cases WHERE run_id=? ORDER BY rowid", (run_id,)),
            )
            db.executemany(
                "INSERT INTO artifacts(run_id, path, size) VALUES (?, ?, ?)",
                origin.execute("SELECT run_id, path, size FROM artifacts WHERE run_id=?", (run_id,)),
            )
            event_ids = {}
            for event_id, *event in origin.execute("SELECT * FROM events WHERE run_id=? ORDER BY id", (run_id,)):
                event_ids[event_id] = db.execute(
                    "INSERT INTO events(run_id, at, kind, phase, case_id, message, detail) VALUES (?, ?, ?, ?, ?, ?, ?)",
                    event,
                ).lastrowid
            analysis = (
                has_analyses
                and origin.execute("SELECT report FROM failure_analyses WHERE run_id=?", (run_id,)).fetchone()
            )
            if analysis:
                report = json.loads(analysis[0])
                report["event_ids"] = [event_ids[event_id] for event_id in report["event_ids"]]
                db.execute("INSERT INTO failure_analyses VALUES (?, ?)", (run_id, json.dumps(report)))
            imported += 1
    return imported


def unpack(row):
    item = dict(row)
    for key in ("summary", "detail"):
        if key in item and item[key] is not None:
            item[key] = json.loads(item[key])
    if item.get("fault"):
        item["name"] = run_name(item["target"], item["fault"])
    return item


def run_name(target, fault):
    return f"{target} · Faulty ({fault})" if fault else target


def case_log(phase, case_id):
    digest = hashlib.sha256(json.dumps([phase, case_id]).encode()).hexdigest()[:24]
    return f"logs/{digest}.jsonl"


def read_case_log(output, phase, case_id) -> bytes | None:
    """The per-test log, or the matching lines of run.jsonl when that file was not written."""
    root = Path(output)
    path = root / case_log(phase, case_id)
    if path.is_file():
        return path.read_bytes()
    source = root / "run.jsonl"
    if not source.is_file():
        return None
    chosen = []
    for line in source.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            record = json.loads(line)
        except json.JSONDecodeError:
            continue
        detail = record.get("detail") if isinstance(record.get("detail"), dict) else {}
        matched = record.get("case_id") == case_id or detail.get("scenario") == case_id
        if matched and record.get("phase") in {phase, ""}:
            chosen.append(line)
    if not chosen:
        return None
    return ("\n".join(chosen) + "\n").encode()


def append(path, record):
    with path.open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(record, ensure_ascii=True) + "\n")


class Run:
    def __init__(self, db_path, target, command, mode, output, *, fault=None):
        if fault is not None:
            fault = " ".join(fault.split())
            if not fault:
                raise ValueError("Provide a description for the seeded fault.")
        initialize(db_path)
        self.db_path = db_path
        self.id = uuid4().hex
        self.output = output
        self.requirements = {}
        (output / "logs").mkdir()
        with closing(connect(db_path)) as db, db:
            db.execute(
                "INSERT INTO runs(id, target, command, mode, output, started_at, status, fault) "
                "VALUES (?, ?, ?, ?, ?, ?, 'RUNNING', ?)",
                (self.id, target, command, mode, str(output), now(), fault),
            )
        self.event(
            "run_start",
            f"{run_name(target, fault)} {command} started",
            mode=mode,
            run_id=self.id,
            **({"fault": fault} if fault else {}),
        )

    def event(self, kind, message, *, phase="", case_id="", **detail):
        at = now()
        requirement = detail.get("requirement")
        if requirement in self.requirements:
            detail["description"] = self.requirements[requirement]
        data = json.dumps(detail)
        record = {"at": at, "kind": kind, "phase": phase, "case_id": case_id, "message": message, "detail": detail}
        with closing(connect(self.db_path)) as db, db:
            db.execute(
                """INSERT INTO events(run_id, at, kind, phase, case_id, message, detail)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (self.id, at, kind, phase, case_id, message, data),
            )
            if case_id and kind == "case_start":
                db.execute(
                    """INSERT INTO cases VALUES (?, ?, ?, ?, 'RUNNING', ?, NULL, ?, ?)""",
                    (self.id, phase, case_id, detail.get("requirement", case_id), at, data, case_log(phase, case_id)),
                )
            if case_id and kind == "case_end":
                db.execute(
                    """UPDATE cases SET status=?, ended_at=?, detail=?
                       WHERE run_id=? AND phase=? AND case_id=?""",
                    (detail["status"], at, data, self.id, phase, case_id),
                )
        append(self.output / "run.jsonl", record)
        if case_id:
            append(self.output / case_log(phase, case_id), record)
        label = " / ".join(part for part in (phase, case_id) if part)
        terminal = f"[{self.id[:8]} {at[11:19]}] " + (f"{label} | " if label else "") + message
        encoding = sys.stderr.encoding or "utf-8"
        print(terminal.encode(encoding, "backslashreplace").decode(encoding), file=sys.stderr, flush=True)

    def finish(self, status, summary=None, error=None):
        self.event("run_end", f"Run ended with {status}", status=status, error=error)
        with closing(connect(self.db_path)) as db, db:
            ended = now()
            db.execute(
                "UPDATE runs SET status=?, ended_at=?, summary=?, error=? WHERE id=?",
                (status, ended, json.dumps(summary) if summary is not None else None, error, self.id),
            )
            interrupted = "CANCELLED" if status == "CANCELLED" else "ERROR"
            db.execute(
                """UPDATE cases SET status=?, ended_at=?
                   WHERE run_id=? AND status='RUNNING'""",
                (interrupted, ended, self.id),
            )
            from .reports import render

            run = db.execute("SELECT * FROM runs WHERE id=?", (self.id,)).fetchone()
            (self.output / "run-report.html").write_text(render(db, run), encoding="utf-8")
            files = []
            for path in self.output.rglob("*"):
                if path.is_file() and path.resolve().is_relative_to(self.output):
                    name = path.relative_to(self.output).as_posix()
                    files.append((self.id, name, path.stat().st_size))
            db.executemany("INSERT INTO artifacts(run_id, path, size) VALUES (?, ?, ?)", files)
