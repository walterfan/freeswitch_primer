import contextlib
import io
import stat
import subprocess
import unittest
from pathlib import Path

# isort: off
from helpers import CONFIG_LOG, TempRepoCase, git
# isort: on
from fs_agent import cli, configure, runs


class StartTest(TempRepoCase):
    def test_wrong_path(self):
        with self.assertRaisesRegex(runs.RunError, "does not exist"):
            runs.validate_checkout(self.tmp / "nope")

    def test_not_git(self):
        d = self.tmp / "plain"
        (d / "src").mkdir(parents=True)
        (d / "src" / "switch.c").write_text("")
        with self.assertRaisesRegex(runs.RunError, "not a git repository"):
            runs.validate_checkout(d)

    def test_not_freeswitch(self):
        d = self.tmp / "other"
        d.mkdir()
        git(d, "init", "-q")
        with self.assertRaisesRegex(runs.RunError, "not a FreeSWITCH tree"):
            runs.validate_checkout(d)

    def test_start_creates_worktree_and_branch_from_head_commit(self):
        run = self.start_run("Fix SDP parsing in mod_sofia!")
        wt = Path(run["worktree"])
        self.assertEqual(run["branch"], "agent/20261204-fix-sdp-parsing-in-mod-sofia")
        self.assertEqual(wt.parent, self.wt_root)
        self.assertEqual(git(wt, "branch", "--show-current"), run["branch"])
        self.assertEqual(run["base"], git(self.checkout, "rev-parse", "HEAD"))
        self.assertEqual(run["budget"], runs.DEFAULT_BUDGET)
        self.assertTrue(runs.run_file(wt).is_file())

    def test_branch_collision_gets_unique_name(self):
        git(self.checkout, "branch", "agent/20261204-fix-the-thing")
        before = git(self.checkout, "rev-parse", "agent/20261204-fix-the-thing")
        run = self.start_run()
        self.assertEqual(run["branch"], "agent/20261204-fix-the-thing-2")
        self.assertEqual(git(self.checkout, "rev-parse", "agent/20261204-fix-the-thing"), before)
        run3 = self.start_run()
        self.assertEqual(run3["branch"], "agent/20261204-fix-the-thing-3")

    def test_dirty_checkout_is_untouched(self):
        (self.checkout / "README").write_text("local edit\n")
        (self.checkout / "scratch.txt").write_text("mine\n")
        before = self.snapshot()
        run = self.start_run()
        (Path(run["worktree"]) / "src" / "switch_utils.c").write_text("int changed;\n")
        self.assertEqual(self.snapshot(), before)
        # The worktree starts from the base commit, not the dirty working tree.
        self.assertEqual((Path(run["worktree"]) / "README").read_text(), "fs\n")

    def test_worktree_root_inside_checkout_refused(self):
        with self.assertRaisesRegex(runs.RunError, "inside the checkout"):
            runs.start(self.checkout, "t", worktree_root=self.checkout / "wt",
                       lab_prefix=self.lab_prefix, openssl_prefix=None)

    def test_cli_refuses_checkout_prefix_as_lab_prefix(self):
        err = io.StringIO()
        with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
            code = cli.main(["start", "--checkout", str(self.checkout), "--task", "t",
                             "--worktree-root", str(self.wt_root),
                             "--lab-prefix", self.home_prefix, "--openssl-prefix", "none"])
        self.assertEqual(code, 2)
        self.assertIn("own install prefix", err.getvalue())
        self.assertFalse(self.wt_root.exists())


class ProtectionTest(TempRepoCase):
    def test_state_dir_private_and_ignored(self):
        run = self.start_run()
        wt = Path(run["worktree"])
        sd = runs.state_dir(wt)
        self.assertEqual(stat.S_IMODE(sd.stat().st_mode), 0o700)
        self.assertEqual(git(wt, "status", "--porcelain", "--untracked-files=all"), "")
        self.assertEqual(stat.S_IMODE(runs.run_file(wt).stat().st_mode), 0o600)

    def test_checkout_shared_config_only_gets_branch_scoped_entry(self):
        before = git(self.checkout, "config", "--list", "--local").splitlines()
        run = self.start_run()
        after = git(self.checkout, "config", "--list", "--local").splitlines()
        added = [ln for ln in after if ln not in before]
        self.assertEqual(added, [f"branch.{run['branch']}.pushremote={runs.NO_PUSH_REMOTE}"])
        runs.discard(Path(run["worktree"]))
        self.assertEqual(git(self.checkout, "config", "--list", "--local").splitlines(), before)

    def test_bare_push_fails_in_worktree(self):
        remote = self.tmp / "remote.git"
        git(self.tmp, "init", "-q", "--bare", str(remote))
        git(self.checkout, "remote", "add", "origin", str(remote))
        run = self.start_run()
        wt = Path(run["worktree"])
        proc = subprocess.run(["git", "-C", str(wt), "push"], capture_output=True, text=True)
        self.assertNotEqual(proc.returncode, 0)
        self.assertEqual(git(remote, "for-each-ref"), "")


class ConfigureTest(unittest.TestCase):
    LOG = CONFIG_LOG.format(prefix="/Users/me/fs")

    def test_parse_drops_recheck_flags(self):
        args = configure.parse_config_log(self.LOG)
        self.assertNotIn("--no-create", args)
        self.assertFalse(any(a.startswith("CONFIGURE_") for a in args), args)
        self.assertEqual(args, ["--prefix=/Users/me/fs", "--disable-fhs",
                                "--with-modinstdir=/Users/me/fs/mod"])

    def test_rewrite_prefix(self):
        args = configure.rewrite_prefix(configure.parse_config_log(self.LOG),
                                        "/Users/me/fs-agent")
        self.assertEqual(args[:2], ["--prefix=/Users/me/fs-agent",
                                    "--with-modinstdir=/Users/me/fs-agent/mod"])
        joined = " ".join(args)
        self.assertNotRegex(joined, r"/Users/me/fs(?![-\w])")
        self.assertIn("--disable-fhs", args)

    def test_rewrite_only_whole_path(self):
        args = configure.rewrite_prefix(
            ["--prefix=/opt/fs", "--with-foo=/opt/fs/lib", "--with-bar=/opt/fsx"], "/lab")
        self.assertIn("--with-foo=/lab/lib", args)
        self.assertIn("--with-bar=/opt/fsx", args)

    def test_pin_openssl_goes_first(self):
        env = configure.pin_openssl("/o3", {"LDFLAGS": "-L/x", "PKG_CONFIG_PATH": "/p"})
        self.assertEqual(env["CPPFLAGS"], "-I/o3/include")
        self.assertEqual(env["LDFLAGS"], "-L/o3/lib -L/x")
        self.assertEqual(env["PKG_CONFIG_PATH"], "/o3/lib/pkgconfig:/p")

    def test_plan_configure_uses_env_not_args(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "config.log").write_text(self.LOG)
            args, env, source = configure.plan_configure(Path(d), "/lab", "/o3")
        self.assertEqual(source, "config.log")
        self.assertFalse(any(a.startswith("CONFIGURE_") for a in args))
        self.assertTrue(env["CPPFLAGS"].startswith("-I/o3/include"))

    def test_real_config_log_if_present(self):
        log = Path.home() / "workspace/rtc/freeswitch/config.log"
        if not log.is_file():
            self.skipTest("no local upstream config.log")
        args = configure.parse_config_log(log.read_text(errors="replace"))
        prefix = next(a for a in args if a.startswith("--prefix=")).split("=", 1)[1]
        lab = prefix + "-agent"
        out = configure.rewrite_prefix(args, lab)
        for a in out:
            self.assertNotRegex(a, rf"{prefix}(?![-\w])", a)


class ReuseDiscardTest(TempRepoCase):
    def test_discard_restores_checkout(self):
        before = self.snapshot()
        run = self.start_run()
        wt = Path(run["worktree"])
        (wt / "src" / "switch_utils.c").write_text("int x;\n")
        cmds = runs.discard(wt)
        self.assertFalse(wt.exists())
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(len(cmds), 2)

    def test_discard_refuses_unregistered(self):
        run = self.start_run()
        wt = Path(run["worktree"])
        data = runs.load_run(wt)
        data["branch"] = "learn"
        runs.save_run(data)
        with self.assertRaisesRegex(runs.RunError, "non-agent branch"):
            runs.discard(wt)

    def test_reuse_clean_worktree_new_branch(self):
        run = self.start_run("first task")
        wt = Path(run["worktree"])
        (runs.state_dir(wt) / "evidence").mkdir()
        new = runs.reuse(wt, "second task", today="20261204")
        self.assertEqual(new["branch"], "agent/20261204-second-task")
        self.assertEqual(git(wt, "branch", "--show-current"), new["branch"])
        self.assertEqual(new["reused_from"], run["branch"])
        self.assertFalse((runs.state_dir(wt) / "evidence").exists())
        self.assertTrue((runs.state_dir(wt) / "previous").is_dir())

    def test_reuse_dirty_refused(self):
        run = self.start_run()
        wt = Path(run["worktree"])
        (wt / "README").write_text("dirty\n")
        with self.assertRaisesRegex(runs.RunError, "uncommitted"):
            runs.reuse(wt, "next")


if __name__ == "__main__":
    unittest.main()
