"""Build the self-contained results-database SQLite fixture."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path

ROOT = Path(__file__).resolve().parent
OUT = ROOT / "fixture" / "clean.sqlite3"


def prepare() -> Path:
    OUT.parent.mkdir(parents=True, exist_ok=True)
    if OUT.exists():
        OUT.unlink()
    run_id, scenario_id = "framework-contract-fixture", "inventory-check"
    started, ended = "2026-01-01T00:00:00Z", "2026-01-01T00:00:01Z"
    with closing(sqlite3.connect(OUT)) as db:
        db.execute("PRAGMA foreign_keys=ON")
        with db:
            db.executescript(
                """
                CREATE TABLE runs (
                  id TEXT PRIMARY KEY,
                  target TEXT NOT NULL,
                  command TEXT,
                  mode TEXT,
                  output TEXT,
                  started_at TEXT,
                  ended_at TEXT,
                  status TEXT NOT NULL
                );
                CREATE TABLE cases (
                  run_id TEXT NOT NULL,
                  phase TEXT,
                  case_id TEXT NOT NULL,
                  requirement TEXT,
                  status TEXT NOT NULL,
                  started_at TEXT,
                  ended_at TEXT,
                  detail TEXT,
                  log TEXT,
                  PRIMARY KEY (run_id, case_id),
                  FOREIGN KEY (run_id) REFERENCES runs(id)
                );
                """
            )
            db.execute(
                """INSERT INTO runs (id, target, command, mode, output, started_at, ended_at, status)
                   VALUES (?, ?, 'onboard', 'browser', 'fixture-output', ?, ?, 'PASS')""",
                (run_id, "warehouse-demo", started, ended),
            )
            db.execute(
                """INSERT INTO cases (run_id, phase, case_id, requirement, status, started_at, ended_at, detail, log)
                   VALUES (?, 'generated', ?, 'FIX-01', 'PASS', ?, ?, '{}', 'logs/fixture.jsonl')""",
                (run_id, scenario_id, started, ended),
            )
    return OUT


if __name__ == "__main__":
    path = prepare()
    print(path)
