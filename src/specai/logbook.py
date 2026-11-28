"""A readable run log, grouped by stage, rendered from run.jsonl."""

from __future__ import annotations

import json
import re
from html import escape
from pathlib import Path

from .report import action, expectation, format_value, observation, plain_problem, results_summary

STAGE = {
    "probe": ("Probe", "The planner tried the product to learn how to run it. What it printed here is not the expected result."),
    "interface": ("Interface", "How the planner described the product after the probe."),
    "plan": ("Plan", "The tests it intended to write."),
    "test": ("Writing tests", "Each draft, including the ones sent back to be corrected."),
    "review": ("Review", "Which drafts were accepted. Only an accepted test is part of the plan."),
    "execute": ("Running tests", "The accepted tests that were run."),
    "triage": ("Why it failed", "How a failed run was classified."),
    "revise": ("Rewriting refused tests", "Refused tests were sent back to the planner."),
    "re-review": ("Reviewing the rewrites", "The rewritten tests, accepted or refused."),
    "repair": ("Correcting a test", "A failure that was judged to be a mistake in the test."),
    "repair-review": ("Reviewing the correction", "Whether the corrected test was accepted."),
    "repair-execute": ("Running the corrected test", "The corrected test, run again."),
    "not-run": ("Not run", "These were written and then refused, so they did not run."),
    "verdict": ("Verdicts", "The result for each requirement."),
    "run": ("Finished", "The run ended."),
}
TRIAGE = {"product_defect": "Product defect", "test_error": "Mistake in the test", "uncertain": "Cause not settled"}


def _e(value) -> str:
    return escape(value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, default=str), quote=True)


def _clock(at) -> str:
    text = str(at or "")
    if "T" in text:
        return text.split("T", 1)[1][:5]
    return ""


def _badge(word, kind) -> str:
    return f'<span class="badge {kind}">{_e(word)}</span>'


def _load(path: Path) -> list[dict]:
    if not path.is_file():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def _parse_observed(raw):
    if isinstance(raw, str):
        try:
            return json.loads(raw)
        except json.JSONDecodeError:
            return raw
    return raw


def _probe(event) -> tuple[str, str]:
    detail = event.get("detail") or {}
    if not detail.get("tool"):
        return "warn", f"<p>{_e(event.get('message') or 'Probe finished.')}</p>"
    observed = _parse_observed(detail.get("observed"))
    sentence = action({"tool": detail.get("tool"), "args": detail.get("args") or {}})
    if detail.get("error") or (isinstance(observed, str) and not observed.startswith("{")):
        reason = detail.get("error") or observed
        return "fail", f"<p>{_badge('Refused', 'fail')} {_e(sentence)} {_e(reason)}</p>"
    if isinstance(observed, dict) and "exit_code" in observed:
        sentence += f" Exit code {format_value(observed.get('exit_code'))}."
        if observed.get("stdout"):
            sentence += f" Output: {format_value(observed.get('stdout'))}."
        if observed.get("stderr"):
            sentence += f" Error output: {format_value(observed.get('stderr'))}."
    elif isinstance(observed, dict) and "content" in observed:
        sentence += f" Contents: {format_value(observed.get('content'))}."
    elif isinstance(observed, dict) and "entries" in observed:
        found = ", ".join(str(item) for item in observed.get("entries") or []) or "nothing"
        sentence += f" Found {found}."
    return "pass", f"<p>{_badge('Saw a result', 'pass')} {_e(sentence)}</p>"


def _interface(detail) -> str:
    operations = "".join(
        f"<li><b>{_e(item.get('name'))}</b>. {_e(item.get('how'))}</li>"
        for item in detail.get("operations") or []
    )
    unknowns = detail.get("unknowns") or []
    extra = ""
    if unknowns:
        extra = ("<details><summary>Not learned from the probe</summary><ul>"
                 + "".join(f"<li>{_e(item)}</li>" for item in unknowns) + "</ul></details>")
    summary = f"<p>{_e(detail.get('summary'))}</p>" if detail.get("summary") else ""
    return summary + f"<ul>{operations}</ul>" + extra


def _plan(detail) -> str:
    rows = []
    for scenario in detail.get("scenarios") or []:
        clauses = ", ".join(scenario.get("clauses") or [])
        rows.append(f"<li><b>{_e(scenario.get('id'))}</b> {_e(scenario.get('title'))} "
                    f"for {_e(scenario.get('requirement'))}. {_e(scenario.get('situation'))} "
                    f"<span class='meta'>Covers {_e(clauses)}.</span></li>")
    return f"<ul>{''.join(rows)}</ul>"


def _label(event) -> str:
    detail = event.get("detail") or {}
    ident = detail.get("scenario") or (event.get("message") or "").split(" ", 1)[0]
    title = detail.get("title") or ""
    if title:
        return f"{ident} {title}".strip()
    return ident or event.get("message") or "Test"


def _verdict_text(message) -> str:
    parts = (message or "").split()
    words = {"PASS": "passed", "FAIL": "failed", "INCONCLUSIVE": "was not decided", "ERROR": "errored"}
    if len(parts) == 2 and parts[1] in words:
        return f"{parts[0]} {words[parts[1]]}."
    return message or ""


def _test(event) -> tuple[str, str]:
    detail = event.get("detail") or {}
    problems = detail.get("problems") or []
    head = _label(event)
    if problems and not detail.get("test"):
        items = "".join(f"<li>{_e(plain_problem(item))}</li>" for item in problems[:4])
        return "fail", f"<h3>{_badge('Needs a correction', 'fail')} {_e(head)}</h3><ul>{items}</ul>"
    test = detail.get("test") or {}
    steps = "".join(f"<li>{_e(action(step))}</li>" for step in test.get("steps") or [])
    checks = "".join(f"<li>{_e(expectation(item))}</li>" for item in test.get("assertions") or [])
    if problems:
        note = "<ul>" + "".join(f"<li>{_e(plain_problem(item))}</li>" for item in problems[:3]) + "</ul>"
        return "fail", (f"<h3>{_badge('Not runnable', 'fail')} {_e(head)}</h3>"
                        f"<ol>{steps}</ol><ul>{checks}</ul>{note}")
    if test:
        return "pass", f"<h3>{_badge('Written', 'pass')} {_e(head)}</h3><ol>{steps}</ol><ul>{checks}</ul>"
    return "warn", f"<p>{_e(event.get('message') or '')}</p>"


def _review(event) -> tuple[str, str]:
    message = event.get("message") or ""
    accepted = message.endswith("approved")
    word, kind = ("Accepted", "pass") if accepted else ("Refused", "fail")
    name = message.replace(" approved", "").replace(" rejected", "").replace(" repair", "")
    feedback = (event.get("detail") or {}).get("feedback") or []
    shown = "".join(f"<li>{_e(plain_problem(item))}</li>" for item in feedback[:2])
    extra = ""
    if len(feedback) > 2:
        extra = ("<details><summary>Full notes</summary><ul>"
                 + "".join(f"<li>{_e(item)}</li>" for item in feedback) + "</ul></details>")
    body = f"<ul>{shown}</ul>" if shown else ""
    return kind, f"<h3>{_badge(word, kind)} {_e(name)}</h3>{body}{extra}"


def _checks(detail) -> str:
    rows = detail.get("results") or []
    written = ((detail.get("test") or {}).get("assertions") or [])
    items = []
    for index, row in enumerate(rows):
        merged = {**(written[index] if index < len(written) else {}), **row}
        mark = "hit" if merged.get("passed") else "miss" if merged.get("passed") is False else ""
        text = expectation(merged)
        seen = observation(merged)
        if seen:
            text = f"{text} {seen}"
        items.append(f"<li class='{mark}'>{_e(text)}</li>")
    return f"<ul>{''.join(items)}</ul>" if items else ""


def _run(event, finals) -> tuple[str, str]:
    message = event.get("message") or ""
    parts = message.split()
    ident = parts[0] if parts else ""
    status = parts[-1] if parts else ""
    word = {"PASS": "Passed", "FAIL": "Failed"}.get(status, status or "Ran")
    kind = {"PASS": "pass", "FAIL": "fail"}.get(status, "warn")
    final = finals.get(ident) or {}
    detail = final.get("detail") or {}
    checks = _checks(detail) if detail.get("status") == status else ""
    title = detail.get("title") or ""
    label = f"{ident} {title}".strip()
    return kind, f"<h3>{_badge(word, kind)} {_e(label)}</h3>{checks}"


def _triage(event) -> tuple[str, str]:
    message = event.get("message") or ""
    ident, _, category = message.partition(":")
    label = TRIAGE.get(category.strip(), category.strip() or "Classified")
    kind = "fail" if category.strip() == "product_defect" else "warn"
    reason = (event.get("detail") or {}).get("reason") or ""
    sentence = f" {_e(plain_problem(reason))}" if reason else ""
    return kind, f"<p>{_badge(label, kind)} {_e(ident.strip())}.{sentence}</p>"


def _not_run(event) -> str:
    detail = event.get("detail") or {}
    title = detail.get("title") or event.get("case_id") or "Test"
    reason = plain_problem(detail.get("reason") or "")
    return f"<h3>{_badge('Not run', 'warn')} {_e(event.get('case_id') or '')} {_e(title)}</h3><p>{_e(reason)}</p>"


def _item(event, finals) -> tuple[str, str]:
    phase = event.get("phase")
    detail = event.get("detail") or {}
    if phase == "probe":
        return _probe(event)
    if phase == "interface" and detail.get("operations"):
        return "pass", _interface(detail)
    if phase == "plan" and detail.get("scenarios"):
        return "pass", _plan(detail)
    if phase == "test":
        return _test(event)
    if phase in {"review", "re-review", "repair-review"}:
        return _review(event)
    if phase in {"execute", "repair-execute"}:
        return _run(event, finals)
    if phase in {"triage", "repair-triage"}:
        return _triage(event)
    if phase == "not-run":
        return "warn", _not_run(event)
    if phase == "repair":
        message = event.get("message") or ""
        name = message.split(" repair", 1)[0]
        if message.endswith("drafted"):
            return "pass", f"<p>{_badge('Corrected', 'pass')} {_e(name)}. A replacement test was written.</p>"
        if "rejected" in message:
            return "fail", f"<p>{_badge('Not corrected', 'fail')} {_e(name)}.</p>"
    if phase == "run":
        status = str((detail or {}).get("status") or "").upper()
        if not status:
            status = (event.get("message") or "").rsplit(" ", 1)[-1].upper()
        ending = {
            "FAIL": "The run ended. It did not meet the contract.",
            "PASS": "The run ended. It met the contract.",
            "INCONCLUSIVE": "The run ended without a decision on every requirement.",
            "ERROR": "The run ended because of an error.",
            "CANCELLED": "The run was cancelled.",
        }
        kind = "fail" if status == "FAIL" else "pass" if status == "PASS" else "warn"
        return kind, f"<p>{_e(ending.get(status, event.get('message') or 'The run ended.'))}</p>"
    if phase == "verdict":
        text = _verdict_text(event.get("message") or "")
        kind = "fail" if "failed" in text else "pass" if "passed" in text else "warn"
        return kind, f"<p>{_e(text)}</p>"
    return "warn", f"<p>{_e(event.get('message') or '')}</p>"


def _prepare(events):
    prepared = []
    noted_revise = False
    for event in events:
        if event.get("kind") == "progress":
            if "revise" in (event.get("message") or "") and not noted_revise:
                noted_revise = True
                prepared.append({"kind": "note", "phase": "revise", "at": event.get("at"),
                                 "message": "The planner rewrote the tests that had been refused.", "detail": {}})
            continue
        if event.get("kind") == "case_start":
            continue
        detail = event.get("detail") or {}
        if event.get("phase") == "probe" and "calls" in detail:
            prepared.append({"kind": "note", "phase": "probe", "at": event.get("at"),
                             "message": event.get("message") or "Probe finished.", "detail": {}})
            continue
        if event.get("kind") == "case_end":
            if detail.get("status") == "NOT_RUN":
                prepared.append({**event, "phase": "not-run"})
            continue
        prepared.append(event)
    return prepared


def _groups(events):
    groups = []
    for event in events:
        phase = event.get("phase") or "run"
        if groups and groups[-1][0] == phase:
            groups[-1][1].append(event)
        else:
            groups.append((phase, [event]))
    return groups


def _summary(phase, kinds) -> str:
    if phase == "not-run":
        return f"{len(kinds)} not run" if kinds else ""
    words = {
        "probe": ("returned", "refused"),
        "test": ("written", "sent back"),
        "review": ("accepted", "refused"),
        "re-review": ("accepted", "refused"),
        "repair-review": ("accepted", "refused"),
        "execute": ("passed", "failed"),
        "repair-execute": ("passed", "failed"),
    }.get(phase)
    if not words:
        return ""
    passed = kinds.count("pass")
    failed = kinds.count("fail")
    parts = []
    if passed and words[0]:
        parts.append(f"{passed} {words[0]}")
    if failed and words[1]:
        parts.append(f"{failed} {words[1]}")
    if not parts:
        return ""
    if len(parts) == 1:
        return parts[0]
    return ", ".join(parts[:-1]) + " and " + parts[-1]


def _log_scenarios(events):
    found = {}
    for event in events:
        if event.get("kind") != "case_end" or not event.get("case_id"):
            continue
        detail = event.get("detail") or {}
        message = event.get("message") or ""
        final = {"status": detail.get("status"), "reason": detail.get("reason") or ""}
        assertions = detail.get("results") or []
        if detail.get("status") == "FAIL" and "product defect" in message.lower():
            final["category"] = "product_defect"
            final["assertions"] = assertions
        steps = (detail.get("test") or {}).get("steps") or []
        found[event["case_id"]] = {
            "id": event["case_id"],
            "title": detail.get("title") or "",
            "requirement": detail.get("requirement") or "",
            "final": final,
            "execution": {"steps": steps, "assertions": assertions},
        }
    return list(found.values())


def render_log(events: list[dict]) -> str:
    finals = {event.get("case_id"): event for event in events if event.get("kind") == "case_end" and event.get("case_id")}
    prepared = _prepare(events)
    groups = _groups(prepared)
    sections = []
    nav = []
    seen = {}
    verdicts = [_verdict_text(event.get("message") or "") for event in prepared if event.get("phase") == "verdict"]
    lead = " ".join(verdicts) if verdicts else "What happened, stage by stage."
    for phase, items in groups:
        title, blurb = STAGE.get(phase, (phase or "Step", ""))
        seen[phase] = seen.get(phase, 0) + 1
        anchor = phase if seen[phase] == 1 else f"{phase}-{seen[phase]}"
        rendered = []
        kinds = []
        for event in items:
            kind, body = _item(event, finals)
            kinds.append(kind)
            when = _clock(event.get("at"))
            stamp = f"<time>{_e(when)}</time> " if when else ""
            rendered.append(f"<article>{stamp}{body}</article>")
        count = _summary(phase, kinds)
        heading = f"{title}" + (f" — {count}" if count else "")
        nav.append(f"<a href='#{_e(anchor)}'>{_e(heading)}</a>")
        sections.append(f"<section id='{_e(anchor)}'><h2>{_e(heading)}</h2><p class='meta'>{_e(blurb)}</p>"
                        f"{''.join(rendered)}</section>")
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Run log</title>
<style>
body {{ font: 16px/1.5 system-ui, sans-serif; margin: 2rem auto; max-width: 980px; color: #1f2328; background: #fff; color-scheme: light; padding: 0 1rem 3rem; }}
nav {{ display: flex; flex-wrap: wrap; gap: .4rem .8rem; margin: 1rem 0 1.5rem; }}
nav a {{ color: #0969da; }}
section {{ border-top: 2px solid #d0d7de; margin-top: 1.6rem; padding-top: .6rem; }}
article {{ margin: .7rem 0 .9rem; }}
time {{ color: #57606a; font-size: 13px; }}
.meta {{ color: #57606a; }}
.badge {{ display: inline-block; padding: 0 .45rem; border-radius: 1rem; font-weight: 600; font-size: 12px; background: #eaeef2; }}
.pass {{ background: #dafbe1; color: #116329; }} .fail {{ background: #ffebe9; color: #a40e26; }}
.warn {{ background: #fff8c5; color: #7d4e00; }}
.tally {{ display: flex; flex-wrap: wrap; gap: .5rem; margin: .4rem 0 1rem; }}
.tally span {{ background: #f6f8fa; border: 1px solid #d0d7de; border-radius: 8px; padding: .35rem .7rem; }}
.tally .pass {{ border-color: #aceebb; }} .tally .fail {{ border-color: #ffcecb; }} .tally .warn {{ border-color: #f8e3a1; }}
table {{ border-collapse: collapse; width: 100%; margin: .5rem 0 1rem; }}
th, td {{ border: 1px solid #d0d7de; padding: .4rem .5rem; text-align: left; vertical-align: top; }}
th {{ background: #f6f8fa; }}
.hit {{ color: #116329; }} .miss {{ color: #a40e26; }}
h3 {{ font-size: 1rem; margin: 0 0 .3rem; }}
</style></head><body>
<h1>Run log</h1>
{results_summary(_log_scenarios(events), link=False)}
<p>{_e(lead)}</p>
<nav>{''.join(nav)}</nav>
{''.join(sections)}
</body></html>
"""


_WRITING = re.compile(r"^(\w+) is writing the ([A-Za-z0-9-]+) answer$")


def _block(text: str, indent: int = 0) -> str:
    pad = "  " * indent
    return "\n".join(pad + line if line else "" for line in str(text).splitlines()) or pad


def as_text(value, indent: int = 0) -> str:
    """Labeled lines, so a record is readable without being printed as one dictionary."""
    pad = "  " * indent
    if isinstance(value, dict):
        lines = []
        for key, item in value.items():
            if isinstance(item, (dict, list)):
                lines.append(f"{pad}{key}:")
                rendered = as_text(item, indent + 1)
                if rendered:
                    lines.append(rendered)
            elif isinstance(item, str) and "\n" in item:
                lines.append(f"{pad}{key}:")
                lines.append(_block(item, indent + 1))
            elif item is None:
                lines.append(f"{pad}{key}: null")
            else:
                lines.append(f"{pad}{key}: {item}")
        return "\n".join(lines)
    if isinstance(value, list):
        if not value:
            return f"{pad}(none)"
        lines = []
        for index, item in enumerate(value, 1):
            if isinstance(item, (dict, list)):
                lines.append(f"{pad}{index}.")
                lines.append(as_text(item, indent + 1))
            else:
                lines.append(f"{pad}{index}. {item}")
        return "\n".join(lines)
    if isinstance(value, str) and "\n" in value:
        return _block(value, indent)
    return f"{pad}{value if value is not None else 'null'}"


def _answer_text(content) -> str:
    if isinstance(content, str):
        try:
            content = json.loads(content)
        except json.JSONDecodeError:
            return content
    if isinstance(content, (dict, list)):
        return as_text(content)
    return str(content)


def _message(request, role) -> str:
    for message in (request or {}).get("messages") or []:
        if message.get("role") == role:
            return message.get("content") or ""
    return ""


def _call_block(event, call, number) -> str:
    when = _clock(event.get("at"))
    role = call.get("role") or ""
    phase = call.get("phase") or ""
    finish = call.get("finish_reason") or "unknown"
    seconds = call.get("seconds")
    timing = f"{seconds}s" if seconds is not None else ""
    meta = call.get("meta") or {}
    meta_line = ""
    if meta:
        meta_line = "\n" + "  ".join(f"{key}: {value}" for key, value in meta.items())
    warning = ""
    if finish != "stop":
        warning = f"\nThe answer did not finish normally ({finish})."
    header = "  ".join(part for part in (f"[{when}]" if when else "", f"call {number:03d}", role, phase, timing, finish) if part)
    return "\n".join([
        header + meta_line + warning,
        "",
        "System",
        _message(call.get("request"), "system") or "(none)",
        "",
        "Asked",
        _message(call.get("request"), "user") or "(none)",
        "",
        "Answer",
        _answer_text(call.get("response")),
        "",
    ])


def _detail_text(event) -> str:
    detail = dict(event.get("detail") or {})
    if event.get("phase") == "probe" and "calls" in detail:
        detail.pop("calls", None)
    observed = detail.get("observed")
    if isinstance(observed, str):
        try:
            detail["observed"] = json.loads(observed)
        except json.JSONDecodeError:
            pass
    detail = {key: value for key, value in detail.items() if value not in (None, "", [], {})}
    message = event.get("message") or ""
    if event.get("phase") == "probe" and detail.get("tool"):
        return as_text(detail, 1)
    body = as_text(detail, 1) if detail else ""
    return f"{message}\n{body}".rstrip() if body else message


def _load_calls(run_dir: Path) -> list[dict]:
    directory = Path(run_dir) / "model-calls"
    if not directory.is_dir():
        return []
    calls = []
    for path in sorted(directory.glob("*.json")):
        try:
            calls.append(json.loads(path.read_text(encoding="utf-8")))
        except (OSError, json.JSONDecodeError):
            continue
    return calls


def render_text_log(events: list[dict], calls: list[dict] | None = None) -> str:
    """A chronological text log: what was asked, what came back, and what the run did with it."""
    pending = list(calls or [])
    number = 0
    lines = ["Run log", ""]
    for event in events:
        message = event.get("message") or ""
        if event.get("kind") == "progress":
            matched = _WRITING.match(message)
            if matched and pending:
                role, phase = matched.groups()
                index = next((i for i, call in enumerate(pending)
                              if call.get("role") == role and call.get("phase") == phase), None)
                if index is not None:
                    number += 1
                    lines.append(_call_block(event, pending.pop(index), number))
                    continue
        when = _clock(event.get("at"))
        phase = event.get("phase") or event.get("kind") or "log"
        stamp = f"[{when}]  {phase}" if when else phase
        if event.get("kind") == "progress":
            lines.append(f"{stamp}  {message}\n")
            continue
        lines.append(f"{stamp}\n{_detail_text(event)}\n")
    if pending:
        lines.append(f"{len(pending)} model call(s) were recorded without a matching log line.\n")
        for call in pending:
            number += 1
            lines.append(_call_block({}, call, number))
    return "\n".join(lines).rstrip() + "\n"


def write_log(run_dir: Path) -> Path | None:
    events = _load(Path(run_dir) / "run.jsonl")
    if not events:
        return None
    run_dir = Path(run_dir)
    (run_dir / "log.html").write_text(render_log(events), encoding="utf-8")
    path = run_dir / "run.log"
    path.write_text(render_text_log(events, _load_calls(run_dir)), encoding="utf-8")
    return path
