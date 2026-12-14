import copy
import json

import pytest

from specai import skills as skillkit
from specai.agent import (
    conflicting_observation_problems,
    ensure_helper_run_step,
    extract_locator_hints,
    hardcoded_evidence_problems,
    heal_assertion_quote,
    heal_evidence_pointer,
    helper_syntax_problems,
    locator_hints_block,
    operation_fingerprint,
    playwright_goto_url,
    probe_action_problems,
    quote_value,
    quoted_expectation_problems,
    repair_operation_problems,
    review_decision,
    ui_locator_problems,
    uses_broad_playwright_selector,
    uses_unique_playwright_locator,
)
from specai.assertions import evaluate, form_problems, grounding_problems
from specai.contract import ContractError, load_contract
from specai.evidence import Recorder
from specai.llm import repetitive
from specai.plan_cache import load_approved_plan, save_approved_plan
from specai.policy import Policy, PolicyError, Toolbox, ToolError, is_install_command
from specai.report import not_run_explanation
from specai.revision import framework_revision

CONTRACT = """# Demo

Target ID: demo

```access
{access}
```

- DEMO-01. The tool prints "ok".
- DEMO-02: Exits with code 0
  when it succeeds.
"""


def write(tmp_path, access='{"workspace": {}}', text=CONTRACT, newline="\n"):
    path = tmp_path / "contract.md"
    path.write_bytes(text.replace("{access}", access).replace("\n", newline).encode())
    return path


def test_contract_accepts_as_many_requirements_as_it_lists(tmp_path):
    bullets = "\n".join(f"- R-{index:02d}. Outcome {index}." for index in range(1, 41))
    text = f"# Demo\n\nTarget ID: demo\n\n```access\n{{access}}\n```\n\n{bullets}\n"
    contract = load_contract(write(tmp_path, text=text))
    assert len(contract.requirements) == 40
    assert contract.requirements["R-40"] == "Outcome 40."


def test_contract_parses_requirements_and_access(tmp_path):
    contract = load_contract(write(tmp_path, newline="\r\n"))
    assert contract.target == "demo"
    assert contract.requirements == {
        "DEMO-01": 'The tool prints "ok".',
        "DEMO-02": "Exits with code 0 when it succeeds.",
    }
    assert contract.access == {"workspace": {}}
    assert "[access policy omitted]" in contract.context


@pytest.mark.parametrize(
    "text, message",
    [
        (CONTRACT.replace("```access", "```json"), "access"),
        (CONTRACT.replace("DEMO-02", "DEMO-01"), "unique"),
        ("```access\n{}\n```\n", "requirement"),
    ],
)
def test_contract_errors(tmp_path, text, message):
    with pytest.raises(ContractError, match=message):
        load_contract(write(tmp_path, text=text))


@pytest.mark.parametrize(
    "access, message",
    [
        ({"shell": {}}, "Unknown policy sections"),
        ({"workspace": {"network": "yes"}}, "boolean"),
        ({"workspace": {"timeout_seconds": 999}}, "timeout_seconds"),
        ({"workspace": {"seed": ["./missing"]}}, "not found"),
        ({"workspace": {}, "budget": {"probe_calls": 99}}, "probe_calls"),
        ({"vars": {"bad": "x"}, "workspace": {}}, "uppercase"),
    ],
)
def test_policy_rejects_unsafe_or_invalid_sections(tmp_path, access, message):
    with pytest.raises(PolicyError, match=message):
        Policy(access, tmp_path)


def test_workspace_tools_stay_inside_the_sandbox(tmp_path):
    seed = tmp_path / "fixtures"
    seed.mkdir()
    (seed / "a.txt").write_text("hello", encoding="utf-8")
    policy = Policy({"workspace": {"seed": ["./fixtures"]}}, tmp_path)
    recorder = Recorder(tmp_path / "run")
    workspace = tmp_path / "workspace"
    toolbox = Toolbox(policy, recorder, workspace)
    assert (workspace / "a.txt").read_text(encoding="utf-8") == "hello"
    assert toolbox.call("test", "read_file", {"path": "a.txt"})[1]["content"] == "hello"
    assert "a.txt" in toolbox.call("test", "list_files", {"path": "."})[1]["entries"]
    toolbox.call("test", "write_file", {"path": "out/note.txt", "content": "hi"})
    assert (workspace / "out" / "note.txt").read_text(encoding="utf-8") == "hi"
    _, shell = toolbox.call("test", "run_shell", {"command": 'python -c "print(123)"'})
    assert shell["exit_code"] == 0 and "123" in shell["stdout"] and shell["evidence"] is None
    toolbox.call(
        "test",
        "write_file",
        {
            "path": "emit.py",
            "content": "import json\nprint(json.dumps({'evidence': {'ok': True}}))\n",
        },
    )
    _, evidenced = toolbox.call("test", "run_shell", {"command": "python emit.py"})
    assert evidenced["evidence"] == {"ok": True}
    for tool, args, message in [
        ("read_file", {"path": "../secret.txt"}, "outside"),
        ("write_file", {"path": "../escape.txt", "content": "x"}, "outside"),
        ("run_process", {"args": []}, "not permitted"),
        ("read_file", {"bogus": 1}, "Invalid arguments"),
    ]:
        with pytest.raises(ToolError, match=message):
            toolbox.call("test", tool, args)
    errors = [entry for entry in recorder.entries() if "error" in entry]
    assert len(errors) == 4


def test_parse_evidence_from_helper_stdout():
    from specai.policy import parse_evidence

    assert parse_evidence('{"evidence": {"status": 200}}') == {"status": 200}
    assert parse_evidence('{"heading": "Form submitted"}') == {"heading": "Form submitted"}
    assert parse_evidence("not json") is None
    printed = '{"evidence": {"checkbox_present": False , "checkbox_checked": False }}\n'
    assert parse_evidence(printed) == {"checkbox_present": False, "checkbox_checked": False}
    assert parse_evidence("log line\n{'evidence': {'checkbox_present': True}}") == {"checkbox_present": True}
    assertion = {
        "field": "evidence",
        "extract": {"kind": "json_pointer", "arg": "/heading"},
        "compare": "equals",
        "expected": "Form submitted",
    }
    assert evaluate(assertion, {"evidence": {"heading": "Form submitted"}})["passed"] is True


def test_install_commands_are_recognised():
    assert is_install_command("python -m pip install playwright")
    assert is_install_command("python -m playwright install chromium")
    assert is_install_command("pip install playwright && playwright install")
    assert not is_install_command("python -m wordtool count sample.txt")
    assert not is_install_command("python fetch.py")


def test_workspace_uses_a_venv(tmp_path):
    policy = Policy({"workspace": {}}, tmp_path)
    toolbox = Toolbox(policy, Recorder(tmp_path / "run"), tmp_path / "workspace")
    assert toolbox._venv_python().is_file()
    _, result = toolbox.call(
        "test",
        "run_shell",
        {
            "command": 'python -c "import sys; print(sys.prefix)"',
        },
    )
    assert result["exit_code"] == 0
    assert str(toolbox.venv) in result["stdout"].replace("\\\\", "\\") or toolbox.venv.name in result["stdout"]


def test_shell_timeout_kills_a_child_that_keeps_pipes_open(tmp_path):
    """Foreground servers must not wedge run_shell past the workspace timeout."""
    import time

    policy = Policy({"workspace": {"timeout_seconds": 2}}, tmp_path)
    toolbox = Toolbox(policy, Recorder(tmp_path / "run"), tmp_path / "workspace")
    start = time.time()
    with pytest.raises(ToolError, match="Shell timed out after 2 s"):
        toolbox.run_shell('python -c "import time; time.sleep(30)"')
    assert time.time() - start < 15


def test_playwright_skill_is_promoted(tmp_path):
    source = tmp_path / "ws" / ".pw-browsers" / "chromium"
    source.mkdir(parents=True)
    (source / "marker").write_text("ok", encoding="utf-8")
    root = tmp_path / "skills"
    promoted = skillkit.promote_playwright(root, tmp_path / "ws" / ".pw-browsers", "9.9.9")
    assert promoted is not None
    assert (root / "playwright" / "browsers" / "chromium" / "marker").read_text(encoding="utf-8") == "ok"
    meta = json.loads((root / "playwright" / "skill.json").read_text(encoding="utf-8"))
    assert meta["version"] == "9.9.9"
    assert skillkit.browsers_present(root)


@pytest.mark.parametrize(
    "kind, arg, compare, expected, value, passed",
    [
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
    ],
)
def test_assertion_language(kind, arg, compare, expected, value, passed):
    assertion = {"field": "out", "extract": {"kind": kind, "arg": arg}, "compare": compare, "expected": expected}
    assert evaluate(assertion, {"out": value})["passed"] is passed


def test_json_count_parses_a_json_array_embedded_as_a_string():
    assertion = {
        "field": "stdout",
        "extract": {"kind": "json_count", "arg": "/body"},
        "compare": "equals",
        "expected": 3,
    }
    payload = json.dumps({"body": '[{"sku":"A1"},{"sku":"B2"},{"sku":"C3"}]', "status": 200})
    assert evaluate(assertion, {"stdout": payload})["passed"] is True


def test_missing_values_fail_with_a_reason():
    result = evaluate(
        {"field": "out", "extract": {"kind": "line", "arg": "5"}, "compare": "equals", "expected": "x"},
        {"out": "one line"},
    )
    assert result["passed"] is False and "absent" in result["error"]


@pytest.mark.parametrize(
    "kind, arg, compare, expected, bad",
    [
        ("line", "", "equals", "x", True),
        ("line", "0", "equals", "x", True),
        ("line", "-2", "equals", "x", False),
        ("regex", "(", "equals", "x", True),
        ("json_pointer", "items", "equals", "x", True),
        ("json_count", "", "equals", 3, False),
        ("whole", "", "matches", "[", True),
        ("whole", "", "type", "list", True),
    ],
)
def test_form_check(kind, arg, compare, expected, bad):
    assertion = {"extract": {"kind": kind, "arg": arg}, "compare": compare, "expected": expected}
    assert bool(form_problems(assertion)) is bad


def test_assertion_quote_escapes_are_healed():
    requirement = (
        'Entering "Codex sample" in Text input sets that field to exactly "Codex sample". '
        'Submitting the form displays the heading "Form submitted".'
    )
    assertion = {
        "quote": 'sets that field to exactly \\"Codex sample\\"',
        "expected": "Codex sample",
        "basis": "literal",
        "compare": "equals",
    }
    heal_assertion_quote(assertion, requirement)
    assert assertion["quote"] == 'sets that field to exactly "Codex sample"'
    heal_assertion_quote(assertion, requirement)
    assert assertion["quote"] == 'sets that field to exactly "Codex sample"'


def test_evidence_pointer_drops_redundant_prefix():
    assertion = {"field": "evidence", "extract": {"kind": "json_pointer", "arg": "/evidence/heading"}}
    heal_evidence_pointer(assertion)
    assert assertion["extract"]["arg"] == "/heading"
    root = {"field": "evidence", "extract": {"kind": "json_pointer", "arg": "/evidence"}}
    heal_evidence_pointer(root)
    assert root["extract"]["arg"] == ""
    other = {"field": "stdout", "extract": {"kind": "json_pointer", "arg": "/evidence/heading"}}
    heal_evidence_pointer(other)
    assert other["extract"]["arg"] == "/evidence/heading"


def test_quoted_clause_values_must_be_assertion_expectations():
    clauses = [{"id": "FORM-01-C1", "quote": 'sets that field to exactly "Codex sample"'}]
    bad = {
        "assertions": [
            {"clause": "FORM-01-C1", "expected": "FORM-01 PASSED", "compare": "equals"},
        ]
    }
    problems = quoted_expectation_problems(bad, clauses)
    assert problems and "Codex sample" in problems[0] and "evidence" in problems[0]
    good = {
        "assertions": [
            {"clause": "FORM-01-C1", "expected": "Codex sample", "compare": "equals"},
        ]
    }
    assert quoted_expectation_problems(good, clauses) == []


def test_homemade_pass_banner_is_rejected_by_grounding():
    requirement = 'Entering "Codex sample" in Text input sets that field to exactly "Codex sample".'
    assertion = {
        "quote": 'sets that field to exactly "Codex sample"',
        "basis": "inferred",
        "compare": "equals",
        "expected": "FORM-01 PASSED",
    }
    problems = grounding_problems(assertion, requirement)
    assert problems and "homemade pass/fail banner" in problems[0]


def test_helper_syntax_problems_and_false_syntax_review():
    bad = {
        "steps": [{"tool": "write_file", "args": {"path": "S1.py", "content": "def (\n"}}],
        "assertions": [],
    }
    assert helper_syntax_problems(bad)
    good = {
        "steps": [
            {"tool": "write_file", "args": {"path": "S1.py", "content": "print('input[name=\"text-input\"]')\n"}}
        ],
        "assertions": [
            {
                "step": 1,
                "field": "stdout",
                "extract": {"kind": "whole", "arg": ""},
                "compare": "equals",
                "expected": "x",
                "clause": "C1",
                "quote": "x",
                "basis": "literal",
            },
        ],
    }
    assert helper_syntax_problems(good) == []
    response = {
        "clauses": [
            {"clause": "C1", "proved": False, "reason": "Helper script contains a syntax error: unmatched quote"}
        ],
        "inferred": [],
        "problems": ["Helper script syntax error in locator"],
        "approve": False,
    }
    approved, feedback = review_decision(response, good, ["C1"])
    assert approved is True
    assert feedback == []


def test_repair_rejects_identical_operation():
    failed = {
        "steps": [
            {"tool": "write_file", "args": {"path": "S1.py", "content": "print(1)\n"}},
            {"tool": "run_shell", "args": {"command": "python S1.py"}},
        ],
        "assertions": [
            {
                "step": 2,
                "field": "evidence",
                "extract": {"kind": "json_pointer", "arg": "/x"},
                "compare": "equals",
                "expected": "1",
                "clause": "C1",
                "quote": '"1"',
                "basis": "literal",
            },
        ],
    }
    assert repair_operation_problems(failed, copy.deepcopy(failed))
    fixed = copy.deepcopy(failed)
    fixed["steps"][0]["args"]["content"] = 'print(\'{"evidence":{"x":"1"}}\')\n'
    assert repair_operation_problems(failed, fixed) == []
    moved = copy.deepcopy(failed)
    moved["assertions"][0]["field"] = "stdout"
    moved["assertions"][0]["extract"] = {"kind": "line", "arg": "1"}
    assert operation_fingerprint(failed) != operation_fingerprint(moved)
    assert repair_operation_problems(failed, moved) == []
    # Dropping empty env={} is not a real operational change.
    with_env = copy.deepcopy(failed)
    with_env["steps"][1]["args"]["env"] = {}
    cosmetic = copy.deepcopy(with_env)
    del cosmetic["steps"][1]["args"]["env"]
    assert operation_fingerprint(with_env) == operation_fingerprint(cosmetic)
    assert repair_operation_problems(with_env, cosmetic)


def test_locator_hints_and_ui_gate():
    stderr = (
        'strict mode violation: locator("input[type=\\"text\\"]") resolved to 4 elements:\n'
        '    1) <input .../> aka get_by_role("textbox", name="Text input")\n'
        '    3) <input .../> aka get_by_role("textbox", name="Readonly input")\n'
    )
    hints = extract_locator_hints(stderr)
    assert hints["failed"] and "text" in hints["failed"][0]
    assert any("Text input" in item for item in hints["alternates"])
    assert "Known locator hints" in locator_hints_block(hints)

    bad = {
        "steps": [
            {
                "tool": "write_file",
                "args": {
                    "path": "FORM-01-S1.py",
                    "content": (
                        "from playwright.sync_api import sync_playwright\n"
                        "page.locator('input[type=\"text\"]').fill('x')\n"
                    ),
                },
            }
        ],
        "assertions": [],
    }
    problems = ui_locator_problems(bad, hints)
    assert problems and "unique alternate" in problems[0]

    good = copy.deepcopy(bad)
    good["steps"][0]["args"]["content"] = (
        "from playwright.sync_api import sync_playwright\npage.get_by_role('textbox', name='Text input').fill('x')\n"
    )
    assert ui_locator_problems(good, hints) == []


def test_probe_gate_and_harvest_hint_parsing():
    broad = (
        "from playwright.sync_api import sync_playwright\n"
        "page.goto('https://example.test/form')\n"
        "page.locator('input[type=\"text\"]').fill('x')\n"
    )
    assert uses_broad_playwright_selector(broad)
    assert not uses_unique_playwright_locator(broad)
    assert probe_action_problems(
        {
            "tool": "write_file",
            "args": {"path": "probe.py", "content": broad},
        }
    )
    unique = (
        "from playwright.sync_api import sync_playwright\n"
        "page.goto('https://example.test/form')\n"
        "page.get_by_role('textbox', name='Text input').fill('x')\n"
    )
    assert uses_unique_playwright_locator(unique)
    assert (
        probe_action_problems(
            {
                "tool": "write_file",
                "args": {"path": "probe.py", "content": unique},
            }
        )
        == []
    )
    assert playwright_goto_url(unique) == "https://example.test/form"
    harvest = (
        "LOCATOR_HINTS\n"
        'aka get_by_role("textbox", name="Text input")\n'
        'aka locator("#my-text-id")\n'
        '{"evidence": {"locator_hints": ["get_by_role(\\"textbox\\", name=\\"Text input\\")"]}}\n'
    )
    hints = extract_locator_hints(harvest)
    assert 'get_by_role("textbox", name="Text input")' in hints["alternates"]
    assert 'locator("#my-text-id")' in hints["alternates"]
    assert (
        probe_action_problems(
            {
                "tool": "run_shell",
                "args": {"command": "python probe.py"},
            }
        )
        == []
    )
    assert probe_action_problems(
        {
            "tool": "run_shell",
            "args": {
                "command": (
                    'python -c "from playwright.sync_api import sync_playwright; '
                    "page.locator('input[type=text]').fill('x')\""
                )
            },
        }
    )
    assert (
        playwright_goto_url("python -c \"page.goto('https://www.selenium.dev/selenium/web/web-form.html')\"")
        == "https://www.selenium.dev/selenium/web/web-form.html"
    )


def test_approved_plan_cache_round_trip(tmp_path):
    contract = type("C", (), {"sha256": "abc123", "target": "demo", "path": tmp_path / "contract.md"})()
    path = save_approved_plan(
        tmp_path / "plans",
        contract=contract,
        interface={"summary": "ok"},
        clauses=[{"id": "WT-01-C1", "requirement": "WT-01", "quote": "prints ok"}],
        scenarios=[
            {
                "id": "WT-01-S1",
                "requirement": "WT-01",
                "title": "Happy",
                "kind": "positive",
                "situation": "run it",
                "clauses": ["WT-01-C1"],
            }
        ],
        design_review={"approved": True, "problems": [], "source": "coder"},
        probes=[{"tool": "run_shell", "result": {"stdout": 'aka get_by_role("textbox", name="Text input")'}}],
        plan_gaps={},
    )
    assert path.is_file()
    loaded = load_approved_plan(tmp_path / "plans", "abc123")
    assert loaded and loaded["approved"] is True
    assert loaded["scenarios"][0]["id"] == "WT-01-S1"
    assert load_approved_plan(tmp_path / "plans", "nope") is None


def test_hardcoded_evidence_problems():
    test = {
        "steps": [
            {
                "tool": "write_file",
                "args": {
                    "path": "FORM-01-S1.py",
                    "content": (
                        "from playwright.sync_api import sync_playwright\n"
                        "import json\n"
                        "page.fill('input', 'Codex sample')\n"
                        "evidence = {'field_value': 'Codex sample', 'heading': heading}\n"
                        "print(json.dumps({'evidence': evidence}))\n"
                    ),
                },
            }
        ],
        "assertions": [
            {
                "step": 1,
                "field": "evidence",
                "extract": {"kind": "json_pointer", "arg": "/field_value"},
                "compare": "equals",
                "expected": "Codex sample",
                "clause": "C1",
                "quote": '"Codex sample"',
                "basis": "literal",
            },
        ],
    }
    problems = hardcoded_evidence_problems(test)
    assert problems and "hardcodes evidence" in problems[0]
    fixed = copy.deepcopy(test)
    fixed["steps"][0]["args"]["content"] = (
        "from playwright.sync_api import sync_playwright\n"
        "import json\n"
        "page.fill('input', 'Codex sample')\n"
        "field_value = page.input_value('input')\n"
        "evidence = {'field_value': field_value, 'heading': heading}\n"
        "print(json.dumps({'evidence': evidence}))\n"
    )
    assert hardcoded_evidence_problems(fixed) == []


def test_helper_write_keeps_a_run_shell_step():
    test = {
        "steps": [{"tool": "write_file", "args": {"path": "FORM-01-S1.py", "content": "print(1)\n"}}],
        "assertions": [
            {
                "step": 2,
                "field": "evidence",
                "extract": {"kind": "json_pointer", "arg": "/heading"},
                "compare": "equals",
                "expected": "Form submitted",
                "clause": "FORM-01-C2",
                "quote": "x",
                "basis": "literal",
            },
        ],
    }
    ensure_helper_run_step(test)
    assert len(test["steps"]) == 2
    assert test["steps"][1] == {"tool": "run_shell", "args": {"command": "python FORM-01-S1.py"}}
    assert test["assertions"][0]["step"] == 2
    remapped = {
        "steps": [
            {"tool": "write_file", "args": {"path": "FORM-01-S1.py", "content": "print(1)\n"}},
            {"tool": "run_shell", "args": {"command": "python FORM-01-S1.py"}},
        ],
        "assertions": [
            {
                "step": 1,
                "field": "evidence",
                "extract": {"kind": "json_pointer", "arg": "/heading"},
                "compare": "equals",
                "expected": "Form submitted",
                "clause": "FORM-01-C2",
                "quote": "x",
                "basis": "literal",
            },
        ],
    }
    ensure_helper_run_step(remapped)
    assert remapped["assertions"][0]["step"] == 2


def test_quoted_value_is_checked_literally():
    pattern = {
        "compare": "matches",
        "expected": "THE QUICK BROWN FOX",
        "basis": "inferred",
        "quote": 'starting with "THE QUICK BROWN FOX"',
        "extract": {"kind": "regex", "arg": "^THE QUICK BROWN FOX"},
    }
    quote_value(pattern)
    assert pattern["compare"] == "equals" and pattern["basis"] == "literal"
    anchored = {
        "compare": "matches",
        "expected": "^THE QUICK BROWN FOX",
        "basis": "inferred",
        "quote": 'starting with "THE QUICK BROWN FOX"',
        "extract": {"kind": "regex", "arg": "^THE QUICK BROWN FOX"},
    }
    quote_value(anchored)
    assert anchored["compare"] == "equals" and anchored["basis"] == "literal"
    assert anchored["expected"] == "THE QUICK BROWN FOX"
    whole = {
        "compare": "matches",
        "expected": "lines: 3",
        "basis": "inferred",
        "quote": 'prints the line "lines: 3"',
        "extract": {"kind": "whole", "arg": ""},
    }
    quote_value(whole)
    assert whole["compare"] == "contains" and whole["basis"] == "literal"
    regex = {
        "compare": "matches",
        "expected": r"\d+",
        "basis": "inferred",
        "quote": "exits with code 0",
        "extract": {"kind": "whole", "arg": ""},
    }
    quote_value(regex)
    assert regex["compare"] == "matches" and regex["basis"] == "inferred"


def test_refused_draft_explains_that_the_requirement_was_still_tested():
    reason = (
        "Assertion 2: expected value 'THE LAZY DOG' appears nowhere in the requirement. "
        "What the probe observed is evidence of how to run the product, not the expected value."
    )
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
    test = {
        "assertions": [
            {
                "compare": "equals",
                "expected": "THE QUICK BROWN FOX\nJUMPS OVER\nTHE LAZY DOG\n",
                "basis": "inferred",
                "quote": "prints the file content converted to uppercase",
            },
            {
                "compare": "matches",
                "expected": "^THE QUICK BROWN FOX",
                "basis": "inferred",
                "quote": 'starting with "THE QUICK BROWN FOX"',
            },
        ]
    }
    response = {
        "clauses": [
            {"clause": "WT-02-C1", "proved": True, "reason": "whole file"},
            {"clause": "WT-02-C2", "proved": True, "reason": "starts with"},
        ],
        "inferred": [
            {"assertion": 1, "accepted": True, "reason": "fixture"},
            {"assertion": 2, "accepted": False, "reason": "should be literal"},
        ],
        "problems": ["Assertion 2's basis should be literal rather than inferred."],
        "approve": False,
    }
    approved, feedback = review_decision(response, test, ["WT-02-C1", "WT-02-C2"])
    assert approved and feedback == []
    refused = {
        "clauses": [{"clause": "WT-02-C1", "proved": False, "reason": "not the file"}],
        "inferred": [{"assertion": 1, "accepted": False, "reason": "not in the quote"}],
        "problems": ["Assertion 1 is not the converted file."],
        "approve": False,
    }
    file_only = {"assertions": [test["assertions"][0]]}
    approved, feedback = review_decision(refused, file_only, ["WT-02-C1"])
    assert not approved and feedback


def test_repetitive_tail_is_recognised():
    assert repetitive("}, 1" * 80)
    assert not repetitive('{"steps": [{"tool": "run_process"}]}')


def test_sequence_cannot_reuse_one_evidence_field():
    same = {
        "assertions": [
            {
                "step": 2,
                "field": "evidence",
                "extract": {"kind": "json_pointer", "arg": "/checkbox_present"},
                "expected": False,
            },
            {
                "step": 2,
                "field": "evidence",
                "extract": {"kind": "json_pointer", "arg": "/checkbox_present"},
                "expected": True,
            },
        ]
    }
    problems = conflicting_observation_problems(same)
    assert problems and "own evidence field" in problems[0]
    distinct = {
        "assertions": [
            {
                "step": 2,
                "field": "evidence",
                "extract": {"kind": "json_pointer", "arg": "/checkbox_removed"},
                "expected": True,
            },
            {
                "step": 2,
                "field": "evidence",
                "extract": {"kind": "json_pointer", "arg": "/checkbox_restored"},
                "expected": True,
            },
        ]
    }
    assert conflicting_observation_problems(distinct) == []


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
    requirement = "Activating Remove removes the checkbox. The restored checkbox is unchecked."
    present = {
        "quote": "Activating Remove removes the checkbox",
        "basis": "inferred",
        "compare": "equals",
        "expected": False,
    }
    assert grounding_problems(present, requirement) == []
    sentence = {
        "quote": "The restored checkbox is unchecked",
        "basis": "literal",
        "compare": "equals",
        "expected": "Checkbox checked: False",
    }
    sentence_problems = grounding_problems(sentence, requirement)
    assert sentence_problems and "checkbox_checked equals false" in sentence_problems[0]
    assert "mark the assertion inferred" not in sentence_problems[0].lower()
    inferred_sentence = {**sentence, "basis": "inferred"}
    inferred_problems = grounding_problems(inferred_sentence, requirement)
    assert inferred_problems and "do not mark a sentence inferred" in inferred_problems[0].lower()


def test_converted_fixture_is_grounded():
    requirement = (
        "Running `upper sample.txt` prints the file content converted to uppercase, "
        'starting with "THE QUICK BROWN FOX".'
    )
    fixture = "the quick brown fox\njumps over\nthe lazy dog\n"
    assertion = {
        "quote": "prints the file content converted to uppercase",
        "basis": "inferred",
        "compare": "equals",
        "expected": fixture.upper(),
    }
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
    lower = {
        "quote": "prints the file content converted to lowercase",
        "basis": "inferred",
        "compare": "equals",
        "expected": "THE QUICK BROWN FOX\n".lower(),
    }
    assert (
        grounding_problems(
            lower,
            "Running `lower sample.txt` prints the file content converted to lowercase.",
            {"sample.txt": "THE QUICK BROWN FOX\n"},
        )
        == []
    )
    shape = {
        "quote": "prints the file content converted to uppercase",
        "basis": "inferred",
        "compare": "matches",
        "expected": r"^[A-Z\s\n]+$",
    }
    shape_problems = grounding_problems(shape, requirement, fixtures)
    assert shape_problems and "Do not use matches to guess the shape" in shape_problems[0]


def test_framework_revision_reports_git_commit():
    info = framework_revision()
    assert info["version"]
    assert info["commit"]
    assert info["short"] == info["commit"][:12]
    assert info["display"].startswith(info["short"])
    assert "dirty" in info
