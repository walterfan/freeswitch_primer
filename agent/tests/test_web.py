"""Web UI: security guards, read API and actions (fake jobs, real HTTP on loopback)."""

from __future__ import annotations

import http.client
import json
import threading
from pathlib import Path

# isort: off
from helpers import TempRepoCase  # noqa: F401  (sets sys.path)
from test_tui import FakeJob
# isort: on
from fs_agent import evidence, runs, web
from fs_agent.evidence import Record

TOKEN = "t" * 40


class WebCase(TempRepoCase):
    def setUp(self):
        super().setUp()
        FakeJob.instances = []
        self.run = self.start_run(task="为 switch_utils 补测试\nsecond line")
        self.wt = Path(self.run["worktree"])
        self.sd = runs.state_dir(self.wt)
        self.server, self.backend, _ = web.make_server(self.wt_root, port=0, token=TOKEN,
                                                       job_factory=FakeJob)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        super().tearDown()

    def request(self, method, path, body=None, token=TOKEN, host=None, origin=None,
                ctype="application/json"):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        headers = {"Host": host or f"127.0.0.1:{self.port}"}
        if token is not None:
            headers["X-FS-Agent-Token"] = token
        if origin:
            headers["Origin"] = origin
        data = None
        if body is not None:
            data = body if isinstance(body, bytes) else json.dumps(body).encode()
            headers["Content-Type"] = ctype
        conn.request(method, path, body=data, headers=headers)
        res = conn.getresponse()
        raw = res.read()
        conn.close()
        try:
            payload = json.loads(raw)
        except ValueError:
            payload = raw.decode()
        return res.status, dict(res.getheaders()), payload

    def pass_gates(self):
        fp = runs.fingerprint(self.wt, self.run["base"])
        evidence.save_selection(self.sd, 1, {"required": ["diff-hygiene", "build"],
                                             "skipped": {"sip-runtime": "not requested"}})
        for g in ("diff-hygiene", "build"):
            evidence.save_record(self.sd, Record(gate=g, status="pass", iteration=1,
                                                 fingerprint=fp, base=self.run["base"],
                                                 log_excerpt="all good"))


class GuardTest(WebCase):
    def test_page_served_with_strict_headers_and_no_data(self):
        status, headers, body = self.request("GET", "/", token=None)
        self.assertEqual(status, 200)
        self.assertIn("script-src 'self'", headers["Content-Security-Policy"])
        self.assertNotIn("unsafe-inline", headers["Content-Security-Policy"])
        self.assertEqual(headers["X-Frame-Options"], "DENY")
        self.assertNotIn(self.run["run_id"], body)
        self.assertNotIn("innerHTML", (web.STATIC / "app.js").read_text())

    def test_api_needs_token(self):
        self.assertEqual(self.request("GET", "/api/runs", token=None)[0], 401)
        self.assertEqual(self.request("GET", "/api/runs", token="wrong")[0], 401)
        self.assertEqual(self.request("GET", "/api/runs")[0], 200)

    def test_host_and_origin_checks(self):
        self.assertEqual(self.request("GET", "/", host="evil.example:80")[0], 403)
        self.assertEqual(self.request("GET", "/api/runs", host=f"evil.example:{self.port}")[0],
                         403)
        status, _, _ = self.request("POST", "/api/action", {"action": "cancel"},
                                    origin="http://evil.example")
        self.assertEqual(status, 403)
        self.assertEqual(self.request("GET", "/api/runs", host=f"localhost:{self.port}")[0], 200)

    def test_post_requires_json(self):
        status, _, _ = self.request("POST", "/api/action", b"action=cancel",
                                    ctype="application/x-www-form-urlencoded")
        self.assertEqual(status, 415)
        self.assertEqual(self.request("POST", "/api/action", b"[1]")[0], 400)
        self.assertEqual(self.request("POST", "/api/action", b"{nope")[0], 400)

    def test_refuses_non_loopback_bind(self):
        with self.assertRaises(runs.RunError):
            web.make_server(self.wt_root, host="0.0.0.0", port=0)

    def test_run_lookup_never_takes_paths(self):
        for bad in ("../../etc", "/tmp/x", ""):
            status, _, _ = self.request("GET", f"/api/run?id={bad}")
            self.assertEqual(status, 400, bad)
        self.assertEqual(self.request("GET", "/api/run?id=nope-123")[0], 404)
        status, _, body = self.request(
            "GET", f"/api/evidence?id={self.run['run_id']}&gate=../../run")
        self.assertEqual((status, body["error"]), (400, "unknown gate"))


class ReadApiTest(WebCase):
    def test_runs_and_detail(self):
        _, _, data = self.request("GET", "/api/runs")
        self.assertEqual(data["runs"][0]["id"], self.run["run_id"])
        self.assertEqual(data["runs"][0]["task"], "为 switch_utils 补测试")
        self.assertEqual(data["runs"][0]["outcome"], "new")
        self.pass_gates()
        _, _, d = self.request("GET", f"/api/run?id={self.run['run_id']}")
        self.assertTrue(d["complete"])
        self.assertTrue(d["checked_fingerprint"])
        self.assertEqual([g["gate"] for g in d["gates"]], ["diff-hygiene", "build", "sip-runtime"])
        self.assertNotIn("evidence", d["gates"][0])  # no file paths to the client
        (self.wt / "src" / "switch_utils.c").write_text("int later;\n")
        _, _, d = self.request("GET", f"/api/run?id={self.run['run_id']}")
        self.assertEqual(d["outcome"], "stale")

    def test_evidence_report_diff(self):
        self.pass_gates()
        rid = self.run["run_id"]
        _, _, ev = self.request("GET", f"/api/evidence?id={rid}&gate=build")
        self.assertIn("all good", ev["lines"])
        self.assertEqual(self.request("GET", f"/api/evidence?id={rid}&gate=unit")[0], 404)
        _, _, rep = self.request("GET", f"/api/report?id={rid}")
        self.assertTrue(rep["lines"][0].startswith("# fs-agent report"))
        (self.wt / "src" / "switch_utils.c").write_text("int fixed;\n")
        _, _, diff = self.request("GET", f"/api/diff?id={rid}")
        self.assertIn("+int fixed;", diff["lines"])


class ActionTest(WebCase):
    def act(self, **body):
        return self.request("POST", "/api/action", {"id": self.run["run_id"], **body})

    def test_gate_actions_and_busy(self):
        status, _, _ = self.act(action="gate", gate="auto")
        self.assertEqual(status, 200)
        job = FakeJob.instances[-1]
        self.assertEqual(job.argv[2:], ["gate", "auto", "--worktree", str(self.wt)])
        status, _, body = self.act(action="gate", gate="build")
        self.assertEqual((status, body["error"][:4]), (409, "busy"))
        _, _, j = self.request("GET", "/api/job")
        self.assertTrue(j["job"]["running"])
        self.assertEqual(self.act(action="cancel")[0], 200)
        self.assertTrue(job.cancelled)
        job.returncode = 0
        self.assertEqual(self.act(action="gate", gate="nope")[0], 400)
        self.assertEqual(self.act(action="gate", gate="unit")[0], 200)

    def test_discard_requires_run_id(self):
        self.assertEqual(self.act(action="discard")[0], 400)
        self.assertEqual(self.act(action="discard", confirm="yes")[0], 400)
        self.assertEqual(FakeJob.instances, [])
        self.assertEqual(self.act(action="discard", confirm=self.run["run_id"])[0], 200)
        self.assertEqual(FakeJob.instances[-1].argv[2], "discard")

    def test_commit_validation(self):
        self.assertEqual(self.act(action="commit", subject="", body="x")[0], 400)
        self.assertEqual(self.act(action="commit", subject="[a] b\nc", body="x")[0], 400)
        self.assertEqual(self.act(action="commit", subject="[a] " + "x" * 300, body="x")[0], 400)
        status, _, _ = self.act(action="commit", subject="[core] Fix utils", body="Why.")
        self.assertEqual(status, 200)
        self.assertEqual(FakeJob.instances[-1].argv[2:7],
                         ["commit", "--subject", "[core] Fix utils", "--body", "Why."])

    def test_unknown_action(self):
        self.assertEqual(self.act(action="push")[0], 400)
