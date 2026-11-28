"""Canonical JSON results and an offline HTML view rendered from them."""

from __future__ import annotations

import json
from html import escape
from pathlib import Path

VERDICT_WORD = {"PASS": "Passed", "FAIL": "Failed", "INCONCLUSIVE": "Not decided", "ERROR": "Error",
                "NOT_RUN": "Not run"}
VERDICT_CLASS = {"PASS": "pass", "FAIL": "fail", "INCONCLUSIVE": "warn", "ERROR": "fail", "NOT_RUN": "warn"}
FIELDS = {"stdout": "standard output", "stderr": "standard error", "exit_code": "the exit code",
          "content": "the file contents"}
VERBS = {"equals": "equal", "contains": "contain", "not_contains": "not contain", "matches": "match",
         "type": "have type"}


def _e(value) -> str:
    return escape(value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, default=str), quote=True)


def _badge(value) -> str:
    word = VERDICT_WORD.get(value, value if isinstance(value, str) else str(value))
    return f'<span class="badge {VERDICT_CLASS.get(value, "")}">{_e(word)}</span>'


def _first_sentence(text: str, limit: int = 360) -> str:
    text = " ".join(str(text or "").split())
    if not text:
        return "No reason was recorded."
    for mark in (". ", "? ", "! "):
        index = text.find(mark)
        if 20 <= index <= limit:
            return text[:index + 1]
    if len(text) <= limit:
        return text
    return text[:limit].rsplit(" ", 1)[0] + "…"


def plain_problem(text: str) -> str:
    """Turn a framework or reviewer note into one sentence a person can read."""
    raw = " ".join(str(text or "").split())
    if "is not a line number" in raw:
        return "A line to read was not given as a line number, so the test could not be read."
    if "quote must be an exact" in raw:
        return "A quote in the test is not a continuous span of the requirement."
    if "appears nowhere in the requirement" in raw:
        return _first_sentence(raw)
    return _first_sentence(raw)


def format_value(value) -> str:
    if value is None:
        return "nothing"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, str):
        if value.endswith("\n") and value.count("\n") == 1:
            return f"{value[:-1]} followed by a newline"
        if "\n" in value:
            return " / ".join(line for line in value.split("\n") if line)
        return value
    return json.dumps(value, ensure_ascii=False)


def _code(value) -> str:
    return f"<code>{_e(format_value(value))}</code>"


def read_phrase(assertion) -> str:
    field = FIELDS.get(assertion.get("field"), str(assertion.get("field") or "the result"))
    extract = assertion.get("extract") or {}
    kind = extract.get("kind") or "whole"
    arg = str(extract.get("arg") or "")
    if kind == "line" and arg:
        which = {"1": "the first line", "2": "the second line", "-1": "the last line"}.get(arg, f"line {arg}")
        return f"{which} of {field}"
    if kind == "trimmed":
        return f"{field} with surrounding whitespace removed"
    if kind == "regex" and arg:
        return f"the text of {field} matching {arg}"
    if kind in {"json_pointer", "json_count"} and arg:
        return f"{field} at {arg}"
    return field


def expectation(assertion) -> str:
    verb = VERBS.get(assertion.get("compare"), str(assertion.get("compare") or "match"))
    return f"Expect {read_phrase(assertion)} to {verb} {format_value(assertion.get('expected'))}."


def observation(assertion) -> str:
    if assertion.get("error"):
        return str(assertion["error"])
    if assertion.get("passed") is None or "actual" not in assertion:
        return ""
    actual = format_value(assertion.get("actual"))
    if assertion.get("passed"):
        return f"It was {actual}."
    return f"It was {actual}, which does not match."


def action(step) -> str:
    tool = step.get("tool")
    args = step.get("args") or {}
    if not isinstance(args, dict):
        return f"Call {tool}."
    if tool == "run_process":
        command = args.get("args") or []
        rendered = " ".join(str(part) for part in command) if isinstance(command, list) else str(command)
        extra = f", with input from {args['stdin_fixture']}" if args.get("stdin_fixture") else ""
        return f"Run the product as {rendered}{extra}."
    if tool == "read_file":
        return f"Read {args.get('path')}."
    if tool == "list_files":
        path = args.get("path") or "."
        where = "the working directory" if path in {".", ""} else str(path)
        return f"List the files in {where}."
    if tool == "http_request":
        return f"Send {args.get('method') or 'GET'} {args.get('url')}."
    if tool == "sqlite_query":
        return f"Query {args.get('sql')}."
    return f"Call {tool}."


def _owned(requirement, scenarios):
    return [scenario for scenario in scenarios if scenario.get("requirement") == requirement]


def _accepted(scenarios):
    return [scenario for scenario in scenarios if (scenario.get("review") or {}).get("approved")]


def _final(scenario):
    return scenario.get("final") or {}


def outcome(scenario) -> str:
    final = _final(scenario)
    status = final.get("status")
    if status == "PASS" and final.get("repaired"):
        return "Passed after the test was corrected."
    if status == "PASS":
        return "Passed."
    if status == "FAIL" and final.get("category") == "product_defect":
        missed = next((item for item in final.get("assertions") or [] if item.get("passed") is False), None)
        if missed:
            return (f"Failed. {read_phrase(missed).capitalize()} was {format_value(missed.get('actual'))}; "
                    f"the contract requires {format_value(missed.get('expected'))}. This is a product defect.")
        return "Failed. Classified as a product defect."
    if status == "FAIL" and final.get("category") == "test_error":
        return "Failed because of a mistake in the test."
    if status == "FAIL":
        return "Failed, and the cause was not settled."
    if status == "NOT_RUN":
        return "Not run."
    if status == "ERROR":
        return "Stopped because the run itself failed."
    return VERDICT_WORD.get(status, status or "No result.")


def scenario_description(scenario) -> str:
    """One or two sentences for a dashboard row."""
    title = scenario.get("title") or scenario.get("id") or "Test"
    text = outcome(scenario)
    if _final(scenario).get("status") == "NOT_RUN":
        why = plain_problem(_final(scenario).get("reason") or "")
        return f"{title}. Not run. {why}"
    return f"{title}. {text}"


def requirement_lead(item, scenarios) -> str:
    verdict = item.get("verdict")
    own = _owned(item.get("id"), scenarios)
    if verdict == "FAIL":
        defect = next((scenario for scenario in own if _final(scenario).get("category") == "product_defect"), None)
        if defect:
            return outcome(defect)
        failed = next((scenario for scenario in own if _final(scenario).get("status") == "FAIL"), None)
        if failed:
            return outcome(failed)
        return "Failed."
    if verdict == "PASS":
        if any(_final(scenario).get("repaired") for scenario in own):
            return "Passed. A test failed on its first run, was corrected, and passed when it was run again."
        return "Passed. The accepted tests matched the contract."
    if own and all(_final(scenario).get("status") == "NOT_RUN" for scenario in own):
        return "Not decided. No test was accepted, so nothing was run for this requirement."
    return "Not decided. What ran did not settle this requirement."


def verdict_sentence(item, scenarios) -> str:
    return f"{item['id']}. {requirement_lead(item, scenarios)}"


def qualification_gaps(requirements, scenarios) -> dict[str, list[str]]:
    """Requirements the run did not qualify, in the form the dashboard already shows."""
    gaps = {}
    for item in requirements:
        if item.get("verdict") in {"PASS", "FAIL"}:
            continue
        own = [scenario for scenario in scenarios if scenario.get("requirement") == item.get("id")]
        if own and any((scenario.get("final") or {}).get("status") != "NOT_RUN" for scenario in own):
            text = "This requirement was not qualified. What ran did not settle it."
        else:
            text = "No test was accepted. This requirement was not tested and was not qualified."
        gaps[item["id"]] = [text]
    return gaps


def _clause_lines(item, scenarios) -> list[str]:
    lines = []
    own = _owned(item.get("id"), scenarios)
    for clause in item.get("clauses") or []:
        quote = clause.get("quote") or clause.get("id")
        checks = [(scenario, assertion) for scenario in own
                  for assertion in _final(scenario).get("assertions") or []
                  if assertion.get("clause") == clause.get("id")]
        failed = [(scenario, assertion) for scenario, assertion in checks if assertion.get("passed") is False]
        passed = [(scenario, assertion) for scenario, assertion in checks if assertion.get("passed") is True]
        if failed:
            scenario, assertion = failed[0]
            lines.append(f"“{quote}” did not match in {scenario['id']}. "
                         f"{read_phrase(assertion).capitalize()} was {format_value(assertion.get('actual'))}; "
                         f"the test expected {format_value(assertion.get('expected'))}.")
        elif passed:
            scenario, _assertion = passed[0]
            if _final(scenario).get("status") == "PASS":
                lines.append(f"“{quote}” matched in {scenario['id']}.")
            else:
                lines.append(f"“{quote}” matched in {scenario['id']}. That test still failed on another check.")
        else:
            lines.append(f"“{quote}” was not checked.")
    return lines


def _counts_phrase(counts) -> str:
    parts = []
    for key, word in (("PASS", "passed"), ("FAIL", "failed"), ("INCONCLUSIVE", "was not decided")):
        count = (counts or {}).get(key, 0)
        if count:
            parts.append(f"{count} {word}")
    if not parts:
        return ""
    if len(parts) == 1:
        return parts[0]
    return ", ".join(parts[:-1]) + ", and " + parts[-1]


def pass_rate_sentence(passed: int, ran: int) -> str:
    if ran == 0:
        return "No test ran."
    if passed == ran:
        return f"All {ran} test{'s' if ran != 1 else ''} that ran passed."
    if passed == 0:
        return f"Of the {ran} test{'s' if ran != 1 else ''} that ran, none passed."
    percent = round(100 * passed / ran)
    return f"{passed} of {ran} that ran passed ({percent}%)."


def _did(scenario) -> str:
    repair = (scenario.get("repair") or {}).get("execution") or {}
    execution = scenario.get("execution") or {}
    steps = (repair or execution).get("steps") or (scenario.get("test") or {}).get("steps") or []
    phrases = [action(step).rstrip(".") for step in steps[:2]]
    return " ".join(phrases)


def _note(scenario) -> str:
    final = _final(scenario)
    if final.get("status") == "NOT_RUN":
        why = plain_problem(final.get("reason") or "")
        if why and why != "No reason was recorded.":
            return f"Not run. {why}"
        return "Not run."
    return outcome(scenario)


def results_summary(scenarios, *, link: bool = True) -> str:
    """A tally and one row per test, so pass, fail, and not-run are visible together."""
    scenarios = list(scenarios or [])
    if not scenarios:
        return "<h2>Results</h2><p>No tests were written.</p>"
    statuses = [_final(scenario).get("status") for scenario in scenarios]
    passed = statuses.count("PASS")
    failed = statuses.count("FAIL")
    skipped = statuses.count("NOT_RUN")
    errored = statuses.count("ERROR")
    ran = passed + failed + errored
    test_word = "test" if len(scenarios) == 1 else "tests"
    chips = [
        f"<span><b>{len(scenarios)}</b> {test_word}</span>",
        f"<span class='pass'><b>{passed}</b> passed</span>",
        f"<span class='fail'><b>{failed}</b> failed</span>",
        f"<span class='warn'><b>{skipped}</b> did not run</span>",
    ]
    if errored:
        chips.append(f"<span class='fail'><b>{errored}</b> stopped</span>")
    chips.append(f"<span>{_e(pass_rate_sentence(passed, ran))}</span>")
    rank = {"FAIL": 0, "ERROR": 1, "PASS": 2, "NOT_RUN": 3}
    ordered = sorted(enumerate(scenarios), key=lambda pair: (rank.get(_final(pair[1]).get("status"), 4), pair[0]))
    rows = []
    for _index, scenario in ordered:
        status = _final(scenario).get("status")
        ident = scenario.get("id") or ""
        title = scenario.get("title") or ""
        name = f"<a href='#{_e(ident)}'>{_e(ident)}</a>" if ident and link else _e(ident)
        if title:
            name += f"<div class='meta'>{_e(title)}</div>"
        rows.append("<tr>"
                    f"<td>{_badge(status)}</td>"
                    f"<td>{name}</td>"
                    f"<td>{_e(scenario.get('requirement') or '')}</td>"
                    f"<td>{_e(_did(scenario))}</td>"
                    f"<td>{_e(_note(scenario))}</td></tr>")
    return ("<h2>Results</h2>"
            f"<div class='tally'>{''.join(chips)}</div>"
            "<table><thead><tr><th>Result</th><th>Test</th><th>Requirement</th>"
            "<th>What it did</th><th>Outcome</th></tr></thead>"
            f"<tbody>{''.join(rows)}</tbody></table>")


def _headline(results) -> str:
    total = len(results.get("requirements") or [])
    counts = _counts_phrase(results.get("counts"))
    scope = f" Of {total} requirements, {counts}." if counts and total else ""
    if results.get("qualified"):
        return f"This run met the contract.{scope}"
    return f"This run did not meet the contract.{scope}"


def _duration(seconds) -> str:
    try:
        whole = int(round(float(seconds)))
    except (TypeError, ValueError):
        return str(seconds)
    minutes, rest = divmod(whole, 60)
    if minutes:
        return f"{minutes} min {rest} s"
    return f"{rest} s"


def _check_item(assertion, *, with_result: bool) -> str:
    mark = ""
    if with_result and assertion.get("passed") is False:
        mark = ' class="miss"'
    elif with_result and assertion.get("passed") is True:
        mark = ' class="hit"'
    text = expectation(assertion)
    if with_result:
        seen = observation(assertion)
        if seen:
            text = f"{text} {seen}"
    return f"<li{mark}>{_e(text)}</li>"


def _steps(execution) -> str:
    if not execution:
        return ""
    items = []
    for step in execution.get("steps") or []:
        line = _e(action(step))
        result = step.get("result") if isinstance(step.get("result"), dict) else None
        if result and "exit_code" in result:
            line += f" The exit code was {_code(result.get('exit_code'))}."
            if result.get("stdout"):
                line += f" Output: {_code(result.get('stdout'))}."
            if result.get("stderr"):
                line += f" Error output: {_code(result.get('stderr'))}."
        items.append(f"<li>{line}</li>")
    checks = "".join(_check_item(item, with_result=True) for item in execution.get("assertions") or [])
    body = f"<ol>{''.join(items)}</ol>" if items else ""
    return body + (f"<ul>{checks}</ul>" if checks else "")


def _intended(test) -> str:
    if not test:
        return ""
    steps = "".join(f"<li>{_e(action(step))}</li>" for step in test.get("steps") or [])
    checks = "".join(_check_item(item, with_result=False) for item in test.get("assertions") or [])
    body = f"<ol>{steps}</ol>" if steps else ""
    return body + (f"<ul>{checks}</ul>" if checks else "")


def _why_not(scenario) -> str:
    review = scenario.get("review") or {}
    feedback = [plain_problem(item) for item in review.get("feedback") or []]
    if not feedback:
        feedback = [plain_problem(_final(scenario).get("reason") or "")]
    if scenario.get("revised"):
        opener = "It was rewritten once after the first version was rejected. The rewrite was still not accepted."
    elif review.get("source") == "grounding":
        opener = "It was not accepted, because it did not stay inside the requirement."
    elif review and not review.get("approved"):
        opener = "The reviewer did not accept it."
    else:
        opener = "It was not run."
    shown = "".join(f"<li>{_e(item)}</li>" for item in feedback[:3])
    extra = review.get("feedback") or []
    details = ""
    if extra:
        details = ("<details><summary>Full notes</summary><ul>"
                   + "".join(f"<li>{_e(item)}</li>" for item in extra) + "</ul></details>")
    return f"<p>{opener}</p><ul>{shown}</ul>{details}"


def _requirement(item, scenarios) -> str:
    own = _owned(item.get("id"), scenarios)
    accepted = _accepted(own)
    planned = ", ".join(f"{scenario['id']} {scenario.get('title', '')}".strip() for scenario in accepted) or "none"
    clauses = "".join(f"<li>{_e(line)}</li>" for line in _clause_lines(item, scenarios))
    refused = [scenario["id"] for scenario in own if _final(scenario).get("status") == "NOT_RUN"]
    refused_line = ""
    if refused:
        refused_line = f"<p>Not run: {_e(', '.join(refused))}. A refused draft is not part of the plan.</p>"
    return (f"<article class='requirement'><h3>{_e(item.get('id'))} {_badge(item.get('verdict'))}</h3>"
            f"<p>{_e(requirement_lead(item, scenarios))}</p>"
            f"<p>The contract says: {_e(item.get('text') or '')}</p>"
            f"<p>Accepted tests: {_e(planned)}.</p>"
            f"{'<ul>' + clauses + '</ul>' if clauses else ''}"
            f"{refused_line}</article>")


def _plan(results) -> str:
    rows = []
    scenarios = results.get("scenarios") or []
    for item in results.get("requirements") or []:
        accepted = _accepted(_owned(item.get("id"), scenarios))
        if accepted:
            names = "; ".join(f"{scenario['id']} — {scenario.get('title', '')}. {outcome(scenario)}"
                              for scenario in accepted)
        else:
            names = "No test was accepted, so this requirement was not planned."
        rows.append(f"<tr><td>{_e(item.get('id'))}</td><td>{_e(item.get('text') or '')}</td><td>{_e(names)}</td></tr>")
    if not rows:
        return "<p>No requirements were recorded.</p>"
    return ("<p>Only an accepted test is part of the plan. A draft that was refused was not planned and did not run.</p>"
            "<table><thead><tr><th>Requirement</th><th>What the contract requires</th><th>Plan and result</th></tr></thead>"
            f"<tbody>{''.join(rows)}</tbody></table>")


def _ran(scenario) -> str:
    repair = scenario.get("repair") or {}
    parts = [f"<article class='requirement' id='{_e(scenario.get('id'))}'>"
             f"<h3>{_badge(_final(scenario).get('status'))} "
             f"{_e(scenario.get('id'))} · {_e(scenario.get('title') or '')}</h3>",
             f"<p>For {_e(scenario.get('requirement'))}. This was meant to: {_e(scenario.get('situation') or '')}</p>",
             f"<p>{_e(outcome(scenario))}</p>"]
    if repair.get("execution") and scenario.get("execution"):
        parts.append("<p><b>First run</b></p>" + _steps(scenario["execution"]))
        reason = (scenario.get("triage") or {}).get("reason")
        if reason:
            parts.append(f"<p>That failure was classified as a mistake in the test. {_e(plain_problem(reason))}</p>")
        parts.append("<p><b>Corrected run</b></p>" + _steps(repair["execution"]))
    else:
        execution = scenario.get("execution")
        parts.append(_steps(execution) if execution else _intended(scenario.get("test")))
        reason = (scenario.get("triage") or {}).get("reason")
        if reason:
            parts.append("<details><summary>Recorded explanation</summary>"
                         f"<p>{_e(reason)}</p></details>")
    parts.append("</article>")
    return "".join(parts)


def _skipped(scenario) -> str:
    return (f"<article class='requirement' id='{_e(scenario.get('id'))}'><h3>{_badge('NOT_RUN')} {_e(scenario.get('id'))} · "
            f"{_e(scenario.get('title') or '')}</h3>"
            f"<p>For {_e(scenario.get('requirement'))}. This was meant to: {_e(scenario.get('situation') or '')}</p>"
            f"{_intended(scenario.get('test'))}{_why_not(scenario)}</article>")


def _probe(probe) -> str:
    line = _e(action(probe))
    if probe.get("error"):
        return f"<li>{line} Refused: {_e(probe['error'])}</li>"
    result = probe.get("result") if isinstance(probe.get("result"), dict) else None
    if not result:
        return f"<li>{line}</li>"
    if "stdout" in result:
        extra = f" Exit code {_code(result.get('exit_code'))}."
        if result.get("stdout"):
            extra += f" Output: {_code(result.get('stdout'))}."
        if result.get("stderr"):
            extra += f" Error output: {_code(result.get('stderr'))}."
        return f"<li>{line}{extra}</li>"
    if "content" in result:
        return f"<li>{line} Contents: {_code(result.get('content'))}.</li>"
    if "entries" in result:
        found = ", ".join(str(item) for item in result.get("entries") or []) or "nothing"
        return f"<li>{line} Found {_e(found)}.</li>"
    return f"<li>{line}</li>"


def _interface(interface) -> str:
    if not interface:
        return ""
    operations = "".join(
        f"<li><b>{_e(item.get('name'))}</b>: {_e(item.get('how'))}</li>"
        for item in interface.get("operations") or []
    )
    unknowns = interface.get("unknowns") or []
    unknown = ("<details><summary>Things the probe did not learn</summary><ul>"
               + "".join(f"<li>{_e(item)}</li>" for item in unknowns) + "</ul></details>") if unknowns else ""
    summary = f"<p>{_e(interface.get('summary') or '')}</p>" if interface.get("summary") else ""
    return f"<h2>How the product is used</h2>{summary}<ul>{operations}</ul>{unknown}"


def _models(results) -> str:
    calls = results.get("model_calls") or {}
    models = results.get("models") or {}
    names = []
    for role in ("planner", "reviewer"):
        entry = models.get(role) or {}
        if isinstance(entry, dict) and entry.get("file"):
            names.append(f"{role} {entry['file']}")
    named = f" {' and '.join(names)}." if names else ""
    return (f"<p>{_e(calls.get('count', 0))} model calls, {_e(_duration(calls.get('seconds', 0)))} of inference."
            f"{_e(named)}</p>")


def render_html(results: dict) -> str:
    scenarios = results.get("scenarios") or []
    requirements = "".join(_requirement(item, scenarios) for item in results.get("requirements") or [])
    ran = [scenario for scenario in scenarios if scenario.get("execution") or (scenario.get("repair") or {}).get("execution")]
    skipped = [scenario for scenario in scenarios if _final(scenario).get("status") == "NOT_RUN"]
    ran_html = "".join(_ran(scenario) for scenario in ran) or "<p>Nothing was run.</p>"
    if skipped:
        skipped_html = ("<p>These were written and then refused. They are not part of the plan.</p>"
                        + "".join(_skipped(scenario) for scenario in skipped))
    elif scenarios:
        skipped_html = "<p>Every written test was run.</p>"
    else:
        skipped_html = "<p>No test was written.</p>"
    probes = "".join(_probe(item) for item in results.get("probes") or [])
    probe_block = (f"<details><summary>What the probe saw ({len(results.get('probes') or [])} calls)</summary>"
                   f"<ol>{probes}</ol></details>") if probes else ""
    contract = results.get("contract") or {}
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>{_e(results.get('target'))} · {_e(results.get('run_id'))}</title>
<style>
body {{ font: 16px/1.5 system-ui, sans-serif; margin: 2rem auto; max-width: 980px; color: #1f2328; background: #fff; color-scheme: light; padding: 0 1rem; }}
h1 {{ margin-bottom: .2rem; }}
.lead {{ font-size: 1.15rem; }}
.meta {{ color: #57606a; }}
article.requirement {{ border: 1px solid #d0d7de; border-radius: 8px; padding: .8rem 1rem; margin: .8rem 0; }}
table {{ border-collapse: collapse; width: 100%; margin: .5rem 0 1rem; }}
th, td {{ border: 1px solid #d0d7de; padding: .4rem .5rem; text-align: left; vertical-align: top; }}
th {{ background: #f6f8fa; }}
.badge {{ display: inline-block; padding: 0 .45rem; border-radius: 1rem; font-weight: 600; font-size: 12px; background: #eaeef2; }}
.pass {{ background: #dafbe1; color: #116329; }} .fail {{ background: #ffebe9; color: #a40e26; }}
.warn {{ background: #fff8c5; color: #7d4e00; }}
.tally {{ display: flex; flex-wrap: wrap; gap: .5rem; margin: .4rem 0 1rem; }}
.tally span {{ background: #f6f8fa; border: 1px solid #d0d7de; border-radius: 8px; padding: .35rem .7rem; }}
.tally .pass {{ border-color: #aceebb; }} .tally .fail {{ border-color: #ffcecb; }} .tally .warn {{ border-color: #f8e3a1; }}
td .meta {{ color: #57606a; font-size: 13px; }}
.hit {{ color: #116329; }} .miss {{ color: #a40e26; }}
code {{ overflow-wrap: anywhere; }}
</style></head><body>
<h1>{_e(results.get('target'))}</h1>
<p class="lead">{_e(_headline(results))}</p>
<p class="meta">Run <code>{_e(results.get('run_id'))}</code> · {_e(results.get('started_at'))} · {_e(_duration(results.get('seconds')))}
· contract <code>{_e(contract.get('path'))}</code></p>
{results_summary(scenarios)}
<h2>Requirements</h2>
{requirements or '<p>No requirements were recorded.</p>'}
<h2>Plan</h2>
{_plan(results)}
<h2>What ran</h2>
{ran_html}
<h2>What did not run</h2>
{skipped_html}
{_interface(results.get('interface') or {})}
{probe_block}
<h2>Models</h2>
{_models(results)}
<p class="meta">Evidence log: <a href="evidence.jsonl">evidence.jsonl</a> · model calls in <code>model-calls/</code></p>
</body></html>
"""


def write_reports(run_dir: Path, results: dict) -> Path:
    (run_dir / "results.json").write_text(json.dumps(results, indent=2, ensure_ascii=False, default=str) + "\n",
                                          encoding="utf-8")
    report = run_dir / "report.html"
    report.write_text(render_html(results), encoding="utf-8")
    return report
