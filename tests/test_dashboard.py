from contextlib import closing

from specai.dashboard import PUBLIC, STATIC, list_runs
from specai.results import connect, initialize


def test_dashboard_pages_are_present():
    for filename, _mime in PUBLIC.values():
        assert (STATIC / filename).is_file()


def test_run_details_include_the_recorded_environment(tmp_path):
    import json

    from specai.dashboard import run_details

    output = tmp_path / "run"
    output.mkdir()
    (output / "results.json").write_text(
        json.dumps(
            {
                "models": {
                    "runtime": "llama-server.exe",
                    "runtime_version": "version: 1",
                    "designer": {"file": "gpt-oss-20b.gguf", "bytes": 12 * 1024**3},
                    "coder": {"file": "coder.gguf", "bytes": 18 * 1024**3},
                    "healer": {"file": "healer.gguf", "bytes": 16 * 1024**3},
                    "context": 16384,
                    "threads": 8,
                },
                "model_calls": {"by_role": {"designer": 4, "coder": 2, "healer": 0}},
                "policy": {"workspace": {"network": True, "timeout_seconds": 120, "install_timeout_seconds": 600}},
                "system": {"host": {"memory_total_bytes": 32 * 1024**3}},
            }
        ),
        encoding="utf-8",
    )
    path = tmp_path / "history.sqlite3"
    initialize(path)
    with closing(connect(path)) as db, db:
        db.execute(
            "INSERT INTO runs(id, target, command, mode, output, started_at, status) "
            "VALUES ('abc', 'sample', 'specai run', 'agent', ?, '2026-12-02T00:00:00+00:00', 'PASS')",
            (str(output),),
        )
        row = db.execute("SELECT * FROM runs").fetchone()
        detail = run_details(db, row)
    environment = detail["environment"]
    assert environment["runtime"] == "llama-server.exe"
    assert environment["context"] == 16384
    assert environment["roles"][0]["file"] == "gpt-oss-20b.gguf"
    assert environment["roles"][2]["calls"] == 0
    assert environment["workspace"]["network"] is True
    assert environment["memory_total"] == "32.0 GB"


def test_case_log_falls_back_to_the_run_log(tmp_path):
    import json

    from specai.results import read_case_log

    output = tmp_path / "run"
    output.mkdir()
    records = [
        {"phase": "execute", "case_id": "FORM-01-S1", "message": "start"},
        {"phase": "execute", "case_id": "", "message": "other"},
        {"phase": "test", "case_id": "", "message": "draft", "detail": {"scenario": "FORM-01-S1"}},
        {"phase": "execute", "case_id": "FORM-01-S1", "message": "Passed."},
    ]
    (output / "run.jsonl").write_text("".join(json.dumps(item) + "\n" for item in records), encoding="utf-8")
    body = read_case_log(output, "execute", "FORM-01-S1").decode()
    assert "start" in body and "Passed." in body
    assert "other" not in body and "draft" not in body
    assert read_case_log(output, "execute", "MISSING") is None


def test_report_details_keep_control_lines_readable():
    from specai.reports import format_detail

    text = format_detail(
        {
            "url": "https://www.saucedemo.com/",
            "controls": (
                "Controls:\n"
                "textbox 'Username' id=user-name checked=False\n"
                "button 'login-button' id=login-button value='Login' checked=False\n"
                "Texts:\n"
                "(none)"
            ),
            "steps": [{"op": "click", "name": "Login"}],
        }
    )
    assert "\\n" not in text
    assert "url: https://www.saucedemo.com/" in text
    assert "controls: |" in text
    assert "  textbox 'Username' id=user-name checked=False" in text
    assert "- op: click" in text
    assert "name: Login" in text


def test_dashboard_lists_an_empty_history(tmp_path):
    path = tmp_path / "history.sqlite3"
    initialize(path)
    with closing(connect(path)) as db:
        body = list_runs(db, {})
    assert body["total"] == 0
    assert body["runs"] == []
