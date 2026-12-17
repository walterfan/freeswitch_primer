"""TUI model, actions and a pty smoke test (no real FreeSWITCH needed)."""

from __future__ import annotations

import os
import select
import subprocess
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

# isort: off
from helpers import AGENT_ROOT, TempRepoCase  # noqa: F401  (sets sys.path)
# isort: on
from fs_agent import evidence, execute, runs, tui
from fs_agent.evidence import Record


class TextTest(unittest.TestCase):
    def test_clean_drops_escape_sequences(self):
        self.assertEqual(tui.clean("a\x1b[31mb\x07\tc"), "a?[31mb?    c")

    def test_fit_counts_wide_characters(self):
        self.assertEqual(tui.fit("abc", 5), "abc")
        self.assertEqual(tui.fit("abcdef", 4), "abc…")
        self.assertEqual(tui.fit("为单元测试", 6), "为单…")
        self.assertEqual(tui.fit("x", 0), "")

    def test_outcome(self):
        st = {"iteration": 1}
        self.assertEqual(tui.outcome({"committed": "abc", "state": st}, {}), "committed")
        self.assertEqual(tui.outcome({"state": {**st, "stop_reason": "stuck"}}, {}), "stopped")
        self.assertEqual(tui.outcome({"state": st}, {"complete": True}), "pass")
        self.assertEqual(tui.outcome({"state": st}, {"stale": ["build"]}), "stale")
        self.assertEqual(tui.outcome({"state": st}, {"failing": ["unit"]}), "fail")
        self.assertEqual(tui.outcome({"state": {"iteration": 0}}, {}), "new")


class FakeJob:
    instances: list[FakeJob] = []

    def __init__(self, label, argv, worktree, on_done=None):
        self.label, self.argv, self.worktree, self.on_done = label, argv, worktree, on_done
        self.returncode = None
        self.lines = []
        self.cancelled = False
        FakeJob.instances.append(self)

    def start(self):
        return self

    @property
    def running(self):
        return self.returncode is None

    def finish(self, code=0):
        self.returncode = code
        self.on_done(self)

    def cancel(self):
        self.cancelled = True

    def elapsed(self):
        return "00:01"


class AppTest(TempRepoCase):
    def setUp(self):
        super().setUp()
        FakeJob.instances = []
        self.run = self.start_run()
        self.wt = Path(self.run["worktree"])
        self.sd = runs.state_dir(self.wt)

    def record(self, gate, status, reason="", log=""):
        fp = runs.fingerprint(self.wt, self.run["base"])
        evidence.save_record(self.sd, Record(gate=gate, status=status, iteration=1,
                                             reason=reason, fingerprint=fp, log_excerpt=log,
                                             base=self.run["base"], details={"k": "v"}))

    def all_pass(self):
        evidence.save_selection(self.sd, 1, {"required": ["diff-hygiene", "build"],
                                             "skipped": {"sip-runtime": "not requested"}})
        self.record("diff-hygiene", "pass")
        self.record("build", "pass")
        run = runs.load_run(self.wt)
        run["state"]["iteration"] = 1
        runs.save_run(run)

    def app(self):
        return tui.App(self.wt_root, job_factory=FakeJob)

    def keys(self, app, text):
        for ch in text:
            app.handle_key(ch)

    def test_discovers_runs_and_gate_rows(self):
        self.all_pass()
        app = self.app()
        self.assertEqual([v.run_id for v in app.views], [self.run["run_id"]])
        self.assertEqual(app.current.outcome, "pass")
        rows = app.rows()
        self.assertEqual([r["gate"] for r in rows], ["diff-hygiene", "build", "sip-runtime"])
        self.assertEqual(rows[2]["status"], "skipped")
        # Code changed after the gates ran: the selected run shows them stale.
        (self.wt / "src" / "switch_utils.c").write_text("int later;\n")
        app.refresh()
        self.assertEqual(app.current.outcome, "stale")
        self.assertEqual({r["status"] for r in app.rows()[:2]}, {"stale"})

    def test_missing_root_and_broken_run(self):
        self.assertEqual(tui.discover_runs(self.tmp / "nope"), [])
        (runs.run_file(self.wt)).write_text("{broken")
        views = tui.discover_runs(self.wt_root)
        self.assertEqual(views[0].outcome, "error")
        self.assertTrue(tui.header_lines(views[0])[1].startswith("Error:"))

    def test_gate_actions_build_cli_argv_and_refuse_when_busy(self):
        app = self.app()
        app.handle_key("g")
        job = FakeJob.instances[-1]
        self.assertEqual(job.argv[1:], [str(tui.BIN), "gate", "auto", "--worktree", str(self.wt)])
        app.handle_key("B")
        self.assertEqual(len(FakeJob.instances), 1)
        self.assertIn("busy", app.message)
        job.finish(0)
        app.handle_key("B")
        self.assertEqual(FakeJob.instances[-1].argv[2:4], ["gate", "build"])

    def test_evidence_pager(self):
        self.all_pass()
        self.record("build", "fail", reason="make failed", log="error: boom")
        app = self.app()
        self.keys(app, "\t\n")  # focus the gates pane, open the first row
        self.assertIn("evidence: diff-hygiene", app.pager.title)
        app.handle_key("q")
        self.keys(app, "j\n")
        text = "\n".join(app.pager.lines)
        self.assertIn("make failed", text)
        self.assertIn("error: boom", text)
        self.assertIn('"k": "v"', text)

    def test_commit_refused_until_complete_then_prompts(self):
        app = self.app()
        app.handle_key("c")
        self.assertIsNone(app.prompt)
        self.assertIn("every required gate", app.message)
        self.all_pass()
        app.refresh()
        app.handle_key("c")
        self.keys(app, "[core] Fix utils\n")
        self.keys(app, "Why.\n")
        self.assertIn("[y/N]", app.prompt.label)
        self.keys(app, "y\n")
        argv = FakeJob.instances[-1].argv
        self.assertEqual(argv[2:7], ["commit", "--subject", "[core] Fix utils", "--body", "Why."])

    def test_commit_cancel_paths(self):
        self.all_pass()
        app = self.app()
        app.handle_key("c")
        app.handle_key("\x1b")
        self.assertIsNone(app.prompt)
        app.handle_key("c")
        self.keys(app, "[core] Fix utils\nWhy.\nn\n")
        self.assertEqual(FakeJob.instances, [])

    def test_discard_needs_exact_run_id(self):
        app = self.app()
        app.handle_key("D")
        self.keys(app, "yes\n")
        self.assertEqual(FakeJob.instances, [])
        self.assertIn("did not match", app.message)
        app.handle_key("D")
        self.keys(app, self.run["run_id"] + "\n")
        self.assertEqual(FakeJob.instances[-1].argv[2], "discard")

    def test_quit_with_running_job_asks_and_cancels(self):
        app = self.app()
        app.handle_key("g")
        app.handle_key("q")
        self.assertFalse(app.quit)
        self.keys(app, "y\n")
        self.assertTrue(app.quit)
        self.assertTrue(FakeJob.instances[-1].cancelled)

    def test_report_and_diff_views(self):
        self.all_pass()
        (self.wt / "src" / "switch_utils.c").write_text("int fixed;\n")
        app = self.app()
        app.handle_key("r")
        self.assertIn("# fs-agent report", app.pager.lines[0])
        app.handle_key("q")
        app.handle_key("v")
        self.assertIn("+int fixed;", app.pager.lines)
        app.handle_key("G")
        self.assertEqual(app.pager.top, len(app.pager.lines) - 1)


class JobTest(unittest.TestCase):
    def test_collects_cleaned_output_and_exit_code(self):
        done = []
        job = tui.Job("t", [sys.executable, "-c", "print('a\\x1b[31m'); raise SystemExit(3)"],
                      Path("."), done.append).start()
        deadline = time.time() + 10
        while job.running and time.time() < deadline:
            time.sleep(0.05)
        self.assertEqual(job.returncode, 3)
        self.assertIn("a?[31m", job.lines)
        self.assertEqual(done, [job])


class InterruptTest(unittest.TestCase):
    def test_keyboard_interrupt_kills_child_group(self):
        pids = []
        real = execute.subprocess.Popen

        class Interrupting(real):
            calls = 0

            def communicate(self, *a, **kw):
                Interrupting.calls += 1
                if Interrupting.calls == 1:
                    pids.append(self.pid)
                    raise KeyboardInterrupt
                return super().communicate(*a, **kw)

        with mock.patch.object(execute.subprocess, "Popen", Interrupting):
            with self.assertRaises(KeyboardInterrupt):
                execute.run(["sleep", "30"], cwd=".", timeout=60)
        with self.assertRaises(ProcessLookupError):
            os.kill(pids[0], 0)


@unittest.skipUnless(sys.platform != "win32", "needs a pty")
class PtySmokeTest(TempRepoCase):
    def test_tui_starts_shows_help_and_quits(self):
        import pty
        self.start_run(task="为 switch_utils 补测试")
        pid, fd = pty.fork()
        if pid == 0:  # child
            os.environ.update(TERM="xterm-256color", LINES="30", COLUMNS="120")
            os.execv(sys.executable, [sys.executable, str(tui.BIN), "tui",
                                      "--worktree-root", str(self.wt_root)])
        out = b""

        def read_for(seconds):
            nonlocal out
            end = time.time() + seconds
            while time.time() < end:
                r, _, _ = select.select([fd], [], [], 0.1)
                if r:
                    try:
                        out += os.read(fd, 65536)
                    except OSError:
                        return

        read_for(2)
        os.write(fd, b"?")
        read_for(1)
        os.write(fd, b"q")
        read_for(0.5)
        os.write(fd, b"q")
        read_for(1.5)
        _, status = os.waitpid(pid, 0)
        os.close(fd)
        text = out.decode("utf-8", errors="replace")
        self.assertEqual(os.waitstatus_to_exitcode(status), 0, text[-2000:])
        self.assertIn("fs-agent", text)
        self.assertIn("new", text)
        self.assertIn("Every action runs", text)

    def test_refuses_without_terminal(self):
        proc = subprocess.run([sys.executable, str(tui.BIN), "tui", "--worktree-root",
                               str(self.wt_root)], capture_output=True, text=True,
                              stdin=subprocess.DEVNULL)
        self.assertEqual(proc.returncode, 2)
        self.assertIn("interactive terminal", proc.stderr)


if __name__ == "__main__":
    unittest.main()
