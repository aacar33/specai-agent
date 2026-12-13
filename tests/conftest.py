import copy
import json
import sys
from contextlib import contextmanager
from pathlib import Path

import pytest

from specai.agent import Loop
from specai.contract import load_contract
from specai.evidence import Recorder
from specai.policy import Policy, Toolbox

ROOT = Path(__file__).resolve().parents[1]
WORDTOOL = ROOT / "tests" / "fixtures" / "wordtool" / "contract.md"
PYTHON = sys.executable


class FakeLog:
    def __init__(self):
        self.calls = []


class FakeClient:
    def __init__(self, role, handler, log):
        self.role, self.handler, self.log = role, handler, log

    def complete(self, phase, system, prompt, schema, max_tokens, meta=None):
        json.dumps(schema)
        response = self.handler(self.role, phase, prompt, schema, meta or {})
        self.log.calls.append({"role": self.role, "phase": phase, "seconds": 0.0, "usage": {"total_tokens": 1}})
        return copy.deepcopy(response)


class FakeModels:
    def __init__(self, handler):
        self.handler = handler
        self.log = FakeLog()
        self.sessions = []

    def describe(self):
        return {
            "runtime": "fake",
            "designer": {"file": "designer.gguf"},
            "coder": {"file": "coder.gguf"},
            "healer": {"file": "healer.gguf"},
        }

    @contextmanager
    def session(self, role):
        self.sessions.append(role)
        yield FakeClient(role, self.handler, self.log)


def step(*args, module="wordtool"):
    command = f"{PYTHON} -m {module}"
    if args:
        command += " " + " ".join(args)
    return {"tool": "run_shell", "args": {"command": command, "env": {"PYTHONPATH": "product"}}}


def check(step_number, field, kind, arg, compare, expected, clause, quote, basis="literal"):
    return {
        "step": step_number,
        "field": field,
        "extract": {"kind": kind, "arg": arg},
        "compare": compare,
        "expected": expected,
        "clause": clause,
        "quote": quote,
        "basis": basis,
    }


WORDTOOL_PLAN = {
    "requirements": [
        {
            "requirement": "WT-01",
            "clauses": ['prints the line "lines: 3"', 'the line "words: 9"', "exits with code 0"],
            "scenarios": [
                {
                    "title": "Count the sample",
                    "kind": "positive",
                    "situation": "Run count on sample.txt",
                    "clauses": [1, 2, 3],
                }
            ],
        },
        {
            "requirement": "WT-02",
            "clauses": ['starting with "THE QUICK BROWN FOX"'],
            "scenarios": [
                {
                    "title": "Uppercase the sample",
                    "kind": "positive",
                    "situation": "Run upper on sample.txt",
                    "clauses": [1],
                }
            ],
        },
        {
            "requirement": "WT-03",
            "clauses": ['prints "error: file not found: missing.txt" to standard error', "exits with code 1"],
            "scenarios": [
                {
                    "title": "Missing file",
                    "kind": "negative",
                    "situation": "Run count on a missing file",
                    "clauses": [1, 2],
                }
            ],
        },
    ]
}

WORDTOOL_TESTS = {
    "WT-01-S1": {
        "steps": [step("count", "sample.txt")],
        "assertions": [
            check(1, "stdout", "line", "1", "equals", "lines: 3", "WT-01-C1", 'prints the line "lines: 3"'),
            check(1, "stdout", "line", "2", "equals", "words: 9", "WT-01-C2", 'the line "words: 9"'),
            check(1, "exit_code", "whole", "", "equals", 0, "WT-01-C3", "exits with code 0"),
        ],
    },
    "WT-02-S1": {
        "steps": [step("upper", "sample.txt")],
        "assertions": [
            check(
                1,
                "stdout",
                "line",
                "1",
                "equals",
                "THE QUICK BROWN FOX",
                "WT-02-C1",
                'starting with "THE QUICK BROWN FOX"',
            ),
        ],
    },
    "WT-03-S1": {
        "steps": [step("count", "missing.txt")],
        "assertions": [
            check(
                1,
                "stderr",
                "trimmed",
                "",
                "equals",
                "error: file not found: missing.txt",
                "WT-03-C1",
                'prints "error: file not found: missing.txt" to standard error',
            ),
            check(1, "exit_code", "whole", "", "equals", 1, "WT-03-C2", "exits with code 1"),
        ],
    },
}


class Script:
    """A scripted designer, coder, and healer. Override any phase by passing a callable or value."""

    def __init__(self, tests=None, **overrides):
        self.tests = copy.deepcopy(tests or WORDTOOL_TESTS)
        self.overrides = overrides
        self.phases = []

    def __call__(self, role, phase, prompt, schema, meta):
        self.phases.append((role, phase, meta.get("scenario")))
        if phase in self.overrides:
            value = self.overrides[phase]
            return value(prompt, schema, meta) if callable(value) else value
        if phase == "probe":
            if meta["turn"] == 1:
                return {"reasoning": "read the help", "action": step("--help")}
            return {"reasoning": "enough", "action": {"tool": "finish", "args": {}}}
        if phase == "interface":
            return {
                "summary": "wordtool count|upper FILE",
                "operations": [
                    {
                        "name": "count",
                        "tool": "run_shell",
                        "how": "python -m wordtool count FILE",
                        "observe": ["stdout", "exit_code"],
                    }
                ],
                "unknowns": [],
            }
        if phase in {"plan", "plan-repair"}:
            return WORDTOOL_PLAN
        if phase == "design-review":
            ids = schema["properties"]["scenarios"]["items"]["properties"]["scenario"]["enum"]
            return {
                "scenarios": [{"scenario": scenario, "accepted": True, "reason": "ok"} for scenario in ids],
                "problems": [],
                "approve": True,
            }
        if phase in {"test", "test-retry", "repair", "repair-retry"}:
            return self.tests[meta["scenario"]]
        if phase in {"triage", "repair-triage"}:
            failed = [
                item["number"] for item in json.loads(prompt[prompt.index("{") :])["assertions"] if not item["passed"]
            ]
            return {
                "category": "product_defect",
                "assertion": failed[0] if failed else 0,
                "reason": "Observed value contradicts the contract",
            }
        raise AssertionError(f"unexpected phase {phase}")


@pytest.fixture
def make_loop(tmp_path):
    def build(script, contract=WORDTOOL, variables=None):
        loaded = load_contract(contract)
        policy = Policy(loaded.access, loaded.path.parent, variables)
        models = FakeModels(script)
        workspace = tmp_path / "workspace"
        loop = Loop(
            loaded, policy, Toolbox(policy, Recorder(tmp_path / "run"), workspace), models, log=lambda message: None
        )
        return loop, models

    return build
