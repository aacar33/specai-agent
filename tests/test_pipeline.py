import copy
import json
from pathlib import Path

from conftest import WORDTOOL_TESTS, FakeModels, Script, check, step
from specai import cli
from specai.cli import scenario_tally
from specai.report import render_html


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
    assert models.sessions == ["planner", "reviewer"]
    assert loop.probes[0]["result"]["stdout"].startswith("usage: wordtool")


def test_faulty_product_is_reported_as_a_defect(make_loop):
    loop, models = make_loop(Script(), variables={"PRODUCT": "./product-faulty"})
    requirements = loop.run()
    assert verdicts(requirements) == {"WT-01": "FAIL", "WT-02": "PASS", "WT-03": "PASS"}
    scenario = loop.scenarios[0]
    failed = [item for item in scenario["execution"]["assertions"] if not item["passed"]]
    assert [(item["clause"], item["actual"]) for item in failed] == [("WT-01-C2", "words: 7")]
    assert scenario["triage"]["category"] == "product_defect"
    assert models.sessions == ["planner", "reviewer"]


def test_defect_must_cite_a_failed_assertion(make_loop):
    script = Script(triage={"category": "product_defect", "assertion": 1, "reason": "guess"})
    loop, _ = make_loop(script, variables={"PRODUCT": "./product-faulty"})
    requirements = loop.run()
    assert verdicts(requirements)["WT-01"] == "INCONCLUSIVE"
    assert loop.scenarios[0]["triage"]["category"] == "uncertain"


def test_probe_observation_is_not_accepted_as_the_expectation(make_loop):
    copied = copy.deepcopy(WORDTOOL_TESTS)
    copied["WT-01-S1"]["assertions"][1].update(expected="goodbye", basis="inferred")

    def first_draft(prompt, schema, meta):
        return copied[meta["scenario"]] if meta["scenario"] == "WT-01-S1" else WORDTOOL_TESTS[meta["scenario"]]

    script = Script(**{"test": first_draft})
    loop, models = make_loop(script)
    requirements = loop.run()
    assert ("planner", "test-retry", "WT-01-S1") in script.phases
    assert "appears nowhere in the requirement" in " ".join(
        problem for item in loop.decisions if item.get("problems") for problem in item["problems"])
    assert loop.scenarios[0]["test"]["assertions"][1]["expected"] == "words: 9"
    assert loop.scenarios[0]["review"]["source"] == "reviewer"
    assert models.sessions == ["planner", "reviewer"]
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
    assert ("planner", "test-retry", "WT-01-S1") in script.phases
    assert ("reviewer", "review", "WT-01-S1") not in script.phases
    assert "is not a line number" in loop.scenarios[0]["review"]["feedback"][0]
    assert "\"1\" for the first line" in loop.scenarios[0]["review"]["feedback"][0]


def test_cut_off_answer_is_returned_for_correction(make_loop):
    from specai.llm import ModelError

    prompts = []

    def first(prompt, schema, meta):
        raise ModelError("planner output ended with length during test. The answer repeated the same tokens "
                         "and never finished. Return one short complete answer.")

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
    assert ("planner", "test-retry", "WT-01-S1") not in script.phases
    assert "timed out" in loop.scenarios[0]["generation_error"]
    assert verdicts(requirements)["WT-01"] == "INCONCLUSIVE"


def test_quoted_values_marked_inferred_become_literal(make_loop):
    tests = copy.deepcopy(WORDTOOL_TESTS)
    for assertion in tests["WT-01-S1"]["assertions"]:
        assertion["basis"] = "inferred"
    loop, _ = make_loop(Script(tests=tests))
    loop.run()
    assert [item["basis"] for item in loop.scenarios[0]["test"]["assertions"]] == ["literal"] * 3


def test_reviewer_sees_context_and_fixtures(make_loop):
    prompts = []

    def review(prompt, schema, meta):
        prompts.append(prompt)
        return Script()("reviewer", "review", prompt, schema, meta)

    loop, _ = make_loop(Script(review=review))
    loop.run()
    assert "Fixture files present in every fresh copy: sample.txt" in prompts[0]
    assert "Writers use it to check the length" in prompts[0]


def test_reviewer_rejection_leads_to_one_revision(make_loop):
    calls = {"review": 0}

    def review(prompt, schema, meta):
        calls["review"] += 1
        ids = schema["properties"]["clauses"]["items"]["properties"]["clause"]["enum"]
        approve = meta["scenario"] != "WT-02-S1"
        return {"clauses": [{"clause": clause, "proved": approve, "reason": "needs work"} for clause in ids],
                "inferred": [], "problems": [], "approve": approve}

    script = Script(review=review)
    loop, models = make_loop(script)
    requirements = loop.run()
    assert ("planner", "revise", "WT-02-S1") in script.phases
    assert ("reviewer", "re-review", "WT-02-S1") in script.phases
    assert loop.scenarios[1]["revised"] is True
    assert verdicts(requirements) == {"WT-01": "PASS", "WT-02": "PASS", "WT-03": "PASS"}
    assert models.sessions == ["planner", "reviewer", "planner", "reviewer"]


def wrong_location_tests():
    tests = copy.deepcopy(WORDTOOL_TESTS)
    tests["WT-01-S1"]["assertions"][1]["field"] = "stderr"
    return tests


def test_test_error_is_repaired_and_rerun(make_loop):
    script = Script(tests=wrong_location_tests(),
                    triage={"category": "test_error", "assertion": 2, "reason": "read stderr instead of stdout"},
                    repair=lambda prompt, schema, meta: WORDTOOL_TESTS[meta["scenario"]])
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
    script = Script(tests=wrong_location_tests(),
                    triage={"category": "test_error", "assertion": 2, "reason": "wrong field"},
                    repair=weakened)
    loop, _ = make_loop(script)
    requirements = loop.run()
    scenario = loop.scenarios[0]
    assert "may not change" in scenario["repair"]["rejected"]
    assert "execution" not in scenario["repair"]
    assert verdicts(requirements)["WT-01"] == "INCONCLUSIVE"


def invented_plan():
    bad = json.loads(json.dumps(Script()("planner", "plan", "", {}, {})))
    bad["requirements"][0]["clauses"][1] = 'the line "words: 10"'
    return bad


def test_plan_with_invented_quote_gets_one_repair(make_loop):
    script = Script(plan=invented_plan())
    loop, _ = make_loop(script)
    requirements = loop.run()
    assert ("planner", "plan-repair", None) in script.phases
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
    assert "not an exact quote" in " ".join(requirements[0]["reasons"])
    assert verdicts(requirements) == {"WT-01": "INCONCLUSIVE", "WT-02": "PASS", "WT-03": "PASS"}


def test_policy_refusal_during_probe_is_recorded(make_loop):
    script = Script(probe=lambda prompt, schema, meta: (
        {"reasoning": "peek", "action": {"tool": "read_file", "args": {"path": "../contract.md"}}}
        if meta["turn"] == 1 else {"reasoning": "done", "action": {"tool": "finish", "args": {}}}))
    loop, _ = make_loop(script)
    loop.run()
    assert "outside the permitted root" in loop.probes[0]["error"]


def test_cli_run_writes_consistent_reports(tmp_path, monkeypatch):
    monkeypatch.setattr(cli, "LlamaModels", lambda *args, **kwargs: FakeModels(Script()))
    monkeypatch.setattr(cli, "model_paths", lambda args: {"llama": None, "planner": None, "reviewer": None})
    out = tmp_path / "run"
    database = tmp_path / "history.sqlite3"
    code = cli.main(["run", str(cli.ROOT / "examples/wordtool/contract.md"), "--out", str(out),
                     "--db", str(database), "--var", "PRODUCT=./product-faulty"])
    assert code == 1
    import sqlite3
    with sqlite3.connect(database) as db:
        status, summary = db.execute("SELECT status, summary FROM runs").fetchone()
        events = db.execute("SELECT message FROM events ORDER BY id").fetchall()
    assert status == "FAIL"
    assert json.loads(summary)["counts"]["FAIL"] == 1
    assert any("WT-01" in message for message, in events)
    results = json.loads((out / "results.json").read_text(encoding="utf-8"))
    assert results["counts"] == {"PASS": 2, "FAIL": 1, "INCONCLUSIVE": 0}
    assert results["qualified"] is False
    html = (out / "report.html").read_text(encoding="utf-8")
    assert "WT-01" in html and "words: 7" in html
    assert (out / "evidence.jsonl").is_file()
    assert cli.main(["report", str(out)]) == 0


HELLO = Path(__file__).resolve().parents[1] / "examples" / "hello" / "contract.md"
HELLO_PLAN = {"requirements": [{
    "requirement": "H-01",
    "clauses": ['prints "hello"'],
    "scenarios": [{"title": "Run the program", "kind": "positive",
                   "situation": "Run hello with no arguments", "clauses": [1]}],
}]}
HELLO_TEST = {"H-01-S1": {"steps": [step()], "assertions": [
    check(1, "stdout", "whole", "", "equals", "hello", "H-01-C1", 'prints "hello"'),
]}}


def test_hello_program_passes(make_loop):
    loop, _ = make_loop(Script(tests=HELLO_TEST, plan=HELLO_PLAN), contract=HELLO)
    assert verdicts(loop.run()) == {"H-01": "PASS"}
    plan = next(item for item in loop.decisions if item["phase"] == "plan" and "clauses" in item)
    written = next(item for item in loop.decisions if item["phase"] == "test" and item.get("test"))
    assert plan["clauses"][0]["requirement"] == "H-01"
    assert "prints" in plan["clauses"][0]["quote"]
    assert written["requirement"] == "H-01"
    assert written["test"]["assertions"][0]["expected"] == "hello"
    assert "H-01" in written["message"]
    probed = next(item for item in loop.decisions if item["phase"] == "probe" and "calls" in item)
    assert probed["calls"][0]["tool"] == "run_process"
    assert "observed" in probed["calls"][0]
    interface = next(item for item in loop.decisions if item["phase"] == "interface" and "operations" in item)
    assert interface["operations"][0]["tool"] == "run_process"
    assert interface["summary"]


def test_hello_program_that_prints_goodbye_fails(make_loop):
    loop, _ = make_loop(Script(tests=HELLO_TEST, plan=HELLO_PLAN), contract=HELLO,
                        variables={"PRODUCT": "./product-faulty"})
    requirements = loop.run()
    assert verdicts(requirements) == {"H-01": "FAIL"}
    assert loop.scenarios[0]["execution"]["assertions"][0]["actual"] == "goodbye"


def test_report_escapes_product_output():
    results = {
        "run_id": "r", "target": "t", "started_at": "now", "seconds": 1, "qualified": False,
        "counts": {"PASS": 0}, "contract": {"path": "c", "sha256": "x"}, "models": {}, "probes": [],
        "interface": {"summary": "<script>alert(1)</script>"}, "model_calls": {"count": 0, "seconds": 0},
        "requirements": [{"id": "A-1", "verdict": "FAIL", "text": "<b>x</b>", "reasons": [], "clauses": []}],
        "scenarios": [],
    }
    html = render_html(results)
    assert "<script>alert" not in html and "&lt;script&gt;" in html
