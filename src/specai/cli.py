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
from .history import Journal
from .llm import LlamaModels, ModelError
from .policy import Policy, PolicyError, Toolbox
from .logbook import write_log
from .report import qualification_gaps, verdict_sentence, write_reports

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


def database_path(args) -> Path:
    if getattr(args, "db", None):
        return Path(args.db)
    if os.environ.get("SPECAI_DB"):
        return Path(os.environ["SPECAI_DB"])
    config = json.loads(LOCAL_CONFIG.read_text(encoding="utf-8")) if LOCAL_CONFIG.is_file() else {}
    return Path(config.get("database") or ROOT / "runs" / "specai.sqlite3")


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


def scenario_tally(scenarios) -> dict:
    """Scenarios the review accepted. A draft that was refused is not part of the plan."""
    accepted = [scenario for scenario in scenarios if scenario.get("review", {}).get("approved")]
    return {"passed": sum(scenario.get("final", {}).get("status") == "PASS" for scenario in accepted),
            "planned": len(accepted)}


def run_status(results) -> str:
    counts = results["counts"]
    if results["qualified"]:
        return "PASS"
    if counts["FAIL"]:
        return "FAIL"
    return "INCONCLUSIVE"


def run(args) -> int:
    contract = load_contract(args.contract)
    policy = Policy(contract.access, contract.path.parent, variables(args.var))
    run_id = f"{contract.target}-{time.strftime('%Y%m%d-%H%M%S')}-{secrets.token_hex(3)}"
    run_dir = Path(args.out).resolve() if args.out else ROOT / "runs" / run_id
    run_dir.mkdir(parents=True, exist_ok=False)
    (run_dir / "contract.md").write_text(contract.text, encoding="utf-8")
    command = "specai run " + str(contract.path)
    journal = Journal(database_path(args), contract.target, command, run_dir)
    try:
        paths = model_paths(args)
        models = LlamaModels(paths["llama"], paths["planner"], paths["reviewer"], run_dir, context=args.context)
        models.progress = journal.progress
        toolbox = Toolbox(policy, Recorder(run_dir))
        started = datetime.now(UTC)
        loop = Loop(contract, policy, toolbox, models, trace=journal.trace)
        requirements = loop.run()
        for item in requirements:
            journal.trace("decision", "verdict", verdict_sentence(item, loop.scenarios), "",
                          {"reasons": item["reasons"]})
        results = build_results(loop, contract, policy, models, run_id, started, requirements)
        results["dashboard_id"] = journal.id
        report = write_reports(run_dir, results)
        write_log(run_dir)
        summary = {"execution": {
            "passed": results["counts"]["PASS"],
            "scenarios": scenario_tally(loop.scenarios),
        }, "counts": results["counts"], "report": str(report)}
        gaps = qualification_gaps(requirements, loop.scenarios)
        if gaps:
            summary["coverage_gaps"] = gaps
        journal.finish(run_status(results), summary)
    except KeyboardInterrupt:
        journal.finish("CANCELLED", error="interrupted")
        raise
    except Exception as error:
        journal.finish("ERROR", error=str(error))
        raise
    print(json.dumps({"run_id": run_id, "dashboard_id": journal.id, "qualified": results["qualified"],
                      "counts": results["counts"], "report": str(report)}, indent=2))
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
    if (run_dir / "run.jsonl").is_file():
        print(write_log(run_dir))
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
            command.add_argument("--db", type=Path, help="results database the dashboard reads")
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
