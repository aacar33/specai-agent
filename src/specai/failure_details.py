"""Project recorded failure evidence into run and test explanations."""

import json
import re

from .results import unpack

FAILED_CASES = {"FAIL", "ERROR", "BLOCKED", "MISSED", "CANCELLED", "SKIPPED"}
FAILED_RUNS = {"FAIL", "ERROR", "CANCELLED"}
ANSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")


def explanation(event, detail):
    fault = detail.get("failure") or {}
    check = detail.get("assertion") or {}
    kind = fault.get("kind") or detail.get("failure_kind") or detail.get("kind")
    reason = (
        fault.get("message") or fault.get("error") or detail.get("error") or check.get("diagnostic") or event["message"]
    )
    reason = ANSI.sub("", reason).strip()
    step = detail.get("step", fault.get("step"))
    expected = fault.get("expected", detail.get("expected"))
    observed = fault.get("actual", fault.get("observed", detail.get("actual", detail.get("observed"))))
    if "rows" in detail:
        observed = detail["rows"]
    code = re.search(r"net::ERR_NAME_NOT_RESOLVED at (\S+)", reason)
    if code:
        category = "DNS / navigation"
        headline = f"The browser could not resolve the hostname for {code[1]}. Navigation stopped before the requirement assertions."
    elif expected is not None or kind == "assertion" or check:
        category = "Assertion mismatch"
        headline = "The recorded result did not satisfy the test assertion."
    elif kind in {"setup", "environment", "execution", "action"} or detail.get("error"):
        category = "Execution"
        headline = reason.splitlines()[0] if reason else event["message"]
    else:
        category = "Test outcome"
        headline = reason.splitlines()[0] if reason else event["message"]
    result = {
        "event_id": event["id"],
        "category": category,
        "headline": headline,
        "evidence": reason,
        "step": step,
        "expected": expected,
        "observed": observed,
    }
    if detail.get("match"):
        result["match"] = detail["match"]
    return result


def failure_details(db, run, cases):
    failures = {}
    run_reasons = []
    run_failed = run["status"] in FAILED_RUNS
    if not run_failed and not any(case["status"] in FAILED_CASES for case in cases):
        return {"reasons": [], "analysis": None}

    events = db.execute(
        """SELECT * FROM events WHERE run_id=? AND kind IN ('step_end', 'case_end', 'error', 'decision', 'run_end')
           ORDER BY id""",
        (run["id"],),
    )
    steps, endings, errors, rejected = {}, {}, [], []
    run_end_id = None
    for raw in events:
        event = unpack(raw)
        key = (event["phase"], event["case_id"])
        detail = event["detail"]
        if event["kind"] == "step_end" and detail.get("status") in FAILED_CASES:
            assertions = [
                item for item in detail.get("assertions", []) if item.get("passed") is False and "origin" in item
            ]
            if assertions:
                for item in assertions:
                    origin = item["origin"]
                    location = origin.get("member") or origin.get("file") or origin.get("endpoint")
                    field = item["field"] or "selected text"
                    error = item["status"] == "ERROR"
                    evidence = {k: item[k] for k in ("source_observation", "capability_output", "origin") if k in item}
                    steps.setdefault(key, []).append(
                        {
                            "event_id": event["id"],
                            "step": detail.get("step"),
                            "category": "Capability error" if error else "Assertion mismatch",
                            "headline": f"{location} ({field}): {item['reason']}",
                            "evidence": json.dumps(evidence, ensure_ascii=False),
                            "expected": item["expected"],
                            "observed": item.get("observed"),
                            "match": item["match"],
                        }
                    )
            else:
                steps.setdefault(key, []).append(explanation(event, detail))
        elif event["kind"] == "case_end":
            endings[key] = explanation(event, detail)
        elif event["kind"] == "error":
            errors.append(explanation(event, detail))
        elif event["kind"] == "run_end":
            run_end_id = event["id"]
        elif detail.get("accepted") is False or detail.get("gaps"):
            rejected.append(event)

    for case in cases:
        if case["status"] not in FAILED_CASES:
            continue
        key = (case["phase"], case["case_id"])
        reasons = steps.get(key)
        if not reasons and key in endings:
            reasons = [endings[key]]
        case["failures"] = reasons or [
            {
                "event_id": None,
                "category": "Execution interrupted",
                "headline": run["error"] or "Execution ended without a recorded case result.",
            }
        ]
        for reason in case["failures"]:
            group = (reason["category"], reason["headline"])
            failures.setdefault(group, []).append(
                {"case_id": case["case_id"], "phase": case["phase"], "event_id": reason["event_id"]}
            )

    if run_failed:
        if run["error"]:
            run_reasons.append(
                {
                    "category": "Run error",
                    "headline": run["error"],
                    "event_id": errors[-1]["event_id"] if errors else run_end_id,
                }
            )
        for (category, headline), cases_in_group in failures.items():
            run_reasons.append(
                {
                    "category": category,
                    "headline": headline,
                    "cases": list({(row["phase"], row["case_id"]): row for row in cases_in_group}.values()),
                }
            )
        summary = run["summary"] or {}
        failed_requirements = {case["requirement"] for case in cases if case.get("failures")}
        for requirement, gaps in (summary.get("coverage_gaps") or {}).items():
            if requirement in failed_requirements:
                continue
            decision = next(
                (event for event in reversed(rejected) if event["detail"].get("requirement") == requirement), None
            )
            messages = [
                "The local model reached its output limit before it completed its response"
                if gap == "Onboarding generation ended with length"
                else gap
                for gap in gaps
            ]
            gap_text = " ".join(gap if gap.endswith((".", "?", "!")) else gap + "." for gap in messages)
            stage = f" · {decision['phase']}" if decision and decision["phase"] else ""
            run_reasons.append(
                {
                    "category": "Qualification gap",
                    "headline": f"{requirement}{stage} · {gap_text}",
                    "event_id": decision["id"] if decision else None,
                }
            )
        execution = summary.get("execution") or {}
        total, detected = execution.get("faults_total"), execution.get("faults_detected", 0)
        if total and detected < total:
            run_reasons.append(
                {
                    "category": "Missed fault probes",
                    "headline": f"Only {detected} of {total} fault probes were detected.",
                }
            )
        if not run_reasons:
            decision = rejected[-1] if rejected else None
            run_reasons.append(
                {
                    "category": "Run outcome",
                    "headline": decision["message"]
                    if decision
                    else "The runner recorded no more specific failure reason.",
                    "event_id": decision["id"] if decision else run_end_id,
                }
            )

    analysis = db.execute("SELECT report FROM failure_analyses WHERE run_id=?", (run["id"],)).fetchone()
    return {"reasons": run_reasons, "analysis": json.loads(analysis["report"]) if analysis else None}
