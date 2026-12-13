"""Identify which SpecAI checkout produced a run."""

from __future__ import annotations

import subprocess
from pathlib import Path

from . import __version__

ROOT = Path(__file__).resolve().parents[2]


def _git(*args: str, cwd: Path = ROOT) -> str | None:
    try:
        completed = subprocess.run(
            ["git", *args],
            cwd=cwd,
            capture_output=True,
            text=True,
            check=False,
            timeout=5,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if completed.returncode != 0:
        return None
    return (completed.stdout or "").strip()


def framework_revision(root: Path | None = None) -> dict:
    """Return the package version and git commit that ran SpecAI.

    When the working tree has local changes, dirty is true and display ends with '*'.
    Outside a git checkout, commit fields are null and display is 'unknown'.
    """
    base = root or ROOT
    commit = _git("rev-parse", "HEAD", cwd=base)
    if not commit:
        return {
            "version": __version__,
            "commit": None,
            "short": None,
            "dirty": None,
            "display": "unknown",
        }
    porcelain = _git("status", "--porcelain", cwd=base)
    dirty = bool(porcelain)
    short = commit[:12]
    return {
        "version": __version__,
        "commit": commit,
        "short": short,
        "dirty": dirty,
        "display": f"{short}{'*' if dirty else ''}",
    }
