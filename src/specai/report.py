"""Canonical JSON results and an offline HTML view rendered from them."""

from __future__ import annotations

import json
from html import escape
from pathlib import Path

VERDICT_CLASS = {"PASS": "pass", "FAIL": "fail", "INCONCLUSIVE": "warn", "ERROR": "fail", "NOT_RUN": "warn"}


def _e(value) -> str:
    return escape(value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, default=str), quote=True)


def _badge(value) -> str:
    return f'<span class="badge {VERDICT_CLASS.get(value, "")}">{_e(value)}</span>'


def _list(items) -> str:
    return "<ul>" + "".join(f"<li>{_e(item)}</li>" for item in items) + "</ul>" if items else ""


def _assertions(rows) -> str:
    if not rows:
        return ""
    body = "".join(
        "<tr>"
        f"<td>{row['number']}</td><td>{_e(row['clause'])}</td><td>step {row['step']} · {_e(row['field'])} · "
        f"{_e(row['extract']['kind'])} {_e(row['extract']['arg'])}</td><td>{_e(row['compare'])}</td>"
        f"<td><code>{_e(row['expected'])}</code> <small>({_e(row['basis'])})</small></td>"
        f"<td><code>{_e(row.get('actual'))}</code>{'<br><small>' + _e(row['error']) + '</small>' if row.get('error') else ''}</td>"
        f"<td>{_badge('PASS' if row['passed'] else 'FAIL')}</td>"
        "</tr>" for row in rows
    )
    return ("<table><thead><tr><th>#</th><th>Clause</th><th>Reads</th><th>Compare</th><th>Expected</th>"
            f"<th>Observed</th><th>Result</th></tr></thead><tbody>{body}</tbody></table>")


def _draft(test) -> str:
    if not test:
        return ""
    steps = "".join(f"<li><code>{_e(step['tool'])}</code> <code>{_e(step['args'])}</code></li>" for step in test["steps"])
    rows = [{**assertion, "number": index, "actual": None, "error": None, "passed": None}
            for index, assertion in enumerate(test["assertions"], 1)]
    body = "".join(
        "<tr>"
        f"<td>{row['number']}</td><td>{_e(row['clause'])}</td><td>{_e(row['quote'])}</td>"
        f"<td>step {row['step']} · {_e(row['field'])} · {_e(row['extract']['kind'])} {_e(row['extract']['arg'])}</td>"
        f"<td>{_e(row['compare'])}</td><td><code>{_e(row['expected'])}</code> <small>({_e(row['basis'])})</small></td>"
        "</tr>" for row in rows
    )
    table = ("<table><thead><tr><th>#</th><th>Clause</th><th>Contract quote</th><th>Reads</th><th>Compare</th>"
             f"<th>Expected</th></tr></thead><tbody>{body}</tbody></table>")
    return f"<p><b>Generated test</b></p><ol>{steps}</ol>{table}"


def _plan(results) -> str:
    scenarios = {}
    for scenario in results["scenarios"]:
        for clause_id in scenario["clauses"]:
            scenarios.setdefault(clause_id, []).append(f"{scenario['id']} {scenario['title']}")
    rows = "".join(
        f"<tr><td>{_e(item['id'])}</td><td>{_e(clause['id'])}</td><td>{_e(clause['quote'])}</td>"
        f"<td>{_e('; '.join(scenarios.get(clause['id'], [])))}</td></tr>"
        for item in results["requirements"] for clause in item["clauses"]
    )
    if not rows:
        return "<p>No clauses were planned.</p>"
    return ("<table><thead><tr><th>Requirement</th><th>Clause</th><th>Quote</th><th>Scenarios</th></tr></thead>"
            f"<tbody>{rows}</tbody></table>")


def _scenario(scenario) -> str:
    final = scenario["final"]
    parts = [f'<details class="scenario"><summary>{_badge(final["status"])} <b>{_e(scenario["id"])}</b> '
             f'{_e(scenario["requirement"])} · {_e(scenario["title"])} <small>({_e(scenario["kind"])})</small></summary>',
             f"<p>{_e(scenario['situation'])}</p>", _draft(scenario.get("test"))]
    review = scenario.get("review")
    if review:
        parts.append(f"<p><b>Review:</b> {'approved' if review['approved'] else 'rejected'} "
                     f"<small>({_e(review['source'])})</small></p>" + _list(review["feedback"]))
    if scenario.get("revised"):
        parts.append("<p><small>Revised once after review feedback.</small></p>")
    execution = scenario.get("execution")
    if execution:
        steps = "".join(f"<li><code>{_e(step['call'])}</code> {_e(step['tool'])} <code>{_e(step['args'])}</code></li>"
                        for step in execution["steps"])
        parts.append(f"<p><b>Steps</b></p><ol>{steps}</ol>")
        if execution["error"]:
            parts.append(f"<p><b>Execution error:</b> {_e(execution['error'])}</p>")
        parts.append(_assertions(execution["assertions"]))
    if scenario.get("triage"):
        parts.append(f"<p><b>Triage:</b> {_e(scenario['triage']['category'])}. {_e(scenario['triage']['reason'])}</p>")
    repair = scenario.get("repair")
    if repair:
        parts.append("<p><b>Repair:</b> " + _e(repair.get("rejected") or "drafted") + "</p>")
        if repair.get("review"):
            parts.append(_list(repair["review"]["feedback"]))
        if repair.get("execution"):
            parts.append(f"<p>Repaired run: {_badge(repair['execution']['status'])}</p>"
                         + _assertions(repair["execution"]["assertions"]))
        if repair.get("triage"):
            parts.append(f"<p><b>Repair triage:</b> {_e(repair['triage']['category'])}. "
                         f"{_e(repair['triage']['reason'])}</p>")
    parts.append("</details>")
    return "".join(parts)


def render_html(results: dict) -> str:
    rows = "".join(
        f"<tr><td><b>{_e(item['id'])}</b></td><td>{_badge(item['verdict'])}</td><td>{_e(item['text'])}"
        + "".join(f"<div class='clause'>{'✔' if c['verified'] else '✘'} {_e(c['id'])}: {_e(c['quote'])}</div>"
                  for c in item["clauses"])
        + f"</td><td>{_list(item['reasons'])}</td></tr>"
        for item in results["requirements"]
    )
    scenarios = "".join(_scenario(scenario) for scenario in results["scenarios"])
    interface = results["interface"]
    operations = "".join(f"<li><b>{_e(op['name'])}</b> ({_e(op['tool'])}): {_e(op['how'])}</li>"
                         for op in interface.get("operations", []))
    probes = "".join(f"<li><code>{_e(p.get('call', '-'))}</code> {_e(p['tool'])} <code>{_e(p['args'])}</code>"
                     + (f" — error: {_e(p['error'])}" if p.get("error") else "") + "</li>"
                     for p in results["probes"])
    calls = results["model_calls"]
    counts = " · ".join(f"{_e(key)}: {value}" for key, value in results["counts"].items())
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>{_e(results['target'])} · {_e(results['run_id'])}</title>
<style>
body {{ font: 14px/1.45 system-ui, sans-serif; margin: 2rem auto; max-width: 1200px; color: #1f2328; padding: 0 1rem; }}
table {{ border-collapse: collapse; width: 100%; margin: .5rem 0 1rem; }}
th, td {{ border: 1px solid #d0d7de; padding: .4rem .5rem; text-align: left; vertical-align: top; }}
th {{ background: #f6f8fa; }}
.badge {{ display: inline-block; padding: 0 .45rem; border-radius: 1rem; font-weight: 600; font-size: 12px; background: #eaeef2; }}
.pass {{ background: #dafbe1; color: #116329; }} .fail {{ background: #ffebe9; color: #a40e26; }}
.warn {{ background: #fff8c5; color: #7d4e00; }}
.clause {{ color: #57606a; font-size: 12px; }}
details.scenario {{ border: 1px solid #d0d7de; border-radius: 6px; padding: .5rem .8rem; margin: .5rem 0; }}
code {{ overflow-wrap: anywhere; }}
</style></head><body>
<h1>{_e(results['target'])} {_badge('PASS' if results['qualified'] else 'FAIL')}</h1>
<p>Run <code>{_e(results['run_id'])}</code> · {_e(results['started_at'])} · {results['seconds']} s · {counts}</p>
<p>Contract <code>{_e(results['contract']['path'])}</code> · SHA-256 <code>{_e(results['contract']['sha256'])}</code></p>
<h2>Requirements</h2>
<table><thead><tr><th>ID</th><th>Verdict</th><th>Requirement and clauses</th><th>Reasons</th></tr></thead>
<tbody>{rows}</tbody></table>
<h2>Plan</h2>{_plan(results)}
<h2>Scenarios</h2>{scenarios or '<p>No scenarios were planned.</p>'}
<h2>Discovered interface</h2><p>{_e(interface.get('summary', ''))}</p><ul>{operations}</ul>
{('<p><b>Unknowns</b></p>' + _list(interface.get('unknowns', []))) if interface.get('unknowns') else ''}
<h2>Probe calls</h2><ol>{probes}</ol>
<h2>Models</h2><p>{calls['count']} model calls · {calls['seconds']} s of inference · {_e(results['models'])}</p>
<p>Evidence log: <a href="evidence.jsonl">evidence.jsonl</a> · model calls in <code>model-calls/</code></p>
</body></html>
"""


def write_reports(run_dir: Path, results: dict) -> Path:
    (run_dir / "results.json").write_text(json.dumps(results, indent=2, ensure_ascii=False, default=str) + "\n",
                                          encoding="utf-8")
    report = run_dir / "report.html"
    report.write_text(render_html(results), encoding="utf-8")
    return report
