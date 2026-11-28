import copy
import json

from conftest import WORDTOOL_TESTS, FakeModels, Script, check, step
from specai import cli
from specai.report import render_html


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
    loop, _ = make_loop(Script(), variables={"PRODUCT": "./product-faulty"})
    requirements = loop.run()
    assert verdicts(requirements) == {"WT-01": "FAIL", "WT-02": "PASS", "WT-03": "PASS"}
    scenario = loop.scenarios[0]
    failed = [item for item in scenario["execution"]["assertions"] if not item["passed"]]
    assert [(item["clause"], item["actual"]) for item in failed] == [("WT-01-C2", "words: 7")]
    assert scenario["triage"]["category"] == "product_defect"


def test_defect_must_cite_a_failed_assertion(make_loop):
    script = Script(triage={"category": "product_defect", "assertion": 1, "reason": "guess"})
    loop, _ = make_loop(script, variables={"PRODUCT": "./product-faulty"})
    requirements = loop.run()
    assert verdicts(requirements)["WT-01"] == "INCONCLUSIVE"
    assert loop.scenarios[0]["triage"]["category"] == "uncertain"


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
    assert "non-zero line number" in loop.scenarios[0]["review"]["feedback"][0]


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
    code = cli.main(["run", str(cli.ROOT / "examples/wordtool/contract.md"), "--out", str(out),
                     "--var", "PRODUCT=./product-faulty"])
    assert code == 1
    results = json.loads((out / "results.json").read_text(encoding="utf-8"))
    assert results["counts"] == {"PASS": 2, "FAIL": 1, "INCONCLUSIVE": 0}
    assert results["qualified"] is False
    html = (out / "report.html").read_text(encoding="utf-8")
    assert "WT-01" in html and "words: 7" in html
    assert (out / "evidence.jsonl").is_file()
    assert cli.main(["report", str(out)]) == 0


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
