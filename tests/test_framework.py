import json
import sqlite3
from pathlib import Path

import pytest

from specai.agent import quote_value, review_decision
from specai.report import not_run_explanation
from specai.assertions import evaluate, form_problems, grounding_problems
from specai.llm import repetitive
from specai.contract import ContractError, load_contract
from specai.evidence import Recorder
from specai.policy import Policy, PolicyError, ToolError, Toolbox

CONTRACT = """# Demo

Target ID: demo

```access
{access}
```

- DEMO-01. The tool prints "ok".
- DEMO-02: Exits with code 0
  when it succeeds.
"""


def write(tmp_path, access='{"files": {"root": "."}}', text=CONTRACT, newline="\n"):
    path = tmp_path / "contract.md"
    path.write_bytes(text.replace("{access}", access).replace("\n", newline).encode())
    return path


def test_contract_parses_requirements_and_access(tmp_path):
    contract = load_contract(write(tmp_path, newline="\r\n"))
    assert contract.target == "demo"
    assert contract.requirements == {"DEMO-01": 'The tool prints "ok".',
                                     "DEMO-02": "Exits with code 0 when it succeeds."}
    assert contract.access == {"files": {"root": "."}}
    assert "[access policy omitted]" in contract.context


@pytest.mark.parametrize("text, message", [
    (CONTRACT.replace("```access", "```json"), "access"),
    (CONTRACT.replace("DEMO-02", "DEMO-01"), "unique"),
    ("```access\n{}\n```\n", "requirement"),
])
def test_contract_errors(tmp_path, text, message):
    with pytest.raises(ContractError, match=message):
        load_contract(write(tmp_path, text=text))


@pytest.mark.parametrize("access, message", [
    ({}, "grants no tools"),
    ({"shell": {}}, "Unknown policy sections"),
    ({"http": {"origin": "http://example.com:80"}}, "loopback"),
    ({"http": {"origin": "http://127.0.0.1"}}, "loopback"),
    ({"http": {"origin": "http://127.0.0.1:80", "methods": ["TRACE"]}}, "subset"),
    ({"files": {"root": "${MISSING}"}}, "Undefined"),
    ({"files": {"root": "."}, "budget": {"probe_calls": 99}}, "probe_calls"),
    ({"process": {"command": ["python"], "timeout_seconds": 500}}, "timeout"),
])
def test_policy_rejects_unsafe_or_invalid_sections(tmp_path, access, message):
    with pytest.raises(PolicyError, match=message):
        Policy(access, tmp_path)


def test_tools_stay_inside_the_policy(tmp_path):
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "a.txt").write_text("hello", encoding="utf-8")
    (tmp_path / "secret.txt").write_text("secret", encoding="utf-8")
    database = tmp_path / "app.db"
    with sqlite3.connect(database) as db:
        db.execute("create table t (x)")
        db.execute("insert into t values (1)")
    db.close()
    policy = Policy({"files": {"root": "./data"}, "sqlite": {"database": "./app.db"}}, tmp_path)
    recorder = Recorder(tmp_path / "run")
    toolbox = Toolbox(policy, recorder)
    assert toolbox.call("test", "read_file", {"path": "a.txt"})[1]["content"] == "hello"
    assert toolbox.call("test", "list_files", {"path": "."})[1]["entries"] == ["a.txt"]
    assert toolbox.call("test", "sqlite_query", {"sql": "select x from t"})[1]["rows"] == [[1]]
    for tool, args, message in [
        ("read_file", {"path": "../secret.txt"}, "outside"),
        ("read_file", {"path": str(tmp_path / "secret.txt")}, "outside"),
        ("sqlite_query", {"sql": "delete from t"}, "SQLite error"),
        ("sqlite_query", {"sql": "attach database 'x.db' as x"}, "SQLite error"),
        ("run_process", {"args": []}, "not permitted"),
        ("read_file", {"bogus": 1}, "Invalid arguments"),
    ]:
        with pytest.raises(ToolError, match=message):
            toolbox.call("test", tool, args)
    errors = [entry for entry in recorder.entries() if "error" in entry]
    assert len(errors) == 6


def test_process_runs_in_a_fresh_fixture_copy(tmp_path):
    fixtures = tmp_path / "fixtures"
    fixtures.mkdir()
    (fixtures / "in.txt").write_text("data", encoding="utf-8")
    script = tmp_path / "tool.py"
    script.write_text("import sys, pathlib\np = pathlib.Path('in.txt')\nprint(p.read_text())\np.unlink()\n"
                      "sys.stdout.write(sys.stdin.read())\n", encoding="utf-8")
    policy = Policy({"process": {"command": ["python", str(script)], "fixtures": "./fixtures"}}, tmp_path)
    toolbox = Toolbox(policy, Recorder(tmp_path / "run"))
    for _ in range(2):
        _, result = toolbox.call("test", "run_process", {"args": [], "stdin_fixture": "in.txt"})
        assert result == {"exit_code": 0, "stdout": "data\ndata", "stderr": ""}
    assert (fixtures / "in.txt").is_file()
    with pytest.raises(ToolError, match="outside"):
        toolbox.call("test", "run_process", {"args": [], "stdin_fixture": "../tool.py"})


@pytest.mark.parametrize("kind, arg, compare, expected, value, passed", [
    ("line", "2", "equals", "words: 9", "lines: 3\nwords: 9\n", True),
    ("line", "-1", "equals", "words: 9", "lines: 3\nwords: 9\n", True),
    ("regex", r"words: (\d+)", "equals", "9", "words: 9", True),
    ("json_pointer", "/0/qty", "equals", 40, '[{"qty": 40}]', True),
    ("json_pointer", "/0/qty", "equals", "40", '[{"qty": 40}]', False),
    ("json_count", "", "equals", 3, "[1, 2, 3]", True),
    ("trimmed", "", "contains", "ok", "  ok \n", True),
    ("whole", "", "not_contains", "error", "fine", True),
    ("whole", "", "matches", r"\d+", "123", True),
    ("json_pointer", "", "type", "array", "[]", True),
    ("whole", "", "equals", True, 1, False),
])
def test_assertion_language(kind, arg, compare, expected, value, passed):
    assertion = {"field": "out", "extract": {"kind": kind, "arg": arg}, "compare": compare, "expected": expected}
    assert evaluate(assertion, {"out": value})["passed"] is passed


def test_missing_values_fail_with_a_reason():
    result = evaluate({"field": "out", "extract": {"kind": "line", "arg": "5"}, "compare": "equals",
                       "expected": "x"}, {"out": "one line"})
    assert result["passed"] is False and "absent" in result["error"]


@pytest.mark.parametrize("kind, arg, compare, expected, bad", [
    ("line", "", "equals", "x", True),
    ("line", "0", "equals", "x", True),
    ("line", "-2", "equals", "x", False),
    ("regex", "(", "equals", "x", True),
    ("json_pointer", "items", "equals", "x", True),
    ("json_count", "", "equals", 3, False),
    ("whole", "", "matches", "[", True),
    ("whole", "", "type", "list", True),
])
def test_form_check(kind, arg, compare, expected, bad):
    assertion = {"extract": {"kind": kind, "arg": arg}, "compare": compare, "expected": expected}
    assert bool(form_problems(assertion)) is bad


def test_quoted_value_is_checked_literally():
    pattern = {"compare": "matches", "expected": "THE QUICK BROWN FOX", "basis": "inferred",
               "quote": 'starting with "THE QUICK BROWN FOX"', "extract": {"kind": "regex", "arg": "^THE QUICK BROWN FOX"}}
    quote_value(pattern)
    assert pattern["compare"] == "equals" and pattern["basis"] == "literal"
    whole = {"compare": "matches", "expected": "lines: 3", "basis": "inferred",
             "quote": 'prints the line "lines: 3"', "extract": {"kind": "whole", "arg": ""}}
    quote_value(whole)
    assert whole["compare"] == "contains" and whole["basis"] == "literal"
    regex = {"compare": "matches", "expected": r"\d+", "basis": "inferred",
             "quote": "exits with code 0", "extract": {"kind": "whole", "arg": ""}}
    quote_value(regex)
    assert regex["compare"] == "matches" and regex["basis"] == "inferred"


def test_refused_draft_explains_that_the_requirement_was_still_tested():
    reason = ("Assertion 2: expected value 'THE LAZY DOG' appears nowhere in the requirement. "
              "What the probe observed is evidence of how to run the product, not the expected value.")
    skipped = {"id": "WT-02-S2", "requirement": "WT-02", "final": {"status": "NOT_RUN", "reason": reason}}
    passed = {"id": "WT-02-S1", "requirement": "WT-02", "final": {"status": "PASS"}}
    text = not_run_explanation(skipped, [passed, skipped])
    assert "never became part of the plan" in text
    assert "THE LAZY DOG" in text
    assert "WT-02-S1 was accepted and passed" in text
    assert "still tested" in text
    alone = not_run_explanation(skipped, [skipped])
    assert "was not tested" in alone


def test_quoted_pattern_does_not_refuse_a_proved_test():
    test = {"assertions": [
        {"compare": "equals", "expected": "THE QUICK BROWN FOX\nJUMPS OVER\nTHE LAZY DOG\n", "basis": "inferred",
         "quote": "prints the file content converted to uppercase"},
        {"compare": "matches", "expected": "THE QUICK BROWN FOX", "basis": "inferred",
         "quote": 'starting with "THE QUICK BROWN FOX"'},
    ]}
    response = {"clauses": [{"clause": "WT-02-C1", "proved": True, "reason": "whole file"},
                            {"clause": "WT-02-C2", "proved": True, "reason": "starts with"}],
                "inferred": [{"assertion": 1, "accepted": True, "reason": "fixture"},
                             {"assertion": 2, "accepted": False, "reason": "should be literal"}],
                "problems": ["Assertion 2's basis should be literal rather than inferred."],
                "approve": False}
    approved, feedback = review_decision(response, test, ["WT-02-C1", "WT-02-C2"])
    assert approved and feedback == []
    refused = {"clauses": [{"clause": "WT-02-C1", "proved": False, "reason": "not the file"}],
               "inferred": [{"assertion": 1, "accepted": False, "reason": "not in the quote"}],
               "problems": ["Assertion 1 is not the converted file."], "approve": False}
    file_only = {"assertions": [test["assertions"][0]]}
    approved, feedback = review_decision(refused, file_only, ["WT-02-C1"])
    assert not approved and feedback


def test_repetitive_tail_is_recognised():
    assert repetitive(('}, 1' * 80))
    assert not repetitive('{"steps": [{"tool": "run_process"}]}')


def test_grounding_check():
    requirement = 'Running count prints the line "words: 9" and exits with code 0.'
    good = {"quote": 'the line "words: 9"', "basis": "literal", "compare": "equals", "expected": "words: 9"}
    assert grounding_problems(good, requirement) == []
    assert grounding_problems({**good, "expected": "words: 7"}, requirement)
    assert grounding_problems({**good, "quote": "the line words 9"}, requirement)
    assert grounding_problems({**good, "compare": "matches", "expected": "words: \\d"}, requirement)
    assert grounding_problems({**good, "compare": "contains", "expected": ""}, requirement)
    inferred = {"quote": "exits with code 0", "basis": "inferred", "compare": "matches", "expected": "\\d+"}
    assert grounding_problems(inferred, requirement) == []
    assert grounding_problems({**inferred, "compare": "equals", "expected": 0}, requirement) == []
    copied = {"quote": 'prints "hello"', "basis": "inferred", "compare": "equals", "expected": "goodbye"}
    assert grounding_problems(copied, 'Running the program prints "hello".')


def test_converted_fixture_is_grounded():
    requirement = ('Running `upper sample.txt` prints the file content converted to uppercase, '
                   'starting with "THE QUICK BROWN FOX".')
    fixture = "the quick brown fox\njumps over\nthe lazy dog\n"
    assertion = {"quote": "prints the file content converted to uppercase", "basis": "inferred",
                 "compare": "equals", "expected": fixture.upper()}
    fixtures = {"sample.txt": fixture}
    assert grounding_problems(assertion, requirement, fixtures) == []
    assert grounding_problems({**assertion, "expected": "words: 7"}, requirement, fixtures)
    assert grounding_problems({**assertion, "expected": "THE LAZY CAT\n"}, requirement, fixtures)
    assert grounding_problems(assertion, requirement, {"other.txt": fixture})
    assert grounding_problems({**assertion, "expected": fixture}, requirement, fixtures)
    short = grounding_problems({**assertion, "expected": fixture.upper()[:-1]}, requirement, fixtures)
    assert short and "final line break" in short[0]
    assert json.dumps(fixture.upper()) in short[0]
    literal = grounding_problems({**assertion, "basis": "literal"}, requirement, fixtures)
    assert literal and "Mark the assertion inferred" in literal[0]
    assert json.dumps(fixture.upper()) in literal[0]
    lower = {"quote": "prints the file content converted to lowercase", "basis": "inferred",
             "compare": "equals", "expected": "THE QUICK BROWN FOX\n".lower()}
    assert grounding_problems(
        lower, "Running `lower sample.txt` prints the file content converted to lowercase.",
        {"sample.txt": "THE QUICK BROWN FOX\n"}) == []
