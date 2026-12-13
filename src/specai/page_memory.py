"""Page actions that passed, keyed by the contract URL.

A later run replays the record against a fresh page. A passing replay is the result.
A failing replay is discarded and the coder writes the actions again.
"""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from pathlib import Path

SCHEMA_VERSION = 1


def memory_path(root: Path, url: str) -> Path:
    digest = hashlib.sha256(url.encode("utf-8")).hexdigest()
    return Path(root) / f"{digest}.json"


def load_page_memory(root: Path, url: str) -> dict | None:
    path = memory_path(root, url)
    if not path.is_file():
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(payload, dict) or payload.get("schema_version") != SCHEMA_VERSION:
        return None
    if payload.get("url") != url or not payload.get("scripts"):
        return None
    return payload


def snapshot_fingerprint(snapshot: dict | None) -> str:
    """Identity of the controls on one page. A new page has a new fingerprint."""
    parts = []
    for item in (snapshot or {}).get("controls") or []:
        parts.append(
            "|".join(
                [
                    str(item.get("role") or ""),
                    " ".join(str(item.get("name") or "").split()).casefold(),
                    str(item.get("id") or ""),
                ]
            )
        )
    return hashlib.sha256("\n".join(sorted(parts)).encode("utf-8")).hexdigest()[:16]


def failure_path(root: Path, url: str) -> Path:
    path = memory_path(root, url)
    return path.with_name(path.stem + "-failures.json")


def load_page_failures(root: Path, url: str, fingerprint: str) -> list[dict]:
    """Decisions already rejected on this exact page. Other pages are ignored."""
    path = failure_path(root, url)
    if not path.is_file():
        return []
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    if not isinstance(payload, dict) or payload.get("url") != url:
        return []
    found = []
    for item in payload.get("failures") or []:
        if isinstance(item, dict) and item.get("fingerprint") == fingerprint:
            found.append(item)
    return found


def save_page_failure(root: Path, url: str, fingerprint: str, step: dict, error: str) -> None:
    """Remember one rejected action or check, including why, until the page changes."""
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    path = failure_path(root, url)
    payload = {"url": url, "failures": []}
    if path.is_file():
        try:
            loaded = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict) and loaded.get("url") == url:
                payload = loaded
        except (OSError, json.JSONDecodeError):
            payload = {"url": url, "failures": []}
    failures = [item for item in payload.get("failures") or [] if isinstance(item, dict)]
    record = {
        "fingerprint": fingerprint,
        "op": step.get("op"),
        "role": step.get("role") or "",
        "name": step.get("name") or "",
        "id": step.get("id") or "",
        "read": step.get("read") or "",
        "error": str(error)[:500],
        "saved_at": datetime.now(UTC).isoformat(),
    }
    key = (record["fingerprint"], record["op"], record["role"], record["name"], record["id"], record["read"])
    failures = [
        item
        for item in failures
        if (
            item.get("fingerprint"),
            item.get("op"),
            item.get("role"),
            item.get("name"),
            item.get("id"),
            item.get("read") or "",
        )
        != key
    ]
    failures.append(record)
    payload["failures"] = failures[-80:]
    path.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def save_page_memory(root: Path, url: str, scripts: list[dict]) -> Path:
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    path = memory_path(root, url)
    payload = {
        "schema_version": SCHEMA_VERSION,
        "saved_at": datetime.now(UTC).isoformat(),
        "url": url,
        "scripts": scripts,
    }
    path.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return path
