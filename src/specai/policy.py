"""The access policy and the sandboxed workspace tools.

Every run gets a workspace. Models may write helpers and run shell commands there.
The access block configures the sandbox (network, timeout, seed files) and the budget.
"""

from __future__ import annotations

import ast
import hashlib
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

from . import skills as skillkit
from .evidence import Recorder

OUTPUT_LIMIT = 20_000
BODY_LIMIT = 100_000
FIXTURE_LIMIT = 20_000_000
SHELL_LIMIT = 8_000
TOOL_FIELDS = {
    "run_shell": ("exit_code", "stdout", "stderr", "evidence"),
    "write_file": ("path", "bytes"),
    "read_file": ("content", "size", "sha256"),
    "list_files": ("entries",),
}
WORKSPACE_TOOLS = tuple(TOOL_FIELDS)
POLICY_KEYS = {"vars", "workspace", "budget"}
BUDGET_LIMITS = {"probe_calls": (20, 1, 60), "test_steps": (8, 1, 16), "scenarios_per_requirement": (3, 1, 5)}
INSTALLISH = re.compile(
    r"(pip3?|python(?:\.\w+)?\s+-m\s+pip|uv|poetry|npm|npx)\b[\s\S]*\binstall\b"
    r"|(?:python(?:\.\w+)?\s+-m\s+)?playwright\s+install",
    re.IGNORECASE,
)
VARIABLE = re.compile(r"\$\{([A-Z_][A-Z0-9_]*)\}")
UNREACHABLE_PREFIXES = (
    "Shell could not start",
    "HTTP request failed",
    "Process could not start",
    "Process timed out",
)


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


def _load_object(text: str):
    """A JSON object, or the same shape printed with Python literals (True, False, None)."""
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        data = None
    if not isinstance(data, dict):
        try:
            data = ast.literal_eval(text)
        except (SyntaxError, ValueError):
            return None
    if not isinstance(data, dict):
        return None
    evidence = data.get("evidence")
    if isinstance(evidence, dict):
        return evidence
    return data


def parse_evidence(stdout: str):
    """An object the helper printed: {"evidence": {...}}, or that object itself.

    JSON is preferred. A Python literal is accepted when the helper printed True, False,
    or None instead of true, false, or null.
    """
    text = (stdout or "").strip()
    if not text:
        return None
    candidates = [text]
    start, end = text.find("{"), text.rfind("}")
    if start >= 0 and end > start:
        candidates.append(text[start : end + 1])
    for candidate in candidates:
        found = _load_object(candidate)
        if found is not None:
            return found
    return None


def is_install_command(command: str) -> bool:
    """True when the shell command is acquiring packages or browser binaries."""
    return bool(INSTALLISH.search(command or ""))


def product_shell_call(command: str, result: dict | None) -> bool:
    """A shell call that exercised the product rather than installing tooling."""
    if result is None or "exit_code" not in result:
        return False
    if is_install_command(command):
        return False
    if result.get("evidence") is not None:
        return True
    return True


def process_start_only(command: str) -> bool:
    """True when the command only launches a long-lived process, with no product request."""
    if not isinstance(command, str) or not command.strip():
        return False
    lower = command.lower()
    starters = ("server.py", "uvicorn ", "gunicorn ", "http.server", "nohup ")
    if not any(token in lower for token in starters):
        return False
    requestors = (
        "curl ",
        "curl.exe",
        "urllib",
        "requests.",
        "http.client",
        "invoke-webrequest",
        "invoke-restmethod",
        "wget ",
        "fetch(",
    )
    return not any(token in lower for token in requestors)


def helper_crashed(result: dict | None) -> bool:
    """True when a helper died with a Python traceback instead of returning product output."""
    if not isinstance(result, dict):
        return False
    return "Traceback (most recent call last):" in str(result.get("stderr") or "")


def _kill_process_tree(pid: int) -> None:
    """Stop a shell process and any children it started."""
    if pid <= 0:
        return
    if os.name == "nt":
        subprocess.run(
            ["taskkill", "/F", "/T", "/PID", str(pid)],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
        return
    try:
        os.killpg(pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError, OSError):
        try:
            os.kill(pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError, OSError):
            pass


def _run_shell(command: str, *, cwd: Path, env: dict, timeout: float) -> subprocess.CompletedProcess:
    """Run a shell command with a hard timeout that also stops child processes.

    On Windows, ``subprocess.run(..., timeout=...)`` with ``shell=True`` only kills
    ``cmd.exe``. Long-lived children that keep stdout/stderr open (for example a
    foreground HTTP server) leave ``communicate()`` blocked forever. Kill the
    process tree first so the pipes close and the timeout can surface.
    """
    kwargs: dict = {
        "args": command,
        "cwd": cwd,
        "env": env,
        "shell": True,
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.PIPE,
        "stderr": subprocess.PIPE,
    }
    if os.name != "nt":
        kwargs["start_new_session"] = True
    proc = subprocess.Popen(**kwargs)
    try:
        stdout, stderr = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired as error:
        _kill_process_tree(proc.pid)
        try:
            stdout, stderr = proc.communicate(timeout=5)
        except subprocess.TimeoutExpired:
            # Detached children (for example `start /b`) can keep the pipes open
            # after the shell is gone. Closing the pipes unblocks communicate.
            for stream in (proc.stdout, proc.stderr):
                if stream is not None:
                    try:
                        stream.close()
                    except OSError:
                        pass
            try:
                proc.kill()
            except OSError:
                pass
            try:
                stdout, stderr = proc.communicate(timeout=2)
            except Exception:
                stdout, stderr = error.output or b"", error.stderr or b""
        raise subprocess.TimeoutExpired(error.cmd, timeout, output=stdout, stderr=stderr) from None
    return subprocess.CompletedProcess(proc.args, proc.returncode, stdout, stderr)


class Policy:
    def __init__(self, raw: dict, base: Path, overrides: dict[str, str] | None = None):
        if not isinstance(raw, dict):
            raise PolicyError("The access policy must be an object")
        unknown = set(raw) - POLICY_KEYS
        if unknown:
            raise PolicyError(f"Unknown policy sections: {', '.join(sorted(unknown))}")
        variables = dict(raw.get("vars", {}))
        variables.update(overrides or {})
        if any(
            not isinstance(key, str) or not re.fullmatch(r"[A-Z_][A-Z0-9_]*", key) or not isinstance(value, str)
            for key, value in variables.items()
        ):
            raise PolicyError("Policy variables need uppercase names and string values")
        raw = _substitute({key: value for key, value in raw.items() if key != "vars"}, variables)
        self.base = Path(base).resolve()
        self.variables = variables
        self.workspace = self._workspace(raw.get("workspace", {}))
        self.budget = self._budget(raw.get("budget", {}))
        self.tools = list(WORKSPACE_TOOLS)

    def path(self, value: str) -> Path:
        candidate = Path(value)
        return (candidate if candidate.is_absolute() else self.base / candidate).resolve()

    def _workspace(self, section):
        _keys(section, "workspace", {"network", "timeout_seconds", "install_timeout_seconds", "seed"})
        network = section.get("network", False)
        if type(network) is not bool:
            raise PolicyError("workspace.network must be a boolean")
        timeout = section.get("timeout_seconds", 60)
        if type(timeout) is not int or not 1 <= timeout <= 300:
            raise PolicyError("workspace.timeout_seconds must be an integer from 1 to 300")
        install_timeout = section.get("install_timeout_seconds", 600)
        if type(install_timeout) is not int or not 60 <= install_timeout <= 900:
            raise PolicyError("workspace.install_timeout_seconds must be an integer from 60 to 900")
        seed = section.get("seed", [])
        if not isinstance(seed, list) or any(not isinstance(item, str) or not item for item in seed):
            raise PolicyError("workspace.seed must be an array of relative paths")
        resolved = []
        for item in seed:
            source = self.path(item)
            if not source.exists():
                raise PolicyError(f"workspace.seed path not found: {item}")
            resolved.append(source)
        return {"network": network, "timeout": timeout, "install_timeout": install_timeout, "seed": resolved}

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
        return {
            "tools": self.tools,
            "budget": self.budget,
            "workspace": {
                "network": self.workspace["network"],
                "timeout_seconds": self.workspace["timeout"],
                "install_timeout_seconds": self.workspace["install_timeout"],
                "seed": [path.name for path in self.workspace["seed"]],
            },
        }


class Toolbox:
    """Execute workspace tool calls and record each one as evidence."""

    def __init__(self, policy: Policy, recorder: Recorder, workspace: Path, skills_root: Path | None = None):
        self.policy = policy
        self.recorder = recorder
        self.workspace = Path(workspace).resolve()
        self.workspace.mkdir(parents=True, exist_ok=True)
        self.skills_root = Path(skills_root).resolve() if skills_root else None
        self.skills_available: list[dict] = []
        self.browsers_path = self.workspace / ".pw-browsers"
        self._seed()
        self._ensure_venv()
        self._mount_skills()

    def _venv_scripts(self) -> Path:
        return self.venv / ("Scripts" if os.name == "nt" else "bin")

    def _venv_python(self) -> Path:
        return self._venv_scripts() / ("python.exe" if os.name == "nt" else "python")

    def _ensure_venv(self):
        self.venv = self.workspace / ".venv"
        python = self._venv_python()
        if not python.is_file():
            try:
                subprocess.run(
                    [sys.executable, "-m", "venv", str(self.venv)],
                    check=True,
                    capture_output=True,
                    timeout=120,
                )
            except (OSError, subprocess.TimeoutExpired, subprocess.CalledProcessError) as error:
                raise ToolError(f"Could not create workspace venv: {error}") from error
        if not self._venv_python().is_file():
            raise ToolError("Workspace venv is missing a python executable")

    def _mount_skills(self):
        if not self.skills_root:
            return
        mounted = skillkit.mount_playwright(self.skills_root, self._venv_python())
        if not mounted:
            return
        self.browsers_path = Path(mounted["browsers_path"])
        self.skills_available.append(mounted)

    def promote_skills(self):
        """Persist Playwright browsers acquired in this workspace into the skill cache."""
        if not self.skills_root:
            return None
        source = self.workspace / ".pw-browsers"
        if not source.is_dir() or not any(source.iterdir()):
            return None
        version = skillkit.playwright_version(self._venv_python())
        return skillkit.promote_playwright(self.skills_root, source, version)

    def _seed(self):
        total = 0
        for source in self.policy.workspace["seed"]:
            if source.is_file():
                total += source.stat().st_size
            else:
                total += sum(item.stat().st_size for item in source.rglob("*") if item.is_file())
            if total > FIXTURE_LIMIT:
                raise ToolError("Seeded files exceed the size limit")
            if source.is_file():
                shutil.copy2(source, self.workspace / source.name)
                continue
            if source.name == "fixtures":
                for item in source.iterdir():
                    destination = self.workspace / item.name
                    if item.is_dir():
                        shutil.copytree(item, destination, dirs_exist_ok=True, symlinks=False)
                    else:
                        shutil.copy2(item, destination)
            else:
                # product and product-faulty both land as workspace/product so PYTHONPATH stays stable
                name = "product" if source.name.startswith("product") else source.name
                destination = self.workspace / name
                if destination.exists():
                    shutil.rmtree(destination) if destination.is_dir() else destination.unlink()
                shutil.copytree(source, destination, symlinks=False)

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
            self.recorder.record(
                phase=phase,
                tool=tool,
                args=args,
                error=str(error),
                started=started,
                seconds=round(time.time() - started, 3),
                **context,
            )
            raise
        call_id = self.recorder.record(
            phase=phase,
            tool=tool,
            args=args,
            result=result,
            started=started,
            seconds=round(time.time() - started, 3),
            **context,
        )
        return call_id, result

    def run_shell(self, command, env=None):
        if not isinstance(command, str) or not command.strip() or len(command) > SHELL_LIMIT or "\x00" in command:
            raise ToolError(f"command must be a non-empty string of at most {SHELL_LIMIT} characters")
        extra = {}
        if env is not None:
            if not isinstance(env, dict) or any(
                not isinstance(key, str) or not isinstance(value, str) for key, value in env.items()
            ):
                raise ToolError("env must map names to strings")
            if len(env) > 40:
                raise ToolError("env may have at most 40 entries")
            extra = dict(env)
        base = {
            key: os.environ[key]
            for key in (
                "SystemRoot",
                "WINDIR",
                "SYSTEMDRIVE",
                "PATH",
                "PATHEXT",
                "COMSPEC",
                "HOME",
                "USERPROFILE",
                "TEMP",
                "TMP",
                "TERM",
            )
            if key in os.environ
        }
        scripts = str(self._venv_scripts())
        path = scripts + os.pathsep + base.get("PATH", "")
        base.update(
            PATH=path,
            VIRTUAL_ENV=str(self.venv),
            PYTHONIOENCODING="utf-8",
            PYTHONUTF8="1",
            PLAYWRIGHT_BROWSERS_PATH=str(self.browsers_path),
            **extra,
        )
        # Keep venv first even if the caller overwrote PATH
        if "PATH" in extra:
            base["PATH"] = scripts + os.pathsep + extra["PATH"]
        timeout = (
            self.policy.workspace["install_timeout"]
            if is_install_command(command)
            else self.policy.workspace["timeout"]
        )
        try:
            completed = _run_shell(command, cwd=self.workspace, env=base, timeout=timeout)
        except subprocess.TimeoutExpired as error:
            raise ToolError(f"Shell timed out after {timeout} s") from error
        except OSError as error:
            raise ToolError(f"Shell could not start: {error}") from error
        stdout, out_cut = _text(completed.stdout)
        stderr, err_cut = _text(completed.stderr)
        result = {"exit_code": completed.returncode, "stdout": stdout, "stderr": stderr, "evidence": None}
        evidence = parse_evidence(stdout)
        if evidence is not None:
            result["evidence"] = evidence
        if out_cut or err_cut:
            result["truncated"] = True
        if (
            is_install_command(command)
            and completed.returncode == 0
            and "playwright" in command.lower()
            and "install" in command.lower()
        ):
            self.promote_skills()
        return result

    def write_file(self, path, content):
        if not isinstance(content, str) or len(content) > BODY_LIMIT:
            raise ToolError(f"content must be a string of at most {BODY_LIMIT} characters")
        target = _inside(self.workspace, path)
        target.parent.mkdir(parents=True, exist_ok=True)
        data = content.encode("utf-8")
        target.write_bytes(data)
        return {"path": Path(path).as_posix(), "bytes": len(data)}

    def read_file(self, path):
        target = _inside(self.workspace, path)
        if not target.is_file():
            raise ToolError(f"Not a file: {path}")
        with target.open("rb") as stream:
            data = stream.read(BODY_LIMIT + 1)
        content, cut = _text(data[:BODY_LIMIT])
        result = {
            "content": content,
            "size": target.stat().st_size,
            "sha256": hashlib.sha256(target.read_bytes()).hexdigest(),
        }
        if cut or len(data) > BODY_LIMIT:
            result["truncated"] = True
        return result

    def list_files(self, path="."):
        target = _inside(self.workspace, path)
        if not target.is_dir():
            raise ToolError(f"Not a directory: {path}")
        entries = sorted(item.name + ("/" if item.is_dir() else "") for item in target.iterdir())
        return {"entries": entries[:200]}
