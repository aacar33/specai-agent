"""Loopback HTTP API and dashboard for the local results database."""

import json
import re
import shutil
import socket
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

from .failure_details import failure_details
from .reports import render
from .results import connect, initialize, read_case_log, unpack

STATIC = Path(__file__).with_name("web")
PUBLIC = {
    "/": ("index.html", "text/html"),
    "/dashboard.css": ("dashboard.css", "text/css"),
    "/dashboard.js": ("dashboard.js", "text/javascript"),
}
RUN_PATH = re.compile(r"/api/runs/([0-9a-f]{32})(?:/(events|artifact|case-log)|/files/(.+))?")
ROLE_LABELS = (
    ("designer", "Designer"),
    ("coder", "Coder"),
    ("healer", "Healer"),
    ("planner", "Planner"),
    ("reviewer", "Reviewer"),
)


def _gib(value) -> str:
    if not isinstance(value, (int, float)) or value < 0:
        return ""
    return f"{value / (1024**3):.1f} GB"


def run_environment(results: dict | None) -> dict | None:
    """Models, runtime, and host figures recorded for a run."""
    if not isinstance(results, dict):
        return None
    models = results.get("models") or {}
    if not isinstance(models, dict) or not any(isinstance(models.get(role), dict) for role, _ in ROLE_LABELS):
        return None
    calls = (results.get("model_calls") or {}).get("by_role") or {}
    roles = []
    seen = set()
    for role, label in ROLE_LABELS:
        entry = models.get(role)
        if not isinstance(entry, dict) or not entry.get("file"):
            continue
        seen.add(role)
        item = {"role": role, "label": label, "file": entry["file"]}
        size = _gib(entry.get("bytes"))
        if size:
            item["size"] = size
        if role in calls:
            item["calls"] = calls[role]
        roles.append(item)
    workspace = (results.get("policy") or {}).get("workspace") or {}
    host = (results.get("system") or {}).get("host") or {}
    environment = {
        "runtime": models.get("runtime") or "",
        "runtime_version": models.get("runtime_version") or "",
        "context": models.get("context"),
        "threads": models.get("threads"),
        "roles": roles,
    }
    if isinstance(workspace, dict) and workspace:
        environment["workspace"] = {
            "network": bool(workspace.get("network")),
            "timeout_seconds": workspace.get("timeout_seconds"),
            "install_timeout_seconds": workspace.get("install_timeout_seconds"),
        }
    memory = _gib(host.get("memory_total_bytes") if isinstance(host, dict) else None)
    if memory:
        environment["memory_total"] = memory
    return environment


def environment_for_run(run) -> dict | None:
    output = run["output"] if isinstance(run, dict) else run["output"]
    path = Path(output) / "results.json"
    if not path.is_file():
        summary = run["summary"] if isinstance(run, dict) else None
        if isinstance(summary, str):
            try:
                summary = json.loads(summary)
            except json.JSONDecodeError:
                summary = None
        return (summary or {}).get("environment") if isinstance(summary, dict) else None
    try:
        results = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return run_environment(results)


def list_runs(db, query):
    filters = []
    values = []
    for name in ("target", "status"):
        value = query.get(name, [""])[0]
        if value:
            filters.append(f"{name}=?")
            values.append(value)
    where = "WHERE " + " AND ".join(filters) if filters else ""
    offset = max(0, int(query.get("offset", ["0"])[0]))
    limit = min(100, max(1, int(query.get("limit", ["30"])[0])))
    total = db.execute(f"SELECT COUNT(*) FROM runs {where}", values).fetchone()[0]
    rows = db.execute(
        f"SELECT * FROM runs {where} ORDER BY started_at DESC, id DESC LIMIT ? OFFSET ?",
        [*values, limit, offset],
    )
    targets = db.execute("SELECT DISTINCT target FROM runs ORDER BY target")
    return {
        "runs": [unpack(row) for row in rows],
        "total": total,
        "limit": limit,
        "targets": [row["target"] for row in targets],
    }


def run_details(db, run):
    run_id = run["id"]
    cases = [
        unpack(row) for row in db.execute("SELECT * FROM cases WHERE run_id=? ORDER BY started_at, rowid", (run_id,))
    ]
    artifacts = db.execute("SELECT path, size FROM artifacts WHERE run_id=? ORDER BY path", (run_id,))
    decisions = db.execute("SELECT * FROM events WHERE run_id=? AND kind='decision' ORDER BY id", (run_id,))
    activity = reversed(
        db.execute(
            """SELECT * FROM events WHERE run_id=? AND kind NOT IN ('step_start', 'step_end')
           ORDER BY id DESC LIMIT 40""",
            (run_id,),
        ).fetchall()
    )
    run = unpack(run)
    return {
        "run": run,
        "cases": cases,
        "failure": failure_details(db, run, cases),
        "artifacts": [dict(row) for row in artifacts],
        "activity": [unpack(row) for row in activity],
        "decisions": [unpack(row) for row in decisions],
        "environment": environment_for_run(run),
    }


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def begin_response(self, content_type, length):
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(length))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        script = "'none'" if getattr(self, "report_response", False) else "'self'"
        self.send_header(
            "Content-Security-Policy",
            f"default-src 'none'; script-src {script}; connect-src 'self'; "
            "style-src 'self' 'unsafe-inline'; img-src 'self'; base-uri 'none'; "
            "frame-ancestors 'none'; form-action 'none'",
        )
        self.end_headers()

    def respond(self, data, content_type):
        self.begin_response(content_type + "; charset=utf-8", len(data))
        self.wfile.write(data)

    def json(self, value):
        self.respond(json.dumps(value).encode(), "application/json")

    def file(self, run, relative, *, live_log=False):
        root = Path(run["output"]).resolve()
        candidate = (root / relative).resolve()
        if not candidate.is_relative_to(root) or not candidate.is_file():
            self.send_error(404)
            return
        mime = {
            ".json": "application/json",
            ".png": "image/png",
            ".html": "text/html",
            ".log": "text/plain",
            ".jsonl": "text/plain",
            ".txt": "text/plain",
        }
        if relative == "run-report.html" or relative == "tab5-run/report.html":
            content_type = "text/html; charset=utf-8"
            self.report_response = True
        else:
            content_type = mime.get(candidate.suffix.lower(), "application/octet-stream")
            if content_type in {"text/plain", "application/json"}:
                content_type += "; charset=utf-8"
        with candidate.open("rb") as stream:
            if live_log:
                snapshot = stream.read()
                self.begin_response(content_type, len(snapshot))
                self.wfile.write(snapshot)
            else:
                self.begin_response(content_type, candidate.stat().st_size)
                shutil.copyfileobj(stream, self.wfile)

    def do_GET(self):
        port = self.server.server_port
        if self.headers_host() not in {f"localhost:{port}", f"127.0.0.1:{port}"}:
            self.send_error(403)
            return
        try:
            uri = urlsplit(self.path)
            query = parse_qs(uri.query)
            if uri.path in PUBLIC:
                filename, content_type = PUBLIC[uri.path]
                self.respond((STATIC / filename).read_bytes(), content_type)
                return
            with closing(connect(self.server.db_path)) as db, db:
                db.execute("BEGIN")
                if uri.path == "/api/runs":
                    self.json(list_runs(db, query))
                    return
                match = RUN_PATH.fullmatch(uri.path)
                if not match:
                    self.send_error(404)
                    return
                run_id, resource, file_path = match.groups()
                run = db.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
                if not run:
                    self.send_error(404)
                    return
                if resource is None and file_path is None:
                    self.json(run_details(db, run))
                elif resource in {"events", "case-log"}:
                    self.events(db, run, resource, query)
                else:
                    path = unquote(file_path) if file_path else query.get("path", [""])[0]
                    artifact = db.execute(
                        "SELECT 1 FROM artifacts WHERE run_id=? AND path=?",
                        (run_id, path),
                    ).fetchone()
                    if artifact and path == "run-report.html":
                        self.report_response = True
                        prefix = f"/api/runs/{run_id}/files/"
                        self.respond(render(db, run, prefix).encode(), "text/html")
                    elif artifact or path == "run.jsonl":
                        self.file(run, path, live_log=path == "run.jsonl" and run["status"] == "RUNNING")
                    else:
                        self.send_error(404)
        except (BrokenPipeError, ConnectionResetError):
            return
        except ValueError:
            self.send_error(400)

    def headers_host(self):
        return self.headers.get("Host", "")

    def events(self, db, run, resource, query):
        params = [run["id"]]
        clause = "run_id=?"
        if "case" in query:
            phase, case_id = query.get("phase", [""])[0], query["case"][0]
            case = db.execute(
                "SELECT 1 FROM cases WHERE run_id=? AND phase=? AND case_id=?",
                (run["id"], phase, case_id),
            ).fetchone()
            if not case:
                self.send_error(404)
                return
            if resource == "case-log":
                data = read_case_log(run["output"], phase, case_id)
                if data is None:
                    self.send_error(404)
                    return
                self.respond(data, "text/plain")
                return
            clause += " AND phase=? AND case_id=?"
            params.extend((phase, case_id))
        elif resource == "case-log":
            self.send_error(400)
            return
        after = max(0, int(query.get("after", ["0"])[0]))
        rows = db.execute(f"SELECT * FROM events WHERE {clause} AND id>? ORDER BY id LIMIT 500", [*params, after])
        self.json({"events": [unpack(row) for row in rows]})


class DashboardServer(ThreadingHTTPServer):
    allow_reuse_address = not hasattr(socket, "SO_EXCLUSIVEADDRUSE")

    def server_bind(self):
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


def serve(db_path, port):
    try:
        listener = DashboardServer(("127.0.0.1", port), Handler)
    except OSError as error:
        raise OSError(f"Could not listen on 127.0.0.1:{port}: {error}") from error
    with listener as server:
        initialize(db_path)
        server.db_path = db_path
        print(f"SpecAI dashboard: http://127.0.0.1:{server.server_port}/", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
