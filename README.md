# SpecAI

SpecAI tests a product from a Markdown contract. Three local models share the work, one loaded at a time. The designer probes the product and plans scenarios. The coder reviews that design, then writes the automation. Grounded drafts run without a pre-run code review. When a run fails, the healer triages and repairs the test. The framework stays small: sandboxed workspace, evidence, contract grounding, and verdicts from what actually ran.

## Layout

- `src/specai/` — the agent loop, the workspace tools, grounding, reports, and the dashboard.
- `runs/` — one directory per run, including a `workspace/` the models may write helpers into. Reports, logs, evidence, and model calls stay on this machine and are not part of the repository.
- `specai.local.json` — paths to the local model server, the two model files, and the history database. This file stays on this machine.

## Setup

Python 3.11 or newer. From this directory:

```powershell
python -m pip install -e ".[dev]"
$env:PYTHONPATH="src"
python -m specai check contract.md
```

Pull requests are gated by GitHub Actions (`.github/workflows/ci.yml`): separate **Ruff** and **Unit tests** checks. Both must pass when branch protection requires them.

After `python -m pip install -e ".[dev]"`, install the git hooks once so Ruff runs before each commit:

```powershell
python -m pre_commit install
```

Locally:

```powershell
python -m pre_commit run --all-files
python -m pytest -q
```

`specai.local.json` names the llama.cpp server plus three different model weights: `designer`, `coder`, and `healer`, and the SQLite `database` the dashboard reads. Override any of them with `--llama`, `--designer`, `--coder`, `--healer`, `--db`, or `SPECAI_LLAMA` / `SPECAI_DESIGNER` / `SPECAI_CODER` / `SPECAI_HEALER` / `SPECAI_DB`. `--planner` and `--reviewer` remain aliases for designer and healer.

The dashboard listens on `http://127.0.0.1:18766/`.

```powershell
$env:PYTHONPATH="src"
python -m specai serve
```

Leave that process running. It polls the database and updates the open page. Select a run to see the results table, then open **Run report**, **Overview**, or **Run log**.

## Commands

Check that a contract parses and print its requirements and the workspace policy:

```powershell
python -m specai check contract.md
```

Run a contract. `--var` overrides a variable declared in its access block:

```powershell
python -m specai run contract.md --var NAME=value
```

A run that meets every requirement exits 0. A run that does not exits 1. The printed JSON includes `run_id`, `dashboard_id`, `framework` (package version plus git commit; a trailing `*` means a dirty tree), `qualified`, the requirement counts, and the path to `report.html`. The same commit is written into `results.json` and shown on `report.html`. Open the dashboard and go to `#` plus `dashboard_id`.

Regenerate the HTML report and the overview from a finished run directory:

```powershell
python -m specai report runs\<run-id>
```

## What a run does

1. **Probe / interface / plan (designer).** Confirm the product responds, describe how to call it, and plan clauses plus scenarios. The designer model then unloads.
2. **Design review + tests (coder).** Review the planned scenarios against the contract, then write one grounded test per scenario. No pre-run code review. The coder model then unloads. A design-approved plan is saved under `runs/approved-plans/` (keyed by contract hash). The next run on the same contract skips designer and design-review and goes straight to writing tests unless you pass `--fresh-plan`.
3. **Run.** Grounded drafts execute in the workspace.
4. **Triage / repair (healer).** Failures are classified; test mistakes are repaired and re-run. The healer model then unloads.
5. **Verdict.** Each requirement is PASS, FAIL, or INCONCLUSIVE. The run is qualified only when every requirement passed.

### Experiment flags

- `--fresh-plan` — ignore the approved-plan cache; force probe / plan / design-review again.
- `--until probe|plan|design-review|code|execute|heal` — stop after that stage (default `heal`). Each completed stage writes `checkpoint.json` in the run directory.
- `--from-run DIR` — resume after `DIR/checkpoint.json` into a **new** run directory (optionally with a later `--until`). Cannot combine with `--fresh-plan`.
- `--call-timeout SECONDS` — per-model-call HTTP timeout (default 240; raise for slow models such as gpt-oss-20b).
- `--max-output-tokens N` — override every phase output budget; `0` uses the context window (effectively uncapped).

## Workspace tools

Every run creates `runs/<id>/workspace/`. The models may use:

- `run_shell` — run a command in the workspace (observes `exit_code`, `stdout`, `stderr`, `evidence`)
- `write_file` / `read_file` / `list_files` — create and inspect files under the workspace

If stdout is a JSON object, or contains `{"evidence": {...}}`, SpecAI records that object as `evidence`. Assertions may use `json_pointer` on it. Plain CLI products can still assert on `stdout` and `exit_code`.

The access block configures the sandbox. It no longer grants fixed product tools such as `http_request` or `run_process`.

```json
{
  "vars": {"PRODUCT": "./product"},
  "workspace": {
    "network": false,
    "timeout_seconds": 60,
    "seed": ["./fixtures", "${PRODUCT}"]
  },
  "budget": {"probe_calls": 20, "test_steps": 8, "scenarios_per_requirement": 2}
}
```

`seed` copies paths from the contract directory into the workspace at the start of the run. A directory named `fixtures` has its contents copied into the workspace root. Other directories are copied under their own name. `network: true` is an explicit trust choice for products that need installs or public URLs; the first slice does not enforce an allowlist.

Each workspace gets its own `.venv`. Shell commands see that venv first on `PATH`. Install-like commands (`pip install`, `python -m playwright install`, …) use `install_timeout_seconds` (default 600) and do not abort the probe as “product unreachable.”

### Skills

Successful Playwright browser installs are promoted to a machine-local skill cache (default `runs/skills/playwright/`, or `skills` in `specai.local.json`). Later runs mount that skill into the workspace and tell the probe not to reinstall browsers. Approved-plan reuse for unchanged contracts is deferred until a browser run qualifies.

## How a verdict is reached

- **PASS.** Every clause was proved by an accepted test that passed, and nothing unresolved remains.
- **FAIL.** A failed assertion was classified as a product defect. The expected value stays the contract value. The observed value is what the product produced.
- **INCONCLUSIVE.** The requirement was not settled. Either no test was accepted, or what ran did not decide it.
- **NOT_RUN.** The draft was refused, so it never became part of the plan.

## Reading a run

On the dashboard, the results table is the summary: how many tests passed, failed, and did not run, the pass rate of the tests that ran, and one row per test. Failed tests are listed first.

**Run report** (`report.html`) is the narrative. **Overview** (`log.html`) groups the run by stage. **Run log** (`run.log`) is the chronological text.

`results.json` is the canonical record. `evidence.jsonl` stores tool results. `model-calls/` stores each model request and response. `workspace/` holds helpers and installs created during the run.

## The contract

A contract is Markdown.

- A heading, then `Target ID: name`.
- Optional product context. This is shown to the models as background (URLs, how to start a server, package layout).
- One fenced `access` block for workspace settings, variables, and budget.
- Requirement bullets of the form `- REQ-01. ...`.

Quoted text in a requirement becomes a clause the plan has to cover. A test that invents an expected string the requirement does not state, and that is not a seeded fixture after the stated conversion, is refused before it can run.
