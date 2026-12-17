"""Verification gates. Each returns a Record; none needs an LLM to judge it."""

from __future__ import annotations

import ipaddress
import os
import re
import shutil
import socket
import time
from pathlib import Path

from . import execute
from .evidence import Record, read_json, write_json
from .runs import (
    changed_files,
    diff_text,
    fingerprint,
    git,
    record_build_products,
    snapshot,
    untracked_files,
)
from .select import Test, select

PRIMER_ROOT = Path(__file__).resolve().parents[2]

TIMEOUTS = {
    "bootstrap": 1800, "configure": 1800, "full_build": 7200, "build": 1800,
    "test_build": 900, "test": 600, "clang_format": 300, "install": 1800,
    "fs_start": 120, "doctor": 120, "scenario": 300,
}

BUILD_FILES = re.compile(r"(^|/)(configure\.ac|Makefile\.am|[^/]+\.rulesam|modules\.conf\.in)$")
SECRET_PATTERNS = {
    "private-key": re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----"),
    "aws-access-key": re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    "github-token": re.compile(r"\b(ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{36}\b|\bgithub_pat_\w{40,}"),
    "slack-token": re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}"),
    "anthropic-key": re.compile(r"\bsk-ant-[A-Za-z0-9_-]{20,}"),
    "signalwire-token": re.compile(
        r"(?i)signalwire[_-]?(token|pat)\s*[=:]\s*['\"]?[A-Za-z0-9_-]{16,}"),
}
C_SUFFIXES = {".c", ".h", ".cpp", ".cc", ".hpp"}


class Context:
    """What a gate needs: the run, its worktree and the current iteration."""

    def __init__(self, run: dict, iteration: int):
        self.run = run
        self.worktree = Path(run["worktree"])
        self.base = run["base"]
        self.iteration = iteration
        self.changed = changed_files(self.worktree, self.base)
        self.fingerprint = fingerprint(self.worktree, self.base)
        self.head = git(self.worktree, "rev-parse", "HEAD")

    def record(self, gate: str, status: str, reason: str = "", result=None,
               details: dict | None = None, log: str = "") -> Record:
        text = log or (result.output if result else "")
        return Record(
            gate=gate, status=status, reason=reason,
            command=list(result.command) if result else [],
            exit_code=result.exit_code if result else None,
            duration=round(result.duration, 3) if result else 0.0,
            base=self.base, head=self.head, fingerprint=self.fingerprint,
            iteration=self.iteration, log_excerpt=execute.excerpt(text),
            details=details or {},
        )


# --- diff hygiene ---------------------------------------------------------------------

def _in_plan(path: str, planned: list[str]) -> bool:
    return any(path == p or (p.endswith("/") and path.startswith(p)) for p in planned)


def _added_lines(ctx: Context) -> list[tuple[str, int, str]]:
    """(file, line number, text) of every line added relative to base."""
    out: list[tuple[str, int, str]] = []
    diff = diff_text(ctx.worktree, ctx.base, "-U0", "--no-color", "--no-ext-diff")
    current, lineno = None, 0
    for line in diff.splitlines():
        if line.startswith("+++ "):
            current = line[6:] if line.startswith("+++ b/") else None
        elif line.startswith("@@"):
            m = re.search(r"\+(\d+)", line)
            lineno = int(m.group(1)) if m else 0
        elif line.startswith("+") and current:
            out.append((current, lineno, line[1:]))
            lineno += 1
    for rel in untracked_files(ctx.worktree):
        path = ctx.worktree / rel
        if not path.is_file() or path.is_symlink() or path.stat().st_size > 2_000_000:
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        out += [(rel, i, ln) for i, ln in enumerate(text.splitlines(), 1)]
    return out


def gate_hygiene(ctx: Context) -> Record:
    plan = ctx.run["plan"]
    problems: list[str] = []
    planned = plan.get("files", [])
    if not planned:
        problems.append("no plan recorded: run `fs-agent plan --files ...` first")
    untracked = set(untracked_files(ctx.worktree))
    added_status = diff_text(ctx.worktree, ctx.base, "--name-only", "--diff-filter=A")
    added = set(added_status.splitlines()) | untracked
    for path in ctx.changed:
        if planned and not _in_plan(path, planned):
            problems.append(f"out of plan scope: {path}")
        if path.startswith("conf/vanilla/") and path in added:
            problems.append(f"new file under conf/vanilla: {path}")
        # Build files must be named exactly; a directory entry does not cover them.
        if BUILD_FILES.search(path) and path not in planned:
            problems.append(f"build-system file changed but not named in plan: {path}")
    for rel, n, text in _added_lines(ctx):
        if text != text.rstrip():
            problems.append(f"trailing whitespace: {rel}:{n}")
        indent = text[: len(text) - len(text.lstrip(" \t"))]
        if " \t" in indent:
            problems.append(f"space before tab in indent: {rel}:{n}")
        for kind, pattern in SECRET_PATTERNS.items():
            if pattern.search(text):
                problems.append(f"possible secret ({kind}): {rel}:{n}")

    format_note, result = _clang_format(ctx, untracked)
    if format_note:
        problems.append(format_note)
    details = {"changed": ctx.changed, "clang_format": "ran" if result else "skipped"}
    status = "fail" if problems else "pass"
    return ctx.record("diff-hygiene", status, "; ".join(problems[:20]), result=result,
                      details={**details, "problems": problems},
                      log="\n".join(problems) if problems else (result.output if result else ""))


def _clang_format(ctx: Context, untracked: set[str]):
    files = [f for f in ctx.changed if Path(f).suffix in C_SUFFIXES
             and (ctx.worktree / f).is_file()]
    if not files:
        return "", None
    if not (shutil.which("git-clang-format") and shutil.which("clang-format")):
        return "", None
    tracked = [f for f in files if f not in untracked]
    new = [f for f in files if f in untracked]
    result = None
    if tracked:
        result = execute.run(["git", "clang-format", "--diff", ctx.base, "--", *tracked],
                             ctx.worktree, TIMEOUTS["clang_format"])
        out = result.output.strip()
        clean = ("no modified files to format" in out
                 or "did not modify any files" in out or not out)
        if result.timed_out or (result.exit_code not in (0, 1)) or not clean:
            return "clang-format differs on changed lines (git clang-format --diff)", result
    if new:
        result = execute.run(["clang-format", "--style=file", "--dry-run", "-Werror", *new],
                             ctx.worktree, TIMEOUTS["clang_format"])
        if not result.ok:
            return "clang-format differs in new files", result
    return "", result


# --- build ----------------------------------------------------------------------------

def _jobs() -> str:
    return str(os.cpu_count() or 2)


def _prefix_in_makefile(worktree: Path) -> str | None:
    mk = worktree / "Makefile"
    if not mk.is_file():
        return None
    m = re.search(r"^prefix\s*=\s*(\S+)\s*$", mk.read_text(errors="replace"), re.MULTILINE)
    return m.group(1) if m else None


def _libfreeswitch_built(worktree: Path) -> bool:
    return any((worktree / ".libs").glob("libfreeswitch.*")) if (worktree / ".libs").is_dir() \
        else False


def ensure_configured(ctx: Context) -> tuple[bool, str, list]:
    """Bootstrap/configure/full-build the worktree once. Returns (ok, reason, results)."""
    wt, cfg = ctx.worktree, ctx.run["configure"]
    env = cfg.get("env", {})
    results = []
    if not (wt / "config.status").is_file():
        if not (wt / "configure").is_file():
            r = execute.run(["./bootstrap.sh", "-j"], wt, TIMEOUTS["bootstrap"], env)
            results.append(r)
            if not r.ok:
                return False, "bootstrap.sh failed", results
        r = execute.run(["./configure", *cfg["args"]], wt, TIMEOUTS["configure"], env)
        results.append(r)
        if not r.ok:
            return False, "configure failed (see command; environment, not code)", results
    prefix = _prefix_in_makefile(wt)
    if prefix != ctx.run["lab_prefix"]:
        return False, f"worktree prefix is {prefix!r}, expected lab prefix", results
    if not _libfreeswitch_built(wt):
        r = execute.run(["make", f"-j{_jobs()}"], wt, TIMEOUTS["full_build"], env)
        results.append(r)
        if not r.ok:
            if r.timed_out or not _libfreeswitch_built(wt) or _errors_mention(r.output,
                                                                              ctx.changed):
                return False, "initial full build failed", results
            # Core built; the failure is in parts the change does not touch (e.g. a
            # module broken by a newer system library). Record it and go on: the
            # targeted build below still has to pass.
            note = {"status": "failed outside the changed files",
                    "failed_targets": _failed_targets(r.output),
                    "first_errors": [ln for ln in r.output.splitlines()
                                     if " error: " in ln][:5]}
            write_json(_initial_build_file(ctx), note)
    return True, "", results


def _initial_build_file(ctx: Context) -> Path:
    return ctx.worktree / ".fs-agent" / "initial-build.json"


def _errors_mention(output: str, changed: list[str]) -> bool:
    names = {Path(c).name for c in changed}
    stems = {Path(c).stem for c in changed}
    for line in output.splitlines():
        if "error" not in line.lower():
            continue
        if any(n in line for n in names) or any(f"[{s}" in line or f" {s}." in line
                                                for s in stems):
            return True
    return False


def _failed_targets(output: str) -> list[str]:
    found = re.findall(r"\*\*\* \[(\S+?)(?:-all)?\] Error", output)
    return sorted({t for t in found if t not in ("all", "all-recursive")})


def _warnings(output: str, changed: list[str]) -> list[str]:
    found = []
    for line in output.splitlines():
        m = re.match(r"^(\S+?):(\d+):(?:\d+:)? warning: (.*)$", line)
        if m and any(m.group(1).endswith(c) for c in changed):
            found.append(f"{m.group(1)}:{m.group(2)}: {m.group(3)[:200]}")
    return found


def _combine(results) -> tuple[list[str], str, float]:
    command = list(results[-1].command) if results else []
    log = "\n".join(f"$ {' '.join(r.command)}\n{r.output}" for r in results)
    return command, log, sum(r.duration for r in results)


def gate_build(ctx: Context, sel) -> Record:
    if not sel.build_targets:
        return ctx.record("build", "not_run", "no build target for the changed files",
                          details={"notes": sel.notes})
    before = snapshot(ctx.worktree, ctx.base)
    try:
        return _gate_build(ctx, sel)
    finally:
        record_build_products(ctx.worktree, before, ctx.base)


def _gate_build(ctx: Context, sel) -> Record:
    ok, reason, results = ensure_configured(ctx)
    env = ctx.run["configure"].get("env", {})
    if not ok:
        # bootstrap/configure/prefix problems are environment, not code. An initial
        # full build that fails in or before the core (or on a changed file) counts
        # as a code failure.
        status = "fail" if reason.startswith("initial") else "not_run"
        rec = ctx.record("build", status, reason, result=results[-1] if results else None,
                         log=_combine(results)[1])
        rec.details["rerun"] = [" ".join(r.command) for r in results]
        return rec
    for directory, target in sel.build_targets:
        cmd = ["make", f"-j{_jobs()}"] + ([] if target == "all" else [target])
        r = execute.run(cmd, ctx.worktree / directory, TIMEOUTS["build"], env)
        r.command = ["make", "-C", directory, *cmd[1:]]
        results.append(r)
        if not r.ok:
            break
    command, log, duration = _combine(results)
    last = results[-1]
    status = "pass" if last.ok else ("error" if last.timed_out else "fail")
    rec = ctx.record("build", status, "" if last.ok else
                     ("timeout" if last.timed_out else f"make failed in {last.cwd}"),
                     result=last, log=log)
    rec.duration = round(duration, 3)
    rec.details = {"targets": [f"{d}:{t}" for d, t in sel.build_targets],
                   "warnings_in_changed_files": _warnings(log, ctx.changed)}
    if _initial_build_file(ctx).is_file():
        rec.details["initial_full_build"] = read_json(_initial_build_file(ctx))
    return rec


# --- unit tests -----------------------------------------------------------------------

def _build_test(ctx: Context, test: Test, env: dict) -> execute.Result:
    target = test.name
    if test.directory != "tests/unit" and target.endswith(".sh"):
        # Shell wrappers run a compiled program of the same stem.
        target = target[: -len(".sh")]
    cmd = ["make", target]
    r = execute.run(cmd, ctx.worktree / test.directory, TIMEOUTS["test_build"], env)
    r.command = ["make", "-C", test.directory, target]
    return r


def _run_test(ctx: Context, test: Test, env: dict) -> execute.Result:
    path = ctx.worktree / test.directory / test.name
    cmd = ["bash", path.name] if test.name.endswith(".sh") else [f"./{path.name}"]
    r = execute.run(cmd, path.parent, TIMEOUTS["test"], env)
    r.command = [str(Path(test.directory) / test.name)]
    return r


def gate_unit(ctx: Context, sel) -> Record:
    if not sel.tests:
        return ctx.record("unit", "not_run", "no related tests",
                          details={"coverage_gap": True, "notes": sel.notes})
    if not _libfreeswitch_built(ctx.worktree):
        return ctx.record("unit", "not_run", "tree not built; run the build gate first")
    env = ctx.run["configure"].get("env", {})
    outcomes, results = {}, []
    for test in sel.tests:
        before = snapshot(ctx.worktree, ctx.base)
        b = _build_test(ctx, test, env)
        r_products = record_build_products(ctx.worktree, before, ctx.base)
        if r_products:
            ctx.changed = changed_files(ctx.worktree, ctx.base)
        results.append(b)
        if not b.ok:
            outcomes[test.id] = "build-failed" if not b.timed_out else "build-timeout"
            continue
        r = _run_test(ctx, test, env)
        results.append(r)
        outcomes[test.id] = "pass" if r.ok else ("timeout" if r.timed_out else "fail")
    command, log, duration = _combine(results)
    failed = [t for t, o in outcomes.items() if o != "pass"]
    status = "fail" if failed else "pass"
    if failed and all(o.endswith("timeout") for t, o in outcomes.items() if t in failed):
        status = "error"
    rec = ctx.record("unit", status, f"failed: {', '.join(failed)}" if failed else "",
                     result=results[-1], log=log,
                     details={"selected": [t.id for t in sel.tests], "outcomes": outcomes})
    rec.duration = round(duration, 3)
    return rec


# --- SIP runtime ----------------------------------------------------------------------

def _dotenv(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    if not path.is_file():
        return values
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, val = line.partition("=")
        values[key.strip().removeprefix("export ").strip()] = val.strip().strip("'\"")
    return values


def host_allowed(host: str, allowed: list[str]) -> tuple[bool, str]:
    """Loopback always; otherwise every resolved address must be a listed private IP."""
    if not host:
        return False, "FS_SIP_HOST is not set"
    try:
        infos = socket.getaddrinfo(host, None)
    except socket.gaierror:
        return False, "lab host does not resolve"
    allowed_ips = set()
    for a in allowed:
        try:
            ip = ipaddress.ip_address(a)
        except ValueError:
            continue
        if ip.is_private:
            allowed_ips.add(ip)
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        if not (ip.is_loopback or ip in allowed_ips):
            return False, f"lab host resolves to {ip}, not loopback or an allowed private address"
    return True, ""


def _port_owner(port: int, proto: str) -> str | None:
    """Command line of the process listening on ``port``, or None if free/unknown."""
    if not shutil.which("lsof"):
        return None
    spec = f"-i{proto}:{port}"
    args = ["lsof", "-nP", spec, "-Fp"] + (["-sTCP:LISTEN"] if proto == "TCP" else [])
    r = execute.run(args, "/", 15)
    pid = next((ln[1:] for ln in r.output.splitlines() if ln.startswith("p")), None)
    if not pid:
        return None
    ps = execute.run(["ps", "-p", pid, "-o", "command="], "/", 15)
    return ps.output.strip() or None


def sip_prerequisites(ctx: Context) -> tuple[bool, str]:
    prefix = Path(ctx.run["lab_prefix"])
    fs_bin = prefix / "bin" / "freeswitch"
    for port, proto in ((5060, "UDP"), (8021, "TCP")):
        owner = _port_owner(port, proto)
        if owner and not owner.startswith(str(fs_bin)):
            return False, f"port {port}/{proto} is held by a process outside the lab prefix"
    status = execute.run([str(prefix / "bin" / "fs_cli"), "-x", "status"], "/", 30)
    if not status.ok or not status.output.lstrip().startswith("UP"):
        return False, f"lab FreeSWITCH under {prefix} is not running (fs_cli status)"
    doctor = execute.run(["uv", "run", "--project", "tool", "--frozen", "fs-sip-test", "doctor"],
                         PRIMER_ROOT, TIMEOUTS["doctor"])
    if not doctor.ok:
        return False, "SIP Lab native binding unavailable (fs-sip-test doctor failed)"
    host = os.environ.get("FS_SIP_HOST") or _dotenv(PRIMER_ROOT / "tool/.local/lab.env").get(
        "FS_SIP_HOST", "")
    ok, reason = host_allowed(host, ctx.run["plan"].get("allowed_hosts", []))
    return ok, reason


DEFAULT_SCENARIOS = ["tool/examples/register.json", "tool/examples/call.json",
                     "tool/examples/echo-media.json"]


def gate_sip(ctx: Context) -> Record:
    ok, reason = sip_prerequisites(ctx)
    if not ok:
        return ctx.record("sip-runtime", "not_run", reason)
    prefix = ctx.run["lab_prefix"]
    if _prefix_in_makefile(ctx.worktree) != prefix:
        return ctx.record("sip-runtime", "not_run", "worktree is not configured for the lab prefix")
    env = ctx.run["configure"].get("env", {})
    results = [execute.run(["make", "install"], ctx.worktree, TIMEOUTS["install"], env)]
    if not results[-1].ok:
        return ctx.record("sip-runtime", "fail", "make install into lab prefix failed",
                          result=results[-1])
    fs = str(Path(prefix) / "bin" / "freeswitch")
    results.append(execute.run([fs, "-stop"], prefix, TIMEOUTS["fs_start"]))
    time.sleep(2)
    results.append(execute.run([fs, "-nc", "-nonat"], prefix, TIMEOUTS["fs_start"]))
    up = False
    deadline = time.monotonic() + TIMEOUTS["fs_start"]
    while time.monotonic() < deadline:
        st = execute.run([str(Path(prefix) / "bin" / "fs_cli"), "-x", "status"], "/", 15)
        if st.ok and st.output.lstrip().startswith("UP"):
            up = True
            break
        time.sleep(2)
    if not up:
        return ctx.record("sip-runtime", "fail", "lab FreeSWITCH did not come back UP",
                          result=results[-1], log=_combine(results)[1])
    scenarios = ctx.run["plan"].get("scenarios") or DEFAULT_SCENARIOS
    env_file = PRIMER_ROOT / "tool" / ".local" / "lab.env"
    outcomes = {}
    for sc in scenarios:
        cmd = ["uv", "run", "--project", "tool", "--frozen"]
        if env_file.is_file():
            cmd += ["--env-file", str(env_file)]
        cmd += ["fs-sip-test", "run", sc]
        r = execute.run(cmd, PRIMER_ROOT, TIMEOUTS["scenario"])
        results.append(r)
        outcomes[sc] = r.exit_code
    failed = [s for s, code in outcomes.items() if code != 0]
    rec = ctx.record("sip-runtime", "fail" if failed else "pass",
                     f"scenarios failed: {', '.join(failed)}" if failed else "",
                     result=results[-1], log=_combine(results)[1],
                     details={"scenarios": outcomes})
    return rec


# --- dispatch -------------------------------------------------------------------------

GATES = ("diff-hygiene", "build", "unit", "sip-runtime")


def selection_for(ctx: Context):
    return select(ctx.worktree, ctx.changed, ctx.run["plan"].get("tests"))


def required_gates(ctx: Context, sel) -> tuple[list[str], dict[str, str]]:
    """Gates that must pass, and gates skipped with a reason."""
    required, skipped = ["diff-hygiene"], {}
    if sel.build_targets:
        required.append("build")
    else:
        skipped["build"] = "no build target for the changed files"
    if sel.tests:
        required.append("unit")
    else:
        skipped["unit"] = "no related tests"
    if ctx.run["plan"].get("runtime"):
        required.append("sip-runtime")
    else:
        skipped["sip-runtime"] = "not requested in plan"
    return required, skipped


def run_gate(name: str, ctx: Context, sel) -> Record:
    if name == "diff-hygiene":
        return gate_hygiene(ctx)
    if name == "build":
        return gate_build(ctx, sel)
    if name == "unit":
        return gate_unit(ctx, sel)
    if name == "sip-runtime":
        return gate_sip(ctx)
    raise ValueError(f"unknown gate {name}")
