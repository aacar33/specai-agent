"""Local model sessions through llama.cpp, with the planner and reviewer kept separate."""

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
REASONING = {"planner": "off", "reviewer": "low"}
CALL_TIMEOUT = 240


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

    def save(self, role, phase, meta, request, response, metrics) -> dict:
        index = len(self.calls) + 1
        name = f"{index:03d}-{role}-{phase}.json"
        entry = {"index": index, "role": role, "phase": phase, "file": f"model-calls/{name}", **metrics}
        (self.directory / name).write_text(json.dumps(
            {"role": role, "phase": phase, "meta": meta, "request": request, "response": response, **metrics},
            indent=2, ensure_ascii=False), encoding="utf-8")
        self.calls.append(entry)
        return entry


class LlamaClient:
    def __init__(self, url, key, role, model_file, log: CallLog):
        self.url, self.key, self.role, self.model_file, self.log = url, key, role, model_file, log
        self.progress = None

    def complete(self, phase, system, prompt, schema, max_tokens, meta=None) -> dict:
        body = {"messages": [{"role": "system", "content": system}, {"role": "user", "content": prompt}],
                "temperature": 0, "max_tokens": max_tokens, "stream": False,
                "response_format": {"type": "json_schema", "json_schema": {"name": phase, "schema": schema}}}
        request = Request(self.url + "/v1/chat/completions", data=json.dumps(body).encode(),
                          headers={"Content-Type": "application/json", "Authorization": "Bearer " + self.key})
        if self.progress:
            self.progress(f"{self.role} is writing the {phase} answer")
        started = time.monotonic()
        result = None
        last_error = None
        for _ in range(2):
            try:
                with LOCAL.open(request, timeout=CALL_TIMEOUT) as response:
                    result = json.load(response)
                break
            except (OSError, URLError, ValueError) as error:
                last_error = error
        if result is None:
            raise ModelError(f"{self.role} call failed during {phase}: {last_error}") from last_error
        choice = result["choices"][0]
        content = choice["message"]["content"]
        finish = choice.get("finish_reason")
        metrics = {"model_file": self.model_file, "seconds": round(time.monotonic() - started, 2),
                   "usage": result.get("usage"), "finish_reason": finish}
        self.log.save(self.role, phase, meta, body, content, metrics)
        if finish != "stop":
            detail = f"{self.role} output ended with {finish} during {phase}"
            if finish == "length" and repetitive(content):
                detail += ". The answer repeated the same tokens and never finished. Return one short complete answer."
            elif finish == "length":
                detail += ". The answer was cut off before it finished. Return one shorter complete answer."
            raise ModelError(detail)
        try:
            return json.loads(content)
        except json.JSONDecodeError as error:
            raise ModelError(f"{self.role} returned invalid JSON during {phase}. Return one JSON object.") from error


class LlamaModels:
    """Start one llama.cpp server per session so only one model occupies memory at a time."""

    def __init__(self, llama: Path, planner: Path, reviewer: Path, run_dir: Path, *, context=16384, threads=None):
        self.llama = Path(llama).resolve(strict=True)
        self.weights = {"planner": Path(planner).resolve(strict=True), "reviewer": Path(reviewer).resolve(strict=True)}
        if self.weights["planner"] == self.weights["reviewer"]:
            raise ModelError("The reviewer must use different weights from the planner")
        self.run_dir = run_dir
        self.context = context
        self.threads = threads or max(2, min(8, (os.cpu_count() or 4) // 2))
        self.log = CallLog(run_dir)
        self.progress = None

    def describe(self) -> dict:
        try:
            version = subprocess.run([str(self.llama), "--version"], capture_output=True, text=True,
                                     timeout=20, errors="replace")
            text = (version.stdout + version.stderr).strip().splitlines()
        except (OSError, subprocess.TimeoutExpired):
            text = []
        return {"runtime": self.llama.name, "runtime_version": next((line for line in text if "version" in line), ""),
                **{role: {"file": path.name, "bytes": path.stat().st_size} for role, path in self.weights.items()},
                "context": self.context, "threads": self.threads}

    @contextmanager
    def session(self, role: str):
        weights = self.weights[role]
        with socket.socket() as candidate:
            candidate.bind(("127.0.0.1", 0))
            port = candidate.getsockname()[1]
        key = secrets.token_hex(24)
        url = f"http://127.0.0.1:{port}"
        if self.progress:
            self.progress(f"loading the {role} model")
        log_path = self.run_dir / f"server-{role}-{len(self.log.calls):03d}.log"
        command = [str(self.llama), "-m", str(weights), "--host", "127.0.0.1", "--port", str(port),
                   "--api-key", key, "-ngl", "0", "-t", str(self.threads), "-c", str(self.context),
                   "-np", "1", "--reasoning", "off"]
        if REASONING[role] != "off":
            command[-1:] = ["on", "--reasoning-effort", REASONING[role]]
        with log_path.open("wb") as stream:
            process = subprocess.Popen(command, stdout=stream, stderr=subprocess.STDOUT,
                                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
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
                client = LlamaClient(url, key, role, weights.name, self.log)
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
