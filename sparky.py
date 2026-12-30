"""Private, localhost-only workbench for the iFart desktop agent.

No third-party web server dependencies. Task execution is injected for tests.
Run with: python sparky.py --bind 127.0.0.1 --port 6902
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass, field
import datetime as dt
import hmac
import fcntl
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import secrets
import signal
import tempfile
import threading
import time
from urllib.parse import urlsplit

MAX_OBJECTIVE = 4000
MAX_EVENTS = 200
MAX_TASKS = 60
MAX_BODY = 24 * 1024
MAX_HISTORY_BYTES = 500_000
APPROVAL_SECONDS = 120
FINAL = {"completed", "done", "cancelled", "stopped", "failed", "error",
         "denied", "blocked", "max_steps", "limit", "timeout", "finished",
         "success", "budget", "exhausted", "budget_exhausted", "step_limit",
         "paused", "stalled", "busy"}

SECRET_PATTERNS = [
    re.compile(r"(?i)\b(?:Bearer\s+|Basic\s+)[A-Za-z0-9._+/=-]+"),
    re.compile(r"\bAIza[0-9A-Za-z_-]{20,}\b"),
    re.compile(r"\b(?:sk-[A-Za-z0-9_-]{12,}|gh[pousr]_[A-Za-z0-9_]{12,}|github_pat_[A-Za-z0-9_]{12,})\b"),
    re.compile(r"(?i)\b(?:password|passwd|passphrase|api[ _-]?key|token|secret|pin)\s*[:=]\s*(?:\"[^\"]*\"|'[^']*'|\S+)"),
]

def safe_text(value, limit=4000):
    """Best-effort redaction; never intentionally log credentials or action payloads."""
    value = str(value)[:limit]
    for pattern in SECRET_PATTERNS:
        value = pattern.sub("[redacted]", value)
    if re.match(r"(?i)^\s*(?:executing:?\s*)?TYPE\b", value):
        return "Typing text (contents hidden)."
    return value

def now():
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")

def state_path():
    root = Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local" / "state"))
    return root / "ifart" / "history.json"

@dataclass
class Job:
    id: str
    objective: str
    max_steps: int
    created: str
    status: str = "running"
    finished: str | None = None
    pending: dict | None = None
    response: bool | None = None
    cancelled: threading.Event = field(default_factory=threading.Event)

class Workbench:
    def __init__(self, path, runner=None, approval_seconds=APPROVAL_SECONDS):
        self.path = Path(path)
        # Import lazily; unit tests do not need a display or a Gemini account.
        self.runner = runner
        self.approval_seconds = approval_seconds
        self.lock = threading.Condition(threading.RLock())
        self.job = None
        self.tasks = []
        self.events = []
        self.seq = 0
        self.warning = ""
        self._load()

    def _load(self):
        try:
            if self.path.stat().st_size > MAX_HISTORY_BYTES:
                raise ValueError("history too large")
            data = json.loads(self.path.read_text(encoding="utf-8"))
            if not isinstance(data, list):
                raise ValueError("invalid history")
            for row in data[-MAX_TASKS:]:
                if not isinstance(row, dict):
                    continue
                if not isinstance(row.get("objective"), str):
                    continue
                status = row.get("status", "finished")
                if status in ("running", "stopping", "waiting"):
                    status = "interrupted"
                if status not in FINAL | {"interrupted"}:
                    status = "finished"
                self.tasks.append({"id": safe_text(row.get("id", ""), 80),
                                   "objective": safe_text(row["objective"]),
                                   "status": status,
                                   "created": safe_text(row.get("created", ""), 100),
                                   "finished": safe_text(row.get("finished", "") or "", 100)})
        except FileNotFoundError:
            pass
        except (OSError, ValueError, TypeError):
            self.warning = "Saved task history could not be loaded. A new session is ready."

    def _save(self):
        """Atomically persist only redacted task text/status, never screenshots or raw actions."""
        tmp = None
        try:
            self.path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
            data = json.dumps(self.tasks[-MAX_TASKS:], ensure_ascii=False).encode("utf-8")
            fd, tmp = tempfile.mkstemp(prefix=".history-", dir=self.path.parent)
            with os.fdopen(fd, "wb") as stream:
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(tmp, self.path)
            self.warning = ""
        except OSError:
            self.warning = "History could not be saved; this session still works."
        finally:
            if tmp and os.path.exists(tmp):
                try:
                    os.unlink(tmp)
                except OSError:
                    pass

    def _event(self, message, kind="progress", job_id=None):
        self.seq += 1
        self.events.append({"seq": self.seq, "job_id": job_id, "kind": kind,
                            "time": now(), "message": safe_text(message, 600)})
        self.events = self.events[-MAX_EVENTS:]

    def _row(self, job):
        return {"id": job.id, "objective": safe_text(job.objective), "status": job.status,
                "created": job.created, "finished": job.finished}

    def _update_row(self, job):
        for i, row in enumerate(self.tasks):
            if row["id"] == job.id:
                self.tasks[i] = self._row(job)
                break
        else:
            self.tasks.append(self._row(job))
        self.tasks = self.tasks[-MAX_TASKS:]
        self._save()

    def state(self):
        with self.lock:
            j = self.job
            return {"active": (dict(self._row(j), pending=dict(j.pending) if j.pending else None)
                               if j else None),
                    "history": list(self.tasks), "events": list(self.events), "warning": self.warning}

    def start(self, objective, max_steps=40, use_context=True):
        if not isinstance(objective, str) or not objective.strip() or len(objective) > MAX_OBJECTIVE:
            raise ValueError("Enter a nonempty task of at most 4000 characters.")
        if type(max_steps) is not int or not 1 <= max_steps <= 120:
            raise ValueError("Step limit must be an integer from 1 to 120.")
        if type(use_context) is not bool:
            raise ValueError("Context option must be true or false.")
        objective = objective.strip()
        with self.lock:
            if self.job is not None:
                raise RuntimeError("One desktop task is already running. Stop it or wait for completion.")
            seed = tuple(f"Previous task (do not repeat unless asked): {x['objective'][:500]} — {x['status']}"
                         for x in self.tasks[-6:]) if use_context else ()
            j = Job(secrets.token_urlsafe(16), objective, max_steps, now())
            self.job = j
            self._update_row(j)
            self._event("Task accepted. Sparky is using the desktop.", "status", j.id)
            worker = threading.Thread(target=self._work, args=(j, seed), daemon=True,
                                      name="sparky-worker")
            worker.start()
            return j.id

    def _notify(self, j, msg):
        with self.lock:
            if self.job is j:
                self._event(msg, "progress", j.id)

    def _approve(self, j, action):
        with self.lock:
            if self.job is not j or j.cancelled.is_set() or j.pending is not None:
                return False
            ident = secrets.token_urlsafe(16)
            kind = safe_text(getattr(action, "kind", "action"), 80)
            reason = safe_text(getattr(action, "reason", ""), 600)
            # Show exact proposed action arguments only in the transient approval UI.
            # Do not keep these in events, history files or access logs.
            args = getattr(action, "args", ())
            if not isinstance(args, (tuple, list)):
                args = (args,)
            details = [str(x) for x in args[:8]]
            j.pending = {"id": ident, "kind": kind, "reason": reason, "args": details,
                         "expires_at": time.time() + self.approval_seconds}
            j.response = None
            j.status = "waiting"
            deadline = time.monotonic() + self.approval_seconds
            self._event("An action is waiting for your decision.", "approval", j.id)
            while j.response is None and not j.cancelled.is_set():
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                self.lock.wait(remaining)
            accepted = j.response is True and not j.cancelled.is_set() and time.monotonic() <= deadline
            j.pending = None
            j.response = None
            j.status = "stopping" if j.cancelled.is_set() else "running"
            self._event("Action approved." if accepted else "Action not approved.", "approval", j.id)
            return accepted

    def decide(self, job_id, request_id, allowed):
        if type(allowed) is not bool:
            raise ValueError("Approval choice must be a boolean.")
        with self.lock:
            j = self.job
            if (not j or j.id != job_id or j.cancelled.is_set() or not j.pending
                    or j.pending["id"] != request_id or j.response is not None
                    or time.time() >= j.pending["expires_at"]):
                raise RuntimeError("This approval is no longer pending.")
            j.response = allowed
            self.lock.notify_all()

    def stop(self, job_id):
        with self.lock:
            j = self.job
            if not j or j.id != job_id:
                raise RuntimeError("That task is no longer active.")
            j.cancelled.set()
            j.status = "stopping"
            self._event("Stop requested. Waiting for the current model call/action to finish.", "status", j.id)
            self.lock.notify_all()

    def clear_history(self):
        with self.lock:
            if self.job is not None:
                raise RuntimeError("Stop the current task before clearing history.")
            self.tasks.clear()
            self.events.clear()
            self._save()

    def _work(self, j, seed):
        status = "failed"
        try:
            runner = self.runner
            if runner is None:
                from agent import run_agent
                runner = run_agent
            # The CLI uses the same process-level lock. Never let two independent
            # processes manipulate one desktop at once.
            lockfile = Path(os.environ.get("XDG_RUNTIME_DIR", "/tmp")) / "ifart-agent.lock"
            fd = os.open(lockfile, os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0), 0o600)
            try:
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    status = "busy"
                    self._notify(j, "Desktop is busy with another agent; finish that task first.")
                    return
                result = runner(j.objective, max_steps=j.max_steps,
                                approve=lambda action: self._approve(j, action),
                                emit=lambda msg: self._notify(j, msg),
                                cancelled=j.cancelled.is_set, history_seed=seed)
            finally:
                os.close(fd)
            if isinstance(result, str):
                status = result.strip().lower().replace("-", "_").replace(" ", "_")
                if status not in FINAL:
                    status = "finished"
            else:
                status = "finished"
        except Exception as error:
            # Diagnostic details can include provider request content. Avoid persisting/echoing them.
            self._notify(j, f"Could not run task ({type(error).__name__}). Check agent configuration and logs.")
        finally:
            with self.lock:
                j.status = "cancelled" if j.cancelled.is_set() else status
                j.pending = None
                j.finished = now()
                self._update_row(j)
                self._event("Task " + j.status.replace("_", " ") + ".", "result", j.id)
                if self.job is j:
                    self.job = None
                self.lock.notify_all()

class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address, workbench, token, web=None):
        if not re.fullmatch(r"[A-Za-z0-9._~-]{24,128}", token or ""):
            raise ValueError("SPARKY_TOKEN must be a URL-safe random token of 24–128 characters.")
        self.workbench = workbench
        self.token = token.encode("ascii")
        self.page = Path(web or Path(__file__).parent / "web" / "index.html").read_text(encoding="utf-8")
        super().__init__(address, Handler)

class Handler(BaseHTTPRequestHandler):
    server_version = "iFart"
    sys_version = ""

    def setup(self):
        super().setup()
        self.connection.settimeout(10)

    def log_message(self, fmt, *args):
        # Intentionally omit request lines, auth headers and browser data from logs.
        pass

    def _allowed(self):
        expected = {f"{host}:{self.server.server_port}" for host in ("localhost", "127.0.0.1", "[::1]")}
        host = self.headers.get("Host", "").lower()
        origin = self.headers.get("Origin")
        if host not in expected or self.headers.get("Sec-Fetch-Site") == "cross-site":
            return False
        return origin is None or origin == f"http://{host}"

    def _authorized(self):
        value = self.headers.get("Authorization", "")
        try:
            return value.startswith("Bearer ") and hmac.compare_digest(value[7:].encode("ascii"),
                                                                       self.server.token)
        except UnicodeEncodeError:
            return False

    def _response(self, code, payload, kind="application/json; charset=utf-8", nonce=None):
        if not isinstance(payload, bytes):
            payload = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
        policy = "default-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'"
        if nonce:
            policy += (f"; script-src 'nonce-{nonce}'; style-src 'nonce-{nonce}'; connect-src 'self';"
                       " frame-src http://localhost:6901 http://127.0.0.1:6901 http://[::1]:6901;"
                       " img-src 'self' data:")
        self.send_header("Content-Security-Policy", policy)
        self.end_headers()
        self.wfile.write(payload)

    def _error(self, status, message):
        self._response(status, {"error": message})

    def _guard(self, auth=True):
        if not self._allowed():
            self._error(403, "Use the local Sparky address.")
            return False
        if auth and not self._authorized():
            self._error(401, "Enter your Sparky access token.")
            return False
        return True

    def _body(self):
        if self.headers.get("Transfer-Encoding"):
            raise ValueError("Chunked requests are not supported.")
        if self.headers.get_content_type() != "application/json":
            raise ValueError("Expected application/json.")
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            raise ValueError("Invalid request length.") from None
        if not 1 <= length <= MAX_BODY:
            raise ValueError("Request is empty or too large.")
        body = json.loads(self.rfile.read(length))
        if not isinstance(body, dict):
            raise ValueError("Expected a JSON object.")
        return body

    def do_GET(self):
        path = urlsplit(self.path).path
        if path == "/":
            if self._guard(auth=False):
                nonce = secrets.token_urlsafe(20)
                html = self.server.page.replace("__NONCE__", nonce).encode("utf-8")
                self._response(200, html, "text/html; charset=utf-8", nonce)
        elif path == "/api/state":
            if self._guard():
                self._response(200, self.server.workbench.state())
        elif path == "/favicon.ico":
            if self._guard(auth=False):
                self._response(204, b"", "image/x-icon")
        else:
            self._error(404, "Not found.")

    def do_POST(self):
        if not self._guard():
            return
        try:
            data = self._body()
            path = urlsplit(self.path).path
            bench = self.server.workbench
            if path == "/api/tasks":
                result = bench.start(data.get("objective"), data.get("max_steps", 40),
                                     data.get("use_context", True))
                self._response(202, {"id": result})
            elif path == "/api/stop":
                bench.stop(data.get("id"))
                self._response(200, {"ok": True})
            elif path == "/api/approval":
                bench.decide(data.get("id"), data.get("request_id"), data.get("allowed"))
                self._response(200, {"ok": True})
            elif path == "/api/history/clear":
                bench.clear_history()
                self._response(200, {"ok": True})
            else:
                self._error(404, "Not found.")
        except (ValueError, UnicodeError) as error:
            # json decode errors are generic enough to return without request payload.
            self._error(400, str(error)[:200])
        except RuntimeError as error:
            self._error(409, str(error)[:200])

def main():
    parser = argparse.ArgumentParser(description="iFart Sparky private desktop workbench.")
    parser.add_argument("--bind", default="127.0.0.1", choices=("127.0.0.1", "0.0.0.0"))
    parser.add_argument("--port", type=int, default=6902)
    parser.add_argument("--history", type=Path, default=state_path())
    args = parser.parse_args()
    token = os.environ.get("SPARKY_TOKEN")
    if not token:
        parser.error("Set SPARKY_TOKEN at runtime; use the setup_env.py helper to generate it.")
    bench = Workbench(args.history)
    server = Server((args.bind, args.port), bench, token)
    def shutdown(_sig, _frame):
        with bench.lock:
            if bench.job:
                bench.stop(bench.job.id)
        threading.Thread(target=server.shutdown, daemon=True).start()
    signal.signal(signal.SIGTERM, shutdown)
    signal.signal(signal.SIGINT, shutdown)
    print(f"Sparky ready at http://localhost:{args.port}", flush=True)
    try:
        server.serve_forever()
    finally:
        server.server_close()

if __name__ == "__main__":
    main()
