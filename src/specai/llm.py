"""Local model sessions through llama.cpp. One role loads at a time and unloads when done."""

from __future__ import annotations

import json
import os
import secrets
import socket
import subprocess
import time
from contextlib import contextmanager
from pathlib import Path
from urllib.error import URLError
from urllib.request import ProxyHandler, Request, build_opener

LOCAL = build_opener(ProxyHandler({}))
ROLES = ("designer", "coder", "healer")
REASONING = {"designer": "off", "coder": "off", "healer": "low"}
DEFAULT_CALL_TIMEOUT = 240


def repetitive(text: str) -> bool:
    """True when the tail of an answer is the same few characters over and over."""
    tail = text[-240:]
    if len(tail) < 80:
        return False
    piece = tail[:8]
    return bool(piece.strip()) and tail.count(piece) >= 10


class ModelError(RuntimeError):
    """A model call failed or returned unusable output."""


class CallLog:
    def __init__(self, run_dir: Path):
        self.directory = run_dir / "model-calls"
        self.directory.mkdir(parents=True, exist_ok=True)
        self.calls: list[dict] = []

    def begin(self, role, phase, meta, request) -> dict:
        """Write the prompt before the call so a timeout still leaves the request on disk."""
        index = len(self.calls) + 1
        name = f"{index:03d}-{role}-{phase}.json"
        entry = {
            "index": index,
            "role": role,
            "phase": phase,
            "file": f"model-calls/{name}",
            "meta": meta or {},
            "request": request,
            "response": None,
            "error": None,
        }
        self.calls.append(entry)
        self._write(entry)
        return entry

    def finish(self, entry, *, response=None, error=None, metrics=None) -> dict:
        entry["response"] = response
        entry["error"] = None if error is None else str(error)
        if metrics:
            entry.update(metrics)
        self._write(entry)
        return entry

    def _write(self, entry) -> None:
        payload = {
            "role": entry["role"],
            "phase": entry["phase"],
            "meta": entry.get("meta") or {},
            "request": entry.get("request"),
            "response": entry.get("response"),
            "error": entry.get("error"),
        }
        for key in ("model_file", "seconds", "usage", "finish_reason", "max_tokens"):
            if key in entry:
                payload[key] = entry[key]
        name = Path(entry["file"]).name
        (self.directory / name).write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


class LlamaClient:
    def __init__(self, url, key, role, model_file, log: CallLog, call_timeout=DEFAULT_CALL_TIMEOUT):
        self.url, self.key, self.role, self.model_file, self.log = url, key, role, model_file, log
        self.call_timeout = call_timeout
        self.progress = None

    def complete(self, phase, system, prompt, schema, max_tokens, meta=None) -> dict:
        body = {
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": prompt}],
            "temperature": 0,
            "max_tokens": max_tokens,
            "stream": False,
            "response_format": {"type": "json_schema", "json_schema": {"name": phase, "schema": schema}},
        }
        request = Request(
            self.url + "/v1/chat/completions",
            data=json.dumps(body).encode(),
            headers={"Content-Type": "application/json", "Authorization": "Bearer " + self.key},
        )
        if self.progress:
            self.progress(f"{self.role} is writing the {phase} answer")
        started = time.monotonic()
        entry = self.log.begin(self.role, phase, meta or {}, body)
        result = None
        last_error = None
        for attempt in range(2):
            try:
                with LOCAL.open(request, timeout=self.call_timeout) as response:
                    result = json.load(response)
                break
            except (OSError, URLError, ValueError) as error:
                last_error = error
                elapsed = round(time.monotonic() - started, 2)
                self.log.finish(
                    entry,
                    error=error,
                    metrics={
                        "model_file": self.model_file,
                        "seconds": elapsed,
                        "finish_reason": "error",
                        "max_tokens": max_tokens,
                    },
                )
                if attempt == 0:
                    entry = self.log.begin(self.role, phase, meta or {}, body)
                    started = time.monotonic()
        if result is None:
            raise ModelError(f"{self.role} call failed during {phase}: {last_error}") from last_error
        choice = result["choices"][0]
        content = choice["message"]["content"]
        finish = choice.get("finish_reason")
        usage = result.get("usage") or {}
        metrics = {
            "model_file": self.model_file,
            "seconds": round(time.monotonic() - started, 2),
            "usage": usage,
            "finish_reason": finish,
            "max_tokens": max_tokens,
        }
        self.log.finish(entry, response=content, metrics=metrics)
        completion = usage.get("completion_tokens")
        if self.progress and completion is not None:
            self.progress(
                f"{self.role} {phase} used {completion} completion tokens (finish={finish}, max_tokens={max_tokens})"
            )
        if finish != "stop":
            detail = f"{self.role} output ended with {finish} during {phase}"
            if finish == "length" and repetitive(content):
                detail += ". The answer repeated the same tokens and never finished. Return one short complete answer."
            elif finish == "length":
                detail += (
                    f". The answer was cut off before it finished after {completion} completion tokens "
                    f"(max_tokens={max_tokens}). Return one shorter complete answer."
                )
            raise ModelError(detail)
        try:
            return json.loads(content)
        except json.JSONDecodeError as error:
            raise ModelError(f"{self.role} returned invalid JSON during {phase}. Return one JSON object.") from error


class LlamaModels:
    """Start one llama.cpp server per session so only one model occupies memory at a time."""

    def __init__(
        self,
        llama: Path,
        designer: Path,
        coder: Path,
        healer: Path,
        run_dir: Path,
        *,
        context=16384,
        threads=None,
        call_timeout=DEFAULT_CALL_TIMEOUT,
    ):
        self.llama = Path(llama).resolve(strict=True)
        self.weights = {
            "designer": Path(designer).resolve(strict=True),
            "coder": Path(coder).resolve(strict=True),
            "healer": Path(healer).resolve(strict=True),
        }
        # Same weights may be reused across roles (loaded one at a time). At least two
        # distinct files keep the run from collapsing into a single-model loop by mistake.
        if len(set(self.weights.values())) < 2:
            raise ModelError("Configure at least two different model files across designer, coder, and healer")
        self.run_dir = run_dir
        self.context = context
        self.threads = threads or max(2, min(8, (os.cpu_count() or 4) // 2))
        self.call_timeout = call_timeout
        self.log = CallLog(run_dir)
        self.progress = None
        self.metrics = None

    def describe(self) -> dict:
        try:
            version = subprocess.run(
                [str(self.llama), "--version"], capture_output=True, text=True, timeout=20, errors="replace"
            )
            text = (version.stdout + version.stderr).strip().splitlines()
        except (OSError, subprocess.TimeoutExpired):
            text = []
        return {
            "runtime": self.llama.name,
            "runtime_version": next((line for line in text if "version" in line), ""),
            **{role: {"file": path.name, "bytes": path.stat().st_size} for role, path in self.weights.items()},
            "context": self.context,
            "threads": self.threads,
        }

    @contextmanager
    def session(self, role: str):
        if role not in self.weights:
            raise ModelError(f"Unknown model role {role!r}")
        weights = self.weights[role]
        with socket.socket() as candidate:
            candidate.bind(("127.0.0.1", 0))
            port = candidate.getsockname()[1]
        key = secrets.token_hex(24)
        url = f"http://127.0.0.1:{port}"
        if self.progress:
            self.progress(f"loading the {role} model")
        log_path = self.run_dir / f"server-{role}-{len(self.log.calls):03d}.log"
        command = [
            str(self.llama),
            "-m",
            str(weights),
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
            "--api-key",
            key,
            "-ngl",
            "0",
            "-t",
            str(self.threads),
            "-c",
            str(self.context),
            "-np",
            "1",
            "--reasoning",
            "off",
        ]
        if REASONING.get(role, "off") != "off":
            command[-1:] = ["on", "--reasoning-effort", REASONING[role]]
        else:
            # gpt-oss still opens an analysis channel when --reasoning off. A budget of 0
            # closes that channel immediately so the JSON schema applies to the real answer.
            command.extend(["--reasoning-budget", "0"])
        with log_path.open("wb") as stream:
            process = subprocess.Popen(
                command,
                stdout=stream,
                stderr=subprocess.STDOUT,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            if self.metrics is not None:
                self.metrics.watch(process.pid)
            try:
                deadline = time.monotonic() + 300
                while True:
                    if process.poll() is not None:
                        raise ModelError(f"The {role} model exited while loading. See {log_path}")
                    try:
                        probe = Request(url + "/health", headers={"Authorization": "Bearer " + key})
                        with LOCAL.open(probe, timeout=2) as response:
                            if json.load(response).get("status") == "ok":
                                break
                    except (OSError, URLError, ValueError):
                        pass
                    if time.monotonic() > deadline:
                        raise ModelError(f"The {role} model did not become ready. See {log_path}")
                    time.sleep(1)
                if self.progress:
                    self.progress(f"{role} model is ready")
                client = LlamaClient(url, key, role, weights.name, self.log, call_timeout=self.call_timeout)
                client.progress = self.progress
                yield client
            finally:
                if process.poll() is None:
                    process.terminate()
                    try:
                        process.wait(timeout=15)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.wait()
                if self.progress:
                    self.progress(f"unloaded the {role} model")
