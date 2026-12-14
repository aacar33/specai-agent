import copy
import json
import sqlite3
from pathlib import Path

import pytest

from conftest import WORDTOOL_TESTS, FakeModels, Script, check, step
from specai import cli
from specai.agent import ProbeError
from specai.cli import scenario_tally
from specai.logbook import render_log, render_text_log
from specai.report import qualification_gaps, render_html


def test_windows_cmd_rejects_a_bash_heredoc():
    import os

    from specai.agent import probe_action_problems, shell_command_problems, windows_shell_problems

    command = "python - <<'PY'\nprint(1)\nPY"
    message = windows_shell_problems(command, windows=True)[0]
    assert "Windows cmd" in message and "write_file" in message
    assert windows_shell_problems("python helper.py", windows=True) == []
    assert windows_shell_problems(command, windows=False) == []
    if os.name != "nt":
        return
    assert "Windows cmd" in probe_action_problems({"tool": "run_shell", "args": {"command": command}})[0]
    problems = shell_command_problems({"steps": [{"tool": "run_shell", "args": {"command": command}}]})
    assert problems and problems[0].startswith("Step 1:")


def test_windows_cmd_rejects_bash_backgrounding():
    from specai.agent import windows_shell_problems

    message = windows_shell_problems("python server.py --port 18080 &", windows=True)[0]
    assert "already-listening" in message and "start /b" in message
    assert "process control" in windows_shell_problems("nohup python server.py --port 18080", windows=True)[0]
    assert "process control" in windows_shell_problems("start /b python server.py --port 18080", windows=True)[0]
    assert windows_shell_problems("python server.py --port 18080", windows=True) == []
    assert windows_shell_problems("python server.py --port 18080 &", windows=False) == []


def test_json_extract_rejects_curl_http_code_glued_onto_stdout():
    from specai.agent import glued_json_stdout_problems

    bad = {
        "steps": [
            {
                "tool": "run_shell",
                "args": {"command": 'curl -s -w "%{http_code}" http://127.0.0.1:18080/items'},
            }
        ],
        "assertions": [
            {
                "step": 1,
                "field": "stdout",
                "extract": {"kind": "json_count", "arg": ""},
                "compare": "equals",
                "expected": 3,
            }
        ],
    }
    assert glued_json_stdout_problems(bad)
    good = {
        "steps": [{"tool": "run_shell", "args": {"command": "python fetch.py"}}],
        "assertions": bad["assertions"],
    }
    assert glued_json_stdout_problems(good) == []


def test_process_start_only_is_not_a_product_response(make_loop, tmp_path, monkeypatch):
    from specai.agent import probe_action_problems
    from specai.policy import Toolbox, process_start_only

    assert process_start_only("python server.py --port 18080")
    assert process_start_only("nohup python server.py --port 18080 > server.log 2>&1 & echo $!")
    assert not process_start_only(
        "python -c \"import urllib.request; print(urllib.request.urlopen('http://127.0.0.1:18080/items').read().decode())\""
    )
    refused = probe_action_problems({"tool": "run_shell", "args": {"command": "python server.py --port 18080"}})
    assert refused and "only starts a process" in refused[0]

    contract = tmp_path / "contract.md"
    contract.write_text(
        "# Inventory\n\nTarget ID: inventory\n\n```access\n"
        '{"workspace": {"network": true}}\n```\n\n'
        "- INV-01. GET /items returns HTTP status 200.\n",
        encoding="utf-8",
    )
    turns = {"n": 0}

    def probe(prompt, schema, meta):
        turns["n"] += 1
        if turns["n"] == 1:
            return {
                "reasoning": "start",
                "action": {"tool": "run_shell", "args": {"command": "python server.py --port 18080"}},
            }
        return {
            "reasoning": "request",
            "action": {"tool": "run_shell", "args": {"command": "python fetch.py"}},
        }

    script = Script(probe=probe)
    loop, models = make_loop(script, contract)
    original = Toolbox.call

    def fake(self, phase, tool, args, **context):
        command = args.get("command", "")
        if tool == "run_shell" and "fetch.py" in command:
            return "c2", {"exit_code": 0, "stdout": '[{"sku":"A1"}]', "stderr": "", "evidence": [{"sku": "A1"}]}
        return original(self, phase, tool, args, **context)

    monkeypatch.setattr(Toolbox, "call", fake)
    with models.session("designer") as client:
        loop.probe(client)
    assert any("only starts a process" in item.get("error", "") for item in loop.probes)
    assert any("Probing stops after this one call" in item["message"] for item in loop.decisions)


def test_refused_scenarios_are_not_counted_as_planned():
    scenarios = [
        {"review": {"approved": True}, "final": {"status": "PASS"}},
        {"review": {"approved": True}, "final": {"status": "FAIL"}},
        {"review": {"approved": False, "source": "grounding"}, "final": {"status": "NOT_RUN"}},
    ]
    assert scenario_tally(scenarios) == {"passed": 1, "planned": 2}


def verdicts(requirements):
    return {item["id"]: item["verdict"] for item in requirements}


def test_healthy_product_passes_every_requirement(make_loop):
    script = Script()
    loop, models = make_loop(script)
    requirements = loop.run()
    assert verdicts(requirements) == {"WT-01": "PASS", "WT-02": "PASS", "WT-03": "PASS"}
    assert all(clause["verified"] for item in requirements for clause in item["clauses"])
    assert models.sessions == ["designer", "coder"]
    assert loop.probes[0]["result"]["stdout"].startswith("usage: wordtool")


def test_approved_plan_is_reused_without_designer(make_loop, tmp_path):
    first, models = make_loop(Script())
    first.plans_dir = tmp_path / "plans"
    first.reuse_plan = True
    first.run()
    assert first.plan_source == "generated"
    assert ("designer", "probe", None) in models.handler.phases or any(
        role == "designer" for role, _, _ in models.handler.phases
    )
    assert any("Saved design-approved plan" in item["message"] for item in first.decisions)

    script = Script()
    second, models2 = make_loop(script)
    second.plans_dir = tmp_path / "plans"
    second.reuse_plan = True
    requirements = second.run()
    assert second.plan_source == "cache"
    assert models2.sessions == ["coder"]
    assert ("designer", "probe", None) not in script.phases
    assert ("coder", "design-review", None) not in script.phases
    assert verdicts(requirements) == {"WT-01": "PASS", "WT-02": "PASS", "WT-03": "PASS"}


def test_until_plan_stops_before_coder(make_loop, tmp_path):
    loop, models = make_loop(Script())
    loop.run_dir = tmp_path / "partial"
    loop.run_dir.mkdir()
    loop.until = "plan"
    loop.reuse_plan = False
    requirements = loop.run()
    assert loop.completed_stage == "plan"
    assert models.sessions == ["designer"]
    assert (tmp_path / "partial" / "checkpoint.json").is_file()
    assert loop.scenarios
    assert all(scenario.get("final", {}).get("status") == "NOT_RUN" for scenario in loop.scenarios)
    assert all(item["verdict"] == "INCONCLUSIVE" for item in requirements)


def test_fresh_plan_cannot_combine_with_from_run(tmp_path):
    from types import SimpleNamespace

    from specai.checkpoint import CheckpointError, save_checkpoint
    from specai.cli import resolve_resume
    from specai.contract import load_contract

    contract = load_contract(Path(__file__).resolve().parents[1] / "tests" / "fixtures" / "wordtool" / "contract.md")
    prior = tmp_path / "prior"
    prior.mkdir()
    save_checkpoint(
        prior,
        contract_sha256=contract.sha256,
        completed_stage="plan",
        interface={},
        probes=[],
        clauses=[],
        scenarios=[],
        design_review={},
        plan_gaps={},
    )
    args = SimpleNamespace(from_run=prior, fresh_plan=True, until="code")
    with pytest.raises(CheckpointError, match="fresh-plan"):
        resolve_resume(args, contract)


def test_from_run_resumes_into_code_then_stops(make_loop, tmp_path):
    first, _ = make_loop(Script())
    first.run_dir = tmp_path / "probe-plan"
    first.run_dir.mkdir()
    first.until = "design-review"
    first.reuse_plan = False
    first.run()
    assert first.completed_stage == "design-review"
    assert first.design_review.get("approved")

    script = Script()
    second, models = make_loop(script)
    second.run_dir = tmp_path / "code-only"
    second.run_dir.mkdir()
    second.until = "code"
    second.from_stage = "code"
    second.reuse_plan = False
    second.restore_checkpoint(json.loads((first.run_dir / "checkpoint.json").read_text(encoding="utf-8")))
    second.from_stage = "code"
    requirements = second.run()
    assert second.completed_stage == "code"
    assert models.sessions == ["coder"]
    assert ("coder", "design-review", None) not in script.phases
    assert any("test" in scenario for scenario in second.scenarios)
    assert all(scenario.get("execution") is None for scenario in second.scenarios)
    assert all(item["verdict"] == "INCONCLUSIVE" for item in requirements)


def test_faulty_product_is_reported_as_a_defect(make_loop):
    loop, models = make_loop(Script(), variables={"PRODUCT": "./product-faulty"})
    requirements = loop.run()
    assert verdicts(requirements) == {"WT-01": "FAIL", "WT-02": "PASS", "WT-03": "PASS"}
    scenario = loop.scenarios[0]
    failed = [item for item in scenario["execution"]["assertions"] if not item["passed"]]
    assert [(item["clause"], item["actual"]) for item in failed] == [("WT-01-C2", "words: 7")]
    assert scenario["triage"]["category"] == "product_defect"
    assert models.sessions == ["designer", "coder", "healer"]


def test_defect_must_cite_a_failed_assertion(make_loop):
    script = Script(triage={"category": "product_defect", "assertion": 1, "reason": "guess"})
    loop, _ = make_loop(script, variables={"PRODUCT": "./product-faulty"})
    requirements = loop.run()
    assert verdicts(requirements)["WT-01"] == "INCONCLUSIVE"
    assert loop.scenarios[0]["triage"]["category"] == "uncertain"


def test_converted_fixture_is_an_acceptable_expectation(make_loop):
    text = (
        (Path(__file__).resolve().parents[1] / "tests" / "fixtures" / "wordtool" / "fixtures" / "sample.txt")
        .read_text(encoding="utf-8")
        .replace("\r\n", "\n")
    )
    tests = copy.deepcopy(WORDTOOL_TESTS)
    tests["WT-02-S1"]["assertions"] = [
        check(
            1,
            "stdout",
            "whole",
            "",
            "equals",
            text.upper(),
            "WT-02-C1",
            "prints the file content converted to uppercase",
            "inferred",
        ),
    ]
    prompts = []

    def write(prompt, schema, meta):
        prompts.append(prompt)
        return tests[meta["scenario"]]

    loop, _ = make_loop(Script(**{"test": write}))
    requirements = loop.run()
    assert "that fixture after the conversion the requirement states" in prompts[0]
    assert "Do not use matches to restate a quoted string" in prompts[0]
    assert "write_file to create a helper script" in prompts[0]
    assert "not /evidence/heading" in prompts[0]
    assert "Never invent pass/fail banners" in prompts[0]
    assert "scenario id plus .py" in prompts[0]
    assert "role and accessible name" in prompts[0]
    assert "do not hardcode the requirement's expected strings" in prompts[0]
    assert "checkbox_checked equals false" in prompts[0]
    assert "own evidence field" in prompts[0]
    assert loop.scenarios[1]["review"]["source"] == "no-code-review"
    assert loop.scenarios[1]["final"]["status"] == "PASS"
    assert loop.scenarios[1]["final"]["assertions"][0]["actual"] == text.upper()
    assert verdicts(requirements)["WT-02"] == "PASS"


def test_probe_observation_is_not_accepted_as_the_expectation(make_loop):
    copied = copy.deepcopy(WORDTOOL_TESTS)
    copied["WT-01-S1"]["assertions"][1].update(expected="goodbye", basis="inferred")

    def first_draft(prompt, schema, meta):
        return copied[meta["scenario"]] if meta["scenario"] == "WT-01-S1" else WORDTOOL_TESTS[meta["scenario"]]

    script = Script(**{"test": first_draft})
    loop, models = make_loop(script)
    requirements = loop.run()
    assert ("coder", "test-retry", "WT-01-S1") in script.phases
    assert "appears nowhere in the requirement" in " ".join(
        problem for item in loop.decisions if item.get("problems") for problem in item["problems"]
    )
    assert loop.scenarios[0]["test"]["assertions"][1]["expected"] == "words: 9"
    assert loop.scenarios[0]["review"]["source"] == "no-code-review"
    assert models.sessions == ["designer", "coder"]
    assert verdicts(requirements)["WT-01"] == "PASS"


def test_ungrounded_expectation_is_retried_then_blocked(make_loop):
    tests = copy.deepcopy(WORDTOOL_TESTS)
    tests["WT-01-S1"]["assertions"][1]["expected"] = "words: 7"
    loop, _ = make_loop(Script(tests=tests))
    requirements = loop.run()
    scenario = loop.scenarios[0]
    assert scenario["review"]["source"] == "grounding"
    assert "execution" not in scenario
    assert verdicts(requirements)["WT-01"] == "INCONCLUSIVE"


def test_malformed_extraction_is_caught_before_review(make_loop):
    tests = copy.deepcopy(WORDTOOL_TESTS)
    tests["WT-01-S1"]["assertions"][0]["extract"]["arg"] = ""
    script = Script(tests=tests)
    loop, _ = make_loop(script)
    loop.run()
    assert ("coder", "test-retry", "WT-01-S1") in script.phases
    assert "is not a line number" in loop.scenarios[0]["review"]["feedback"][0]
    assert '"1" for the first line' in loop.scenarios[0]["review"]["feedback"][0]


def test_cut_off_answer_is_returned_for_correction(make_loop):
    from specai.llm import ModelError

    prompts = []

    def first(prompt, schema, meta):
        raise ModelError(
            "planner output ended with length during test. The answer repeated the same tokens "
            "and never finished. Return one short complete answer."
        )

    def corrected(prompt, schema, meta):
        prompts.append(prompt)
        return WORDTOOL_TESTS[meta["scenario"]]

    loop, _ = make_loop(Script(**{"test": first, "test-retry": corrected}))
    requirements = loop.run()
    assert "repeated the same tokens" in prompts[0]
    assert "Writers use it to check the length" in prompts[0]
    assert verdicts(requirements) == {"WT-01": "PASS", "WT-02": "PASS", "WT-03": "PASS"}


def test_transport_failure_is_not_retried_as_a_correction(make_loop):
    from specai.llm import ModelError

    def failed(prompt, schema, meta):
        raise ModelError("planner call failed during test: timed out")

    script = Script(**{"test": failed})
    loop, _ = make_loop(script)
    requirements = loop.run()
    assert ("coder", "test-retry", "WT-01-S1") not in script.phases
    assert "timed out" in loop.scenarios[0]["generation_error"]
    assert verdicts(requirements)["WT-01"] == "INCONCLUSIVE"


def test_quoted_values_marked_inferred_become_literal(make_loop):
    tests = copy.deepcopy(WORDTOOL_TESTS)
    for assertion in tests["WT-01-S1"]["assertions"]:
        assertion["basis"] = "inferred"
    loop, _ = make_loop(Script(tests=tests))
    loop.run()
    assert [item["basis"] for item in loop.scenarios[0]["test"]["assertions"]] == ["literal"] * 3


def test_design_review_sees_contract_context(make_loop):
    prompts = []

    def design_review(prompt, schema, meta):
        prompts.append(prompt)
        return Script()("coder", "design-review", prompt, schema, meta)

    loop, _ = make_loop(Script(**{"design-review": design_review}))
    loop.run()
    assert "WT-01" in prompts[0]
    assert "sample.txt" in prompts[0] or "Writers use it to check the length" in prompts[0]


def test_design_rejection_reloads_designer_then_coder_writes(make_loop):
    def design_review(prompt, schema, meta):
        ids = schema["properties"]["scenarios"]["items"]["properties"]["scenario"]["enum"]
        return {
            "scenarios": [{"scenario": scenario, "accepted": False, "reason": "needs work"} for scenario in ids],
            "problems": ["scenarios need clearer situations"],
            "approve": False,
        }

    script = Script(**{"design-review": design_review})
    loop, models = make_loop(script)
    requirements = loop.run()
    assert ("coder", "design-review", None) in script.phases
    assert ("designer", "plan-repair", None) in script.phases
    assert ("coder", "test", "WT-01-S1") in script.phases
    assert verdicts(requirements) == {"WT-01": "PASS", "WT-02": "PASS", "WT-03": "PASS"}
    assert models.sessions == ["designer", "coder", "designer", "coder"]


def wrong_location_tests():
    tests = copy.deepcopy(WORDTOOL_TESTS)
    tests["WT-01-S1"]["assertions"][1]["field"] = "stderr"
    return tests


def test_test_error_is_repaired_and_rerun(make_loop):
    script = Script(
        tests=wrong_location_tests(),
        triage={"category": "test_error", "assertion": 2, "reason": "read stderr instead of stdout"},
        repair=lambda prompt, schema, meta: WORDTOOL_TESTS[meta["scenario"]],
    )
    loop, _ = make_loop(script)
    requirements = loop.run()
    scenario = loop.scenarios[0]
    assert scenario["execution"]["status"] == "FAIL"
    assert scenario["repair"]["execution"]["status"] == "PASS"
    assert scenario["final"]["repaired"] is True
    assert verdicts(requirements)["WT-01"] == "PASS"


def test_repair_may_not_change_expectations(make_loop):
    weakened = copy.deepcopy(WORDTOOL_TESTS["WT-01-S1"])
    weakened["assertions"][1].update(compare="contains", expected="words:", quote='the line "words: 9"')
    script = Script(
        tests=wrong_location_tests(),
        triage={"category": "test_error", "assertion": 2, "reason": "wrong field"},
        repair=weakened,
        **{"repair-retry": weakened},
    )
    loop, _ = make_loop(script)
    requirements = loop.run()
    scenario = loop.scenarios[0]
    assert "may not change" in scenario["repair"]["rejected"]
    assert "execution" not in scenario["repair"]
    assert verdicts(requirements)["WT-01"] == "INCONCLUSIVE"


def test_repair_rejects_unchanged_helper_then_retries(make_loop):
    failed = wrong_location_tests()
    retry_prompts = []

    def first_repair(prompt, schema, meta):
        return failed[meta["scenario"]]

    def second_repair(prompt, schema, meta):
        retry_prompts.append(prompt)
        return WORDTOOL_TESTS[meta["scenario"]]

    script = Script(
        tests=failed,
        triage={"category": "test_error", "assertion": 2, "reason": "wrong field"},
        repair=first_repair,
        **{"repair-retry": second_repair},
    )
    loop, _ = make_loop(script)
    requirements = loop.run()
    scenario = loop.scenarios[0]
    assert ("healer", "repair", "WT-01-S1") in script.phases
    assert ("healer", "repair-retry", "WT-01-S1") in script.phases
    assert "unchanged from the failed test" in retry_prompts[0]
    assert scenario["repair"]["execution"]["status"] == "PASS"
    assert verdicts(requirements)["WT-01"] == "PASS"


def invented_plan():
    bad = json.loads(json.dumps(Script()("designer", "plan", "", {}, {})))
    bad["requirements"][0]["clauses"][1] = 'the line "words: 10"'
    return bad


def test_focused_context_keeps_only_the_requirement_under_test(make_loop):
    loop, _ = make_loop(Script())
    text = loop.focused_context("WT-01")
    assert "WT-01" in text and "words: 9" in text
    assert "WT-02" not in text and "WT-03" not in text
    assert "sample.txt" in text


def test_rejected_clause_names_the_words_that_are_contiguous():
    from specai.agent import contiguous_parts, heal_clause_text

    source = "get /items returns http status 200 and a json array of 3 items"
    assert contiguous_parts("get /items returns a json array of 3 items", source) == [
        "get /items returns",
        "a json array of 3 items",
    ]
    assert (
        heal_clause_text("get /items returns a json array of 3 items", source, {"get /items returns http status 200"})
        == "a json array of 3 items"
    )
    source = 'get /items/a1 returns a json object whose name is "bolt" and whose qty is 40'
    assert contiguous_parts("get /items/a1 returns a json object whose qty is 40", source) == [
        "get /items/a1 returns a json object whose",
        "whose qty is 40",
    ]
    assert (
        heal_clause_text(
            "get /items/a1 returns a json object whose qty is 40",
            source,
            {'get /items/a1 returns a json object whose name is "bolt"'},
            ("bolt",),
        )
        == "whose qty is 40"
    )
    assert contiguous_parts("nothing here", source) == []


def test_accept_plan_heals_a_joined_second_clause(make_loop, tmp_path):
    contract = tmp_path / "contract.md"
    contract.write_text(
        "# Inventory\n\nTarget ID: inventory\n\n```access\n"
        '{"workspace": {"network": true}}\n```\n\n'
        "- INV-01. GET /items returns HTTP status 200 and a JSON array of 3 items.\n"
        '- INV-02. GET /items/A1 returns a JSON object whose name is "Bolt" and whose qty is 40.\n'
        '- INV-03. GET /items/ZZ returns HTTP status 404 with the JSON field error equal to "not found".\n',
        encoding="utf-8",
    )
    loop, _ = make_loop(Script(), contract=contract)
    problems = loop.accept_plan(
        {
            "requirements": [
                {
                    "requirement": "INV-01",
                    "clauses": ["GET /items returns HTTP status 200", "GET /items returns a JSON array of 3 items"],
                    "scenarios": [{"title": "List", "kind": "positive", "situation": "GET /items", "clauses": [1, 2]}],
                },
                {
                    "requirement": "INV-02",
                    "clauses": [
                        'GET /items/A1 returns a JSON object whose name is "Bolt"',
                        "GET /items/A1 returns a JSON object whose qty is 40",
                    ],
                    "scenarios": [{"title": "A1", "kind": "positive", "situation": "GET /items/A1", "clauses": [1, 2]}],
                },
                {
                    "requirement": "INV-03",
                    "clauses": [
                        "GET /items/ZZ returns HTTP status 404",
                        'GET /items/ZZ returns the JSON field error equal to "not found"',
                    ],
                    "scenarios": [{"title": "ZZ", "kind": "negative", "situation": "GET /items/ZZ", "clauses": [1, 2]}],
                },
            ]
        }
    )
    assert problems == []
    by_req = {}
    for clause in loop.clauses:
        by_req.setdefault(clause["requirement"], []).append(clause["quote"])
    assert by_req["INV-01"] == ["GET /items returns HTTP status 200", "a JSON array of 3 items"]
    assert by_req["INV-02"] == ['GET /items/A1 returns a JSON object whose name is "Bolt"', "whose qty is 40"]
    assert by_req["INV-03"] == ["GET /items/ZZ returns HTTP status 404", 'the JSON field error equal to "not found"']
    assert all(len(scenario["clauses"]) == 2 for scenario in loop.scenarios)


def test_accept_plan_heals_global_clause_indexes_onto_local_numbers(make_loop, tmp_path):
    contract = tmp_path / "contract.md"
    contract.write_text(
        "# Inventory\n\nTarget ID: inventory\n\n```access\n"
        '{"workspace": {"network": true}}\n```\n\n'
        "- INV-01. GET /items returns HTTP status 200 and a JSON array of 3 items.\n"
        '- INV-02. GET /items/A1 returns a JSON object whose name is "Bolt" and whose qty is 40.\n'
        '- INV-03. GET /items/ZZ returns HTTP status 404 with the JSON field error equal to "not found".\n',
        encoding="utf-8",
    )
    loop, _ = make_loop(Script(), contract=contract)
    problems = loop.accept_plan(
        {
            "requirements": [
                {
                    "requirement": "INV-01",
                    "clauses": ["GET /items returns HTTP status 200", "a JSON array of 3 items"],
                    "scenarios": [{"title": "List", "kind": "positive", "situation": "GET /items", "clauses": [1, 2]}],
                },
                {
                    "requirement": "INV-02",
                    "clauses": [
                        'GET /items/A1 returns a JSON object whose name is "Bolt"',
                        "whose qty is 40",
                    ],
                    # Model numbered clauses globally across requirements.
                    "scenarios": [{"title": "A1", "kind": "positive", "situation": "GET /items/A1", "clauses": [3, 4]}],
                },
                {
                    "requirement": "INV-03",
                    "clauses": [
                        "GET /items/ZZ returns HTTP status 404",
                        'the JSON field error equal to "not found"',
                    ],
                    "scenarios": [{"title": "ZZ", "kind": "negative", "situation": "GET /items/ZZ", "clauses": [5, 6]}],
                },
            ]
        }
    )
    assert problems == []
    assert {scenario["id"] for scenario in loop.scenarios} == {"INV-01-S1", "INV-02-S1", "INV-03-S1"}
    assert all(len(scenario["clauses"]) == 2 for scenario in loop.scenarios)


def test_plan_repair_shows_the_requirement_and_the_contiguous_words(make_loop):
    seen = {}

    def repair(prompt, schema, meta):
        seen["prompt"] = prompt
        return Script()("designer", "plan", "", {}, {})

    plan = invented_plan()
    plan["requirements"][0]["clauses"][1] = "this invented outcome appears nowhere in the requirement text"
    loop, _ = make_loop(Script(plan=plan, **{"plan-repair": repair}))
    loop.run()
    assert "The requirement reads" in seen["prompt"]
    assert "not an exact quote" in seen["prompt"]


def test_plan_with_invented_quote_gets_one_repair(make_loop):
    script = Script(plan=invented_plan())
    loop, _ = make_loop(script)
    requirements = loop.run()
    assert ("designer", "plan-repair", None) in script.phases
    assert verdicts(requirements) == {"WT-01": "PASS", "WT-02": "PASS", "WT-03": "PASS"}


def test_plan_that_drops_a_contracted_value_cannot_pass(make_loop):
    plan = invented_plan()
    plan["requirements"][0]["clauses"] = ['prints the line "lines: 3"', "exits with code 0"]
    plan["requirements"][0]["scenarios"][0]["clauses"] = [1, 2]
    script = Script(plan=plan, **{"plan-repair": plan})
    loop, _ = make_loop(script)
    requirements = loop.run()
    assert 'no clause containing the contracted value "words: 9"' in " ".join(requirements[0]["reasons"])
    assert verdicts(requirements)["WT-01"] == "INCONCLUSIVE"


def test_unrepaired_invented_quote_blocks_the_requirement(make_loop):
    script = Script(plan=invented_plan(), **{"plan-repair": invented_plan()})
    loop, _ = make_loop(script)
    requirements = loop.run()
    reasons = " ".join(requirements[0]["reasons"])
    assert "not an exact quote" in reasons or 'contracted value "words: 9"' in reasons
    assert verdicts(requirements) == {"WT-01": "INCONCLUSIVE", "WT-02": "PASS", "WT-03": "PASS"}
    assert any(scenario["requirement"] == "WT-01" for scenario in loop.scenarios)
    assert any(scenario["requirement"] == "WT-02" for scenario in loop.scenarios)


def test_probe_asks_again_after_a_cut_off_answer(make_loop):
    from specai.llm import ModelError

    state = {"n": 0}

    def probe(prompt, schema, meta):
        state["n"] += 1
        if state["n"] == 1:
            raise ModelError(
                "designer output ended with length during probe. The answer was cut off before it finished "
                "after 700 completion tokens (max_tokens=700). Return one shorter complete answer."
            )
        return {"reasoning": "count the sample", "action": step("count", "sample.txt")}

    loop, _ = make_loop(Script(probe=probe))
    requirements = loop.run()
    assert state["n"] == 2
    assert any("asking again" in item["message"] for item in loop.decisions)
    assert verdicts(requirements)["WT-01"] == "PASS"


def test_probe_stops_after_one_product_call(make_loop):
    def probe(prompt, schema, meta):
        if meta["turn"] == 1:
            return {"reasoning": "see the count", "action": step("count", "sample.txt")}
        if meta["turn"] == 2:
            return {"reasoning": "help", "action": step("--help")}
        return {"reasoning": "read the fixture", "action": {"tool": "read_file", "args": {"path": "sample.txt"}}}

    loop, _ = make_loop(Script(probe=probe))
    loop.run()
    assert "result" in loop.probes[0]
    assert "words:" in loop.probes[0]["result"]["stdout"]
    assert len(loop.probes) == 1
    assert any("Probing stops after this one call" in item["message"] for item in loop.decisions)


def test_probe_continues_after_a_helper_traceback(make_loop):
    prompts = []

    def probe(prompt, schema, meta):
        prompts.append(prompt)
        if meta["turn"] == 1:
            return {
                "reasoning": "write a helper",
                "action": {
                    "tool": "write_file",
                    "args": {"path": "crash.py", "content": "raise RuntimeError('missing frame')\n"},
                },
            }
        if meta["turn"] == 2:
            return {"reasoning": "run it", "action": {"tool": "run_shell", "args": {"command": "python crash.py"}}}
        if meta["turn"] == 3:
            return {"reasoning": "see the count", "action": step("count", "sample.txt")}
        return {"reasoning": "done", "action": {"tool": "finish", "args": {}}}

    loop, _ = make_loop(Script(probe=probe))
    loop.run()
    assert "page under test" in prompts[0]
    assert "Do not use page.frame" in prompts[0]
    assert "Traceback (most recent call last):" in prompts[2]
    assert any("Probing continues" in item["message"] for item in loop.decisions)
    assert any("Probing stops after this one call" in item["message"] for item in loop.decisions)
    assert loop.probes[1]["result"]["exit_code"] != 0
    assert "words:" in loop.probes[-1]["result"]["stdout"]


def test_probe_rejects_broad_playwright_helpers(make_loop, tmp_path):
    broad = (
        "from playwright.sync_api import sync_playwright\n"
        "page.goto('https://example.test/form')\n"
        "page.locator('input[type=\"text\"]').fill('x')\n"
    )

    def probe(prompt, schema, meta):
        if meta["turn"] == 1:
            return {
                "reasoning": "write helper",
                "action": {
                    "tool": "write_file",
                    "args": {"path": "probe.py", "content": broad},
                },
            }
        if meta["turn"] == 2:
            return {"reasoning": "see the count", "action": step("count", "sample.txt")}
        return {"reasoning": "done", "action": {"tool": "finish", "args": {}}}

    loop, _ = make_loop(Script(probe=probe))
    loop.run()
    assert "broad Playwright selector" in loop.probes[0]["error"]
    assert not (loop.toolbox.workspace / "probe.py").exists()
    assert "result" in loop.probes[1]
    assert any("Probing stops after this one call" in item["message"] for item in loop.decisions)


def test_policy_refusal_during_probe_is_recorded(make_loop):
    script = Script(
        probe=lambda prompt, schema, meta: (
            {"reasoning": "peek", "action": {"tool": "read_file", "args": {"path": "../contract.md"}}}
            if meta["turn"] == 1
            else {"reasoning": "done", "action": {"tool": "finish", "args": {}}}
        )
    )
    loop, _ = make_loop(script)
    with pytest.raises(ProbeError, match="without a response from the product"):
        loop.run()
    assert "outside the permitted root" in loop.probes[0]["error"]
    assert [phase for _, phase, _ in script.phases] == ["probe", "probe"]


def test_unreachable_product_stops_before_a_plan(make_loop, tmp_path, monkeypatch):
    from specai.policy import Toolbox, ToolError

    contract = tmp_path / "contract.md"
    contract.write_text(
        "# Inventory\n\nTarget ID: inventory\n\n```access\n"
        '{"workspace": {"network": true}}\n```\n\n'
        "- INV-01. GET /items returns HTTP status 200.\n",
        encoding="utf-8",
    )
    script = Script(
        probe=lambda prompt, schema, meta: {
            "reasoning": "call the API",
            "action": {"tool": "run_shell", "args": {"command": "python fetch.py"}},
        }
    )
    loop, _ = make_loop(script, contract)
    original = Toolbox.call

    def fail(self, phase, tool, args, **context):
        if tool == "run_shell":
            raise ToolError("HTTP request failed: connection refused")
        return original(self, phase, tool, args, **context)

    monkeypatch.setattr(Toolbox, "call", fail)
    with pytest.raises(ProbeError, match="could not reach the product"):
        loop.run()
    assert [phase for _, phase, _ in script.phases] == ["probe"]


def test_shell_timeout_during_probe_continues_so_a_later_call_can_reach_the_product(make_loop, tmp_path, monkeypatch):
    from specai.policy import Toolbox, ToolError

    contract = tmp_path / "contract.md"
    contract.write_text(
        "# Inventory\n\nTarget ID: inventory\n\n```access\n"
        '{"workspace": {"network": true}}\n```\n\n'
        "- INV-01. GET /items returns HTTP status 200.\n",
        encoding="utf-8",
    )
    turns = {"n": 0}

    def probe(prompt, schema, meta):
        turns["n"] += 1
        if turns["n"] == 1:
            return {
                "reasoning": "slow helper",
                "action": {
                    "tool": "run_shell",
                    "args": {"command": 'python -c "import time; time.sleep(30)"'},
                },
            }
        return {
            "reasoning": "request items",
            "action": {"tool": "run_shell", "args": {"command": "python fetch.py"}},
        }

    script = Script(probe=probe)
    loop, models = make_loop(script, contract)
    original = Toolbox.call

    def flaky(self, phase, tool, args, **context):
        command = args.get("command", "")
        if tool == "run_shell" and "time.sleep" in command:
            raise ToolError("Shell timed out after 60 s")
        if tool == "run_shell" and "fetch.py" in command:
            return "c1", {"exit_code": 0, "stdout": '[{"sku":"A1"}]', "stderr": "", "evidence": [{"sku": "A1"}]}
        return original(self, phase, tool, args, **context)

    monkeypatch.setattr(Toolbox, "call", flaky)
    with models.session("designer") as client:
        loop.probe(client)
    assert any(item.get("error", "").startswith("Shell timed out") for item in loop.probes)
    assert any("result" in item for item in loop.probes)
    assert any("Probing stops after this one call" in item["message"] for item in loop.decisions)


def test_install_timeout_during_probe_is_not_product_unreachable(make_loop, tmp_path, monkeypatch):
    from specai.policy import Toolbox, ToolError

    contract = tmp_path / "contract.md"
    contract.write_text(
        '# Form\n\nTarget ID: form\n\n```access\n{"workspace": {"network": true}}\n```\n\n- FORM-01. Shows "ok".\n',
        encoding="utf-8",
    )
    turns = {"n": 0}

    def probe(prompt, schema, meta):
        turns["n"] += 1
        if turns["n"] == 1:
            return {
                "reasoning": "install",
                "action": {
                    "tool": "run_shell",
                    "args": {"command": "python -m playwright install chromium"},
                },
            }
        return {
            "reasoning": "hit the page",
            "action": {
                "tool": "run_shell",
                "args": {"command": "python -c \"print('ready')\""},
            },
        }

    script = Script(probe=probe)
    loop, models = make_loop(script, contract)
    original = Toolbox.call

    def flaky(self, phase, tool, args, **context):
        if tool == "run_shell" and "playwright install" in args.get("command", ""):
            raise ToolError("Shell timed out after 600 s")
        return original(self, phase, tool, args, **context)

    monkeypatch.setattr(Toolbox, "call", flaky)
    with models.session("designer") as client:
        loop.probe(client)
    assert any("error" in item and "timed out" in item["error"] for item in loop.probes)
    assert any("result" in item for item in loop.probes)
    assert any("Probing stops after this one call" in item["message"] for item in loop.decisions)


def test_unreachable_probe_is_a_run_error(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(cli, "LlamaModels", lambda *args, **kwargs: FakeModels(Script()))
    monkeypatch.setattr(
        cli, "model_paths", lambda args: {"llama": None, "designer": None, "coder": None, "healer": None}
    )

    def fail(self):
        raise ProbeError("The probe could not reach the product: HTTP request failed: refused")

    monkeypatch.setattr(cli.Loop, "run", fail)
    database = tmp_path / "history.sqlite3"
    code = cli.main(
        [
            "run",
            str(cli.ROOT / "tests" / "fixtures" / "wordtool" / "contract.md"),
            "--out",
            str(tmp_path / "run"),
            "--db",
            str(database),
            "--var",
            "PRODUCT=./product",
        ]
    )
    assert code == 1
    assert "could not reach the product" in capsys.readouterr().err
    with sqlite3.connect(database) as db:
        status, error = db.execute("SELECT status, error FROM runs").fetchone()
    assert status == "ERROR"
    assert "could not reach the product" in error
    assert not (tmp_path / "run" / "results.json").exists()


def test_cli_run_writes_consistent_reports(tmp_path, monkeypatch):
    monkeypatch.setattr(cli, "LlamaModels", lambda *args, **kwargs: FakeModels(Script()))
    monkeypatch.setattr(
        cli, "model_paths", lambda args: {"llama": None, "designer": None, "coder": None, "healer": None}
    )
    out = tmp_path / "run"
    database = tmp_path / "history.sqlite3"
    code = cli.main(
        [
            "run",
            str(cli.ROOT / "tests" / "fixtures" / "wordtool" / "contract.md"),
            "--out",
            str(out),
            "--db",
            str(database),
            "--var",
            "PRODUCT=./product-faulty",
        ]
    )
    assert code == 1
    import sqlite3

    with sqlite3.connect(database) as db:
        status, summary = db.execute("SELECT status, summary FROM runs").fetchone()
        events = db.execute("SELECT message FROM events ORDER BY id").fetchall()
    assert status == "FAIL"
    assert json.loads(summary)["counts"]["FAIL"] == 1
    assert any("WT-01" in message for (message,) in events)
    results = json.loads((out / "results.json").read_text(encoding="utf-8"))
    assert results["counts"] == {"PASS": 2, "FAIL": 1, "INCONCLUSIVE": 0}
    assert results["qualified"] is False
    html = (out / "report.html").read_text(encoding="utf-8")
    assert "WT-01" in html and "words: 7" in html
    assert (out / "evidence.jsonl").is_file()
    assert cli.main(["report", str(out)]) == 0


HELLO = Path(__file__).resolve().parents[1] / "tests" / "fixtures" / "hello" / "contract.md"
HELLO_PLAN = {
    "requirements": [
        {
            "requirement": "H-01",
            "clauses": ['prints "hello"'],
            "scenarios": [
                {
                    "title": "Run the program",
                    "kind": "positive",
                    "situation": "Run hello with no arguments",
                    "clauses": [1],
                }
            ],
        }
    ]
}
HELLO_TEST = {
    "H-01-S1": {
        "steps": [step(module="hello")],
        "assertions": [
            check(1, "stdout", "whole", "", "equals", "hello", "H-01-C1", 'prints "hello"'),
        ],
    }
}


def test_hello_program_passes(make_loop):
    def probe(prompt, schema, meta):
        if meta["turn"] == 1:
            return {"reasoning": "run hello", "action": step(module="hello")}
        return {"reasoning": "enough", "action": {"tool": "finish", "args": {}}}

    def interface(prompt, schema, meta):
        return {
            "summary": "hello prints one word",
            "operations": [
                {"name": "run", "tool": "run_shell", "how": "python -m hello", "observe": ["stdout", "exit_code"]}
            ],
            "unknowns": [],
        }

    loop, _ = make_loop(Script(tests=HELLO_TEST, plan=HELLO_PLAN, probe=probe, interface=interface), contract=HELLO)
    assert verdicts(loop.run()) == {"H-01": "PASS"}
    plan = next(item for item in loop.decisions if item["phase"] == "plan" and "clauses" in item)
    written = next(item for item in loop.decisions if item["phase"] == "test" and item.get("test"))
    assert plan["clauses"][0]["requirement"] == "H-01"
    assert "prints" in plan["clauses"][0]["quote"]
    assert written["requirement"] == "H-01"
    assert written["test"]["assertions"][0]["expected"] == "hello"
    assert "H-01" in written["message"]
    probed = next(item for item in loop.decisions if item["phase"] == "probe" and "calls" in item)
    assert probed["calls"][0]["tool"] == "run_shell"
    assert "observed" in probed["calls"][0]
    interface_note = next(item for item in loop.decisions if item["phase"] == "interface" and "operations" in item)
    assert interface_note["operations"][0]["tool"] == "run_shell"
    assert interface_note["summary"]


def test_hello_program_that_prints_goodbye_fails(make_loop):
    def probe(prompt, schema, meta):
        if meta["turn"] == 1:
            return {"reasoning": "run hello", "action": step(module="hello")}
        return {"reasoning": "enough", "action": {"tool": "finish", "args": {}}}

    loop, _ = make_loop(
        Script(tests=HELLO_TEST, plan=HELLO_PLAN, probe=probe),
        contract=HELLO,
        variables={"PRODUCT": "./product-faulty"},
    )
    requirements = loop.run()
    assert verdicts(requirements) == {"H-01": "FAIL"}
    assert loop.scenarios[0]["execution"]["assertions"][0]["actual"] == "goodbye"


def test_report_escapes_product_output():
    results = {
        "run_id": "r",
        "target": "t",
        "started_at": "now",
        "seconds": 1,
        "qualified": False,
        "counts": {"PASS": 0},
        "contract": {"path": "c", "sha256": "x"},
        "models": {},
        "probes": [],
        "interface": {"summary": "<script>alert(1)</script>"},
        "model_calls": {"count": 0, "seconds": 0},
        "requirements": [{"id": "A-1", "verdict": "FAIL", "text": "<b>x</b>", "reasons": [], "clauses": []}],
        "scenarios": [],
    }
    html = render_html(results)
    assert "<script>alert" not in html and "&lt;script&gt;" in html


def test_unqualified_requirement_is_named_alongside_a_defect():
    requirements = [
        {"id": "WT-01", "verdict": "FAIL"},
        {"id": "WT-02", "verdict": "INCONCLUSIVE"},
        {"id": "WT-03", "verdict": "PASS"},
    ]
    scenarios = [
        {"requirement": "WT-01", "final": {"status": "FAIL"}},
        {"requirement": "WT-02", "final": {"status": "NOT_RUN"}},
        {"requirement": "WT-03", "final": {"status": "PASS"}},
    ]
    assert qualification_gaps(requirements, scenarios) == {
        "WT-02": ["No test was accepted. This requirement was not tested and was not qualified."],
    }
    settled = [
        {"id": "WT-02", "verdict": "INCONCLUSIVE"},
    ]
    ran = [{"requirement": "WT-02", "final": {"status": "FAIL", "category": "uncertain"}}]
    assert qualification_gaps(settled, ran) == {
        "WT-02": ["This requirement was not qualified. What ran did not settle it."],
    }


def test_report_says_what_ran_and_what_did_not():
    results = {
        "run_id": "r",
        "target": "wordtool",
        "started_at": "now",
        "seconds": 90,
        "qualified": False,
        "counts": {"PASS": 0, "FAIL": 1, "INCONCLUSIVE": 1},
        "contract": {"path": "contract.md", "sha256": "x"},
        "models": {},
        "probes": [],
        "interface": {"summary": "A command line tool.", "operations": []},
        "model_calls": {"count": 1, "seconds": 2},
        "requirements": [
            {
                "id": "WT-01",
                "verdict": "FAIL",
                "text": 'Running count sample.txt prints the line "words: 9".',
                "reasons": ["WT-01-C1 was not verified"],
                "clauses": [{"id": "WT-01-C1", "quote": 'the line "words: 9"', "verified": False}],
            },
            {
                "id": "WT-02",
                "verdict": "INCONCLUSIVE",
                "text": "Running upper sample.txt prints uppercase.",
                "reasons": [],
                "clauses": [{"id": "WT-02-C1", "quote": "prints uppercase", "verified": False}],
            },
        ],
        "scenarios": [
            {
                "id": "WT-01-S1",
                "requirement": "WT-01",
                "title": "Count the sample",
                "kind": "positive",
                "situation": "Run count on sample.txt.",
                "clauses": ["WT-01-C1"],
                "review": {"approved": True, "feedback": [], "source": "reviewer"},
                "execution": {
                    "status": "FAIL",
                    "steps": [
                        {
                            "tool": "run_shell",
                            "args": {"command": "python -m wordtool count sample.txt"},
                            "result": {"exit_code": 0, "stdout": "words: 7\n", "stderr": "", "evidence": None},
                        }
                    ],
                    "assertions": [
                        {
                            "clause": "WT-01-C1",
                            "field": "stdout",
                            "extract": {"kind": "line", "arg": "1"},
                            "compare": "equals",
                            "expected": "words: 9",
                            "passed": False,
                            "actual": "words: 7",
                        }
                    ],
                },
                "triage": {"category": "product_defect", "reason": "observed words: 7"},
                "final": {
                    "status": "FAIL",
                    "category": "product_defect",
                    "reason": "observed words: 7",
                    "assertions": [
                        {
                            "clause": "WT-01-C1",
                            "field": "stdout",
                            "extract": {"kind": "line", "arg": "1"},
                            "compare": "equals",
                            "expected": "words: 9",
                            "passed": False,
                            "actual": "words: 7",
                        }
                    ],
                },
            },
            {
                "id": "WT-02-S1",
                "requirement": "WT-02",
                "title": "Uppercase the sample",
                "kind": "positive",
                "situation": "Run upper on sample.txt.",
                "clauses": ["WT-02-C1"],
                "test": {
                    "steps": [{"tool": "run_shell", "args": {"command": "python -m wordtool upper sample.txt"}}],
                    "assertions": [],
                },
                "review": {
                    "approved": False,
                    "source": "grounding",
                    "feedback": ["Assertion 1: quote must be an exact, contiguous span of the requirement text"],
                },
                "final": {
                    "status": "NOT_RUN",
                    "reason": "quote must be an exact, contiguous span of the requirement text",
                    "assertions": [],
                },
            },
        ],
    }
    html = render_html(results)
    assert "This run did not meet the contract" in html
    assert "words: 7" in html and "words: 9" in html
    assert "product defect" in html
    assert "was not verified" not in html
    assert "What did not run" in html
    assert "not a continuous span of the requirement" in html
    assert "No test was accepted" in html
    assert "Count the sample" in html
    assert "color-scheme: dark" in html
    assert "<h2>Results</h2>" not in html


def test_run_log_is_stages_not_raw_records():
    events = [
        {
            "at": "2026-11-28T14:00:00+00:00",
            "kind": "decision",
            "phase": "probe",
            "message": "ran",
            "detail": {
                "tool": "run_shell",
                "args": {"command": "python -m wordtool count sample.txt"},
                "observed": '{"exit_code": 0, "stdout": "words: 7\\n", "stderr": ""}',
            },
        },
        {
            "at": "2026-11-28T14:01:00+00:00",
            "kind": "decision",
            "phase": "review",
            "message": "WT-01-S1 rejected",
            "detail": {"feedback": ["quote must be an exact, contiguous span of the requirement text"]},
        },
        {
            "at": "2026-11-28T14:02:00+00:00",
            "kind": "decision",
            "phase": "execute",
            "message": "WT-01-S1 FAIL",
            "detail": {"error": None},
        },
        {
            "at": "2026-11-28T14:02:01+00:00",
            "kind": "case_end",
            "phase": "execute",
            "case_id": "WT-01-S1",
            "message": "WT-01-S1 FAIL",
            "detail": {
                "status": "FAIL",
                "title": "Count the sample",
                "results": [
                    {
                        "field": "stdout",
                        "extract": {"kind": "line", "arg": "2"},
                        "compare": "equals",
                        "expected": "words: 9",
                        "actual": "words: 7",
                        "passed": False,
                    }
                ],
            },
        },
    ]
    html = render_log(events)
    assert "color-scheme: dark" in html
    assert "<h2>Results</h2>" not in html
    assert "Probe" in html and "Review" in html and "Running tests" in html
    assert "words: 7" in html and "Refused" in html and "Failed" in html
    assert "stdin_fixture" not in html


def test_text_log_records_the_question_and_the_answer():
    events = [
        {
            "at": "2026-11-28T14:00:00+00:00",
            "kind": "progress",
            "phase": "model",
            "message": "planner is writing the test answer",
            "detail": {},
        },
        {
            "at": "2026-11-28T14:01:00+00:00",
            "kind": "decision",
            "phase": "test",
            "message": "WT-01-S1 cannot be run as written; asking for a correction",
            "detail": {"problems": ["'}, ' is not a line number"]},
        },
    ]
    calls = [
        {
            "role": "planner",
            "phase": "test",
            "meta": {"scenario": "WT-01-S1"},
            "request": {
                "messages": [
                    {"role": "system", "content": "You write executable tests."},
                    {"role": "user", "content": "Write one test for WT-01-S1.\nUse the contract, not the probe."},
                ],
                "response_format": {"type": "json_schema", "json_schema": {"name": "test"}},
            },
            "response": '{"assertions": [{"extract": {"arg": "}, "}}]}',
            "seconds": 12.5,
            "finish_reason": "stop",
        }
    ]
    text = render_text_log(events, calls)
    assert "Asked" in text and "Write one test for WT-01-S1." in text
    assert "You write executable tests." in text
    assert '"}, "' in text or "}, " in text
    assert "not a line number" in text
    assert "json_schema" not in text


def test_timed_out_call_keeps_the_prompt(tmp_path):
    from specai.llm import CallLog

    log = CallLog(tmp_path)
    request = {
        "messages": [
            {"role": "system", "content": "You confirm that a product responds."},
            {"role": "user", "content": "Confirm that the product responds.\n\nContract:\nFORM-01."},
        ],
        "max_tokens": 16384,
        "response_format": {
            "type": "json_schema",
            "json_schema": {
                "name": "probe",
                "schema": {"type": "object", "properties": {"reasoning": {"type": "string"}}},
            },
        },
    }
    entry = log.begin("designer", "probe", {"turn": 1}, request)
    saved = json.loads((tmp_path / "model-calls" / "001-designer-probe.json").read_text(encoding="utf-8"))
    assert saved["request"]["messages"][1]["content"].startswith("Confirm that the product responds.")
    assert saved["response"] is None
    log.finish(entry, error="timed out", metrics={"seconds": 900.0, "finish_reason": "error", "max_tokens": 16384})
    text = render_text_log(
        [
            {
                "at": "2026-12-02T10:39:39+00:00",
                "kind": "progress",
                "phase": "model",
                "message": "designer is writing the probe answer",
                "detail": {},
            }
        ],
        [json.loads((tmp_path / "model-calls" / "001-designer-probe.json").read_text(encoding="utf-8"))],
    )
    assert "Confirm that the product responds." in text
    assert "FORM-01." in text
    assert "You confirm that a product responds." in text
    assert "timed out" in text
    assert "reasoning" in text


def test_a_page_contract_asks_for_actions(make_loop):
    contract = Path(__file__).resolve().parents[1] / "examples" / "selenium-web-form" / "contract.md"
    quote = 'sets that field to exactly "Codex sample"'

    def setup(prompt, schema, meta):
        assert "ready" in schema["properties"]
        assert "prerequisites" in prompt.lower() or "Establish the prerequisites" in prompt
        return {"ready": True, "observe": False, "steps": []}

    def answer(prompt, schema, meta):
        assert "You do not write Python" in prompt
        assert "Text input" in prompt
        assert "Prerequisites are already accepted" in prompt
        return {
            "observe": False,
            "steps": [
                {
                    "op": "fill",
                    "role": "textbox",
                    "name": "Text input",
                    "id": "my-text-id",
                    "value": "Codex sample",
                    "key": "",
                },
                {
                    "op": "check",
                    "read": "value",
                    "role": "textbox",
                    "name": "Text input",
                    "id": "",
                    "compare": "equals",
                    "expected": "Codex sample",
                    "clause": "FORM-01-C1",
                    "quote": quote,
                    "basis": "literal",
                },
            ],
        }

    script = Script(**{"page-setup": setup, "page-test": answer})
    loop, models = make_loop(script, contract=contract)
    assert loop.page_url() == "https://www.selenium.dev/selenium/web/web-form.html"
    loop.page_snapshot = {
        "url": loop.page_url(),
        "title": "Form",
        "texts": [],
        "controls": [{"id": "my-text-id", "role": "textbox", "name": "Text input", "value": "", "checked": None}],
    }
    loop.clauses = [{"id": "FORM-01-C1", "requirement": "FORM-01", "quote": quote}]
    loop.scenarios = [
        {
            "id": "FORM-01-S1",
            "requirement": "FORM-01",
            "title": "Enter the sample",
            "kind": "positive",
            "situation": "Enter the sample text",
            "clauses": ["FORM-01-C1"],
        }
    ]
    with models.session("coder") as coder:
        loop.generate_tests(coder)
    test = loop.scenarios[0]["test"]
    assert test["driver"] == "page"
    assert test["steps"][0]["op"] == "fill"
    assert loop.scenarios[0]["grounding_problems"] == []


def test_a_page_repair_cannot_change_the_expected_value(make_loop):
    contract = Path(__file__).resolve().parents[1] / "examples" / "selenium-web-form" / "contract.md"
    quote = 'sets that field to exactly "Codex sample"'

    def setup(prompt, schema, meta):
        return {"ready": True, "observe": False, "steps": []}

    def changed(prompt, schema, meta):
        return {
            "observe": False,
            "steps": [
                {
                    "op": "fill",
                    "role": "textbox",
                    "name": "Text input",
                    "id": "my-text-id",
                    "value": "Codex sample",
                    "key": "",
                },
                {
                    "op": "check",
                    "read": "value",
                    "role": "textbox",
                    "name": "Text input",
                    "id": "",
                    "compare": "equals",
                    "expected": "Received!",
                    "clause": "FORM-01-C1",
                    "quote": quote,
                    "basis": "literal",
                },
            ],
        }

    script = Script(**{"page-setup": setup, "page-repair": changed, "page-repair-retry": changed})
    loop, models = make_loop(script, contract=contract)
    loop.page_snapshot = {
        "url": loop.page_url(),
        "title": "Form",
        "texts": [],
        "controls": [{"id": "my-text-id", "role": "textbox", "name": "Text input", "value": "", "checked": None}],
    }
    loop.clauses = [{"id": "FORM-01-C1", "requirement": "FORM-01", "quote": quote}]
    scenario = {
        "id": "FORM-01-S1",
        "requirement": "FORM-01",
        "title": "Enter the sample",
        "kind": "positive",
        "situation": "Enter the sample text",
        "clauses": ["FORM-01-C1"],
    }
    original = loop.normalize_page_test(
        {
            "steps": [
                {
                    "op": "fill",
                    "role": "textbox",
                    "name": "Text input",
                    "id": "my-text-id",
                    "value": "Codex sample",
                    "key": "",
                },
                {
                    "op": "check",
                    "read": "value",
                    "role": "textbox",
                    "name": "Text input",
                    "id": "",
                    "compare": "equals",
                    "expected": "Codex sample",
                    "clause": "FORM-01-C1",
                    "quote": quote,
                    "basis": "literal",
                },
            ],
        }
    )
    with models.session("healer") as healer:
        _repaired, problems = loop.repair_page(
            healer,
            scenario,
            original,
            {
                "status": "FAIL",
                "error": None,
                "steps": [],
                "assertions": [{"number": 1, "passed": False, "actual": "other", "error": None}],
            },
            {"reason": "read the wrong control"},
        )
    assert any("may not change" in problem for problem in problems)


def test_saved_page_actions_replay_without_the_coder(make_loop, tmp_path, monkeypatch):
    from specai.page_memory import load_page_memory, save_page_memory

    contract = Path(__file__).resolve().parents[1] / "examples" / "selenium-web-form" / "contract.md"
    loop, models = make_loop(Script(), contract=contract)
    loop.plans_dir = tmp_path / "plans"
    loop.page_snapshot = {"url": loop.page_url(), "title": "Form", "texts": [], "controls": []}
    loop.clauses = [{"id": "FORM-01-C1", "requirement": "FORM-01", "quote": "Codex sample"}]
    loop.scenarios = [
        {
            "id": "FORM-01-S1",
            "requirement": "FORM-01",
            "title": "Enter",
            "kind": "positive",
            "situation": "Enter the sample",
            "clauses": ["FORM-01-C1"],
        }
    ]
    steps = [
        {"op": "fill", "role": "textbox", "name": "Text input", "id": "", "value": "Codex sample", "key": ""},
        {
            "op": "check",
            "read": "value",
            "role": "textbox",
            "name": "Text input",
            "id": "",
            "compare": "equals",
            "expected": "Codex sample",
            "clause": "FORM-01-C1",
            "quote": "Codex sample",
            "basis": "literal",
        },
    ]
    save_page_memory(
        loop.page_memory_root(),
        loop.page_url(),
        [
            {
                "requirement": "FORM-01",
                "scenario": "FORM-01-S1",
                "clauses": ["FORM-01-C1"],
                "steps": steps,
            }
        ],
    )

    def replay(scenario, test, phase="execute"):
        return {
            "status": "PASS",
            "error": None,
            "steps": [],
            "assertions": [{"number": 1, "clause": "FORM-01-C1", "passed": True, "actual": "Codex sample"}],
        }

    monkeypatch.setattr(loop, "execute_page", replay)
    loop.stage_code()
    assert models.sessions == []
    assert loop.scenarios[0]["execution"]["status"] == "PASS"
    assert loop.scenarios[0]["review"]["source"] == "page-memory"
    loop.scenarios[0]["test"] = loop.normalize_page_test({"steps": steps})
    loop.remember_page()
    assert load_page_memory(loop.page_memory_root(), loop.page_url())["scripts"][0]["requirement"] == "FORM-01"


def test_stale_page_actions_go_back_to_the_coder(make_loop, tmp_path, monkeypatch):
    from specai.page_memory import save_page_memory

    contract = Path(__file__).resolve().parents[1] / "examples" / "selenium-web-form" / "contract.md"
    quote = 'sets that field to exactly "Codex sample"'

    def setup(prompt, schema, meta):
        return {"ready": True, "observe": False, "steps": []}

    def answer(prompt, schema, meta):
        return {
            "observe": False,
            "steps": [
                {"op": "fill", "role": "textbox", "name": "Text input", "id": "", "value": "Codex sample", "key": ""},
                {
                    "op": "check",
                    "read": "value",
                    "role": "textbox",
                    "name": "Text input",
                    "id": "",
                    "compare": "equals",
                    "expected": "Codex sample",
                    "clause": "FORM-01-C1",
                    "quote": quote,
                    "basis": "literal",
                },
            ],
        }

    loop, models = make_loop(
        Script(
            **{
                "page-setup": setup,
                "page-setup-retry": setup,
                "page-test": answer,
                "page-test-retry": answer,
            }
        ),
        contract=contract,
    )
    loop.plans_dir = tmp_path / "plans"
    loop.page_snapshot = {
        "url": loop.page_url(),
        "title": "Form",
        "texts": [],
        "controls": [{"id": "text", "role": "textbox", "name": "Text input", "value": "", "checked": None}],
    }
    loop.clauses = [{"id": "FORM-01-C1", "requirement": "FORM-01", "quote": quote}]
    loop.scenarios = [
        {
            "id": "FORM-01-S1",
            "requirement": "FORM-01",
            "title": "Enter",
            "kind": "positive",
            "situation": "Enter the sample",
            "clauses": ["FORM-01-C1"],
        }
    ]
    save_page_memory(
        loop.page_memory_root(),
        loop.page_url(),
        [
            {
                "requirement": "FORM-01",
                "scenario": "FORM-01-S1",
                "clauses": ["FORM-01-C1"],
                "steps": [{"op": "click", "role": "button", "name": "Missing", "id": "", "value": "", "key": ""}],
            }
        ],
    )
    monkeypatch.setattr(
        loop, "execute_page", lambda *args, **kwargs: {"status": "FAIL", "error": None, "steps": [], "assertions": []}
    )
    with models.session("coder") as coder:
        loop.stage_code(coder)
    assert ("coder", "page-test", "FORM-01-S1") in models.handler.phases
    assert loop.scenarios[0]["test"]["driver"] == "page"


def test_a_page_script_may_type_a_quoted_string_and_count_the_outcome(make_loop):
    from specai.agent import quoted_expectation_problems

    contract = Path(__file__).resolve().parents[1] / "examples" / "datatables" / "contract.md"
    loop, _models = make_loop(Script(), contract=contract)
    search = 'Searching for "Airi Satou" leaves exactly one employee result row'
    named = 'That result has the name "Airi Satou"'
    loop.clauses = [
        {"id": "TABLE-01-C1", "requirement": "TABLE-01", "quote": search},
        {"id": "TABLE-01-C2", "requirement": "TABLE-01", "quote": named},
    ]
    scenario = {
        "id": "TABLE-01-S1",
        "requirement": "TABLE-01",
        "title": "Search",
        "kind": "positive",
        "situation": "Search for Airi Satou",
        "clauses": ["TABLE-01-C1", "TABLE-01-C2"],
    }
    test = loop.normalize_page_test(
        {
            "steps": [
                {"op": "fill", "role": "textbox", "name": "Search:", "id": "", "value": "Airi Satou", "key": ""},
                {
                    "op": "check",
                    "read": "present",
                    "role": "row",
                    "name": "Airi Satou",
                    "id": "",
                    "compare": "equals",
                    "expected": 1,
                    "clause": "TABLE-01-C1",
                    "quote": search,
                    "basis": "literal",
                },
                {
                    "op": "check",
                    "read": "texts",
                    "role": "",
                    "name": "",
                    "id": "",
                    "compare": "contains",
                    "expected": "Airi Satou",
                    "clause": "TABLE-01-C2",
                    "quote": named,
                    "basis": "literal",
                },
            ]
        }
    )
    assert loop.page_test_problems(scenario, test) == []
    assert test["assertions"][0]["basis"] == "inferred"
    helper = {"assertions": [{"clause": "TABLE-01-C1", "expected": 1}]}
    helper_problems = quoted_expectation_problems(helper, [{"id": "TABLE-01-C1", "quote": search}])
    assert helper_problems and "evidence JSON" in helper_problems[0]


def test_a_page_script_may_type_account_text_from_the_contract_setup(make_loop, tmp_path):
    contract = tmp_path / "contract.md"
    contract.write_text(
        "# Shop\n\nTarget ID: shop\n\n## Product context\n\nURL: https://example.test/\n\n"
        "## Test environment\n\nUse account `standard_user` with password `secret_sauce`.\n\n"
        "## Access\n\n```access\n"
        '{"workspace": {"network": true, "timeout_seconds": 30, "install_timeout_seconds": 60, "seed": []},'
        ' "budget": {"probe_calls": 2, "test_steps": 8, "scenarios_per_requirement": 1}}\n'
        "```\n\n## Requirements\n\n"
        "- SHOP-01. Adding the named item sets the cart badge to 2.\n"
        "- SHOP-02. Checkout uses postal code 99999.\n",
        encoding="utf-8",
    )
    loop, _models = make_loop(Script(), contract=contract)
    quote = "Adding the named item sets the cart badge to 2."
    loop.clauses = [{"id": "SHOP-01-C1", "requirement": "SHOP-01", "quote": quote}]
    scenario = {
        "id": "SHOP-01-S1",
        "requirement": "SHOP-01",
        "title": "Add",
        "kind": "positive",
        "situation": "Sign in and add the item",
        "clauses": ["SHOP-01-C1"],
    }
    steps = [
        {"op": "fill", "role": "textbox", "name": "Username", "id": "", "value": "standard_user", "key": ""},
        {"op": "fill", "role": "textbox", "name": "Password", "id": "", "value": "secret_sauce", "key": ""},
        {
            "op": "check",
            "read": "present",
            "role": "",
            "name": "",
            "id": "",
            "compare": "equals",
            "expected": 1,
            "clause": "SHOP-01-C1",
            "quote": quote,
            "basis": "inferred",
        },
    ]
    assert loop.page_test_problems(scenario, loop.normalize_page_test({"steps": steps})) == []
    invented = loop.normalize_page_test({"steps": [{**steps[0], "value": "invented-password"}, *steps[1:]]})
    assert any("invented-password" in problem for problem in loop.page_test_problems(scenario, invented))
    other = loop.normalize_page_test({"steps": [{**steps[0], "value": "99999"}, *steps[1:]]})
    assert any("99999" in problem for problem in loop.page_test_problems(scenario, other))


def test_a_cached_plan_snapshot_is_replaced_by_a_live_one(make_loop, monkeypatch):
    contract = Path(__file__).resolve().parents[1] / "examples" / "selenium-web-form" / "contract.md"
    loop, _models = make_loop(Script(), contract=contract)
    loop.interface = {
        "summary": "This is a web page. A test clicks, fills, or presses a control.",
        "snapshot": {
            "url": loop.page_url(),
            "texts": [],
            "controls": [
                {"id": "login-button", "role": "button", "name": "login-button", "value": "Login"},
            ],
        },
    }

    def capture():
        snapshot = {
            "url": loop.page_url(),
            "texts": [],
            "controls": [
                {"id": "login-button", "role": "button", "name": "Login", "value": "Login"},
            ],
        }
        loop.page_snapshot = snapshot
        return snapshot

    monkeypatch.setattr(loop, "capture_page", capture)
    assert loop.ensure_page_snapshot()["controls"][0]["name"] == "Login"


def test_a_rejected_check_is_available_on_the_same_page_next_time(make_loop, tmp_path):
    contract = tmp_path / "contract.md"
    contract.write_text(
        "# Shop\n\nTarget ID: shop\n\n## Product context\n\nURL: https://example.test/\n\n"
        "## Test environment\n\nSign in with `standard_user`.\n\n"
        "## Access\n\n```access\n"
        '{"workspace": {"network": true, "timeout_seconds": 30, "install_timeout_seconds": 60, "seed": []},'
        ' "budget": {"probe_calls": 2, "test_steps": 8, "scenarios_per_requirement": 1}}\n'
        "```\n\n## Requirements\n\n- SHOP-01. The catalogue opens.\n",
        encoding="utf-8",
    )
    quote = "The catalogue opens."
    snapshot = {
        "url": "https://example.test/inventory",
        "texts": ["Products", "Sauce Labs Backpack"],
        "controls": [
            {
                "id": "item_4_title_link",
                "role": "link",
                "name": "View details for Sauce Labs Backpack",
                "value": "",
                "checked": None,
            }
        ],
    }

    def setup(prompt, schema, meta):
        return {"ready": True, "observe": False, "steps": []}

    def wrong(prompt, schema, meta):
        return {
            "observe": False,
            "steps": [
                {
                    "op": "check",
                    "read": "present",
                    "role": "link",
                    "name": "Sauce Labs Backpack",
                    "id": "missing-link",
                    "compare": "equals",
                    "expected": 1,
                    "clause": "SHOP-01-C1",
                    "quote": quote,
                    "basis": "inferred",
                },
            ],
        }

    loop, models = make_loop(
        Script(
            **{
                "page-setup": setup,
                "page-test": wrong,
                "page-test-retry": wrong,
            }
        ),
        contract=contract,
    )
    loop.plans_dir = tmp_path / "plans"
    loop.page_snapshot = snapshot
    loop.clauses = [{"id": "SHOP-01-C1", "requirement": "SHOP-01", "quote": quote}]
    scenario = {
        "id": "SHOP-01-S1",
        "requirement": "SHOP-01",
        "title": "Open",
        "kind": "positive",
        "situation": "Sign in",
        "clauses": ["SHOP-01-C1"],
    }
    with models.session("coder") as coder:
        _test, problems = loop.write_page_test(coder, scenario)
    assert any("visible text" in problem for problem in problems)

    from specai.page_memory import load_page_failures, snapshot_fingerprint

    saved = load_page_failures(loop.page_memory_root(), loop.page_url(), snapshot_fingerprint(snapshot))
    assert any("Sauce Labs Backpack" in item["error"] for item in saved)

    later_prompts = []

    def later(prompt, schema, meta):
        later_prompts.append(prompt)
        return wrong(prompt, schema, meta)

    loop2, models2 = make_loop(
        Script(
            **{
                "page-setup": setup,
                "page-test": later,
                "page-test-retry": later,
            }
        ),
        contract=contract,
    )
    loop2.plans_dir = tmp_path / "plans"
    loop2.page_snapshot = snapshot
    loop2.clauses = loop.clauses
    with models2.session("coder") as coder:
        loop2.write_page_test(coder, scenario)
    assert any("already rejected" in prompt for prompt in later_prompts)
    assert any("visible text" in prompt for prompt in later_prompts)


def test_a_wrong_control_name_is_told_the_name_in_the_snapshot(make_loop):
    contract = Path(__file__).resolve().parents[1] / "examples" / "selenium-web-form" / "contract.md"
    loop, _models = make_loop(Script(), contract=contract)
    snapshot = {
        "texts": ["Products", "Sauce Labs Backpack"],
        "controls": [
            {
                "id": "item_4_title_link",
                "role": "link",
                "name": "View details for Sauce Labs Backpack",
            }
        ],
    }
    problems = loop.unseen_control_problems(
        snapshot,
        [
            {"op": "check", "read": "texts", "role": "heading", "name": "Products", "id": ""},
            {
                "op": "check",
                "read": "present",
                "role": "link",
                "name": "Sauce Labs Backpack",
                "id": "item_4_title_link",
            },
            {"op": "check", "read": "present", "role": "link", "name": "Sauce Labs Backpack", "id": ""},
        ],
    )
    assert problems == [
        "Step 2: id 'item_4_title_link' is link 'View details for Sauce Labs Backpack'. Copy that name.",
        "Step 3: 'Sauce Labs Backpack' is visible text on this page, not a link. "
        "Check it with read texts and leave role and name empty.",
    ]


def test_a_name_can_be_corrected_on_the_snapshot_just_taken(make_loop, tmp_path, monkeypatch):
    contract = tmp_path / "contract.md"
    contract.write_text(
        "# Shop\n\nTarget ID: shop\n\n## Product context\n\nURL: https://example.test/\n\n"
        "## Test environment\n\nUse account `standard_user` with password `secret_sauce`.\n\n"
        "## Access\n\n```access\n"
        '{"workspace": {"network": true, "timeout_seconds": 30, "install_timeout_seconds": 60, "seed": []},'
        ' "budget": {"probe_calls": 2, "test_steps": 8, "scenarios_per_requirement": 1}}\n'
        "```\n\n## Requirements\n\n"
        '- SHOP-01. The catalogue includes "Sauce Labs Backpack".\n',
        encoding="utf-8",
    )
    quote = 'includes "Sauce Labs Backpack"'
    setup_calls = {"n": 0}

    def setup(prompt, schema, meta):
        setup_calls["n"] += 1
        if setup_calls["n"] == 1:
            return {
                "ready": False,
                "observe": True,
                "steps": [
                    {"op": "click", "role": "button", "name": "Login", "id": "login-button", "value": "", "key": ""},
                ],
            }
        assert "View details for Sauce Labs Backpack" in prompt
        return {"ready": True, "observe": False, "steps": []}

    def answer(prompt, schema, meta):
        return {
            "observe": False,
            "steps": [
                {
                    "op": "check",
                    "read": "present",
                    "role": "button",
                    "name": "Sauce Labs Backpack",
                    "id": "item_4_title_link",
                    "compare": "equals",
                    "expected": 1,
                    "clause": "SHOP-01-C1",
                    "quote": quote,
                    "basis": "inferred",
                },
                {
                    "op": "check",
                    "read": "texts",
                    "role": "",
                    "name": "",
                    "compare": "contains",
                    "expected": "Sauce Labs Backpack",
                    "clause": "SHOP-01-C1",
                    "quote": quote,
                    "basis": "literal",
                },
            ],
        }

    loop, models = make_loop(
        Script(
            **{
                "page-setup": setup,
                "page-setup-retry": setup,
                "page-test": answer,
                "page-test-retry": answer,
            }
        ),
        contract=contract,
    )
    loop.page_snapshot = {
        "url": "https://example.test/",
        "title": "Login",
        "texts": [],
        "controls": [{"id": "login-button", "role": "button", "name": "Login", "value": "Login", "checked": False}],
    }
    loop.clauses = [{"id": "SHOP-01-C1", "requirement": "SHOP-01", "quote": quote}]
    scenario = {
        "id": "SHOP-01-S1",
        "requirement": "SHOP-01",
        "title": "Catalogue",
        "kind": "positive",
        "situation": "Sign in",
        "clauses": ["SHOP-01-C1"],
    }

    def advance(steps):
        return {
            "status": "PASS",
            "error": None,
            "snapshot": {
                "url": "https://example.test/inventory",
                "texts": ["Products", "Sauce Labs Backpack"],
                "controls": [
                    {
                        "id": "item_4_title_link",
                        "role": "link",
                        "name": "View details for Sauce Labs Backpack",
                        "value": "",
                        "checked": None,
                    }
                ],
            },
        }

    monkeypatch.setattr(loop, "advance_page", advance)
    with models.session("coder") as coder:
        test, problems = loop.write_page_test(coder, scenario)
    assert problems == []
    assert [step["op"] for step in test["steps"]] == ["click", "check", "check"]
    assert test["steps"][1]["role"] == "link"
    assert test["steps"][1]["name"] == "View details for Sauce Labs Backpack"
    assert setup_calls["n"] == 2


def test_a_valid_prefix_is_run_before_names_from_the_next_page(make_loop, tmp_path, monkeypatch):
    contract = tmp_path / "contract.md"
    contract.write_text(
        "# Shop\n\nTarget ID: shop\n\n## Product context\n\nURL: https://example.test/\n\n"
        "## Test environment\n\nUse account `standard_user` with password `secret_sauce`.\n\n"
        "## Access\n\n```access\n"
        '{"workspace": {"network": true, "timeout_seconds": 30, "install_timeout_seconds": 60, "seed": []},'
        ' "budget": {"probe_calls": 2, "test_steps": 8, "scenarios_per_requirement": 1}}\n'
        "```\n\n## Requirements\n\n"
        '- SHOP-01. The catalogue includes "Sauce Labs Backpack".\n',
        encoding="utf-8",
    )
    quote = 'includes "Sauce Labs Backpack"'
    setup_calls = {"n": 0}

    def setup(prompt, schema, meta):
        setup_calls["n"] += 1
        if setup_calls["n"] == 1:
            return {
                "ready": False,
                "observe": True,
                "steps": [
                    {"op": "click", "role": "button", "name": "Login", "id": "login-button", "value": "", "key": ""},
                ],
            }
        return {"ready": True, "observe": False, "steps": []}

    def answer(prompt, schema, meta):
        return {
            "observe": False,
            "steps": [
                {
                    "op": "click",
                    "role": "link",
                    "name": "Sauce Labs Backpack",
                    "id": "item_4_title_link",
                    "value": "",
                    "key": "",
                },
                {"op": "click", "role": "button", "name": "Back to products", "id": "n30", "value": "", "key": ""},
                {
                    "op": "check",
                    "read": "texts",
                    "role": "",
                    "name": "",
                    "compare": "contains",
                    "expected": "Sauce Labs Backpack",
                    "clause": "SHOP-01-C1",
                    "quote": quote,
                    "basis": "literal",
                },
            ],
        }

    loop, models = make_loop(
        Script(
            **{
                "page-setup": setup,
                "page-setup-retry": setup,
                "page-test": answer,
                "page-test-retry": answer,
            }
        ),
        contract=contract,
    )
    loop.page_snapshot = {
        "url": "https://example.test/",
        "title": "Login",
        "texts": [],
        "controls": [{"id": "login-button", "role": "button", "name": "Login", "value": "Login", "checked": False}],
    }
    loop.clauses = [{"id": "SHOP-01-C1", "requirement": "SHOP-01", "quote": quote}]
    scenario = {
        "id": "SHOP-01-S1",
        "requirement": "SHOP-01",
        "title": "Detail",
        "kind": "positive",
        "situation": "Open the backpack",
        "clauses": ["SHOP-01-C1"],
    }
    seen = []

    def advance(steps):
        seen.append([step.get("name") for step in steps if step.get("op") != "check"])
        if "View details for Sauce Labs Backpack" not in seen[-1]:
            return {
                "status": "PASS",
                "error": None,
                "snapshot": {
                    "url": "https://example.test/inventory",
                    "texts": ["Products", "Sauce Labs Backpack"],
                    "controls": [
                        {
                            "id": "item_4_title_link",
                            "role": "link",
                            "name": "View details for Sauce Labs Backpack",
                            "value": "",
                            "checked": None,
                        }
                    ],
                },
            }
        return {
            "status": "PASS",
            "error": None,
            "snapshot": {
                "url": "https://example.test/item",
                "texts": ["Sauce Labs Backpack"],
                "controls": [
                    {
                        "id": "back-to-products",
                        "role": "button",
                        "name": "Back to products",
                        "value": "",
                        "checked": None,
                    }
                ],
            },
        }

    monkeypatch.setattr(loop, "advance_page", advance)
    with models.session("coder") as coder:
        test, problems = loop.write_page_test(coder, scenario)
    assert problems == []
    assert setup_calls["n"] == 2
    assert test["steps"][-2]["id"] == "back-to-products"
    assert test["steps"][-2]["name"] == "Back to products"
    # Login → detail → Back runs before trailing checks are judged on the post-click page.
    assert len(seen) == 3
    assert seen[2] == ["Login", "View details for Sauce Labs Backpack", "Back to products"]


def test_prerequisites_run_before_checks_and_snapshot_the_ready_page(make_loop, tmp_path, monkeypatch):
    contract = tmp_path / "contract.md"
    contract.write_text(
        "# Shop\n\nTarget ID: shop\n\n## Product context\n\nURL: https://example.test/\n\n"
        "## Test environment\n\nUse account `standard_user` with password `secret_sauce`.\n\n"
        "## Access\n\n```access\n"
        '{"workspace": {"network": true, "timeout_seconds": 30, "install_timeout_seconds": 60, "seed": []},'
        ' "budget": {"probe_calls": 2, "test_steps": 8, "scenarios_per_requirement": 1}}\n'
        "```\n\n## Requirements\n\n"
        '- SHOP-01. The cart shows "Sauce Labs Backpack".\n',
        encoding="utf-8",
    )
    quote = 'shows "Sauce Labs Backpack"'
    notes = []

    def setup(prompt, schema, meta):
        if "Cart, 1 items" in prompt:
            return {"ready": True, "observe": False, "steps": []}
        assert "ready" in schema["properties"]
        assert "Login" in prompt
        return {
            "ready": False,
            "observe": True,
            "steps": [
                {
                    "op": "fill",
                    "role": "textbox",
                    "name": "Username",
                    "id": "user-name",
                    "value": "standard_user",
                    "key": "",
                },
                {"op": "click", "role": "button", "name": "Login", "id": "login-button", "value": "", "key": ""},
            ],
        }

    def verify(prompt, schema, meta):
        assert "Prerequisites are already accepted" in prompt
        assert "Cart, 1 items" in prompt
        assert "Username" not in prompt or "Steps already accepted" in prompt
        return {
            "observe": False,
            "steps": [
                {
                    "op": "check",
                    "read": "texts",
                    "role": "",
                    "name": "",
                    "compare": "contains",
                    "expected": "Sauce Labs Backpack",
                    "clause": "SHOP-01-C1",
                    "quote": quote,
                    "basis": "literal",
                },
            ],
        }

    loop, models = make_loop(
        Script(
            **{
                "page-setup": setup,
                "page-setup-retry": setup,
                "page-test": verify,
            }
        ),
        contract=contract,
    )
    loop.page_snapshot = {
        "url": "https://example.test/",
        "title": "Login",
        "texts": [],
        "controls": [
            {"id": "user-name", "role": "textbox", "name": "Username", "value": "", "checked": False},
            {"id": "login-button", "role": "button", "name": "Login", "value": "Login", "checked": False},
        ],
    }
    loop.clauses = [{"id": "SHOP-01-C1", "requirement": "SHOP-01", "quote": quote}]
    scenario = {
        "id": "SHOP-01-S1",
        "requirement": "SHOP-01",
        "title": "Cart",
        "kind": "positive",
        "situation": "Sign in then open the cart",
        "clauses": ["SHOP-01-C1"],
    }
    original_note = loop.note

    def note(phase, message, **detail):
        notes.append(message)
        return original_note(phase, message, **detail)

    def advance(steps):
        assert [step["name"] for step in steps] == ["Username", "Login"]
        return {
            "status": "PASS",
            "error": None,
            "snapshot": {
                "url": "https://example.test/cart",
                "texts": ["Sauce Labs Backpack"],
                "controls": [{"id": "n1", "role": "button", "name": "Cart, 1 items"}],
            },
        }

    monkeypatch.setattr(loop, "advance_page", advance)
    monkeypatch.setattr(loop, "note", note)
    with models.session("coder") as coder:
        test, problems = loop.write_page_test(coder, scenario)
    assert problems == []
    assert [step["op"] for step in test["steps"]] == ["fill", "click", "check"]
    assert any("prerequisites met" in message for message in notes)
    assert any("taking a new snapshot" in message for message in notes)


def test_a_borrowed_id_does_not_rename_a_control_from_the_next_page(make_loop, tmp_path, monkeypatch):
    contract = tmp_path / "contract.md"
    contract.write_text(
        "# Shop\n\nTarget ID: shop\n\n## Product context\n\nURL: https://example.test/\n\n"
        "## Test environment\n\nUse account `standard_user` with password `secret_sauce`.\n\n"
        "## Access\n\n```access\n"
        '{"workspace": {"network": true, "timeout_seconds": 30, "install_timeout_seconds": 60, "seed": []},'
        ' "budget": {"probe_calls": 2, "test_steps": 8, "scenarios_per_requirement": 1}}\n'
        "```\n\n## Requirements\n\n"
        '- SHOP-01. The catalogue includes "Sauce Labs Backpack".\n',
        encoding="utf-8",
    )
    quote = 'includes "Sauce Labs Backpack"'
    setup_calls = {"n": 0}

    def setup(prompt, schema, meta):
        setup_calls["n"] += 1
        if setup_calls["n"] == 1:
            return {"ready": True, "observe": False, "steps": []}
        return {"ready": True, "observe": False, "steps": []}

    def answer(prompt, schema, meta):
        return {
            "observe": False,
            "steps": [
                {
                    "op": "click",
                    "role": "link",
                    "name": "Sauce Labs Backpack",
                    "id": "item_4_title_link",
                    "value": "",
                    "key": "",
                },
                {"op": "click", "role": "link", "name": "Back to products", "id": "n21", "value": "", "key": ""},
                {
                    "op": "check",
                    "read": "texts",
                    "role": "",
                    "name": "",
                    "compare": "contains",
                    "expected": "Sauce Labs Backpack",
                    "clause": "SHOP-01-C1",
                    "quote": quote,
                    "basis": "literal",
                },
            ],
        }

    loop, models = make_loop(
        Script(
            **{
                "page-setup": setup,
                "page-test": answer,
                "page-test-retry": answer,
            }
        ),
        contract=contract,
    )
    loop.page_snapshot = {
        "url": "https://example.test/inventory",
        "texts": ["Products", "Sauce Labs Backpack", "X"],
        "controls": [
            {"id": "item_4_title_link", "role": "link", "name": "View details for Sauce Labs Backpack"},
            {"id": "n21", "role": "link", "name": "X"},
        ],
    }
    loop.clauses = [{"id": "SHOP-01-C1", "requirement": "SHOP-01", "quote": quote}]
    scenario = {
        "id": "SHOP-01-S1",
        "requirement": "SHOP-01",
        "title": "Detail",
        "kind": "positive",
        "situation": "Open the backpack",
        "clauses": ["SHOP-01-C1"],
    }
    seen = []

    def advance(steps):
        seen.append([step.get("name") for step in steps if step.get("op") != "check"])
        return {
            "status": "PASS",
            "error": None,
            "snapshot": {
                "url": "https://example.test/item",
                "texts": ["Sauce Labs Backpack"],
                "controls": [{"id": "back-to-products", "role": "button", "name": "Back to products"}],
            },
        }

    monkeypatch.setattr(loop, "advance_page", advance)
    with models.session("coder") as coder:
        test, problems = loop.write_page_test(coder, scenario)
    assert problems == []
    assert seen == [
        ["View details for Sauce Labs Backpack"],
        ["View details for Sauce Labs Backpack", "Back to products"],
    ]
    assert test["steps"][-2]["id"] == "back-to-products"
    assert test["steps"][-2]["name"] == "Back to products"
    assert test["steps"][-2]["role"] == "button"


def test_an_action_that_opens_a_new_page_requires_a_new_snapshot(make_loop, tmp_path, monkeypatch):
    contract = tmp_path / "contract.md"
    contract.write_text(
        "# Shop\n\nTarget ID: shop\n\n## Product context\n\nURL: https://example.test/\n\n"
        "## Test environment\n\nUse account `standard_user` with password `secret_sauce`.\n\n"
        "## Access\n\n```access\n"
        '{"workspace": {"network": true, "timeout_seconds": 30, "install_timeout_seconds": 60, "seed": []},'
        ' "budget": {"probe_calls": 2, "test_steps": 8, "scenarios_per_requirement": 1}}\n'
        "```\n\n## Requirements\n\n"
        '- SHOP-01. The catalogue includes "Sauce Labs Backpack".\n',
        encoding="utf-8",
    )
    quote = 'includes "Sauce Labs Backpack"'
    setup_calls = {"n": 0}

    def setup(prompt, schema, meta):
        setup_calls["n"] += 1
        if setup_calls["n"] == 1:
            assert "Username" in prompt
            return {
                "ready": False,
                "observe": True,
                "steps": [
                    {
                        "op": "fill",
                        "role": "textbox",
                        "name": "Username",
                        "id": "user-name",
                        "value": "standard_user",
                        "key": "",
                    },
                    {
                        "op": "fill",
                        "role": "textbox",
                        "name": "Password",
                        "id": "password",
                        "value": "secret_sauce",
                        "key": "",
                    },
                    {"op": "click", "role": "button", "name": "Login", "id": "login-button", "value": "", "key": ""},
                ],
            }
        assert "Add to cart" in prompt
        return {"ready": True, "observe": False, "steps": []}

    def answer(prompt, schema, meta):
        assert "Add to cart" in prompt
        assert "Prerequisites are already accepted" in prompt
        return {
            "observe": False,
            "steps": [
                {"op": "click", "role": "button", "name": "Add to cart", "id": "add-backpack", "value": "", "key": ""},
                {
                    "op": "check",
                    "read": "texts",
                    "role": "",
                    "name": "",
                    "compare": "contains",
                    "expected": "Sauce Labs Backpack",
                    "clause": "SHOP-01-C1",
                    "quote": quote,
                    "basis": "literal",
                },
            ],
        }

    loop, models = make_loop(
        Script(
            **{
                "page-setup": setup,
                "page-setup-retry": setup,
                "page-test": answer,
                "page-test-retry": answer,
            }
        ),
        contract=contract,
    )
    loop.page_snapshot = {
        "url": "https://example.test/",
        "title": "Login",
        "texts": [],
        "controls": [
            {"id": "user-name", "role": "textbox", "name": "Username", "value": "", "checked": False},
            {"id": "password", "role": "textbox", "name": "Password", "value": "", "checked": False},
            {"id": "login-button", "role": "button", "name": "Login", "value": "Login", "checked": False},
        ],
    }
    loop.clauses = [{"id": "SHOP-01-C1", "requirement": "SHOP-01", "quote": quote}]
    loop.scenarios = [
        {
            "id": "SHOP-01-S1",
            "requirement": "SHOP-01",
            "title": "Catalogue",
            "kind": "positive",
            "situation": "Sign in and read the catalogue",
            "clauses": ["SHOP-01-C1"],
        }
    ]

    advances = []

    def advance(steps):
        names = [step["name"] for step in steps]
        advances.append(names)
        if names == ["Username", "Password", "Login"]:
            return {
                "status": "PASS",
                "error": None,
                "snapshot": {
                    "url": "https://example.test/inventory",
                    "texts": ["Products", "Sauce Labs Backpack"],
                    "controls": [
                        {"id": "add-backpack", "role": "button", "name": "Add to cart", "value": "", "checked": None}
                    ],
                },
            }
        assert "Add to cart" in names
        return {
            "status": "PASS",
            "error": None,
            "snapshot": {
                "url": "https://example.test/inventory",
                "texts": ["Products", "Sauce Labs Backpack"],
                "controls": [
                    {"id": "add-backpack", "role": "button", "name": "Add to cart", "value": "", "checked": None}
                ],
            },
        }

    monkeypatch.setattr(loop, "advance_page", advance)
    with models.session("coder") as coder:
        test, problems = loop.write_page_test(coder, loop.scenarios[0])
    assert problems == []
    assert [step["op"] for step in test["steps"]] == ["fill", "fill", "click", "click", "check"]
    assert setup_calls["n"] == 2
    assert advances[0] == ["Username", "Password", "Login"]
    assert advances[-1][-1] == "Add to cart"


def test_a_control_missing_from_the_snapshot_is_not_repeated(make_loop, tmp_path):
    contract = tmp_path / "contract.md"
    contract.write_text(
        "# Shop\n\nTarget ID: shop\n\n## Product context\n\nURL: https://example.test/\n\n"
        "## Test environment\n\nSign in with `standard_user`.\n\n"
        "## Access\n\n```access\n"
        '{"workspace": {"network": true, "timeout_seconds": 30, "install_timeout_seconds": 60, "seed": []},'
        ' "budget": {"probe_calls": 2, "test_steps": 8, "scenarios_per_requirement": 1}}\n'
        "```\n\n## Requirements\n\n- SHOP-01. The catalogue opens.\n",
        encoding="utf-8",
    )
    quote = "The catalogue opens."
    seen = []

    def setup(prompt, schema, meta):
        return {"ready": True, "observe": False, "steps": []}

    def answer(prompt, schema, meta):
        seen.append(prompt)
        return {
            "observe": False,
            "steps": [
                {"op": "click", "role": "button", "name": "Add to cart", "id": "", "value": "", "key": ""},
                {
                    "op": "check",
                    "read": "texts",
                    "role": "",
                    "name": "",
                    "compare": "contains",
                    "expected": "catalogue",
                    "clause": "SHOP-01-C1",
                    "quote": quote,
                    "basis": "inferred",
                },
            ],
        }

    loop, models = make_loop(
        Script(
            **{
                "page-setup": setup,
                "page-test": answer,
                "page-test-retry": answer,
            }
        ),
        contract=contract,
    )
    loop.plans_dir = tmp_path / "plans"
    loop.page_snapshot = {
        "url": "https://example.test/",
        "title": "Login",
        "texts": [],
        "controls": [{"id": "login-button", "role": "button", "name": "Login", "value": "", "checked": False}],
    }
    loop.clauses = [{"id": "SHOP-01-C1", "requirement": "SHOP-01", "quote": quote}]
    scenario = {
        "id": "SHOP-01-S1",
        "requirement": "SHOP-01",
        "title": "Open",
        "kind": "positive",
        "situation": "Sign in",
        "clauses": ["SHOP-01-C1"],
    }
    with models.session("coder") as coder:
        _test, problems = loop.write_page_test(coder, scenario)
    assert any("not in this snapshot" in problem for problem in problems)
    assert any("already rejected" in prompt for prompt in seen[1:])
    assert any("not in this snapshot" in prompt for prompt in seen[1:])


def test_triage_cut_off_by_length_does_not_claim_a_product_defect(make_loop):
    from specai.llm import ModelError

    def cut_off(prompt, schema, meta):
        raise ModelError(
            "healer output ended with length during triage. The answer was cut off before it finished "
            "after 900 completion tokens (max_tokens=900). Return one shorter complete answer."
        )

    loop, _ = make_loop(Script(triage=cut_off), variables={"PRODUCT": "./product-faulty"})
    requirements = loop.run()
    triage = loop.scenarios[0]["triage"]
    assert triage["category"] == "uncertain"
    assert triage.get("incomplete") is True
    assert "cut off" in triage["reason"]
    assert "product_defect" not in triage["category"]
    assert loop.scenarios[0]["final"]["status"] == "FAIL"
    assert loop.scenarios[0]["final"]["category"] == "uncertain"
    assert loop.scenarios[0]["final"].get("triage_incomplete") is True
    assert verdicts(requirements)["WT-01"] == "INCONCLUSIVE"


def test_triage_retries_once_with_a_shorter_brief_after_length_cutoff(make_loop):
    from specai.llm import ModelError

    calls = {"n": 0}

    def triage(prompt, schema, meta):
        calls["n"] += 1
        if calls["n"] == 1:
            raise ModelError(
                "healer output ended with length during triage. The answer was cut off before it finished "
                "after 900 completion tokens (max_tokens=900). Return one shorter complete answer."
            )
        assert "Return one short JSON object only" in prompt
        assert "Do not restate the evidence" in prompt
        return {"category": "test_error", "assertion": 1, "reason": "Wrong field"}

    loop, _ = make_loop(Script(triage=triage), variables={"PRODUCT": "./product-faulty"})
    loop.run()
    assert calls["n"] == 2
    assert loop.scenarios[0]["triage"]["category"] == "test_error"
    assert loop.scenarios[0]["triage"].get("incomplete") is not True


def test_same_setup_catalogue_scenarios_must_be_combined():
    from specai.agent import same_setup_oversplit_problems

    numbered = {
        1: {"id": "SHOP-01-C1", "quote": "Signing in opens the Products page"},
        2: {"id": "SHOP-01-C2", "quote": "The catalogue includes Sauce Labs Backpack"},
        3: {"id": "SHOP-01-C3", "quote": "Sauce Labs Bike Light"},
    }
    drafts = [
        {"title": "Sign in", "situation": "Sign in and open the Products page", "clauses": [1]},
        {"title": "Backpack", "situation": "After signing in, confirm Sauce Labs Backpack on Products", "clauses": [2]},
        {
            "title": "Bike Light",
            "situation": "After signing in, confirm Sauce Labs Bike Light on Products",
            "clauses": [3],
        },
    ]
    problems = same_setup_oversplit_problems("SHOP-01", drafts, numbered)
    assert any("same setup" in problem and "Combine" in problem for problem in problems)
    combined = [
        {"title": "Catalogue", "situation": "Sign in and open the Products page", "clauses": [1, 2, 3]},
    ]
    assert same_setup_oversplit_problems("SHOP-01", combined, numbered) == []


def test_trivial_clause_quotes_are_rejected(make_loop, tmp_path):
    from specai.agent import clause_is_trivial

    assert clause_is_trivial("and") is True
    assert clause_is_trivial("  And  ") is True
    assert clause_is_trivial("Sauce Labs Bike Light") is False
    contract = tmp_path / "contract.md"
    contract.write_text(
        "# Shop\n\nTarget ID: shop\n\n## Product context\n\nURL: https://example.test/\n\n"
        "## Test environment\n\nUse fixtures Sauce Labs Backpack and Sauce Labs Bike Light.\n\n"
        "## Access\n\n```access\n"
        '{"workspace": {"network": true, "timeout_seconds": 30, "install_timeout_seconds": 60, "seed": []},'
        ' "budget": {"probe_calls": 2, "test_steps": 8, "scenarios_per_requirement": 1}}\n'
        "```\n\n## Requirements\n\n"
        "- SHOP-01. The catalogue includes Sauce Labs Backpack and Sauce Labs Bike Light.\n",
        encoding="utf-8",
    )
    loop, _ = make_loop(Script(), contract=contract)
    problems = loop.accept_plan(
        {
            "requirements": [
                {
                    "requirement": "SHOP-01",
                    "clauses": ["The catalogue includes Sauce Labs Backpack", "and"],
                    "scenarios": [
                        {
                            "title": "Catalogue",
                            "kind": "positive",
                            "situation": "Open Products",
                            "clauses": [1, 2],
                        }
                    ],
                }
            ],
        }
    )
    assert any("not a checkable outcome" in problem and "'and'" in problem for problem in problems)


def test_present_zero_cannot_target_the_item_the_clause_leaves(make_loop, tmp_path):
    contract = tmp_path / "contract.md"
    contract.write_text(
        "# Shop\n\nTarget ID: shop\n\n## Product context\n\nURL: https://example.test/\n\n"
        "## Test environment\n\nUse fixtures Sauce Labs Backpack and Sauce Labs Bike Light.\n\n"
        "## Access\n\n```access\n"
        '{"workspace": {"network": true, "timeout_seconds": 30, "install_timeout_seconds": 60, "seed": []},'
        ' "budget": {"probe_calls": 2, "test_steps": 8, "scenarios_per_requirement": 1}}\n'
        "```\n\n## Requirements\n\n"
        "- SHOP-01. Removing Sauce Labs Backpack leaves only Sauce Labs Bike Light at quantity 1.\n",
        encoding="utf-8",
    )
    quote = "Removing Sauce Labs Backpack leaves only Sauce Labs Bike Light at quantity 1"
    loop, _ = make_loop(Script(), contract=contract)
    loop.clauses = [{"id": "SHOP-01-C1", "requirement": "SHOP-01", "quote": quote}]
    scenario = {
        "id": "SHOP-01-S1",
        "requirement": "SHOP-01",
        "title": "Remove",
        "kind": "positive",
        "situation": "Remove backpack",
        "clauses": ["SHOP-01-C1"],
    }
    wrong = loop.normalize_page_test(
        {
            "steps": [
                {
                    "op": "click",
                    "id": "remove-sauce-labs-backpack",
                    "role": "button",
                    "name": "Remove",
                    "value": "",
                    "key": "",
                },
                {
                    "op": "check",
                    "id": "remove-sauce-labs-bike-light",
                    "role": "button",
                    "name": "Remove",
                    "value": "",
                    "key": "",
                    "read": "present",
                    "compare": "equals",
                    "expected": 0,
                    "clause": "SHOP-01-C1",
                    "quote": quote,
                    "basis": "inferred",
                },
            ]
        }
    )
    problems = loop.page_test_problems(scenario, wrong)
    assert any("remains" in problem and "present equals 0" in problem for problem in problems)
    right = loop.normalize_page_test(
        {
            "steps": [
                {
                    "op": "click",
                    "id": "remove-sauce-labs-backpack",
                    "role": "button",
                    "name": "Remove",
                    "value": "",
                    "key": "",
                },
                {
                    "op": "check",
                    "id": "remove-sauce-labs-backpack",
                    "role": "button",
                    "name": "Remove",
                    "value": "",
                    "key": "",
                    "read": "present",
                    "compare": "equals",
                    "expected": 0,
                    "clause": "SHOP-01-C1",
                    "quote": quote,
                    "basis": "inferred",
                },
                {
                    "op": "check",
                    "id": "remove-sauce-labs-bike-light",
                    "role": "button",
                    "name": "Remove",
                    "value": "",
                    "key": "",
                    "read": "present",
                    "compare": "equals",
                    "expected": 1,
                    "clause": "SHOP-01-C1",
                    "quote": quote,
                    "basis": "inferred",
                },
            ]
        }
    )
    assert not any("remains" in problem for problem in loop.page_test_problems(scenario, right))


def test_empty_form_value_cannot_be_read_as_value(make_loop, tmp_path):
    contract = tmp_path / "contract.md"
    contract.write_text(
        "# Shop\n\nTarget ID: shop\n\n## Product context\n\nURL: https://example.test/\n\n"
        "## Test environment\n\nUse account `standard_user`.\n\n"
        "## Access\n\n```access\n"
        '{"workspace": {"network": true, "timeout_seconds": 30, "install_timeout_seconds": 60, "seed": []},'
        ' "budget": {"probe_calls": 2, "test_steps": 8, "scenarios_per_requirement": 1}}\n'
        "```\n\n## Requirements\n\n"
        "- SHOP-01. Adding items sets the cart badge to 2.\n",
        encoding="utf-8",
    )
    loop, _ = make_loop(Script(), contract=contract)
    snapshot = {
        "url": "https://example.test/inventory",
        "texts": ["Products"],
        "controls": [
            {"id": "n1", "role": "button", "name": "Cart, 2 items", "value": "", "checked": False},
        ],
    }
    steps = [
        {
            "op": "check",
            "id": "n1",
            "role": "button",
            "name": "Cart, 2 items",
            "value": "",
            "key": "",
            "read": "value",
            "compare": "equals",
            "expected": "2",
            "clause": "SHOP-01-C1",
            "quote": "sets the cart badge to 2",
            "basis": "literal",
        },
    ]
    problems = loop.empty_value_problems(snapshot, steps)
    assert len(problems) == 1
    assert "empty form value" in problems[0]
    assert "present" in problems[0]
    textbox_steps = [
        {
            "op": "check",
            "id": "u1",
            "role": "textbox",
            "name": "Username",
            "value": "",
            "key": "",
            "read": "value",
            "compare": "equals",
            "expected": "",
            "clause": "SHOP-01-C1",
            "quote": "sets the cart badge to 2",
            "basis": "literal",
        },
    ]
    textbox_snapshot = {
        "url": "https://example.test/",
        "texts": [],
        "controls": [
            {"id": "u1", "role": "textbox", "name": "Username", "value": "", "checked": False},
        ],
    }
    assert loop.empty_value_problems(textbox_snapshot, textbox_steps) == []


def test_actions_before_trailing_checks_are_split(make_loop, tmp_path):
    contract = tmp_path / "contract.md"
    contract.write_text(
        "# Shop\n\nTarget ID: shop\n\n## Product context\n\nURL: https://example.test/\n\n"
        "## Access\n\n```access\n"
        '{"workspace": {"network": true, "timeout_seconds": 30, "install_timeout_seconds": 60, "seed": []},'
        ' "budget": {"probe_calls": 2, "test_steps": 8, "scenarios_per_requirement": 1}}\n'
        "```\n\n## Requirements\n\n"
        "- SHOP-01. Choosing Back to products returns to Products.\n",
        encoding="utf-8",
    )
    loop, _ = make_loop(Script(), contract=contract)
    steps = [
        {"op": "click", "id": "back-to-products", "role": "button", "name": "Back to products", "value": "", "key": ""},
        {
            "op": "check",
            "id": "",
            "role": "heading",
            "name": "Products",
            "value": "",
            "key": "",
            "read": "present",
            "compare": "equals",
            "expected": 1,
            "clause": "SHOP-01-C1",
            "quote": "returns to Products",
            "basis": "inferred",
        },
    ]
    split = loop._actions_before_trailing_checks(steps)
    assert split is not None
    prior, checks = split
    assert [step["op"] for step in prior] == ["click"]
    assert [step["op"] for step in checks] == ["check"]
    assert loop._actions_before_trailing_checks(checks) is None
    fill_then_check = [
        {"op": "fill", "id": "user-name", "role": "textbox", "name": "Username", "value": "standard_user", "key": ""},
        {
            "op": "check",
            "id": "",
            "role": "heading",
            "name": "Products",
            "value": "",
            "key": "",
            "read": "present",
            "compare": "equals",
            "expected": 1,
            "clause": "SHOP-01-C1",
            "quote": "returns to Products",
            "basis": "inferred",
        },
    ]
    assert loop._actions_before_trailing_checks(fill_then_check) is None


def test_quoted_error_may_be_checked_by_control_name(make_loop, tmp_path):
    from specai.agent import page_quoted_problems

    clauses = [
        {
            "id": "SHOP-01-C1",
            "quote": 'displays "Error: First Name is required"',
        }
    ]
    test = {
        "steps": [
            {
                "op": "check",
                "id": "h1",
                "role": "heading",
                "name": "Error: First Name is required",
                "read": "present",
                "compare": "equals",
                "expected": 1,
                "clause": "SHOP-01-C1",
                "quote": clauses[0]["quote"],
                "basis": "inferred",
            },
        ],
        "assertions": [
            {
                "step": 1,
                "field": "present",
                "compare": "equals",
                "expected": 1,
                "clause": "SHOP-01-C1",
                "quote": clauses[0]["quote"],
                "basis": "inferred",
            },
        ],
    }
    assert page_quoted_problems(test, clauses) == []


def test_literal_expected_from_requirement_heals_to_inferred(make_loop, tmp_path):
    contract = tmp_path / "contract.md"
    contract.write_text(
        "# Shop\n\nTarget ID: shop\n\n## Product context\n\nURL: https://example.test/\n\n"
        "## Test environment\n\nUse fixtures Sauce Labs Backpack and Sauce Labs Bike Light.\n\n"
        "## Access\n\n```access\n"
        '{"workspace": {"network": true, "timeout_seconds": 30, "install_timeout_seconds": 60, "seed": []},'
        ' "budget": {"probe_calls": 2, "test_steps": 8, "scenarios_per_requirement": 1}}\n'
        "```\n\n## Requirements\n\n"
        "- SHOP-01. Opening the cart again shows the same remaining item and quantity "
        "Sauce Labs Bike Light.\n",
        encoding="utf-8",
    )
    loop, _ = make_loop(Script(), contract=contract)
    loop.clauses = [
        {
            "id": "SHOP-01-C1",
            "requirement": "SHOP-01",
            "quote": "Opening the cart again shows the same remaining item and quantity",
        }
    ]
    scenario = {
        "id": "SHOP-01-S1",
        "requirement": "SHOP-01",
        "title": "Cart",
        "kind": "positive",
        "situation": "Open cart",
        "clauses": ["SHOP-01-C1"],
    }
    test = loop.normalize_page_test(
        {
            "steps": [
                {
                    "op": "check",
                    "id": "",
                    "role": "",
                    "name": "",
                    "value": "",
                    "key": "",
                    "read": "texts",
                    "compare": "contains",
                    "expected": "Sauce Labs Bike Light",
                    "clause": "SHOP-01-C1",
                    "quote": "Opening the cart again shows the same remaining item and quantity",
                    "basis": "literal",
                },
            ]
        }
    )
    problems = loop.page_test_problems(scenario, test)
    assert not any("does not appear in the quote" in problem for problem in problems)
    assert test["assertions"][0]["basis"] == "inferred"


def test_setup_rejects_repeated_prerequisite_steps(make_loop, tmp_path):
    contract = tmp_path / "contract.md"
    contract.write_text(
        "# Shop\n\nTarget ID: shop\n\n## Product context\n\nURL: https://example.test/\n\n"
        "## Test environment\n\nUse account `standard_user`.\n\n"
        "## Access\n\n```access\n"
        '{"workspace": {"network": true, "timeout_seconds": 30, "install_timeout_seconds": 60, "seed": []},'
        ' "budget": {"probe_calls": 2, "test_steps": 8, "scenarios_per_requirement": 1}}\n'
        "```\n\n## Requirements\n\n"
        '- SHOP-01. The cart shows "Sauce Labs Backpack".\n',
        encoding="utf-8",
    )
    loop, _ = make_loop(Script(), contract=contract)
    done = [
        {"op": "fill", "role": "textbox", "name": "Username", "value": "standard_user", "key": ""},
        {"op": "click", "role": "button", "name": "Login", "value": "", "key": ""},
    ]
    again = [
        {"op": "fill", "role": "textbox", "name": "Username", "value": "standard_user", "key": ""},
        {"op": "click", "role": "button", "name": "Login", "value": "", "key": ""},
    ]
    problems = loop.setup_progress_problems(done, again, None)
    assert any("already accepted" in problem for problem in problems)
    stuck = [{"op": "click", "role": "button", "name": "Remove", "value": "", "key": ""}]
    prior = {"ready": False, "observe": True, "steps": stuck}
    problems = loop.setup_progress_problems([], stuck, prior)
    assert any("already tried" in problem for problem in problems)


def test_a_value_read_on_an_empty_control_is_rejected_while_writing(make_loop, tmp_path, monkeypatch):
    contract = tmp_path / "contract.md"
    contract.write_text(
        "# Shop\n\nTarget ID: shop\n\n## Product context\n\nURL: https://example.test/\n\n"
        "## Test environment\n\nThe cart badge appears in the cart control's accessible name, "
        "such as `Cart, 2 items`.\n\n"
        "## Access\n\n```access\n"
        '{"workspace": {"network": true, "timeout_seconds": 30, "install_timeout_seconds": 60, "seed": []},'
        ' "budget": {"probe_calls": 2, "test_steps": 8, "scenarios_per_requirement": 1}}\n'
        "```\n\n## Requirements\n\n"
        "- SHOP-01. Adding items sets the cart badge to 2.\n",
        encoding="utf-8",
    )
    quote = "sets the cart badge to 2"
    calls = {"n": 0}

    def setup(prompt, schema, meta):
        return {"ready": True, "observe": False, "steps": []}

    def answer(prompt, schema, meta):
        calls["n"] += 1
        if calls["n"] == 1:
            return {
                "observe": False,
                "steps": [
                    {
                        "op": "check",
                        "id": "n1",
                        "role": "button",
                        "name": "Cart, 2 items",
                        "value": "",
                        "key": "",
                        "read": "value",
                        "compare": "equals",
                        "expected": "2",
                        "clause": "SHOP-01-C1",
                        "quote": quote,
                        "basis": "literal",
                    },
                ],
            }
        assert "empty form value" in prompt
        return {
            "observe": False,
            "steps": [
                {"op": "click", "id": "menu", "role": "button", "name": "Open Menu", "value": "", "key": ""},
                {
                    "op": "check",
                    "id": "n1",
                    "role": "button",
                    "name": "Cart, 2 items",
                    "value": "",
                    "key": "",
                    "read": "present",
                    "compare": "equals",
                    "expected": 1,
                    "clause": "SHOP-01-C1",
                    "quote": quote,
                    "basis": "inferred",
                },
            ],
        }

    loop, models = make_loop(
        Script(
            **{
                "page-setup": setup,
                "page-test": answer,
                "page-test-retry": answer,
            }
        ),
        contract=contract,
    )
    loop.page_snapshot = {
        "url": "https://example.test/inventory",
        "texts": ["Products"],
        "controls": [
            {"id": "menu", "role": "button", "name": "Open Menu", "value": "", "checked": False},
            {"id": "n1", "role": "button", "name": "Cart, 2 items", "value": "", "checked": False},
        ],
    }
    loop.clauses = [{"id": "SHOP-01-C1", "requirement": "SHOP-01", "quote": quote}]
    scenario = {
        "id": "SHOP-01-S1",
        "requirement": "SHOP-01",
        "title": "Badge",
        "kind": "positive",
        "situation": "After adding two items",
        "clauses": ["SHOP-01-C1"],
    }

    def advance(steps):
        return {"status": "PASS", "error": None, "snapshot": loop.page_snapshot}

    monkeypatch.setattr(loop, "advance_page", advance)
    with models.session("coder") as coder:
        test, problems = loop.write_page_test(coder, scenario)
    assert problems == []
    assert test["steps"][-1]["read"] == "present"
    assert calls["n"] == 2
