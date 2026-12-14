# Git working tree status

Target ID: git-status

## Product context

Git tracks changes to files in a working tree and its index. A developer uses status before a commit to distinguish staged changes, unstaged changes and ignored files. The prepare script `prepare_fixture.py` builds the isolated worktree at `fixture/`.

## Test environment

Run `python prepare_fixture.py` to create or reuse `fixture/` (safe to run again). Then inspect with the Git executable on PATH. Do not change the worktree or index after prepare. Use porcelain v1. On Windows run `git -C fixture status --porcelain` for staged and unstaged entries, and `git -C fixture status --porcelain --ignored` when ignored files are requested. Assert against that git status command's stdout with contains (not the prepare_fixture.py stdout).

## Access

```access
{
  "workspace": {
    "network": false,
    "timeout_seconds": 60,
    "seed": ["./prepare_fixture.py"]
  },
  "budget": {"probe_calls": 8, "test_steps": 6, "scenarios_per_requirement": 1}
}
```

## Requirements

- GIT-01. After prepare, git -C fixture status --porcelain stdout contains
  "staged.txt".
- GIT-02. After prepare, git -C fixture status --porcelain stdout contains
  "modified.txt".
- GIT-03. After prepare, git -C fixture status --porcelain --ignored stdout
  contains "ignored.log".
