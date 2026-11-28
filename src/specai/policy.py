"""The access policy and the generic tools it permits.

Models choose tools and arguments. The policy, written by a person in the contract,
fixes what each tool can reach.
"""

from __future__ import annotations

import hashlib
import http.client
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
from contextlib import closing
from pathlib import Path
from urllib.parse import urlsplit

from .evidence import Recorder

OUTPUT_LIMIT = 20_000
BODY_LIMIT = 100_000
FIXTURE_LIMIT = 20_000_000
TOOL_FIELDS = {
    "run_process": ("exit_code", "stdout", "stderr"),
    "read_file": ("content", "size", "sha256"),
    "list_files": ("entries",),
    "sqlite_query": ("columns", "rows"),
    "http_request": ("status", "content_type", "body"),
}
POLICY_KEYS = {"vars", "process", "files", "sqlite", "http", "budget"}
BUDGET_LIMITS = {"probe_calls": (12, 1, 40), "test_steps": (6, 1, 12), "scenarios_per_requirement": (3, 1, 5)}
HTTP_METHODS = ("GET", "HEAD", "POST", "PUT", "PATCH", "DELETE")
LOOPBACK = {"127.0.0.1", "localhost", "::1"}
HTTP_PATH = re.compile(r"/[A-Za-z0-9._~!$&'()*+,;=:@%/?-]*")
VARIABLE = re.compile(r"\$\{([A-Z_][A-Z0-9_]*)\}")


class PolicyError(ValueError):
    """The access policy is invalid."""


class ToolError(RuntimeError):
    """A tool call was refused or failed."""


def _substitute(value, variables):
    if isinstance(value, str):
        def replace(match):
            if match[1] not in variables:
                raise PolicyError(f"Undefined policy variable ${{{match[1]}}}")
            return variables[match[1]]
        return VARIABLE.sub(replace, value)
    if isinstance(value, list):
        return [_substitute(item, variables) for item in value]
    if isinstance(value, dict):
        return {key: _substitute(item, variables) for key, item in value.items()}
    return value


def _keys(section, name, allowed, required=()):
    if not isinstance(section, dict):
        raise PolicyError(f"Policy section {name} must be an object")
    unknown = set(section) - set(allowed)
    missing = set(required) - set(section)
    if unknown:
        raise PolicyError(f"Policy section {name} has unknown keys: {', '.join(sorted(unknown))}")
    if missing:
        raise PolicyError(f"Policy section {name} is missing: {', '.join(sorted(missing))}")


class Policy:
    def __init__(self, raw: dict, base: Path, overrides: dict[str, str] | None = None):
        if not isinstance(raw, dict):
            raise PolicyError("The access policy must be an object")
        unknown = set(raw) - POLICY_KEYS
        if unknown:
            raise PolicyError(f"Unknown policy sections: {', '.join(sorted(unknown))}")
        variables = dict(raw.get("vars", {}))
        variables.update(overrides or {})
        if any(not isinstance(key, str) or not re.fullmatch(r"[A-Z_][A-Z0-9_]*", key)
               or not isinstance(value, str) for key, value in variables.items()):
            raise PolicyError("Policy variables need uppercase names and string values")
        raw = _substitute({key: value for key, value in raw.items() if key != "vars"}, variables)
        self.base = Path(base).resolve()
        self.variables = variables
        self.process = self._process(raw["process"]) if "process" in raw else None
        self.files = self._files(raw["files"]) if "files" in raw else None
        self.sqlite = self._sqlite(raw["sqlite"]) if "sqlite" in raw else None
        self.http = self._http(raw["http"]) if "http" in raw else None
        self.budget = self._budget(raw.get("budget", {}))
        self.tools = [name for name, enabled in (
            ("run_process", self.process), ("read_file", self.files), ("list_files", self.files),
            ("sqlite_query", self.sqlite), ("http_request", self.http),
        ) if enabled]
        if not self.tools:
            raise PolicyError("The access policy grants no tools")

    def path(self, value: str) -> Path:
        candidate = Path(value)
        return (candidate if candidate.is_absolute() else self.base / candidate).resolve()

    def _process(self, section):
        _keys(section, "process", {"command", "fixtures", "env", "timeout_seconds"}, {"command"})
        command = section["command"]
        if (not isinstance(command, list) or not command
                or any(not isinstance(part, str) or not part for part in command)):
            raise PolicyError("process.command must be a non-empty array of strings")
        executable = command[0]
        if executable in {"python", "python3"}:
            resolved = sys.executable
        elif "/" in executable or "\\" in executable:
            resolved = str(self.path(executable))
            if not Path(resolved).is_file():
                raise PolicyError(f"process executable not found: {executable}")
        else:
            resolved = shutil.which(executable)
            if not resolved:
                raise PolicyError(f"process executable not found on PATH: {executable}")
        fixtures = section.get("fixtures")
        if fixtures is not None:
            fixtures = self.path(fixtures)
            if not fixtures.is_dir():
                raise PolicyError(f"process.fixtures is not a directory: {fixtures}")
        env = section.get("env", {})
        if not isinstance(env, dict) or any(not isinstance(v, str) for v in env.values()):
            raise PolicyError("process.env must map names to strings")
        env = {key: str(self.path(value)) if value.startswith(("./", "../")) else value
               for key, value in env.items()}
        timeout = section.get("timeout_seconds", 10)
        if type(timeout) is not int or not 1 <= timeout <= 120:
            raise PolicyError("process.timeout_seconds must be an integer from 1 to 120")
        return {"command": [resolved, *command[1:]], "display": command, "fixtures": fixtures,
                "env": env, "timeout": timeout}

    def _files(self, section):
        _keys(section, "files", {"root"}, {"root"})
        root = self.path(section["root"])
        if not root.is_dir():
            raise PolicyError(f"files.root is not a directory: {root}")
        return {"root": root}

    def _sqlite(self, section):
        _keys(section, "sqlite", {"database"}, {"database"})
        database = self.path(section["database"])
        if not database.is_file():
            raise PolicyError(f"sqlite.database is not a file: {database}")
        return {"database": database}

    def _http(self, section):
        _keys(section, "http", {"origin", "methods"}, {"origin"})
        parts = urlsplit(section["origin"])
        if (parts.scheme != "http" or parts.hostname not in LOOPBACK or not parts.port
                or parts.username or parts.password or parts.path not in {"", "/"}
                or parts.query or parts.fragment):
            raise PolicyError("http.origin must be a loopback origin such as http://127.0.0.1:8000")
        methods = section.get("methods", ["GET"])
        if not isinstance(methods, list) or not methods or set(methods) - set(HTTP_METHODS):
            raise PolicyError(f"http.methods must be a subset of {', '.join(HTTP_METHODS)}")
        return {"host": parts.hostname, "port": parts.port, "origin": section["origin"].rstrip("/"),
                "methods": list(dict.fromkeys(methods))}

    def _budget(self, section):
        _keys(section, "budget", set(BUDGET_LIMITS))
        budget = {}
        for key, (default, low, high) in BUDGET_LIMITS.items():
            value = section.get(key, default)
            if type(value) is not int or not low <= value <= high:
                raise PolicyError(f"budget.{key} must be an integer from {low} to {high}")
            budget[key] = value
        return budget

    def summary(self) -> dict:
        result = {"tools": self.tools, "budget": self.budget}
        if self.process:
            result["process"] = {"command": self.process["display"],
                                 "fixtures": self.process["fixtures"].name if self.process["fixtures"] else None,
                                 "timeout_seconds": self.process["timeout"]}
        if self.files:
            result["files"] = {"root": self.files["root"].name}
        if self.sqlite:
            result["sqlite"] = {"database": self.sqlite["database"].name}
        if self.http:
            result["http"] = {"origin": self.http["origin"], "methods": self.http["methods"]}
        return result


def _text(data: bytes, limit=OUTPUT_LIMIT) -> tuple[str, bool]:
    text = data.decode("utf-8", errors="replace").replace("\r\n", "\n")
    return text[:limit], len(text) > limit


def _inside(root: Path, relative) -> Path:
    if not isinstance(relative, str) or len(relative) > 300 or "\x00" in relative:
        raise ToolError("Expected a relative path string")
    target = (root / relative).resolve()
    if not target.is_relative_to(root):
        raise ToolError("Path is outside the permitted root")
    return target


class Toolbox:
    """Execute tool calls permitted by the policy and record each one as evidence."""

    def __init__(self, policy: Policy, recorder: Recorder):
        self.policy = policy
        self.recorder = recorder

    def call(self, phase: str, tool: str, args: dict, **context) -> tuple[str, dict]:
        started = time.time()
        try:
            if tool not in self.policy.tools:
                raise ToolError(f"Tool {tool} is not permitted by the access policy")
            if not isinstance(args, dict):
                raise ToolError("Tool arguments must be an object")
            try:
                result = getattr(self, tool)(**args)
            except TypeError as error:
                raise ToolError(f"Invalid arguments for {tool}: {error}") from error
        except ToolError as error:
            self.recorder.record(phase=phase, tool=tool, args=args, error=str(error),
                                 started=started, seconds=round(time.time() - started, 3), **context)
            raise
        call_id = self.recorder.record(phase=phase, tool=tool, args=args, result=result,
                                       started=started, seconds=round(time.time() - started, 3), **context)
        return call_id, result

    def run_process(self, args, stdin_fixture=None):
        process = self.policy.process
        if (not isinstance(args, list) or len(args) > 16
                or any(not isinstance(arg, str) or len(arg) > 500 or "\x00" in arg for arg in args)):
            raise ToolError("args must be at most 16 strings")
        with tempfile.TemporaryDirectory(prefix="specai-") as work:
            workdir = Path(work).resolve()
            if process["fixtures"]:
                total = sum(item.stat().st_size for item in process["fixtures"].rglob("*") if item.is_file())
                if total > FIXTURE_LIMIT:
                    raise ToolError("Fixture directory exceeds the size limit")
                shutil.copytree(process["fixtures"], workdir, dirs_exist_ok=True, symlinks=False)
            data = None
            if stdin_fixture is not None:
                source = _inside(workdir, stdin_fixture)
                if not source.is_file():
                    raise ToolError(f"stdin_fixture not found: {stdin_fixture}")
                data = source.read_bytes()
            env = {key: os.environ[key] for key in ("SystemRoot", "WINDIR", "SYSTEMDRIVE", "PATH", "PATHEXT")
                   if key in os.environ}
            env.update(HOME=work, USERPROFILE=work, TEMP=work, TMP=work,
                       PYTHONIOENCODING="utf-8", PYTHONUTF8="1", **process["env"])
            try:
                completed = subprocess.run(
                    [*process["command"], *args], cwd=workdir, env=env, input=data,
                    stdin=None if data is not None else subprocess.DEVNULL,
                    capture_output=True, timeout=process["timeout"], shell=False,
                )
            except subprocess.TimeoutExpired as error:
                raise ToolError(f"Process timed out after {process['timeout']} s") from error
            except OSError as error:
                raise ToolError(f"Process could not start: {error}") from error
        stdout, out_cut = _text(completed.stdout)
        stderr, err_cut = _text(completed.stderr)
        result = {"exit_code": completed.returncode, "stdout": stdout, "stderr": stderr}
        if out_cut or err_cut:
            result["truncated"] = True
        return result

    def read_file(self, path):
        root = self.policy.files["root"]
        target = _inside(root, path)
        if not target.is_file():
            raise ToolError(f"Not a file: {path}")
        with target.open("rb") as stream:
            data = stream.read(BODY_LIMIT + 1)
        content, cut = _text(data[:BODY_LIMIT])
        result = {"content": content, "size": target.stat().st_size,
                  "sha256": hashlib.sha256(target.read_bytes()).hexdigest()}
        if cut or len(data) > BODY_LIMIT:
            result["truncated"] = True
        return result

    def list_files(self, path="."):
        root = self.policy.files["root"]
        target = _inside(root, path)
        if not target.is_dir():
            raise ToolError(f"Not a directory: {path}")
        entries = sorted(item.name + ("/" if item.is_dir() else "") for item in target.iterdir())
        return {"entries": entries[:200]}

    def sqlite_query(self, sql):
        if not isinstance(sql, str) or not sql.strip() or len(sql) > 4000:
            raise ToolError("Expected one SQL statement of at most 4000 characters")
        allowed = {sqlite3.SQLITE_READ, sqlite3.SQLITE_SELECT, sqlite3.SQLITE_FUNCTION, sqlite3.SQLITE_RECURSIVE}

        def authorize(action, first, second, database, source):
            if action == sqlite3.SQLITE_READ and database not in {"main", None}:
                return sqlite3.SQLITE_DENY
            if action == sqlite3.SQLITE_FUNCTION and (second or "").lower() in {
                "load_extension", "readfile", "writefile", "edit",
            }:
                return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK if action in allowed else sqlite3.SQLITE_DENY

        uri = self.policy.sqlite["database"].as_uri() + "?mode=ro"
        try:
            with closing(sqlite3.connect(uri, uri=True, timeout=2)) as db:
                db.execute("PRAGMA query_only=ON")
                db.execute("PRAGMA trusted_schema=OFF")
                db.set_authorizer(authorize)
                deadline = time.monotonic() + 3
                db.set_progress_handler(lambda: int(time.monotonic() >= deadline), 1000)
                cursor = db.execute(sql)
                if not cursor.description:
                    raise ToolError("The statement returned no result set")
                rows = cursor.fetchmany(201)
        except sqlite3.Error as error:
            raise ToolError(f"SQLite error: {error}") from error
        if len(rows) > 200:
            raise ToolError("Query returned more than 200 rows")
        values = [[value.hex() if isinstance(value, bytes) else value for value in row] for row in rows]
        return {"columns": [column[0] for column in cursor.description], "rows": values}

    def http_request(self, method, path, body=None):
        http = self.policy.http
        if method not in http["methods"]:
            raise ToolError(f"HTTP method {method} is not permitted")
        if not isinstance(path, str) or len(path) > 512 or not HTTP_PATH.fullmatch(path) or path.startswith("//"):
            raise ToolError("path must be an absolute local path with an optional query string")
        if body is not None and (not isinstance(body, str) or len(body) > 10_000):
            raise ToolError("body must be a string of at most 10000 characters")
        headers = {"Accept": "application/json, text/plain, */*"}
        if body is not None:
            headers["Content-Type"] = "application/json"
        try:
            with closing(http.client.HTTPConnection(http["host"], http["port"], timeout=5)) as connection:
                connection.request(method, path, body=body.encode() if body is not None else None, headers=headers)
                response = connection.getresponse()
                raw = response.read(BODY_LIMIT + 1)
                status, content_type = response.status, response.headers.get_content_type()
        except (OSError, http.client.HTTPException) as error:
            raise ToolError(f"HTTP request failed: {error}") from error
        text, cut = _text(raw[:BODY_LIMIT], BODY_LIMIT)
        result = {"status": status, "content_type": content_type, "body": text}
        if cut or len(raw) > BODY_LIMIT:
            result["truncated"] = True
        return result
