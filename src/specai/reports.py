"""Shared HTML report for a completed run."""

import json
import re
from html import escape
from urllib.parse import quote

from .failure_details import failure_details
from .results import unpack

_PLAIN = re.compile(r"[A-Za-z0-9_./:@?&=%+\-#]*")
_KEY = re.compile(r"[A-Za-z_][A-Za-z0-9_-]*")
_RESERVED = re.compile(r"(?i)(true|false|null|yes|no|on|off|~)")
_NUMBER = re.compile(r"-?\d+(\.\d+)?")


def format_detail(value, indent: int = 0) -> str:
    """YAML-style text for a report detail, with multiline strings kept as lines."""
    return _yaml(value, indent)


def _plain(value: str) -> str:
    if value == "" or value.startswith("-") or _RESERVED.fullmatch(value) or _NUMBER.fullmatch(value):
        return json.dumps(value, ensure_ascii=False)
    if _PLAIN.fullmatch(value):
        return value
    return json.dumps(value, ensure_ascii=False)


def _yaml(value, indent: int) -> str:
    pad = " " * indent
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, str):
        if "\n" in value:
            lines = value.split("\n")
            if lines[-1] == "":
                lines = lines[:-1]
            return "|\n" + "\n".join(pad + "  " + line for line in lines)
        return _plain(value)
    if isinstance(value, list):
        if not value:
            return "[]"
        rows = []
        child_pad = " " * (indent + 2)
        for item in value:
            rendered = _yaml(item, indent + 2)
            lines = rendered.split("\n")
            if lines[0].startswith(child_pad):
                first = pad + "- " + lines[0][len(child_pad) :]
            else:
                first = pad + "- " + lines[0]
            rows.append("\n".join([first, *lines[1:]]))
        return "\n".join(rows)
    if isinstance(value, dict):
        if not value:
            return "{}"
        rows = []
        for key, item in value.items():
            name = key if isinstance(key, str) and _KEY.fullmatch(key) else json.dumps(str(key), ensure_ascii=False)
            rendered = _yaml(item, indent + 2)
            if "\n" in rendered and not rendered.startswith("|"):
                rows.append(f"{pad}{name}:\n{rendered}")
            else:
                rows.append(f"{pad}{name}: {rendered}")
        return "\n".join(rows)
    return json.dumps(value, ensure_ascii=False, default=str)


def render(db, run, link_prefix=""):
    run = unpack(run)
    run_id = run["id"]
    name = run.get("name", run["target"])
    cases = [
        unpack(row) for row in db.execute("SELECT * FROM cases WHERE run_id=? ORDER BY started_at, rowid", (run_id,))
    ]
    failure = failure_details(db, run, cases)
    decisions = db.execute("SELECT * FROM events WHERE run_id=? AND kind='decision' ORDER BY id", (run_id,)).fetchall()

    def link(path):
        return link_prefix + quote(path)

    def e(value):
        return escape(str(value), quote=True)

    def details(value):
        return f"<pre>{e(format_detail(value))}</pre>"

    summary = run["summary"] or {}
    comparison = summary.get("comparison")
    comparison_html = ""
    if comparison:
        result = "Execution parity" if comparison["execution_parity"] else "Execution differences"
        rows = []
        for name, item in {**comparison["requirements"], **comparison["faults"]}.items():
            rows.append(f"<tr><td>{e(name)}</td><td>{e(item['baseline'])}</td><td>{e(item['generated'])}</td></tr>")
        comparison_html = (
            f"<h2>Baseline comparison</h2><p>{e(result)} · Baseline "
            f"{e(comparison['baseline_run_id'])}</p>"
            "<table><thead><tr><th>Check</th><th>Baseline</th><th>Generated</th>"
            "</tr></thead><tbody>" + "".join(rows) + "</tbody></table>"
        )
    execution = summary.get("execution", {})
    checks = execution.get(
        "passed",
        sum(case["status"] == "PASS" and case["phase"] in {"normal", "generated", "live", "replay"} for case in cases),
    )
    counts = f"{checks} scenarios passed"
    scenarios = execution.get("scenarios")
    if scenarios:
        counts = (
            f"{checks}/{execution['required']} requirements passed clean execution"
            f" · {scenarios['passed']}/{scenarios['planned']} planned scenarios passed"
        )
        if scenarios["exploratory"]:
            counts += f" · {scenarios['exploratory']} exploratory ideas"
    if execution.get("faults_total"):
        counts += f" · {execution['faults_detected']}/{execution['faults_total']} fault probes detected"
    if summary.get("coverage_gaps"):
        counts += f" · {len(summary['coverage_gaps'])} requirements with coverage gaps"

    def case_failure(item):
        step = item.get("step")
        label = f"Step {step} · " if isinstance(step, int) else ""
        label += item["headline"]
        evidence = item.get("evidence")
        context = []
        if item.get("event_id"):
            context.append(f"<p>Event {e(item['event_id'])}</p>")
        if evidence and evidence != item["headline"]:
            context.append(f"<pre>{e(evidence)}</pre>")
        if item.get("expected") is not None or item.get("observed") is not None:
            values = {key: item[key] for key in ("match", "expected", "observed") if key in item}
            context.append(details(values))
        return (
            f"<details><summary>{e(label)}</summary>{''.join(context)}</details>" if context else f"<p>{e(label)}</p>"
        )

    case_rows = []
    for case in cases:
        evidence = case["detail"].get("screenshot")
        links = [f'<a href="{e(link(case["log"]))}">Execution log</a>']
        if evidence:
            links.append(f'<a href="{e(link(evidence))}">Screenshot</a>')
        for item in case["detail"].get("evidence", []):
            path = "tab5-run/" + item["path"]
            links.append(f'<a href="{e(link(path))}">{e(item["direction"])}</a>')
        description = case["detail"].get("description")
        tested = f"<br><small>{e(description)}</small>" if description else ""
        case_reasons = "".join(case_failure(item) for item in case.get("failures", ()))
        case_rows.append(
            f"<tr><td>{e(case['case_id'])}</td><td>{e(case['requirement'])}{tested}</td>"
            f"<td>{e(case['phase'])}</td><td>{e(case['status'])}</td>"
            f"<td>{case_reasons}{' · '.join(links)}</td></tr>"
        )
    decision_rows = [
        f"<details><summary>{e(row['phase'])} · {e(row['message'])}</summary>"
        f"{details(json.loads(row['detail']))}</details>"
        for row in decisions
    ]
    failure_rows = []
    for item in failure["reasons"]:
        affected = ", ".join(f"{case['case_id']} ({case['phase']})" for case in item.get("cases", ()))
        reference = f"Event {item['event_id']}" if item.get("event_id") else ""
        context = f"<br><small>{e(affected or reference)}</small>" if affected or reference else ""
        failure_rows.append(f"<li><strong>{e(item['category'])}</strong> · {e(item['headline'])}{context}</li>")
    failure_title = "Why the run stopped" if run["status"] == "CANCELLED" else "Why the run failed"
    failure_html = f"<h2>{failure_title}</h2><ul>" + "".join(failure_rows) + "</ul>" if failure_rows else ""
    analysis = failure["analysis"]
    if analysis:
        citations = ", ".join(map(str, analysis["event_ids"]))
        failure_html += (
            f"<h2>Local model analysis</h2><p>{e(analysis['assessment'])}</p>"
            f"<p><strong>Next check</strong> · {e(analysis['next_check'])}</p>"
            f"<p><small>{e(analysis['model'])} · Evidence events {e(citations)}</small></p>"
        )
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<title>{e(name)} · Run report</title>
<style>:root{{color-scheme:dark;--bg:#101319;--panel:#181d26;--line:#2f3849;--ink:#eff3fb;--dim:#a3b0c4;--blue:#a1bcff;--pass:#a1ebc3;--fail:#ffb3b9}}
body{{font:16px/1.5 "Segoe UI",system-ui,sans-serif;color:var(--ink);background:radial-gradient(ellipse at top right,#1b2333 0%,var(--bg) 54%) fixed;margin:0}}
main{{max-width:980px;margin:2rem auto;padding:0 1.5rem 3rem}}h1{{margin-bottom:.4rem}}
h2{{margin-top:2rem}}table{{border-collapse:collapse;width:100%}}
th,td{{padding:.7rem;border-bottom:1px solid var(--line);text-align:left;vertical-align:top}}
th{{color:var(--dim)}}p{{line-height:1.6}}a{{color:var(--blue)}}
pre{{white-space:pre-wrap;overflow-wrap:anywhere;background:#111722;border:1px solid var(--line);border-radius:7px;padding:1rem;color:#d9e1ee}}
details{{border-bottom:1px solid var(--line);padding:.65rem 0}}summary{{cursor:pointer}}small{{color:var(--dim)}}</style>
</head><body><main><p>SpecAI Runner · Run report</p>
<h1>{e(name)} · {e(run["status"])}</h1>
<p>{e(counts)}</p>
<p>{e(run["command"])} / {e(run["mode"])} · {e(run["started_at"])} to {e(run["ended_at"] or "in progress")}<br>
Run {e(run_id)} · <a href="{e(link("run.jsonl"))}">Run log</a></p>
{failure_html}
<h2>Test executions</h2>
<table><thead><tr><th>Test</th><th>Requirement</th><th>Phase</th><th>Result</th><th>Evidence</th></tr></thead>
<tbody>{"".join(case_rows) or '<tr><td colspan="5">No test executions recorded.</td></tr>'}</tbody></table>
{comparison_html}
<h2>Decisions</h2>{"".join(decision_rows) or "<p>No decisions recorded.</p>"}
<h2>Result data</h2>{details(summary) if summary else "<p>No qualification result was produced.</p>"}
</main></body></html>"""
