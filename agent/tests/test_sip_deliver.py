import contextlib
import io
import unittest
from pathlib import Path
from unittest import mock

# isort: off
from helpers import TempRepoCase, git
# isort: on
from fs_agent import cli, deliver, evidence, execute, gates, runs
from fs_agent.evidence import Record


def result(code=0, out=""):
    return execute.Result(["x"], "/", code, 0.1, False, out)


class SipPrereqTest(TempRepoCase):
    def setUp(self):
        super().setUp()
        self.run = self.start_run()
        self.wt = Path(self.run["worktree"])
        self.fs_bin = str(Path(self.lab_prefix) / "bin" / "freeswitch")

    def check(self, *, owner=None, status="UP 0 years", doctor=0, host="127.0.0.1",
              allowed=None):
        run = runs.load_run(self.wt)
        run["plan"]["allowed_hosts"] = allowed or []
        ctx = gates.Context(run, 1)

        def fake_run(cmd, cwd, timeout, env=None):
            if cmd[0].endswith("fs_cli"):
                return result(0 if status else 1, status or "")
            if cmd[:2] == ["uv", "run"]:
                return result(doctor)
            raise AssertionError(cmd)

        with mock.patch.object(gates, "_port_owner", return_value=owner), \
                mock.patch.object(gates.execute, "run", side_effect=fake_run), \
                mock.patch.dict("os.environ", {"FS_SIP_HOST": host}):
            return gates.sip_prerequisites(ctx)

    def test_all_present(self):
        self.assertEqual(self.check(owner=f"{self.fs_bin} -nc -nonat"), (True, ""))

    def test_port_held_by_other_instance(self):
        ok, reason = self.check(owner="/Users/me/fs/bin/freeswitch -nc")
        self.assertFalse(ok)
        self.assertIn("outside the lab prefix", reason)

    def test_lab_not_running(self):
        ok, reason = self.check(status="")
        self.assertFalse(ok)
        self.assertIn("not running", reason)

    def test_doctor_fails(self):
        ok, reason = self.check(doctor=3)
        self.assertFalse(ok)
        self.assertIn("native binding", reason)

    def test_public_host_refused(self):
        ok, reason = self.check(host="8.8.8.8")
        self.assertFalse(ok)
        self.assertIn("not loopback", reason)

    def test_private_host_must_be_allowed(self):
        self.assertFalse(self.check(host="192.168.1.20")[0])
        self.assertTrue(self.check(host="192.168.1.20", allowed=["192.168.1.20"])[0])
        # A public address cannot be allow-listed.
        self.assertFalse(self.check(host="8.8.8.8", allowed=["8.8.8.8"])[0])

    def test_missing_host(self):
        ok, reason = self.check(host="")
        self.assertFalse(ok)

    def test_gate_reports_not_run_never_pass(self):
        ctx = gates.Context(runs.load_run(self.wt), 1)
        with mock.patch.object(gates, "sip_prerequisites",
                               return_value=(False, "lab FreeSWITCH is not running")):
            rec = gates.gate_sip(ctx)
        self.assertEqual(rec.status, "not_run")
        self.assertIn("not running", rec.reason)


class SipGateRunTest(TempRepoCase):
    def setUp(self):
        super().setUp()
        self.run = self.start_run()
        self.wt = Path(self.run["worktree"])
        (self.wt / "Makefile").write_text(f"prefix = {self.lab_prefix}\n")
        self.calls = []

    def gate(self, scenario_codes, up=True, install=0, prefix_ok=True):
        if not prefix_ok:
            (self.wt / "Makefile").write_text("prefix = /Users/me/fs\n")
        run = runs.load_run(self.wt)
        run["plan"]["scenarios"] = [sc for sc, _ in scenario_codes]
        ctx = gates.Context(run, 1)
        codes = dict(scenario_codes)

        def fake_run(cmd, cwd, timeout, env=None):
            self.calls.append(cmd)
            if cmd == ["make", "install"]:
                return result(install)
            if cmd[0].endswith("/freeswitch"):
                return result(0)
            if cmd[0].endswith("fs_cli"):
                return result(0, "UP 0 years" if up else "")
            if "fs-sip-test" in cmd:
                return result(codes[cmd[-1]])
            raise AssertionError(cmd)

        with mock.patch.object(gates, "sip_prerequisites", return_value=(True, "")), \
                mock.patch.object(gates.execute, "run", side_effect=fake_run), \
                mock.patch.object(gates.time, "sleep"), \
                mock.patch.dict(gates.TIMEOUTS, {"fs_start": 0.2}):
            return gates.gate_sip(ctx)

    def test_all_scenarios_pass(self):
        rec = self.gate([("tool/examples/register.json", 0), ("tool/examples/call.json", 0)])
        self.assertEqual(rec.status, "pass", rec.reason)
        self.assertEqual(self.calls[0], ["make", "install"])
        self.assertEqual(self.calls[1][1:], ["-stop"])
        self.assertEqual(self.calls[2][1:], ["-nc", "-nonat"])
        self.assertTrue(self.calls[1][0].startswith(self.lab_prefix))
        self.assertEqual(rec.details["scenarios"],
                         {"tool/examples/register.json": 0, "tool/examples/call.json": 0})

    def test_one_scenario_fails(self):
        rec = self.gate([("tool/examples/register.json", 0), ("tool/examples/call.json", 1)])
        self.assertEqual(rec.status, "fail")
        self.assertIn("tool/examples/call.json", rec.reason)

    def test_not_up_after_restart(self):
        rec = self.gate([("tool/examples/register.json", 0)], up=False)
        self.assertEqual(rec.status, "fail")
        self.assertIn("did not come back UP", rec.reason)
        self.assertFalse(any("fs-sip-test" in c for c in self.calls))

    def test_install_failure(self):
        rec = self.gate([("tool/examples/register.json", 0)], install=2)
        self.assertEqual(rec.status, "fail")
        self.assertIn("make install", rec.reason)

    def test_wrong_prefix_never_installs(self):
        rec = self.gate([("tool/examples/register.json", 0)], prefix_ok=False)
        self.assertEqual(rec.status, "not_run")
        self.assertNotIn(["make", "install"], self.calls)


class DeliverTest(TempRepoCase):
    def setUp(self):
        super().setUp()
        self.run = self.start_run()
        self.wt = Path(self.run["worktree"])
        self.sd = runs.state_dir(self.wt)
        (self.wt / "src" / "switch_utils.c").write_text("int fixed;\n")
        git(self.wt, "config", "user.email", "test@example.invalid")
        git(self.wt, "config", "user.name", "Test")
        git(self.wt, "config", "commit.gpgsign", "false")

    def record(self, gate, status, fp=None):
        fp = fp or runs.fingerprint(self.wt, self.run["base"])
        evidence.save_record(self.sd, Record(gate=gate, status=status, iteration=1,
                                             fingerprint=fp, base=self.run["base"]))

    def select(self, required, skipped=None):
        evidence.save_selection(self.sd, 1, {"required": required, "skipped": skipped or {}})

    def index_state(self):
        return git(self.wt, "diff", "--cached", "--name-only"), git(self.wt, "rev-parse", "HEAD")

    def test_subject_format(self):
        deliver.check_subject("[core] Handle empty input")
        for bad in ("Handle empty input", "[core]Handle", "[core] a\nb"):
            with self.assertRaises(runs.RunError):
                deliver.check_subject(bad)

    def test_refuses_fail_not_run_missing_stale(self):
        self.select(["diff-hygiene", "build", "unit"])
        before = self.index_state()
        # Missing first: records accumulate across cases.
        cases = [("pass", "pass", None), ("fail", "pass", "pass"), ("pass", "not_run", "pass")]
        for hyg, build, unit in cases:
            self.record("diff-hygiene", hyg)
            self.record("build", build)
            if unit:
                self.record("unit", unit)
            with self.assertRaisesRegex(runs.RunError, "gates not all passing"):
                deliver.commit(runs.load_run(self.wt), "[core] Fix utils", "body")
            self.assertEqual(self.index_state(), before)
        # All pass but the code changed after the gates ran.
        for g in ("diff-hygiene", "build", "unit"):
            self.record(g, "pass")
        (self.wt / "src" / "switch_utils.c").write_text("int changed_again;\n")
        with self.assertRaisesRegex(runs.RunError, "stale"):
            deliver.commit(runs.load_run(self.wt), "[core] Fix utils", "body")
        self.assertEqual(self.index_state(), before)

    def test_commits_when_complete(self):
        self.select(["diff-hygiene", "unit"], {"build": "no build target"})
        self.record("diff-hygiene", "pass")
        self.record("unit", "pass")
        sha = deliver.commit(runs.load_run(self.wt), "[core] Fix utils", "Why and how.")
        msg = git(self.wt, "log", "-1", "--format=%B")
        self.assertTrue(msg.startswith("[core] Fix utils\n\nWhy and how."))
        self.assertIn("diff-hygiene=pass, unit=pass", msg)
        self.assertEqual(runs.load_run(self.wt)["committed"], sha)
        self.assertEqual(git(self.wt, "status", "--porcelain"), "")
        self.assertNotIn(".fs-agent", git(self.wt, "show", "--name-only", "--format=", "HEAD"))
        # Not pushed: the run branch has no upstream.
        self.assertEqual(git(self.wt, "rev-parse", "--abbrev-ref", "@{u}", check=False), "")

    def test_commits_tracked_file_in_ignored_directory(self):
        # The user's fork ignores tests/unit/ while tracking sources in it.
        (self.wt / ".gitignore").write_text("config.log\ntests/unit/\n")
        git(self.wt, "add", ".gitignore")
        git(self.wt, "commit", "-q", "-m", "ignore unit dir")
        run = runs.load_run(self.wt)
        run["base"] = git(self.wt, "rev-parse", "HEAD")
        runs.save_run(run)
        self.run = run
        git(self.wt, "checkout", "-q", "--", "src/switch_utils.c")
        (self.wt / "tests" / "unit" / "switch_utils.c").write_text("int t2;\n")
        (self.wt / "src" / "new_file.c").write_text("int n;\n")
        self.select(["diff-hygiene"])
        self.record("diff-hygiene", "pass")
        deliver.commit(runs.load_run(self.wt), "[unit-tests] Add more tests", "body")
        self.assertEqual(
            sorted(git(self.wt, "show", "--name-only", "--format=", "HEAD").split()),
            ["src/new_file.c", "tests/unit/switch_utils.c"])

    def test_report_snapshot(self):
        run = runs.load_run(self.wt)
        run["plan"].update(files=["src/switch_utils.c"], summary="Fix utils.",
                           context=["AGENTS.md", "man/1.architecture/06-c-runtime.md"],
                           acceptance=["utils test passes"])
        runs.save_run(run)
        self.select(["diff-hygiene", "build", "unit"], {"sip-runtime": "not requested in plan"})
        self.record("diff-hygiene", "pass")
        self.record("build", "pass")
        evidence.save_record(self.sd, Record(gate="unit", status="not_run", iteration=1,
                                             reason="no related tests"))
        summary, text = deliver.report(runs.load_run(self.wt))
        self.assertFalse(summary["complete"])
        self.assertIn("**Outcome:** NOT COMPLETED", text)
        self.assertIn("| unit | yes | not_run | no related tests |", text)
        self.assertIn("| sip-runtime | no | not_run | not requested in plan | |", text)
        self.assertIn("- src/switch_utils.c", text)
        self.assertIn("- utils test passes", text)
        self.assertIn("- man/1.architecture/06-c-runtime.md", text)
        self.assertIn(f"branch -D {run['branch']}", text)
        self.assertIn("worktree remove --force", text)
        self.assertTrue((self.sd / "report.md").is_file())
        self.assertTrue((self.sd / "summary.json").is_file())

    def test_cli_summary_exit_code(self):
        self.select(["diff-hygiene"])
        self.record("diff-hygiene", "fail")
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(cli.main(["summary", "--worktree", str(self.wt)]), 1)


if __name__ == "__main__":
    unittest.main()
