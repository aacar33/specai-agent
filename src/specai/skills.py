"""Durable skills SpecAI has already acquired (Playwright browsers, and later others).

Skills live outside a single run. A healthy skill is mounted into the workspace so the
probe can skip slow reinstalls.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from datetime import UTC, datetime
from pathlib import Path

SKILL_PLAYWRIGHT = "playwright"


def skills_root(config: dict | None, default: Path) -> Path:
    value = (config or {}).get("skills")
    return Path(value) if value else Path(default)


def playwright_dir(root: Path) -> Path:
    return Path(root) / SKILL_PLAYWRIGHT


def browsers_dir(root: Path) -> Path:
    return playwright_dir(root) / "browsers"


def skill_meta_path(root: Path) -> Path:
    return playwright_dir(root) / "skill.json"


def _base_env():
    keys = ("SystemRoot", "WINDIR", "SYSTEMDRIVE", "PATH", "PATHEXT", "COMSPEC", "HOME", "USERPROFILE", "TEMP", "TMP")
    env = {key: os.environ[key] for key in keys if key in os.environ}
    env.update(PYTHONIOENCODING="utf-8", PYTHONUTF8="1")
    return env


def browsers_present(root: Path) -> bool:
    browsers = browsers_dir(root)
    return browsers.is_dir() and any(browsers.iterdir())


def _browser_env(root: Path) -> dict:
    return {**_base_env(), "PLAYWRIGHT_BROWSERS_PATH": str(browsers_dir(root))}


def ensure_playwright_package(python: str | Path) -> bool:
    """Install the Playwright Python package into the given interpreter (no browsers)."""
    try:
        check = subprocess.run(
            [str(python), "-c", "import playwright; print(playwright.__version__)"],
            capture_output=True,
            timeout=30,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=_base_env(),
        )
        if check.returncode == 0 and check.stdout.strip():
            return True
        completed = subprocess.run(
            [str(python), "-m", "pip", "install", "--upgrade", "playwright"],
            capture_output=True,
            timeout=300,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=_base_env(),
        )
        return completed.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def chromium_launchable(root: Path, python: str | Path) -> bool:
    """True when this interpreter can launch Chromium from the skill browser cache."""
    browsers_dir(root).mkdir(parents=True, exist_ok=True)
    probe = (
        "from playwright.sync_api import sync_playwright\n"
        "with sync_playwright() as p:\n"
        "    browser = p.chromium.launch(headless=True)\n"
        "    browser.close()\n"
        "print('ok')\n"
    )
    try:
        completed = subprocess.run(
            [str(python), "-c", probe],
            capture_output=True,
            timeout=120,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=_browser_env(root),
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return completed.returncode == 0 and "ok" in (completed.stdout or "")


def ensure_playwright_browsers(root: Path, python: str | Path) -> bool:
    """Install Chromium into the skill cache when this Playwright package cannot launch it."""
    if not ensure_playwright_package(python):
        return False
    if chromium_launchable(root, python):
        return True
    browsers_dir(root).mkdir(parents=True, exist_ok=True)
    try:
        completed = subprocess.run(
            [str(python), "-m", "playwright", "install", "chromium"],
            capture_output=True,
            timeout=900,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=_browser_env(root),
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    if completed.returncode != 0:
        return False
    version = playwright_version(python)
    meta = {
        "name": SKILL_PLAYWRIGHT,
        "version": version or "unknown",
        "acquired_at": datetime.now(UTC).isoformat(),
        "browsers_path": "browsers",
        "health": "chromium launch",
    }
    skill_meta_path(root).parent.mkdir(parents=True, exist_ok=True)
    skill_meta_path(root).write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")
    return chromium_launchable(root, python)


def playwright_healthy(root: Path, python: str | Path) -> bool:
    """The package is importable and Chromium launches from the skill cache."""
    if not ensure_playwright_package(python):
        return False
    return chromium_launchable(root, python)


def mount_playwright(root: Path, workspace_python: str | Path) -> dict | None:
    """Attach a healthy Playwright skill to this run. Installs browsers when needed."""
    if not ensure_playwright_browsers(root, workspace_python):
        return None
    meta = {}
    path = skill_meta_path(root)
    if path.is_file():
        try:
            meta = json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            meta = {}
    return {
        "name": SKILL_PLAYWRIGHT,
        "browsers_path": str(browsers_dir(root)),
        "version": meta.get("version") or playwright_version(workspace_python) or "unknown",
        "message": (
            "Skill playwright is available (browsers cached for this package). "
            "Use python -m playwright. Do not run playwright install again. "
            "Locate one control by role and accessible name, id, or label; "
            "if an error lists alternate locators, use one of those."
        ),
    }


def promote_playwright(root: Path, source_browsers: Path, version: str | None = None) -> Path | None:
    """Copy acquired browsers into the durable skill cache."""
    if not source_browsers.is_dir() or not any(source_browsers.iterdir()):
        return None
    destination = browsers_dir(root)
    destination.parent.mkdir(parents=True, exist_ok=True)
    if destination.exists():
        shutil.rmtree(destination)
    shutil.copytree(source_browsers, destination, symlinks=False)
    meta = {
        "name": SKILL_PLAYWRIGHT,
        "version": version or "unknown",
        "acquired_at": datetime.now(UTC).isoformat(),
        "browsers_path": "browsers",
        "health": "python -m playwright --version",
    }
    skill_meta_path(root).write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")
    return destination


def playwright_version(python: str | Path) -> str | None:
    try:
        completed = subprocess.run(
            [str(python), "-c", "import playwright; print(playwright.__version__)"],
            capture_output=True,
            timeout=30,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=_base_env(),
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if completed.returncode != 0:
        return None
    return (completed.stdout or "").strip() or None
