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

from .agent import Loop, ProbeError
from .checkpoint import STAGES, CheckpointError, copy_workspace, load_checkpoint, next_stage
from .contract import ContractError, load_contract
from .evidence import Recorder
from .history import Journal
from .llm import LlamaModels, ModelError
from .logbook import write_log
from .metrics import MetricsSampler, dashboard_system
from .plan_cache import plans_root
from .policy import Policy, PolicyError, Toolbox
from .report import qualification_gaps, verdict_sentence, write_reports
from .skills import skills_root

ROOT = Path(__file__).resolve().parents[2]
LOCAL_CONFIG = ROOT / "specai.local.json"


def model_paths(args) -> dict:
    config = local_config()
    aliases = {"designer": "planner", "healer": "reviewer"}
    paths = {}
    for name in ("llama", "designer", "coder", "healer"):
        alias = aliases.get(name)
        value = (
            getattr(args, name, None)
            or (getattr(args, alias, None) if alias else None)
            or os.environ.get(f"SPECAI_{name.upper()}")
            or (os.environ.get(f"SPECAI_{alias.upper()}") if alias else None)
            or config.get(name)
            or (config.get(alias) if alias else None)
        )
        if not value:
            hint = f"Pass --{name}" + (f" (or --{alias})" if alias else "")
            raise ModelError(
                f"No {name} configured. {hint}, set SPECAI_{name.upper()}, or add it to {LOCAL_CONFIG.name}."
            )
        paths[name] = Path(value)
    return paths


def local_config() -> dict:
    return json.loads(LOCAL_CONFIG.read_text(encoding="utf-8")) if LOCAL_CONFIG.is_file() else {}


def database_path(args) -> Path:
    if getattr(args, "db", None):
        return Path(args.db)
    if os.environ.get("SPECAI_DB"):
        return Path(os.environ["SPECAI_DB"])
    config = local_config()
    return Path(config.get("database") or ROOT / "runs" / "specai.sqlite3")


def skills_path() -> Path:
    return skills_root(local_config(), ROOT / "runs" / "skills")


def plans_path() -> Path:
    return plans_root(local_config(), ROOT / "runs" / "approved-plans")


def variables(items) -> dict:
    result = {}
    for item in items or ():
        name, separator, value = item.partition("=")
        if not separator:
            raise PolicyError(f"--var expects NAME=VALUE, got {item!r}")
        result[name] = value
    return result


def build_results(loop, contract, policy, models, run_id, started, requirements, system=None):
    from .revision import framework_revision

    ended = datetime.now(UTC)
    counts = {key: sum(item["verdict"] == key for item in requirements) for key in ("PASS", "FAIL", "INCONCLUSIVE")}
    calls = models.log.calls
    results = {
        "schema_version": 1,
        "run_id": run_id,
        "target": contract.target,
        "framework": framework_revision(),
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
        "plan_source": getattr(loop, "plan_source", "generated"),
        "until": getattr(loop, "until", STAGES[-1]),
        "from_stage": getattr(loop, "from_stage", None),
        "completed_stage": getattr(loop, "completed_stage", None),
        "requirements": requirements,
        "scenarios": loop.scenarios,
        "plan_gaps": loop.plan_gaps,
        "decisions": loop.decisions,
        "timings": loop.timings,
        "model_calls": {
            "count": len(calls),
            "seconds": round(sum(call["seconds"] for call in calls), 1),
            "by_role": {role: sum(call["role"] == role for call in calls) for role in ("designer", "coder", "healer")},
            "tokens": sum((call.get("usage") or {}).get("total_tokens", 0) for call in calls),
            "completion_tokens": sum((call.get("usage") or {}).get("completion_tokens", 0) for call in calls),
            "by_phase": [
                {
                    "role": call.get("role"),
                    "phase": call.get("phase"),
                    "finish_reason": call.get("finish_reason"),
                    "completion_tokens": (call.get("usage") or {}).get("completion_tokens"),
                    "prompt_tokens": (call.get("usage") or {}).get("prompt_tokens"),
                    "max_tokens": call.get("max_tokens"),
                    "seconds": call.get("seconds"),
                    "file": call.get("file"),
                }
                for call in calls
            ],
        },
    }
    if system:
        results["system"] = system
    return results


def scenario_tally(scenarios) -> dict:
    """Scenarios the review accepted. A draft that was refused is not part of the plan."""
    accepted = [scenario for scenario in scenarios if scenario.get("review", {}).get("approved")]
    return {
        "passed": sum(scenario.get("final", {}).get("status") == "PASS" for scenario in accepted),
        "planned": len(accepted),
    }


def run_status(results) -> str:
    counts = results["counts"]
    if results["qualified"]:
        return "PASS"
    if counts["FAIL"]:
        return "FAIL"
    return "INCONCLUSIVE"


def resolve_resume(args, contract) -> tuple[Path | None, str | None]:
    """Return (from_run_dir, from_stage) for --from-run, or (None, None)."""
    source = getattr(args, "from_run", None)
    if not source:
        return None, None
    if getattr(args, "fresh_plan", False):
        raise CheckpointError(
            "--fresh-plan cannot be combined with --from-run; "
            "resume continues a prior checkpoint, or start a new fresh run"
        )
    source_dir = Path(source).resolve()
    payload = load_checkpoint(source_dir, contract_sha256=contract.sha256)
    nxt = next_stage(payload["completed_stage"])
    if nxt is None:
        raise CheckpointError(f"Checkpoint in {source_dir} already finished through heal; nothing left to run")
    until = getattr(args, "until", None) or STAGES[-1]
    if STAGES.index(until) < STAGES.index(nxt):
        raise CheckpointError(f"--until {until} is before the next stage {nxt} from {source_dir}")
    return source_dir, nxt


def run(args) -> int:
    contract = load_contract(args.contract)
    from_run, from_stage = resolve_resume(args, contract)
    policy = Policy(contract.access, contract.path.parent, variables(args.var))
    run_id = f"{contract.target}-{time.strftime('%Y%m%d-%H%M%S')}-{secrets.token_hex(3)}"
    run_dir = Path(args.out).resolve() if args.out else ROOT / "runs" / run_id
    run_dir.mkdir(parents=True, exist_ok=False)
    (run_dir / "contract.md").write_text(contract.text, encoding="utf-8")
    command = "specai run " + str(contract.path)
    journal = Journal(database_path(args), contract.target, command, run_dir)
    metrics = MetricsSampler()
    metrics.start()
    system = {}
    try:
        paths = model_paths(args)
        models = LlamaModels(
            paths["llama"],
            paths["designer"],
            paths["coder"],
            paths["healer"],
            run_dir,
            context=args.context,
            call_timeout=getattr(args, "call_timeout", None) or 240,
        )
        models.progress = journal.progress
        models.metrics = metrics
        toolbox = Toolbox(policy, Recorder(run_dir), run_dir / "workspace", skills_path())
        if from_run is not None:
            copy_workspace(from_run, run_dir)
        started = datetime.now(UTC)
        loop = Loop(
            contract,
            policy,
            toolbox,
            models,
            trace=journal.trace,
            max_output_tokens=getattr(args, "max_output_tokens", None),
            plans_dir=plans_path(),
            reuse_plan=not getattr(args, "fresh_plan", False),
            run_dir=run_dir,
            until=getattr(args, "until", None) or STAGES[-1],
            from_stage=from_stage,
        )
        if from_run is not None:
            loop.restore_checkpoint(load_checkpoint(from_run, contract_sha256=contract.sha256))
            loop.from_stage = from_stage
        requirements = loop.run()
        toolbox.promote_skills()
        for item in requirements:
            journal.trace(
                "decision", "verdict", verdict_sentence(item, loop.scenarios), "", {"reasons": item["reasons"]}
            )
        system = metrics.stop()
        results = build_results(loop, contract, policy, models, run_id, started, requirements, system=system)
        results["dashboard_id"] = journal.id
        if from_run is not None:
            results["from_run"] = str(from_run)
        if getattr(args, "max_output_tokens", None) is not None:
            results["max_output_tokens"] = args.max_output_tokens
        report = write_reports(run_dir, results)
        write_log(run_dir)
        summary = {
            "execution": {
                "passed": results["counts"]["PASS"],
                "scenarios": scenario_tally(loop.scenarios),
            },
            "counts": results["counts"],
            "report": str(report),
            "framework": results.get("framework"),
            "completed_stage": results.get("completed_stage"),
            "until": results.get("until"),
        }
        compact = dashboard_system(system)
        if compact:
            summary["system"] = compact
        gaps = qualification_gaps(requirements, loop.scenarios)
        if gaps:
            summary["coverage_gaps"] = gaps
        journal.finish(run_status(results), summary)
    except ProbeError as error:
        system = system or metrics.stop()
        journal.finish("ERROR", error=str(error), summary={"system": dashboard_system(system)} if system else None)
        write_log(run_dir)
        print(str(error), file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        system = system or metrics.stop()
        journal.finish(
            "CANCELLED", error="interrupted", summary={"system": dashboard_system(system)} if system else None
        )
        write_log(run_dir)
        raise
    except Exception as error:
        system = system or metrics.stop()
        journal.finish("ERROR", error=str(error), summary={"system": dashboard_system(system)} if system else None)
        write_log(run_dir)
        raise
    token_rows = (results.get("model_calls") or {}).get("by_phase") or []
    print(
        json.dumps(
            {
                "run_id": run_id,
                "dashboard_id": journal.id,
                "framework": results.get("framework"),
                "qualified": results["qualified"],
                "counts": results["counts"],
                "completed_stage": results.get("completed_stage"),
                "until": results.get("until"),
                "report": str(report),
                "completion_tokens": (results.get("model_calls") or {}).get("completion_tokens"),
                "token_usage": token_rows,
            },
            indent=2,
        )
    )
    # Early stop is success for the requested slice; qualification still gates full heal runs.
    if (results.get("until") or STAGES[-1]) != STAGES[-1]:
        return 0
    return 0 if results["qualified"] else 1


def check(args) -> int:
    contract = load_contract(args.contract)
    policy = Policy(contract.access, contract.path.parent, variables(args.var))
    print(
        json.dumps(
            {"target": contract.target, "requirements": list(contract.requirements), "policy": policy.summary()},
            indent=2,
        )
    )
    return 0


def serve(args) -> int:
    from .dashboard import serve as serve_dashboard

    serve_dashboard(database_path(args), args.port)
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
        command.add_argument(
            "--var", action="append", metavar="NAME=VALUE", help="override a policy variable declared in the contract"
        )
        if name == "run":
            command.add_argument("--out", help="run directory (default: runs/<run-id>)")
            command.add_argument("--llama")
            command.add_argument("--designer")
            command.add_argument("--coder")
            command.add_argument("--healer")
            command.add_argument("--planner", help="alias for --designer")
            command.add_argument("--reviewer", help="alias for --healer")
            command.add_argument("--context", type=int, default=16384)
            command.add_argument(
                "--max-output-tokens",
                type=int,
                default=None,
                help="override every phase output budget; 0 uses the context window (effectively uncapped)",
            )
            command.add_argument(
                "--fresh-plan",
                action="store_true",
                help="ignore any design-approved plan cache and regenerate probe/plan/design-review",
            )
            command.add_argument(
                "--until",
                choices=STAGES,
                default=STAGES[-1],
                help="stop after this stage (probe, plan, design-review, code, execute, heal)",
            )
            command.add_argument(
                "--from-run",
                type=Path,
                metavar="DIR",
                help="resume after checkpoint.json in DIR (writes a new run directory)",
            )
            command.add_argument(
                "--call-timeout",
                type=int,
                default=240,
                help="HTTP timeout in seconds for each model call (raise for slow models like gpt-oss-20b)",
            )
            command.add_argument("--db", type=Path, help="results database the dashboard reads")
    regenerate = commands.add_parser("report", help="regenerate report.html from results.json")
    regenerate.add_argument("run")
    dashboard = commands.add_parser("serve", help="serve the local results dashboard")
    dashboard.add_argument("--db", type=Path, help="results database to serve")
    dashboard.add_argument("--port", type=int, default=18766)
    args = parser.parse_args(argv)
    handlers = {"check": check, "run": run, "report": report, "serve": serve}
    try:
        return handlers[args.command](args)
    except KeyboardInterrupt:
        print("error: interrupted", file=sys.stderr)
        return 130
    except (ContractError, PolicyError, ModelError, CheckpointError, OSError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 2
