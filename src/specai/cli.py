"""Command-line entry point."""

from __future__ import annotations

import argparse
import json
import os
import secrets
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

from .agent import Loop
from .contract import ContractError, load_contract
from .evidence import Recorder
from .llm import LlamaModels, ModelError
from .policy import Policy, PolicyError, Toolbox
from .report import write_reports

ROOT = Path(__file__).resolve().parents[2]
LOCAL_CONFIG = ROOT / "specai.local.json"


def model_paths(args) -> dict:
    config = json.loads(LOCAL_CONFIG.read_text(encoding="utf-8")) if LOCAL_CONFIG.is_file() else {}
    paths = {}
    for name in ("llama", "planner", "reviewer"):
        value = getattr(args, name) or os.environ.get(f"SPECAI_{name.upper()}") or config.get(name)
        if not value:
            raise ModelError(f"No {name} configured. Pass --{name}, set SPECAI_{name.upper()}, "
                             f"or add it to {LOCAL_CONFIG.name}.")
        paths[name] = Path(value)
    return paths


def variables(items) -> dict:
    result = {}
    for item in items or ():
        name, separator, value = item.partition("=")
        if not separator:
            raise PolicyError(f"--var expects NAME=VALUE, got {item!r}")
        result[name] = value
    return result


def build_results(loop, contract, policy, models, run_id, started, requirements):
    ended = datetime.now(UTC)
    counts = {key: sum(item["verdict"] == key for item in requirements) for key in ("PASS", "FAIL", "INCONCLUSIVE")}
    calls = models.log.calls
    return {
        "schema_version": 1,
        "run_id": run_id,
        "target": contract.target,
        "contract": {"path": str(contract.path), "sha256": contract.sha256},
        "started_at": started.isoformat(),
        "ended_at": ended.isoformat(),
        "seconds": round((ended - started).total_seconds(), 1),
        "qualified": counts["PASS"] == len(requirements),
        "counts": counts,
        "models": models.describe(),
        "policy": policy.summary(),
        "interface": loop.interface,
        "probes": loop.probes,
        "requirements": requirements,
        "scenarios": loop.scenarios,
        "plan_gaps": loop.plan_gaps,
        "decisions": loop.decisions,
        "timings": loop.timings,
        "model_calls": {"count": len(calls),
                        "seconds": round(sum(call["seconds"] for call in calls), 1),
                        "by_role": {role: sum(call["role"] == role for call in calls) for role in ("planner", "reviewer")},
                        "tokens": sum((call.get("usage") or {}).get("total_tokens", 0) for call in calls)},
    }


def run(args) -> int:
    contract = load_contract(args.contract)
    policy = Policy(contract.access, contract.path.parent, variables(args.var))
    run_id = f"{contract.target}-{time.strftime('%Y%m%d-%H%M%S')}-{secrets.token_hex(3)}"
    run_dir = Path(args.out).resolve() if args.out else ROOT / "runs" / run_id
    run_dir.mkdir(parents=True, exist_ok=False)
    (run_dir / "contract.md").write_text(contract.text, encoding="utf-8")
    paths = model_paths(args)
    models = LlamaModels(paths["llama"], paths["planner"], paths["reviewer"], run_dir, context=args.context)
    toolbox = Toolbox(policy, Recorder(run_dir))
    started = datetime.now(UTC)
    loop = Loop(contract, policy, toolbox, models)
    requirements = loop.run()
    results = build_results(loop, contract, policy, models, run_id, started, requirements)
    report = write_reports(run_dir, results)
    print(json.dumps({"run_id": run_id, "qualified": results["qualified"], "counts": results["counts"],
                      "report": str(report)}, indent=2))
    return 0 if results["qualified"] else 1


def check(args) -> int:
    contract = load_contract(args.contract)
    policy = Policy(contract.access, contract.path.parent, variables(args.var))
    print(json.dumps({"target": contract.target, "requirements": list(contract.requirements),
                      "policy": policy.summary()}, indent=2))
    return 0


def report(args) -> int:
    run_dir = Path(args.run).resolve()
    results = json.loads((run_dir / "results.json").read_text(encoding="utf-8"))
    print(write_reports(run_dir, results))
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="specai")
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("check", "run"):
        command = commands.add_parser(name)
        command.add_argument("contract", type=Path)
        command.add_argument("--var", action="append", metavar="NAME=VALUE",
                             help="override a policy variable declared in the contract")
        if name == "run":
            command.add_argument("--out", help="run directory (default: runs/<run-id>)")
            command.add_argument("--llama")
            command.add_argument("--planner")
            command.add_argument("--reviewer")
            command.add_argument("--context", type=int, default=16384)
    regenerate = commands.add_parser("report", help="regenerate report.html from results.json")
    regenerate.add_argument("run")
    args = parser.parse_args(argv)
    handlers = {"check": check, "run": run, "report": report}
    try:
        return handlers[args.command](args)
    except KeyboardInterrupt:
        print("error: interrupted", file=sys.stderr)
        return 130
    except (ContractError, PolicyError, ModelError, OSError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 2
