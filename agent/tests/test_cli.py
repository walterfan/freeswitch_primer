import contextlib
import io
import subprocess
import sys
import unittest

# isort: off
from helpers import AGENT_ROOT
# isort: on
from fs_agent import cli


class CliTest(unittest.TestCase):
    def test_help_lists_all_subcommands(self):
        out = subprocess.run([sys.executable, str(AGENT_ROOT / "bin" / "fs-agent"), "--help"],
                             capture_output=True, text=True, check=True).stdout
        for name in ("start", "plan", "gate", "summary", "commit", "discard"):
            self.assertIn(name, out)

    def test_missing_task_is_usage_error(self):
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as cm:
            cli.main(["start", "--checkout", "/nonexistent"])
        self.assertEqual(cm.exception.code, 2)

    def test_bad_checkout_returns_usage_code(self):
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            code = cli.main(["start", "--checkout", "/nonexistent/fs", "--task", "x"])
        self.assertEqual(code, 2)
        self.assertIn("does not exist", err.getvalue())

    def test_budget_bounds(self):
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            code = cli.main(["start", "--checkout", "/nonexistent", "--task", "x",
                             "--max-iterations", "0"])
        self.assertEqual(code, 2)


if __name__ == "__main__":
    unittest.main()
