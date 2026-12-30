"""Private HTTP integration, task lifecycle and auth tests; no live provider call."""
from __future__ import annotations
import fcntl
import json
import os
from pathlib import Path
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from urllib.request import Request, urlopen
from urllib.error import HTTPError

from sparky import Server, Workbench

TOKEN = "fixture-secret-token-" + "7"*24

class SparkyTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name) / "history.json"
        self.runtime = patch.dict(os.environ, {"XDG_RUNTIME_DIR": self.temp.name})
        self.runtime.start()
        self.calls = []
        self.do_run = lambda *a, **k: "done"
        def runner(objective, **kwargs):
            self.calls.append((objective, kwargs.get("history_seed"), kwargs.get("max_steps")))
            return self.do_run(objective, **kwargs)
        self.bench = Workbench(self.path, runner, approval_seconds=0.4)
        self.server = Server(("127.0.0.1", 0), self.bench, TOKEN)
        self.base = f"http://127.0.0.1:{self.server.server_port}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        state = self.bench.state()
        if state["active"]:
            self.bench.stop(state["active"]["id"])
            self.until(lambda: not self.bench.state()["active"])
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(1)
        self.runtime.stop()
        self.temp.cleanup()

    def call(self, endpoint="/api/state", body=None, token=TOKEN, headers=None, raw=None):
        h = {}
        if token is not None:
            h["Authorization"] = "Bearer " + token
        if body is not None or raw is not None:
            h["Content-Type"] = "application/json"
        h.update(headers or {})
        request = Request(self.base + endpoint, (raw if raw is not None else json.dumps(body).encode())
                          if (body is not None or raw is not None) else None, h)
        try:
            response = urlopen(request, timeout=3)
        except HTTPError as error:
            response = error
        with response:
            payload = response.read()
            if response.headers.get_content_type() == "application/json":
                payload = json.loads(payload)
            return response.status, payload, response.headers

    def until(self, condition, timeout=3):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            value = condition()
            if value:
                return value
            time.sleep(.01)
        self.fail("Timed out waiting for state transition")

    def start(self, objective="open a clean note", **kwargs):
        status, data, _ = self.call("/api/tasks", dict(objective=objective, **kwargs))
        self.assertEqual(status, 202, data)
        return data["id"]

    def complete(self):
        self.until(lambda: self.bench.state()["active"] is None)
        return self.call()[1]["history"][-1]

    def test_auth_and_no_cache(self):
        code, page, h = self.call("/", token=None)
        self.assertEqual(code, 200)
        self.assertIn(b"Sparky", page)
        self.assertNotIn(TOKEN.encode(), page)
        self.assertNotIn(b"__NONCE__", page)
        self.assertIn("script-src 'nonce-", h["Content-Security-Policy"])
        self.assertEqual(h["Cache-Control"], "no-store")
        self.assertEqual(self.call(token=None)[0], 401)
        self.assertEqual(self.call(token="wrong")[0], 401)
        self.assertEqual(self.call()[0], 200)

    def test_all_mutation_auth(self):
        for endpoint, body in [("/api/tasks", {"objective": "x"}), ("/api/stop", {"id":"x"}),
                               ("/api/approval", {}), ("/api/history/clear", {})]:
            self.assertEqual(self.call(endpoint, body, token=None)[0], 401)

    def test_host_origin_and_cross_site(self):
        self.assertEqual(self.call(headers={"Host": "evil.invalid"})[0], 403)
        self.assertEqual(self.call(headers={"Origin": "http://evil.invalid"})[0], 403)
        self.assertEqual(self.call(headers={"Sec-Fetch-Site": "cross-site"})[0], 403)
        self.assertEqual(self.call("/api/tasks", {"objective":"x"},
                                   headers={"Origin": "http://evil.invalid"})[0], 403)
        self.assertEqual(self.call(headers={"Origin": self.base})[0], 200)

    def test_validation(self):
        for body in [{"objective":""}, {"objective":"a"*4001}, {"objective":1},
                     {"objective":"x","max_steps":0}, {"objective":"x","max_steps":121},
                     {"objective":"x","max_steps":True}, {"objective":"x","use_context":"true"}]:
            self.assertEqual(self.call("/api/tasks", body)[0], 400, body)
        self.assertEqual(self.call("/api/tasks", raw=b"not json")[0], 400)
        self.assertEqual(self.call("/api/tasks", raw=b"[]")[0], 400)
        self.assertEqual(len(self.calls), 0)

    def test_history_followup_and_restart(self):
        self.start("first task", max_steps=9)
        row = self.complete()
        self.assertEqual(row["status"], "done")
        self.assertEqual(self.calls[0], ("first task", (), 9))
        self.start("second task", use_context=True)
        self.complete()
        self.assertIn("first task", self.calls[1][1][0])
        self.start("third task", use_context=False)
        self.complete()
        self.assertEqual(self.calls[2][1], ())
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)
        restored = Workbench(self.path)
        self.assertEqual([x["objective"] for x in restored.tasks],
                         ["first task", "second task", "third task"])

    def test_approval_and_single_job(self):
        proposed = SimpleNamespace(kind="TYPE", args=("exact sample",), reason="Write the note.", approval=True)
        decisions=[]
        def run(objective, approve, emit, **kwargs):
            emit("Before action.")
            decisions.append(approve(proposed))
            return "done" if decisions[-1] else "paused"
        self.do_run = run
        ident = self.start()
        pending = self.until(lambda: (self.call()[1]["active"] or {}).get("pending"))
        self.assertEqual(pending["args"], ["exact sample"])
        self.assertEqual(self.call("/api/tasks", {"objective":"duplicate"})[0], 409)
        self.assertEqual(self.call("/api/approval", {"id":ident,"request_id":"stale","allowed":True})[0],409)
        self.assertEqual(self.call("/api/approval", {"id":ident,"request_id":pending["id"],"allowed":"true"})[0],400)
        self.assertEqual(self.call("/api/approval", {"id":ident,"request_id":pending["id"],"allowed":True})[0],200)
        self.assertEqual(self.complete()["status"],"done")
        self.assertEqual(decisions,[True])
        self.assertNotIn("exact sample",self.path.read_text())
        self.assertNotIn("Before action.",self.path.read_text())
        self.assertEqual(self.call("/api/approval", {"id":ident,"request_id":pending["id"],"allowed":True})[0],409)

    def test_deny(self):
        decision=[]
        self.do_run=lambda objective,approve,**kwargs: "done" if (decision.append(approve(SimpleNamespace(kind="CLICK", args=(100,100),reason="Click"))) or decision[-1]) else "paused"
        ident=self.start()
        req=self.until(lambda:(self.call()[1]["active"] or {}).get("pending"))
        self.assertEqual(self.call("/api/approval",{"id":ident,"request_id":req["id"],"allowed":False})[0],200)
        self.assertEqual(self.complete()["status"],"paused")
        self.assertEqual(decision,[False])

    def test_expired_request_never_executes(self):
        flags=[]
        def run(objective,approve,**kwargs):
            flags.append(approve(SimpleNamespace(kind="CLICK", args=(100,100),reason="Click")))
            return "done" if flags[-1] else "paused"
        self.do_run=run
        ident=self.start()
        req=self.until(lambda:(self.call()[1]["active"] or {}).get("pending"))
        self.assertEqual(self.complete()["status"],"paused")
        self.assertEqual(flags,[False])
        self.assertEqual(self.call("/api/approval",{"id":ident,"request_id":req["id"],"allowed":True})[0],409)

    def test_stop_releases_pending_approval(self):
        flags=[]
        def run(objective,approve,cancelled,**kwargs):
            flags.append(approve(SimpleNamespace(kind="CLICK", args=(4,4),reason="Click")))
            self.assertTrue(cancelled())
            return "cancelled"
        self.do_run=run
        ident=self.start()
        req=self.until(lambda:(self.call()[1]["active"] or {}).get("pending"))
        self.assertEqual(self.call("/api/stop",{"id":"stale"})[0],409)
        self.assertEqual(self.call("/api/stop",{"id":ident})[0],200)
        self.assertEqual(self.complete()["status"],"cancelled")
        self.assertEqual(flags,[False])
        self.assertEqual(self.call("/api/approval",{"id":ident,"request_id":req["id"],"allowed":True})[0],409)

    def test_shared_desktop_lock(self):
        lockfile=Path(self.temp.name)/"ifart-agent.lock"
        with lockfile.open("w") as lock:
            fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
            self.start()
            self.assertEqual(self.complete()["status"],"busy")
            self.assertEqual(self.calls,[])
        self.start()
        self.assertEqual(self.complete()["status"],"done")

    def test_error_no_provider_payload(self):
        def run(*a,**k):
            raise RuntimeError("secret request contents")
        self.do_run=run
        self.start("task with password=sample-private")
        row=self.complete()
        self.assertEqual(row["status"],"failed")
        text=self.path.read_text()
        self.assertNotIn("sample-private",text)
        self.assertNotIn("secret request contents",text)
        self.assertNotIn("secret request contents",str(self.call()[1]))
        self.assertNotIn(TOKEN,text)

    def test_persist_pending_marked_interrupted(self):
        self.path.write_text(json.dumps([{"id":"a","objective":"old task","status":"running"}]))
        restored=Workbench(self.path)
        self.assertEqual(restored.tasks[0]["status"],"interrupted")
        self.assertIsNone(restored.job)

    def test_clear_history(self):
        self.start()
        self.complete()
        self.assertEqual(self.call("/api/history/clear",{})[0],200)
        self.assertEqual(self.call()[1]["history"],[])
        self.assertEqual(json.loads(self.path.read_text()),[])

if __name__ == "__main__":
    unittest.main()
