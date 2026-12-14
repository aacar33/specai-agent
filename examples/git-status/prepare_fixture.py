"""Build the git-status porcelain fixture worktree."""

from __future__ import annotations

import os
import shutil
import stat
import subprocess
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
OUT = ROOT / "fixture"


def _git(*args: str) -> None:
    subprocess.run(["git", *args], cwd=OUT, check=True, capture_output=True)


def _rmtree(path: Path) -> None:
    def onexc(func, name, _exc):
        os.chmod(name, stat.S_IWRITE)
        func(name)

    for _ in range(5):
        if not path.exists():
            return
        try:
            shutil.rmtree(path, onexc=onexc)
            return
        except OSError:
            time.sleep(0.2)
    shutil.rmtree(path, onexc=onexc)


def _porcelain(ignored: bool = False) -> str:
    args = ["git", "status", "--porcelain"]
    if ignored:
        args.append("--ignored")
    completed = subprocess.run(args, cwd=OUT, check=True, capture_output=True, text=True)
    return completed.stdout


def prepare() -> Path:
    if OUT.exists() and (OUT / ".git").is_dir():
        text = _porcelain(ignored=True)
        if "staged.txt" in text and "modified.txt" in text and "ignored.log" in text:
            return OUT
    _rmtree(OUT)
    OUT.mkdir(parents=True)
    _git("init", "-q")
    _git("config", "user.email", "fixture@example.com")
    _git("config", "user.name", "Fixture")
    (OUT / ".gitignore").write_text("ignored.log\n", encoding="utf-8", newline="\n")
    (OUT / "modified.txt").write_text("original\n", encoding="utf-8", newline="\n")
    _git("add", ".gitignore", "modified.txt")
    _git("commit", "-qm", "baseline")
    (OUT / "modified.txt").write_text("changed\n", encoding="utf-8", newline="\n")
    (OUT / "staged.txt").write_text("staged\n", encoding="utf-8", newline="\n")
    _git("add", "staged.txt")
    (OUT / "ignored.log").write_text("noise\n", encoding="utf-8", newline="\n")
    return OUT


if __name__ == "__main__":
    path = prepare()
    print(path)
    print(_porcelain(ignored=True), end="")
