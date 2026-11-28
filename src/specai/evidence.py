"""Append-only record of every product interaction."""

from __future__ import annotations

import json
import threading
from pathlib import Path


class Recorder:
    def __init__(self, run_dir: Path):
        run_dir.mkdir(parents=True, exist_ok=True)
        self.path = run_dir / "evidence.jsonl"
        self.count = 0
        self._lock = threading.Lock()

    def record(self, **entry) -> str:
        with self._lock:
            self.count += 1
            call_id = f"E{self.count:04d}"
            with self.path.open("a", encoding="utf-8") as stream:
                stream.write(json.dumps({"id": call_id, **entry}, ensure_ascii=False) + "\n")
            return call_id

    def entries(self) -> list[dict]:
        if not self.path.exists():
            return []
        return [json.loads(line) for line in self.path.read_text(encoding="utf-8").splitlines() if line]
