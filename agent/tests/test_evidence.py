import stat
import tempfile
import time
import unittest
from pathlib import Path

# isort: off
import helpers  # noqa: F401  (sets sys.path)
# isort: on
from fs_agent import evidence, execute
from fs_agent.evidence import Record
from fs_agent.redact import MARK, redact


class SummaryTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.sd = Path(self._tmp.name) / ".fs-agent"

    def tearDown(self):
        self._tmp.cleanup()

    def _save(self, gate, status, it=1, fp="fp1", t=None):
        evidence.save_record(self.sd, Record(gate=gate, status=status, iteration=it,
                                             fingerprint=fp, recorded_at=t or time.time()))

    def test_invalid_status_rejected(self):
        with self.assertRaises(ValueError):
            Record(gate="x", status="ok")

    def test_no_selection_is_not_complete(self):
        self._save("diff-hygiene", "pass")
        self.assertFalse(evidence.summarize(self.sd)["complete"])

    def test_all_statuses_and_missing(self):
        evidence.save_selection(self.sd, 1, {"required": ["diff-hygiene", "build", "unit"],
                                             "skipped": {"sip-runtime": "not requested"}})
        self._save("diff-hygiene", "pass")
        self._save("build", "not_run")
        s = evidence.summarize(self.sd)
        self.assertFalse(s["complete"])
        self.assertEqual(s["missing"], ["unit"])
        self.assertEqual(s["failing"], ["build"])
        self.assertEqual(s["gates"]["unit"]["status"], "missing")
        self.assertIn("sip-runtime", s["skipped"])

    def test_latest_record_wins_and_complete(self):
        evidence.save_selection(self.sd, 1, {"required": ["diff-hygiene", "build"]})
        self._save("diff-hygiene", "fail", it=1, t=1)
        self._save("build", "error", it=1, t=2)
        evidence.save_selection(self.sd, 2, {"required": ["diff-hygiene", "build"]})
        self._save("diff-hygiene", "pass", it=2, t=3)
        self._save("build", "pass", it=2, t=4)
        s = evidence.summarize(self.sd)
        self.assertTrue(s["complete"])
        self.assertEqual(s["iteration"], 2)

    def test_stale_fingerprint_not_complete(self):
        evidence.save_selection(self.sd, 1, {"required": ["diff-hygiene"]})
        self._save("diff-hygiene", "pass", fp="old")
        s = evidence.summarize(self.sd, fingerprint="new")
        self.assertFalse(s["complete"])
        self.assertEqual(s["stale"], ["diff-hygiene"])

    def test_files_are_private(self):
        self._save("build", "pass")
        path = self.sd / "evidence" / "001" / "build.json"
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE((self.sd / "evidence").stat().st_mode), 0o700)
        data = evidence.read_json(path)
        for key in ("gate", "status", "command", "exit_code", "duration", "base", "head",
                    "log_excerpt", "schema"):
            self.assertIn(key, data)
        self.assertEqual(data["schema"], 1)


class ExecuteTest(unittest.TestCase):
    def test_timeout_kills_and_records(self):
        r = execute.run(["sh", "-c", "echo start; sleep 30"], "/", timeout=1)
        self.assertTrue(r.timed_out)
        self.assertFalse(r.ok)
        self.assertLess(r.duration, 15)
        self.assertIn("start", r.output)

    def test_truncation(self):
        r = execute.run(["sh", "-c", "i=0; while [ $i -lt 500 ]; do "
                         "printf '%0600d\\n' $i; i=$((i+1)); done"], "/", timeout=30)
        ex = execute.excerpt(r.output)
        lines = ex.splitlines()
        self.assertEqual(len(lines), execute.MAX_LINES)
        self.assertTrue(all(len(ln) <= execute.MAX_LINE_CHARS + 1 for ln in lines))
        self.assertTrue(lines[-1].startswith("0" * 10))

    def test_missing_binary(self):
        r = execute.run(["definitely-not-a-binary-xyz"], "/", timeout=5)
        self.assertIsNone(r.exit_code)
        self.assertFalse(r.ok)


class RedactTest(unittest.TestCase):
    def test_env_values_and_patterns(self):
        env = {"FS_SIP_PASSWORD": "S3cretValue!", "ESL_PASSWORD": "ClueConX9",
               "API_TOKEN": "tok-abcdef123", "HOME": "/Users/me"}
        text = "\n".join([
            "register with S3cretValue! failed",
            "esl auth ClueConX9 rejected",
            "Authorization: Digest username=\"1000\", response=\"abc\"",
            "password=hunter22",
            "-----BEGIN RSA PRIVATE KEY-----", "MIIEow", "-----END RSA PRIVATE KEY-----",
            "INVITE sip:1000@127.0.0.1 SIP/2.0",
            "Via: SIP/2.0/UDP 127.0.0.1",
            "v=0",
            "2026-12-04 10:00:00 [INFO] call done",
            "home is /Users/me",
        ])
        out = redact(text, env)
        for secret in ("S3cretValue!", "ClueConX9", "response=", "hunter22", "MIIEow",
                       "Via: SIP/2.0", "v=0"):
            self.assertNotIn(secret, out)
        self.assertIn("call done", out)
        self.assertIn("/Users/me", out)
        self.assertIn(MARK, out)

    def test_excerpt_redacts(self):
        import os
        os.environ["FS_SIP_PASSWORD_B"] = "AnotherSecret77"
        try:
            self.assertNotIn("AnotherSecret77", execute.excerpt("x AnotherSecret77 y"))
        finally:
            del os.environ["FS_SIP_PASSWORD_B"]


class BudgetTest(unittest.TestCase):
    def run_state(self, **state):
        base = {"iteration": 0, "loop_started_at": None, "failure_history": []}
        return {"budget": {"max_iterations": 6, "max_minutes": 90, "max_repeat_failures": 2},
                "state": {**base, **state}}

    def test_within_budget(self):
        self.assertIsNone(evidence.budget_check(self.run_state(iteration=3)))

    def test_iterations(self):
        self.assertIn("iteration", evidence.budget_check(self.run_state(iteration=6)))

    def test_minutes(self):
        r = self.run_state(iteration=2, loop_started_at=1000.0)
        self.assertIn("time", evidence.budget_check(r, now=1000 + 91 * 60))
        self.assertIsNone(evidence.budget_check(r, now=1000 + 60))

    def test_stuck(self):
        sig = ["abc"]
        self.assertIsNone(evidence.budget_check(self.run_state(iteration=2,
                                                               failure_history=[sig, sig])))
        self.assertIn("stuck", evidence.budget_check(
            self.run_state(iteration=3, failure_history=[sig, sig, sig])))
        # Passing iterations (empty signature lists) never count as stuck.
        self.assertIsNone(evidence.budget_check(self.run_state(iteration=3,
                                                               failure_history=[[], [], []])))

    def test_signature_ignores_numbers(self):
        a = evidence.failure_signature("build", "foo.c:12:3: error: x undeclared")
        b = evidence.failure_signature("build", "foo.c:99:7: error: x undeclared")
        c = evidence.failure_signature("build", "foo.c:99:7: error: y undeclared")
        self.assertEqual(a, b)
        self.assertNotEqual(a, c)


if __name__ == "__main__":
    unittest.main()
