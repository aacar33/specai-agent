"""Persist design-approved plans so later runs can skip probe/plan/design-review.

Cache key is the contract SHA-256. A changed contract never reuses a prior plan.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

SCHEMA_VERSION = 1


def plans_root(config: dict | None, default: Path) -> Path:
    value = (config or {}).get("plans")
    return Path(value) if value else Path(default)


def plan_path(root: Path, contract_sha256: str) -> Path:
    return Path(root) / f"{contract_sha256}.json"


def load_approved_plan(root: Path, contract_sha256: str) -> dict | None:
    path = plan_path(root, contract_sha256)
    if not path.is_file():
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(payload, dict):
        return None
    if payload.get("schema_version") != SCHEMA_VERSION:
        return None
    if payload.get("contract_sha256") != contract_sha256:
        return None
    if not payload.get("approved"):
        return None
    if not payload.get("clauses") or not payload.get("scenarios"):
        return None
    return payload


def save_approved_plan(
    root: Path, *, contract, interface, clauses, scenarios, design_review, probes, plan_gaps
) -> Path:
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    path = plan_path(root, contract.sha256)
    payload = {
        "schema_version": SCHEMA_VERSION,
        "approved": True,
        "saved_at": datetime.now(UTC).isoformat(),
        "target": contract.target,
        "contract_sha256": contract.sha256,
        "contract_path": str(contract.path),
        "interface": interface,
        "clauses": clauses,
        "scenarios": [
            {key: scenario[key] for key in ("id", "requirement", "title", "kind", "situation", "clauses")}
            for scenario in scenarios
        ],
        "design_review": {
            "approved": True,
            "problems": list((design_review or {}).get("problems") or []),
            "source": (design_review or {}).get("source") or "coder",
        },
        "plan_gaps": plan_gaps or {},
        # Probe observations (including harvest aka lines) help the coder without re-probing.
        "probes": probes or [],
    }
    path.write_text(json.dumps(payload, indent=2, ensure_ascii=False, default=str) + "\n", encoding="utf-8")
    return path
