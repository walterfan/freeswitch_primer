import contextlib
import io
import unittest
from pathlib import Path
from unittest import mock

# isort: off
from helpers import PathPatch, TempRepoCase, fake_bin, git
# isort: on
from fs_agent import cli, evidence, gates, runs, select


class HygieneTest(TempRepoCase):
    def setUp(self):
        super().setUp()
        self.run = self.start_run()
        self.wt = Path(self.run["worktree"])
        self.plan(["src/switch_utils.c"])

    def plan(self, files):
        self.run["plan"]["files"] = files
        runs.save_run(self.run)

    def hygiene(self):
        # Keep clang-format out of these tests; it has its own test below.
        with mock.patch.object(gates, "_clang_format", return_value=("", None)):
            return gates.gate_hygiene(gates.Context(runs.load_run(self.wt), 1))

    def test_clean_change_passes(self):
        (self.wt / "src/switch_utils.c").write_text("int a;\n\tint b;\n")
        rec = self.hygiene()
        self.assertEqual(rec.status, "pass", rec.reason)

    def test_no_plan_fails(self):
        self.plan([])
        (self.wt / "src/switch_utils.c").write_text("int a2;\n")
        self.assertIn("no plan recorded", self.hygiene().reason)

    def test_unplanned_file(self):
        (self.wt / "README").write_text("changed\n")
        rec = self.hygiene()
        self.assertEqual(rec.status, "fail")
        self.assertIn("out of plan scope: README", rec.reason)

    def test_directory_plan_entry(self):
        self.plan(["src/"])
        (self.wt / "src/switch_utils.c").write_text("int z;\n")
        self.assertEqual(self.hygiene().status, "pass")

    def test_trailing_whitespace_and_space_before_tab(self):
        (self.wt / "src/switch_utils.c").write_text("int a;  \n \tint b;\n")
        rec = self.hygiene()
        self.assertIn("trailing whitespace: src/switch_utils.c:1", rec.reason)
        self.assertIn("space before tab in indent: src/switch_utils.c:2", rec.reason)

    def test_new_untracked_file_checked(self):
        self.plan(["src/"])
        (self.wt / "src/new.c").write_text("int n; \n")
        self.assertIn("trailing whitespace: src/new.c:1", self.hygiene().reason)

    def test_conf_vanilla_new_file(self):
        self.plan(["conf/"])
        (self.wt / "conf/vanilla/autoload_configs").mkdir(parents=True)
        (self.wt / "conf/vanilla/autoload_configs/mod_x.conf.xml").write_text("<x/>\n")
        self.assertIn("new file under conf/vanilla", self.hygiene().reason)

    def test_conf_vanilla_edit_allowed_if_planned(self):
        self.plan(["conf/vanilla/vars.xml"])
        (self.wt / "conf/vanilla/vars.xml").write_text("<y/>\n")
        self.assertEqual(self.hygiene().status, "pass")

    def test_build_file_not_in_plan(self):
        self.plan(["src/", "tests/unit/"])
        (self.wt / "tests/unit/Makefile.am").write_text("noinst_PROGRAMS = x\n")
        self.assertIn("build-system file changed but not named in plan", self.hygiene().reason)
        self.plan(["src/", "tests/unit/Makefile.am"])
        self.assertEqual(self.hygiene().status, "pass")

    def test_secret_not_echoed(self):
        token = "ghp_" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8"
        (self.wt / "src/switch_utils.c").write_text(f'const char *t = "{token}";\n')
        rec = self.hygiene()
        self.assertIn("possible secret (github-token): src/switch_utils.c:1", rec.reason)
        self.assertNotIn(token, rec.reason)
        self.assertNotIn(token, rec.log_excerpt)
        self.assertNotIn(token, str(rec.details))

    def test_clang_format_runs_on_changed_lines(self):
        if not (gates.shutil.which("git-clang-format") and gates.shutil.which("clang-format")):
            self.skipTest("clang-format not installed")
        (self.wt / ".clang-format").write_text("BasedOnStyle: LLVM\nUseTab: Never\n")
        git(self.wt, "add", ".clang-format")
        git(self.wt, "commit", "-q", "-m", "fmt")
        self.run["base"] = git(self.wt, "rev-parse", "HEAD")
        runs.save_run(self.run)
        (self.wt / "src/switch_utils.c").write_text("int   a  =1;\n")
        rec = gates.gate_hygiene(gates.Context(runs.load_run(self.wt), 1))
        self.assertIn("clang-format differs", rec.reason)
        (self.wt / "src/switch_utils.c").write_text("int a = 1;\n")
        rec = gates.gate_hygiene(gates.Context(runs.load_run(self.wt), 1))
        self.assertEqual(rec.status, "pass", rec.reason)


class SelectionTest(TempRepoCase):
    def sel(self, changed, extra=None):
        return select.select(self.checkout, changed, extra)

    def test_core_file_same_name(self):
        s = self.sel(["src/switch_utils.c"])
        self.assertEqual(s.build_targets, [(".", "libfreeswitch.la")])
        self.assertEqual([t.id for t in s.tests], ["tests/unit/switch_utils"])

    def test_core_prefix_match(self):
        s = self.sel(["src/switch_ivr_bridge.c"])
        self.assertEqual([t.id for t in s.tests],
                         ["tests/unit/switch_ivr_originate", "tests/unit/switch_ivr_play_say"])

    def test_header(self):
        s = self.sel(["src/include/switch_core_media.h"])
        self.assertEqual(s.build_targets, [(".", "libfreeswitch.la")])
        self.assertEqual([t.id for t in s.tests], ["tests/unit/switch_core_media"])

    def test_module_only(self):
        s = self.sel(["src/mod/endpoints/mod_sofia/sofia.c"])
        self.assertEqual(s.build_targets, [("src/mod/endpoints/mod_sofia", "all")])
        self.assertEqual([t.id for t in s.tests], [
            "src/mod/endpoints/mod_sofia/test/test_603plus",
            "src/mod/endpoints/mod_sofia/test/test_nuafail",
            "src/mod/endpoints/mod_sofia/test/test_sofia_funcs.sh"])

    def test_new_unit_test(self):
        s = self.sel(["tests/unit/switch_utils.c", "tests/unit/Makefile.am"])
        self.assertEqual(s.build_targets, [("tests/unit", "switch_utils")])
        self.assertEqual([t.id for t in s.tests], ["tests/unit/switch_utils"])

    def test_unlisted_unit_test_noted(self):
        s = self.sel(["tests/unit/switch_newthing.c"])
        self.assertTrue(any("not listed" in n for n in s.notes))
        self.assertEqual(s.tests, [])

    def test_docs_only(self):
        s = self.sel(["docs/README.md", "README.md"])
        self.assertEqual(s.build_targets, [])
        self.assertEqual(s.tests, [])
        self.assertTrue(all("documentation" in n for n in s.notes))

    def test_conditional_program_parsed(self):
        self.assertIn("switch_rtp_pcap", select.unit_tests(self.checkout))
        self.assertNotIn("$(noinst_PROGRAMS)", select.unit_tests(self.checkout))

    def test_extra_tests(self):
        s = self.sel([], ["switch_hash", "src/mod/endpoints/mod_sofia/test/test_nuafail"])
        ids = [t.id for t in s.tests]
        self.assertIn("tests/unit/switch_hash", ids)
        self.assertIn("src/mod/endpoints/mod_sofia/test/test_nuafail", ids)
        t = next(t for t in s.tests if "nuafail" in t.id)
        self.assertEqual((t.directory, t.name), ("src/mod/endpoints/mod_sofia",
                                                 "test/test_nuafail"))


class FakeBuildCase(TempRepoCase):
    """A worktree that looks configured and built for the lab prefix."""

    def setUp(self):
        super().setUp()
        self.run = self.start_run()
        self.wt = Path(self.run["worktree"])
        self.run["plan"]["files"] = ["src/", "tests/unit/"]
        runs.save_run(self.run)
        (self.wt / "config.status").write_text("")
        (self.wt / "Makefile").write_text(f"prefix = {self.lab_prefix}\n")
        (self.wt / ".libs").mkdir()
        (self.wt / ".libs" / "libfreeswitch.dylib").write_text("")
        # Ignore the fake build products like a real tree's .gitignore does.
        (self.wt / ".git_info_exclude").write_text("")
        git_dir = Path(git(self.wt, "rev-parse", "--git-common-dir"))
        if not git_dir.is_absolute():
            git_dir = self.wt / git_dir
        (git_dir / "info").mkdir(exist_ok=True)
        (git_dir / "info" / "exclude").write_text(
            "config.status\nMakefile\n.libs/\n.git_info_exclude\nswitch_utils\n*.log\n")
        self.bin = self.tmp / "bin"
        self.log = self.tmp / "make.log"

    def make_script(self, body):
        fake_bin(self.bin, "make", f'echo "make $@ in $(pwd)" >> {self.log}\n{body}')

    def ctx(self):
        return gates.Context(runs.load_run(self.wt), 1)


class BuildUnitGateTest(FakeBuildCase):
    def test_build_targets_only_module(self):
        self.make_script("exit 0\n")
        (self.wt / "src/mod/endpoints/mod_sofia/mod_sofia.c").write_text("int c2;\n")
        ctx = self.ctx()
        with PathPatch(self.bin):
            rec = gates.gate_build(ctx, gates.selection_for(ctx))
        self.assertEqual(rec.status, "pass", rec.reason)
        calls = self.log.read_text().splitlines()
        self.assertEqual(len(calls), 1)
        self.assertTrue(calls[0].endswith("src/mod/endpoints/mod_sofia"))

    def test_build_failure_reports_warnings_and_fails(self):
        self.make_script('echo "src/switch_utils.c:1:5: warning: unused x"\n'
                         'echo "src/switch_utils.c:2:1: error: boom"; exit 2\n')
        (self.wt / "src/switch_utils.c").write_text("int a;\nbad\n")
        ctx = self.ctx()
        with PathPatch(self.bin):
            rec = gates.gate_build(ctx, gates.selection_for(ctx))
        self.assertEqual(rec.status, "fail")
        self.assertEqual(rec.details["warnings_in_changed_files"],
                         ["src/switch_utils.c:1: unused x"])
        self.assertIn("error: boom", rec.log_excerpt)

    def test_initial_build_failure_outside_change_continues(self):
        (self.wt / ".libs" / "libfreeswitch.dylib").unlink()
        self.make_script(
            'if [ "$#" = 1 ]; then mkdir -p .libs; : > .libs/libfreeswitch.dylib; '
            'echo "/opt/homebrew/include/libavformat/avformat.h:1083:5: error: anon"; '
            'echo "make[3]: *** [mod_av-all] Error 1"; echo "make: *** [all] Error 2"; '
            'exit 2; fi; exit 0\n')
        (self.wt / "src/switch_utils.c").write_text("int q2;\n")
        ctx = self.ctx()
        with PathPatch(self.bin):
            rec = gates.gate_build(ctx, gates.selection_for(ctx))
        self.assertEqual(rec.status, "pass", rec.reason)
        note = rec.details["initial_full_build"]
        self.assertEqual(note["failed_targets"], ["mod_av"])
        self.assertEqual(len(self.log.read_text().splitlines()), 2)  # full + targeted

    def test_initial_build_failure_on_changed_file_fails(self):
        (self.wt / ".libs" / "libfreeswitch.dylib").unlink()
        self.make_script(
            'mkdir -p .libs; : > .libs/libfreeswitch.dylib; '
            'echo "src/switch_utils.c:3:1: error: boom"; exit 2\n')
        (self.wt / "src/switch_utils.c").write_text("int q3;\n")
        ctx = self.ctx()
        with PathPatch(self.bin):
            rec = gates.gate_build(ctx, gates.selection_for(ctx))
        self.assertEqual((rec.status, rec.reason), ("fail", "initial full build failed"))

    def test_initial_build_failure_before_core_fails(self):
        (self.wt / ".libs" / "libfreeswitch.dylib").unlink()
        self.make_script('echo "libs/apr/x.c:1:1: error: nope"; exit 2\n')
        (self.wt / "src/switch_utils.c").write_text("int q4;\n")
        ctx = self.ctx()
        with PathPatch(self.bin):
            rec = gates.gate_build(ctx, gates.selection_for(ctx))
        self.assertEqual(rec.status, "fail")

    def test_unconfigured_tree_is_not_run(self):
        (self.wt / "config.status").unlink()
        (self.wt / "src/switch_utils.c").write_text("int q;\n")
        fake_bin(self.bin, "configure-fail", "exit 1\n")
        (self.wt / "configure").write_text("#!/bin/sh\necho 'missing openssl'; exit 1\n")
        (self.wt / "configure").chmod(0o755)
        ctx = self.ctx()
        rec = gates.gate_build(ctx, gates.selection_for(ctx))
        self.assertEqual(rec.status, "not_run")
        self.assertIn("configure failed", rec.reason)
        self.assertTrue(rec.details["rerun"][0].startswith("./configure --prefix="))

    def test_wrong_prefix_refused(self):
        (self.wt / "Makefile").write_text("prefix = /Users/someone/fs\n")
        (self.wt / "src/switch_utils.c").write_text("int q;\n")
        ctx = self.ctx()
        rec = gates.gate_build(ctx, gates.selection_for(ctx))
        self.assertEqual(rec.status, "not_run")
        self.assertIn("expected lab prefix", rec.reason)

    def test_unit_builds_and_runs_selected(self):
        self.make_script('if [ "$1" = switch_utils ]; then printf "#!/bin/sh\\necho ok\\n" '
                         '> switch_utils; chmod +x switch_utils; fi; exit 0\n')
        (self.wt / "src/switch_utils.c").write_text("int z;\n")
        ctx = self.ctx()
        with PathPatch(self.bin):
            rec = gates.gate_unit(ctx, gates.selection_for(ctx))
        self.assertEqual(rec.status, "pass", rec.log_excerpt)
        self.assertEqual(rec.details["outcomes"], {"tests/unit/switch_utils": "pass"})

    def test_unit_failure(self):
        self.make_script('printf "#!/bin/sh\\necho FAIL; exit 1\\n" > switch_utils; '
                         'chmod +x switch_utils\n')
        (self.wt / "src/switch_utils.c").write_text("int z;\n")
        ctx = self.ctx()
        with PathPatch(self.bin):
            rec = gates.gate_unit(ctx, gates.selection_for(ctx))
        self.assertEqual(rec.status, "fail")
        self.assertIn("tests/unit/switch_utils", rec.reason)

    def test_no_related_tests(self):
        (self.wt / "README").write_text("x\n")
        ctx = self.ctx()
        rec = gates.gate_unit(ctx, gates.selection_for(ctx))
        self.assertEqual((rec.status, rec.reason), ("not_run", "no related tests"))
        self.assertTrue(rec.details["coverage_gap"])


class BuildProductsTest(FakeBuildCase):
    def test_products_excluded_from_changes_fingerprint_and_commit(self):
        # A tracked generated file (like a committed libtool wrapper) and an
        # unignored artifact, both written by the build.
        (self.wt / "tests/unit/wrapper").write_text("old\n")
        git(self.wt, "add", "tests/unit/wrapper")
        git(self.wt, "commit", "-q", "-m", "tracked artifact")
        run = runs.load_run(self.wt)
        run["base"] = git(self.wt, "rev-parse", "HEAD")
        runs.save_run(run)
        self.make_script(f'echo regenerated > {self.wt}/tests/unit/wrapper; '
                         f'echo bin > {self.wt}/src/artifact.bin; exit 0\n')
        (self.wt / "src/switch_utils.c").write_text("int z;\n")
        ctx = self.ctx()
        fp_before = ctx.fingerprint
        with PathPatch(self.bin):
            rec = gates.gate_build(ctx, gates.selection_for(ctx))
        self.assertEqual(rec.status, "pass", rec.reason)
        self.assertEqual(runs.build_products(self.wt), {"tests/unit/wrapper", "src/artifact.bin"})
        self.assertEqual(runs.changed_files(self.wt, run["base"]), ["src/switch_utils.c"])
        self.assertEqual(runs.fingerprint(self.wt, run["base"]), fp_before)
        with mock.patch.object(gates, "_clang_format", return_value=("", None)):
            hyg = gates.gate_hygiene(self.ctx())
        self.assertEqual(hyg.status, "pass", hyg.reason)

        from fs_agent import deliver
        for g in ("diff-hygiene", "build"):
            evidence.save_record(runs.state_dir(self.wt), evidence.Record(
                gate=g, status="pass", iteration=1, fingerprint=fp_before))
        evidence.save_selection(runs.state_dir(self.wt), 1, {"required": ["diff-hygiene",
                                                                          "build"]})
        git(self.wt, "config", "commit.gpgsign", "false")
        deliver.commit(runs.load_run(self.wt), "[core] Fix utils", "body")
        committed = git(self.wt, "show", "--name-only", "--format=", "HEAD").splitlines()
        self.assertEqual(committed, ["src/switch_utils.c"])


class AutoAndBudgetTest(FakeBuildCase):
    def cli(self, *args):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            code = cli.main(list(args))
        return code, out.getvalue()

    def test_auto_iteration_pass_then_budget_stop(self):
        self.make_script('if [ "$1" = switch_utils ]; then printf "#!/bin/sh\\nexit 0\\n" '
                         '> switch_utils; chmod +x switch_utils; fi; exit 0\n')
        (self.wt / "src/switch_utils.c").write_text("int z;\n")
        with PathPatch(self.bin), mock.patch.object(gates, "_clang_format",
                                                    return_value=("", None)):
            code, out = self.cli("gate", "auto", "--worktree", str(self.wt))
        self.assertEqual(code, 0, out)
        s = evidence.summarize(runs.state_dir(self.wt))
        self.assertTrue(s["complete"])
        self.assertEqual(s["required"], ["diff-hygiene", "build", "unit"])
        self.assertEqual(s["skipped"]["sip-runtime"], "not requested in plan")

        run = runs.load_run(self.wt)
        run["state"]["iteration"] = run["budget"]["max_iterations"]
        runs.save_run(run)
        code, out = self.cli("gate", "auto", "--worktree", str(self.wt))
        self.assertEqual(code, 4)
        self.assertIn("STOP", out)
        self.assertIn("iteration budget", runs.load_run(self.wt)["state"]["stop_reason"])

    def test_repeated_failure_stops_early(self):
        self.make_script('echo "src/switch_utils.c:2:1: error: boom"; exit 2\n')
        (self.wt / "src/switch_utils.c").write_text("int z;\n")
        codes = []
        with PathPatch(self.bin), mock.patch.object(gates, "_clang_format",
                                                    return_value=("", None)):
            for _ in range(3):
                codes.append(self.cli("gate", "auto", "--worktree", str(self.wt))[0])
        self.assertEqual(codes, [1, 1, 4])
        run = runs.load_run(self.wt)
        self.assertIn("stuck", run["state"]["stop_reason"])
        # unit was not run because build failed
        rec = evidence.latest_records(runs.state_dir(self.wt))["unit"][0]
        self.assertEqual(rec["status"], "not_run")


if __name__ == "__main__":
    unittest.main()
