"""Loopback-only web UI over fs-agent runs (stdlib http.server).

Same contract as the TUI: statuses come from evidence files, actions run the
``fs-agent`` subcommands in a background job, one job at a time, no push.

Security model (single local user):
- binds 127.0.0.1 / ::1 only; any other ``--host`` is refused;
- a random per-process token (printed once in the URL fragment, never logged) is
  required on every /api request in the ``X-FS-Agent-Token`` header;
- the Host header must name the loopback address and port (DNS-rebinding guard),
  and a present Origin must match it; POST bodies must be JSON (CSRF guard);
- runs are looked up by id among the discovered runs; no client-supplied paths;
- strict CSP with no inline script, and the page writes only via textContent.
"""

from __future__ import annotations

import hmac
import ipaddress
import json
import re
import secrets
import socket
import sys
import threading
from collections.abc import Callable
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from . import gates, runs
from .deliver import report
from .view import (
    Job,
    RunView,
    discover_runs,
    evidence_lines,
    fs_agent_argv,
    gate_rows,
    load_view,
    outcome,
)

STATIC = Path(__file__).resolve().parent / "webui"
ASSETS = {"/": ("index.html", "text/html; charset=utf-8"),
          "/app.js": ("app.js", "text/javascript; charset=utf-8"),
          "/app.css": ("app.css", "text/css; charset=utf-8")}
DEFAULT_PORT = 7011
MAX_BODY = 16 * 1024
MAX_SUBJECT = 200
MAX_COMMIT_BODY = 4000
JOB_LINES = 400
SECURITY_HEADERS = {
    "Content-Security-Policy": ("default-src 'none'; script-src 'self'; style-src 'self'; "
                                "connect-src 'self'; img-src 'self'; base-uri 'none'; "
                                "form-action 'none'; frame-ancestors 'none'"),
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-store",
    "Cross-Origin-Opener-Policy": "same-origin",
    "Cross-Origin-Resource-Policy": "same-origin",
}
RUN_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,120}$")


class ApiError(Exception):
    def __init__(self, status: HTTPStatus, message: str):
        super().__init__(message)
        self.status = status


def is_loopback(host: str) -> bool:
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return host == "localhost"


class Backend:
    """State shared by request threads: the run root and the single background job."""

    def __init__(self, root: Path, job_factory: Callable[..., Job] = Job):
        self.root = Path(root).expanduser()
        self.job_factory = job_factory
        self.job: Job | None = None
        self.job_run: str = ""
        self._lock = threading.Lock()

    # lookups ------------------------------------------------------------------------
    def find(self, run_id: str, with_fingerprint: bool = False) -> RunView:
        if not RUN_ID_RE.match(run_id or ""):
            raise ApiError(HTTPStatus.BAD_REQUEST, "invalid run id")
        for view in discover_runs(self.root):
            if view.run_id == run_id:
                return load_view(view.worktree, with_fingerprint) if with_fingerprint else view
        raise ApiError(HTTPStatus.NOT_FOUND, "no such run")

    # read API -----------------------------------------------------------------------
    def list_runs(self) -> dict:
        items = []
        for v in discover_runs(self.root):
            state, budget = v.run.get("state", {}), v.run.get("budget", {})
            items.append({
                "id": v.run_id, "outcome": v.outcome, "error": v.error,
                "task": (v.run.get("task") or "").splitlines()[0] if v.run.get("task") else "",
                "branch": v.run.get("branch", ""),
                "iteration": state.get("iteration", 0),
                "max_iterations": budget.get("max_iterations"),
            })
        return {"root": str(self.root), "runs": items, "job": self.job_state(lines=0)}

    def run_detail(self, run_id: str) -> dict:
        v = self.find(run_id, with_fingerprint=True)
        if v.error:
            return {"id": run_id, "error": v.error, "gates": []}
        run, state = v.run, v.run.get("state", {})
        return {
            "id": v.run_id,
            "outcome": outcome(run, v.summary),
            "task": run.get("task", ""),
            "branch": run.get("branch"),
            "base": run.get("base"),
            "worktree": run.get("worktree"),
            "checkout": run.get("checkout"),
            "committed": run.get("committed"),
            "iteration": state.get("iteration", 0),
            "stop_reason": state.get("stop_reason"),
            "loop_started_at": state.get("loop_started_at"),
            "budget": run.get("budget", {}),
            "plan": run.get("plan", {}),
            "complete": bool(v.summary.get("complete")),
            "checked_fingerprint": v.checked_fingerprint,
            "gates": [{k: r[k] for k in ("gate", "required", "status", "iteration", "reason")}
                      | {"has_evidence": bool(r["evidence"])} for r in gate_rows(v)],
        }

    def evidence(self, run_id: str, gate: str) -> dict:
        if gate not in gates.GATES:
            raise ApiError(HTTPStatus.BAD_REQUEST, "unknown gate")
        v = self.find(run_id)
        row = next((r for r in gate_rows(v) if r["gate"] == gate and r["evidence"]), None)
        if row is None:
            raise ApiError(HTTPStatus.NOT_FOUND, "no evidence recorded for this gate")
        return {"title": f"evidence: {gate}", "lines": evidence_lines(row["evidence"])}

    def report(self, run_id: str) -> dict:
        v = self.find(run_id)
        try:
            _, text = report(runs.load_run(v.worktree))
        except (runs.RunError, OSError, ValueError, KeyError) as exc:
            raise ApiError(HTTPStatus.CONFLICT, f"report failed: {exc}") from exc
        return {"title": f"report: {run_id}", "lines": text.splitlines()}

    def diff(self, run_id: str) -> dict:
        v = self.find(run_id)
        run = v.run
        wt, base = Path(run["worktree"]), run["base"]
        try:
            if run.get("committed"):
                text = runs.git(wt, "diff", base, run["branch"])
            else:
                text = runs.diff_text(wt, base)
                untracked = runs.untracked_files(wt)
                if untracked:
                    text += "\n\nuntracked (not shown above):\n" + "\n".join(untracked)
        except (runs.RunError, OSError) as exc:
            raise ApiError(HTTPStatus.CONFLICT, f"diff failed: {exc}") from exc
        return {"title": f"diff {base[:12]}: {run_id}", "lines": text.splitlines()}

    def job_state(self, lines: int = JOB_LINES) -> dict | None:
        job = self.job
        if job is None:
            return None
        return {"label": job.label, "run": self.job_run, "running": job.running,
                "returncode": job.returncode, "elapsed": job.elapsed(),
                "lines": list(job.lines)[-lines:] if lines else []}

    # actions ------------------------------------------------------------------------
    def action(self, body: dict) -> dict:
        kind = body.get("action")
        if kind == "cancel":
            with self._lock:
                if not (self.job and self.job.running):
                    raise ApiError(HTTPStatus.CONFLICT, "no job running")
                self.job.cancel()
            return {"ok": True, "message": f"cancelling {self.job.label}"}
        v = self.find(str(body.get("id", "")))
        if v.error:
            raise ApiError(HTTPStatus.CONFLICT, v.error)
        if kind == "gate":
            name = body.get("gate")
            if name != "auto" and name not in gates.GATES:
                raise ApiError(HTTPStatus.BAD_REQUEST, "unknown gate")
            return self._launch(v, f"gate {name}", "gate", name)
        if kind == "commit":
            subject = _text(body.get("subject"), MAX_SUBJECT, "subject")
            message = _text(body.get("body"), MAX_COMMIT_BODY, "body")
            if "\n" in subject:
                raise ApiError(HTTPStatus.BAD_REQUEST, "subject must be one line")
            if v.run.get("committed"):
                raise ApiError(HTTPStatus.CONFLICT, "already committed")
            return self._launch(v, "commit", "commit", "--subject", subject, "--body", message)
        if kind == "discard":
            if body.get("confirm") != v.run_id:
                raise ApiError(HTTPStatus.BAD_REQUEST, "type the run id to confirm discard")
            return self._launch(v, "discard", "discard")
        raise ApiError(HTTPStatus.BAD_REQUEST, "unknown action")

    def _launch(self, v: RunView, label: str, *args: str) -> dict:
        with self._lock:
            if self.job and self.job.running:
                raise ApiError(HTTPStatus.CONFLICT, f"busy: {self.job.label} is running")
            argv = fs_agent_argv(*args, "--worktree", str(v.worktree))
            self.job = self.job_factory(label, argv, v.worktree, None).start()
            self.job_run = v.run_id
        return {"ok": True, "message": f"started {label}"}


def _text(value, limit: int, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ApiError(HTTPStatus.BAD_REQUEST, f"{name} is required")
    if len(value) > limit or "\x00" in value:
        raise ApiError(HTTPStatus.BAD_REQUEST, f"{name} too long or invalid")
    return value.strip()


def make_handler(backend: Backend, token: str, port_ref: list[int]):
    class Handler(BaseHTTPRequestHandler):
        server_version = "fs-agent-web"
        sys_version = ""

        def log_message(self, fmt, *args):  # no request log: URLs never hold secrets,
            pass                            # but keep the console quiet anyway

        # helpers ----------------------------------------------------------------
        def _send(self, status: HTTPStatus, body: bytes, ctype: str) -> None:
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            for k, val in SECURITY_HEADERS.items():
                self.send_header(k, val)
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def _json(self, status: HTTPStatus, data: dict) -> None:
            self._send(status, json.dumps(data, ensure_ascii=False).encode(),
                       "application/json; charset=utf-8")

        def _host_ok(self) -> bool:
            host = self.headers.get("Host", "")
            port = port_ref[0]
            allowed = {f"127.0.0.1:{port}", f"localhost:{port}", f"[::1]:{port}"}
            if host not in allowed:
                return False
            origin = self.headers.get("Origin")
            return origin is None or origin in {f"http://{h}" for h in allowed}

        def _authorized(self) -> bool:
            got = self.headers.get("X-FS-Agent-Token", "")
            return hmac.compare_digest(got.encode(), token.encode())

        def _guard(self) -> bool:
            if not self._host_ok():
                self._json(HTTPStatus.FORBIDDEN, {"error": "host or origin not allowed"})
                return False
            return True

        # verbs ------------------------------------------------------------------
        def do_GET(self):  # noqa: N802
            if not self._guard():
                return
            url = urlsplit(self.path)
            if url.path in ASSETS:
                name, ctype = ASSETS[url.path]
                self._send(HTTPStatus.OK, (STATIC / name).read_bytes(), ctype)
                return
            if not url.path.startswith("/api/"):
                self._json(HTTPStatus.NOT_FOUND, {"error": "not found"})
                return
            if not self._authorized():
                self._json(HTTPStatus.UNAUTHORIZED, {"error": "missing or wrong token"})
                return
            q = {k: v[0] for k, v in parse_qs(url.query).items()}
            routes = {
                "/api/runs": lambda: backend.list_runs(),
                "/api/run": lambda: backend.run_detail(q.get("id", "")),
                "/api/evidence": lambda: backend.evidence(q.get("id", ""), q.get("gate", "")),
                "/api/report": lambda: backend.report(q.get("id", "")),
                "/api/diff": lambda: backend.diff(q.get("id", "")),
                "/api/job": lambda: {"job": backend.job_state()},
            }
            self._dispatch(routes.get(url.path))

        do_HEAD = do_GET

        def do_POST(self):  # noqa: N802
            if not self._guard():
                return
            if urlsplit(self.path).path != "/api/action":
                self._json(HTTPStatus.NOT_FOUND, {"error": "not found"})
                return
            if not self._authorized():
                self._json(HTTPStatus.UNAUTHORIZED, {"error": "missing or wrong token"})
                return
            ctype = self.headers.get("Content-Type", "").split(";")[0].strip()
            if ctype != "application/json":
                self._json(HTTPStatus.UNSUPPORTED_MEDIA_TYPE, {"error": "JSON body required"})
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                length = -1
            if length < 0 or length > MAX_BODY:
                self._json(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, {"error": "body too large"})
                return
            try:
                body = json.loads(self.rfile.read(length) or b"{}")
            except (ValueError, UnicodeDecodeError):
                self._json(HTTPStatus.BAD_REQUEST, {"error": "invalid JSON"})
                return
            if not isinstance(body, dict):
                self._json(HTTPStatus.BAD_REQUEST, {"error": "JSON object required"})
                return
            self._dispatch(lambda: backend.action(body))

        def _dispatch(self, fn) -> None:
            if fn is None:
                self._json(HTTPStatus.NOT_FOUND, {"error": "not found"})
                return
            try:
                self._json(HTTPStatus.OK, fn())
            except ApiError as exc:
                self._json(exc.status, {"error": str(exc)})
            except Exception as exc:  # keep the server up; generic message to the client
                print(f"fs-agent web: internal error: {type(exc).__name__}", file=sys.stderr)
                self._json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": "internal error"})

    return Handler


def make_server(root: Path, host: str = "127.0.0.1", port: int = DEFAULT_PORT,
                token: str | None = None, job_factory: Callable[..., Job] = Job):
    if not is_loopback(host):
        raise runs.RunError("the web UI binds loopback only (127.0.0.1, ::1 or localhost)")
    token = token or secrets.token_urlsafe(32)
    port_ref = [port]
    backend = Backend(root, job_factory)
    cls = ThreadingHTTPServer
    if ":" in host:
        class V6Server(ThreadingHTTPServer):
            address_family = socket.AF_INET6
        cls = V6Server
    server = cls((host, port), make_handler(backend, token, port_ref))
    server.daemon_threads = True
    port_ref[0] = server.server_address[1]
    return server, backend, token


def run_web(root: Path, host: str, port: int) -> int:
    try:
        server, backend, token = make_server(root, host, port)
    except OSError as exc:
        raise runs.RunError(f"cannot listen on {host}:{port}: {exc.strerror}") from exc
    shown = "127.0.0.1" if host == "localhost" else host
    port = server.server_address[1]
    print(f"fs-agent web UI for {backend.root}", flush=True)
    print(f"open: http://{shown}:{port}/#token={token}", flush=True)
    print("(loopback only; the token is valid until this process exits; Ctrl-C stops)",
          flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        if backend.job and backend.job.running:
            backend.job.cancel()
        server.server_close()
    return 0
