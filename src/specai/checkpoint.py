"""Run-dir checkpoints so a partial SpecAI run can stop early and resume later."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

SCHEMA_VERSION = 1

STAGES = ("probe", "plan", "design-review", "code", "execute", "heal")


class CheckpointError(ValueError):
    """Checkpoint is missing, corrupt, or incompatible with this run."""


def checkpoint_path(run_dir: Path) -> Path:
    return Path(run_dir) / "checkpoint.json"


def stage_index(stage: str) -> int:
    try:
        return STAGES.index(stage)
    except ValueError as error:
        raise CheckpointError(f"Unknown stage {stage!r}; choose one of {', '.join(STAGES)}") from error


def next_stage(completed: str) -> str | None:
    index = stage_index(completed)
    if index + 1 >= len(STAGES):
        return None
    return STAGES[index + 1]


def save_checkpoint(
    run_dir: Path,
    *,
    contract_sha256: str,
    completed_stage: str,
    interface,
    probes,
    clauses,
    scenarios,
    design_review,
    plan_gaps,
    timings=None,
    plan_source=None,
) -> Path:
    stage_index(completed_stage)
    path = checkpoint_path(run_dir)
    Path(run_dir).mkdir(parents=True, exist_ok=True)
    payload = {
        "schema_version": SCHEMA_VERSION,
        "completed_stage": completed_stage,
        "contract_sha256": contract_sha256,
        "interface": interface or {},
        "probes": probes or [],
        "clauses": clauses or [],
        "scenarios": scenarios or [],
        "design_review": design_review or {},
        "plan_gaps": plan_gaps or {},
        "timings": timings or {},
        "plan_source": plan_source or "generated",
    }
    path.write_text(json.dumps(payload, indent=2, ensure_ascii=False, default=str) + "\n", encoding="utf-8")
    return path


def load_checkpoint(run_dir: Path, *, contract_sha256: str | None = None) -> dict:
    path = checkpoint_path(run_dir)
    if not path.is_file():
        raise CheckpointError(f"No checkpoint.json in {run_dir}")
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise CheckpointError(f"Could not read checkpoint at {path}: {error}") from error
    if not isinstance(payload, dict):
        raise CheckpointError(f"Checkpoint at {path} is not an object")
    if payload.get("schema_version") != SCHEMA_VERSION:
        raise CheckpointError(f"Unsupported checkpoint schema in {path}")
    if not payload.get("completed_stage"):
        raise CheckpointError(f"Checkpoint at {path} is missing completed_stage")
    stage_index(payload["completed_stage"])
    if contract_sha256 and payload.get("contract_sha256") != contract_sha256:
        raise CheckpointError(
            f"Checkpoint contract hash {payload.get('contract_sha256')} "
            f"does not match this contract ({contract_sha256})"
        )
    return payload


def copy_workspace(source_run: Path, dest_run: Path) -> None:
    """Overlay prior workspace files onto the new run (after seed)."""
    source = Path(source_run) / "workspace"
    dest = Path(dest_run) / "workspace"
    if not source.is_dir():
        return
    dest.mkdir(parents=True, exist_ok=True)
    for item in source.iterdir():
        target = dest / item.name
        if item.is_dir():
            if target.exists():
                shutil.rmtree(target)
            shutil.copytree(item, target)
        else:
            shutil.copy2(item, target)
