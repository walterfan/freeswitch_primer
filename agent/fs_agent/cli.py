"""fs-agent command line. Exit codes: 0 ok, 1 fail, 2 usage, 3 not run, 4 stop (budget)."""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path, PurePosixPath

from . import EXIT_BUDGET, EXIT_FAIL, EXIT_NOT_RUN, EXIT_OK, EXIT_USAGE, evidence, gates, runs
from .configure import parse_config_log
from .deliver import commit, report

MAX_TASK_BYTES = 64 * 1024


def _budget_args(p: argparse.ArgumentParser) -> None:
    p.add_argument("--max-iterations", type=int)
    p.add_argument("--max-minutes", type=int)
    p.add_argument("--max-repeat-failures", type=int)


def _budget(ns) -> dict:
    out = {}
    for key in ("max_iterations", "max_minutes", "max_repeat_failures"):
        val = getattr(ns, key, None)
        if val is not None:
            if val < 1 or val > 1000:
                raise runs.RunError(f"--{key.replace('_', '-')} must be between 1 and 1000")
            out[key] = val
    return out


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="fs-agent",
        description="Isolated runs and deterministic gates for FreeSWITCH coding tasks.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("start", help="create an isolated worktree + local branch for a task")
    p.add_argument("--checkout", type=Path, help="upstream FreeSWITCH checkout (repo root)")
    task = p.add_mutually_exclusive_group(required=True)
    task.add_argument("--task", help="task description")
    task.add_argument("--task-file", type=Path, help="file containing the task description")
    task.add_argument("--issue", help="GitHub issue reference (owner/repo#N or URL)")
    p.add_argument("--base", default="HEAD", help="commit to branch from (default: HEAD)")
    p.add_argument("--worktree-root", type=Path, default=runs.DEFAULT_WORKTREE_ROOT)
    p.add_argument("--lab-prefix", default=runs.DEFAULT_LAB_PREFIX,
                   help="install prefix for this worktree (never the checkout's prefix)")
    p.add_argument("--openssl-prefix", default="auto",
                   help="OpenSSL 3 prefix to pin for configure, 'auto' or 'none'")
    p.add_argument("--reuse", type=Path, metavar="WORKTREE",
                   help="start on a clean, already-built worktree of a previous run")
    _budget_args(p)

    p = sub.add_parser("plan", help="record plan, scope and acceptance criteria")
    p.add_argument("--worktree", type=Path, default=Path.cwd())
    p.add_argument("--files", nargs="+", default=None,
                   help="expected changed paths (repo-relative; trailing / for a directory)")
    p.add_argument("--tests", nargs="*", default=None, help="extra tests to run")
    p.add_argument("--scenarios", nargs="*", default=None, help="SIP Lab scenario JSON paths")
    rt = p.add_mutually_exclusive_group()
    rt.add_argument("--runtime", dest="runtime", action="store_true", default=None,
                    help="require the SIP runtime gate")
    rt.add_argument("--no-runtime", dest="runtime", action="store_false")
    p.add_argument("--allow-host", action="append", default=None,
                   help="private lab IP allowed for the SIP runtime gate")
    p.add_argument("--context", nargs="*", default=None,
                   help="sources read before editing (upstream AGENTS.md, PKB pages, code)")
    p.add_argument("--summary", help="one-paragraph plan summary")
    p.add_argument("--acceptance", action="append", default=None, help="acceptance criterion")
    _budget_args(p)

    p = sub.add_parser("gate", help="run one gate or 'auto' (one iteration)")
    p.add_argument("name", choices=["auto", *gates.GATES])
    p.add_argument("--worktree", type=Path, default=Path.cwd())

    p = sub.add_parser("summary", help="write summary.json and report.md, print the report")
    p.add_argument("--worktree", type=Path, default=Path.cwd())
    p.add_argument("--json", action="store_true", help="print summary JSON instead")

    p = sub.add_parser("commit", help="commit on the run branch if every required gate passed")
    p.add_argument("--worktree", type=Path, default=Path.cwd())
    p.add_argument("--subject", required=True, help="'[component] Summary'")
    body = p.add_mutually_exclusive_group(required=True)
    body.add_argument("--body")
    body.add_argument("--body-file", type=Path)

    p = sub.add_parser("discard", help="remove the run's worktree and branch")
    p.add_argument("--worktree", type=Path, required=True)

    p = sub.add_parser("tui", help="terminal UI: watch runs, rerun gates, read evidence")
    p.add_argument("--worktree-root", type=Path, default=runs.DEFAULT_WORKTREE_ROOT,
                   help="directory holding the run worktrees")

    p = sub.add_parser("web", help="loopback web UI: watch runs, rerun gates, read evidence")
    p.add_argument("--worktree-root", type=Path, default=runs.DEFAULT_WORKTREE_ROOT,
                   help="directory holding the run worktrees")
    p.add_argument("--host", default="127.0.0.1", help="loopback address only")
    p.add_argument("--port", type=int, default=7011)
    return parser


# --- commands -------------------------------------------------------------------------

def _checkout_prefix(checkout: Path) -> str | None:
    log = checkout / "config.log"
    if not log.is_file():
        return None
    try:
        args = parse_config_log(log.read_text(errors="replace"))
    except ValueError:
        return None
    return next((a.split("=", 1)[1] for a in args if a.startswith("--prefix=")), None)


def cmd_start(ns) -> int:
    if ns.task_file:
        data = ns.task_file.read_bytes()
        if len(data) > MAX_TASK_BYTES:
            raise runs.RunError("task file larger than 64 KiB")
        task, source = data.decode("utf-8", errors="replace").strip(), f"file:{ns.task_file}"
    elif ns.issue:
        task, source = f"GitHub issue {ns.issue}", f"issue:{ns.issue}"
    else:
        task, source = ns.task.strip(), "text"
    if not task:
        raise runs.RunError("task is empty")
    if ns.reuse:
        run = runs.reuse(ns.reuse, task, task_source=source, budget=_budget(ns))
    else:
        if not ns.checkout:
            raise runs.RunError("--checkout is required unless --reuse is given")
        checkout = runs.validate_checkout(ns.checkout)
        lab = str(Path(ns.lab_prefix).expanduser().resolve())
        main_prefix = _checkout_prefix(checkout)
        if main_prefix and Path(main_prefix).resolve() == Path(lab):
            raise runs.RunError(f"lab prefix {lab} is the checkout's own install prefix")
        openssl = None if ns.openssl_prefix == "none" else ns.openssl_prefix
        run = runs.start(checkout, task, task_source=source, base=ns.base,
                         worktree_root=ns.worktree_root, lab_prefix=lab,
                         openssl_prefix=openssl, budget=_budget(ns))
    print(json.dumps({
        "worktree": run["worktree"], "branch": run["branch"], "base": run["base"],
        "lab_prefix": run["lab_prefix"], "configure_source": run["configure"]["source"],
        "openssl_prefix": run["configure"]["openssl_prefix"],
        "discard": runs.discard_commands(run),
    }, indent=2))
    return EXIT_OK


def _clean_rel(path: str) -> str:
    p = PurePosixPath(path)
    if p.is_absolute() or ".." in p.parts or not path.strip():
        raise runs.RunError(f"plan path must be repo-relative without '..': {path}")
    return path


def cmd_plan(ns) -> int:
    run = runs.load_run(ns.worktree)
    plan = run["plan"]
    if ns.files is not None:
        plan["files"] = [_clean_rel(f) for f in ns.files]
    if ns.tests is not None:
        plan["tests"] = [_clean_rel(t) for t in ns.tests]
    if ns.scenarios is not None:
        plan["scenarios"] = [_clean_rel(s) for s in ns.scenarios]
    if ns.runtime is not None:
        plan["runtime"] = ns.runtime
    if ns.allow_host is not None:
        plan["allowed_hosts"] = ns.allow_host
    if ns.context is not None:
        plan["context"] = ns.context
    if ns.summary is not None:
        plan["summary"] = ns.summary
    if ns.acceptance is not None:
        plan["acceptance"] = ns.acceptance
    run["budget"].update(_budget(ns))
    runs.save_run(run)
    print(json.dumps({"plan": plan, "budget": run["budget"]}, indent=2, ensure_ascii=False))
    return EXIT_OK


def _exit_for(records: list[evidence.Record], required: list[str]) -> int:
    statuses = {r.gate: r.status for r in records if r.gate in required}
    if all(s == "pass" for s in statuses.values()) and len(statuses) == len(required):
        return EXIT_OK
    if any(s in ("fail", "error") for s in statuses.values()):
        return EXIT_FAIL
    return EXIT_NOT_RUN


def _print_records(records: list[evidence.Record]) -> None:
    for r in records:
        line = f"{r.gate:13} {r.status:8} {r.duration:8.1f}s"
        print(f"{line}  {r.reason}" if r.reason else line)


def cmd_gate(ns) -> int:
    run = runs.load_run(ns.worktree)
    sd = runs.state_dir(Path(run["worktree"]))
    state = run["state"]
    if ns.name != "auto":
        it = max(state["iteration"], 1)
        ctx = gates.Context(run, it)
        sel = gates.selection_for(ctx)
        if not (evidence.evidence_dir(sd) / f"{it:03d}" / "selection.json").is_file():
            req, skipped = gates.required_gates(ctx, sel)
            evidence.save_selection(sd, it, {"required": req, "skipped": skipped,
                                             **sel.to_dict()})
        rec = gates.run_gate(ns.name, ctx, sel)
        path = evidence.save_record(sd, rec)
        _print_records([rec])
        print(f"evidence: {path}")
        return {"pass": EXIT_OK, "not_run": EXIT_NOT_RUN}.get(rec.status, EXIT_FAIL)

    stop = evidence.budget_check(run)
    if stop:
        state["stop_reason"] = stop
        runs.save_run(run)
        print(f"STOP: {stop}. Do not continue editing; run `fs-agent summary`.")
        return EXIT_BUDGET
    state["iteration"] += 1
    runs.save_run(run)
    ctx = gates.Context(run, state["iteration"])
    sel = gates.selection_for(ctx)
    required, skipped = gates.required_gates(ctx, sel)
    evidence.save_selection(sd, ctx.iteration, {"required": required, "skipped": skipped,
                                                "fingerprint": ctx.fingerprint, **sel.to_dict()})
    records: list[evidence.Record] = []
    for name in gates.GATES:
        if name not in required:
            continue
        build = next((r for r in records if r.gate == "build"), None)
        if name in ("unit", "sip-runtime") and build and build.status != "pass":
            rec = ctx.record(name, "not_run", f"build gate is {build.status}")
        else:
            rec = gates.run_gate(name, ctx, sel)
        evidence.save_record(sd, rec)
        records.append(rec)
    for name, why in skipped.items():
        print(f"{name:13} skipped   {why}")
    _print_records(records)

    failing = sorted(evidence.failure_signature(r.gate, r.log_excerpt)
                     for r in records if r.status in ("fail", "error"))
    state["failure_history"] = [*state.get("failure_history", []), failing][-20:]
    if state["iteration"] == 1 and not state.get("loop_started_at"):
        state["loop_started_at"] = time.time()  # clock excludes the first (full) build
    code = _exit_for(records, required)
    if code != EXIT_OK:
        stop = evidence.budget_check(run)
        if stop:
            state["stop_reason"] = stop
            runs.save_run(run)
            print(f"STOP: {stop}. Do not continue editing; run `fs-agent summary`.")
            return EXIT_BUDGET
    runs.save_run(run)
    print(f"iteration {state['iteration']}/{run['budget']['max_iterations']}: "
          f"{'all required gates pass' if code == EXIT_OK else 'not complete'}")
    return code


def cmd_summary(ns) -> int:
    run = runs.load_run(ns.worktree)
    summary, text = report(run)
    print(json.dumps(summary, indent=2) if ns.json else text)
    return EXIT_OK if summary["complete"] or run.get("committed") else EXIT_FAIL


def cmd_commit(ns) -> int:
    run = runs.load_run(ns.worktree)
    body = ns.body if ns.body is not None else ns.body_file.read_text(encoding="utf-8")
    sha = commit(run, ns.subject, body)
    report(run)
    print(f"committed {sha} on {run['branch']} (local only, not pushed)")
    return EXIT_OK


def cmd_discard(ns) -> int:
    cmds = runs.discard(ns.worktree)
    print("removed worktree and branch:")
    print("\n".join(f"  {c}" for c in cmds))
    return EXIT_OK


def cmd_tui(ns) -> int:
    from .tui import run_tui  # curses is only needed here
    return run_tui(ns.worktree_root)


def cmd_web(ns) -> int:
    from .web import run_web
    if not 0 <= ns.port <= 65535:
        raise runs.RunError("--port must be 0-65535")
    return run_web(ns.worktree_root, ns.host, ns.port)


COMMANDS = {"start": cmd_start, "plan": cmd_plan, "gate": cmd_gate, "summary": cmd_summary,
            "commit": cmd_commit, "discard": cmd_discard, "tui": cmd_tui,
            "web": cmd_web}


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    ns = parser.parse_args(argv)
    try:
        return COMMANDS[ns.command](ns)
    except runs.RunError as exc:
        print(f"fs-agent: {exc}", file=sys.stderr)
        return EXIT_USAGE
    except KeyboardInterrupt:
        print("fs-agent: interrupted", file=sys.stderr)
        return 130
