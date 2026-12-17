"""Commit (only on complete evidence) and the human-readable report."""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

from .evidence import summarize, write_json
from .runs import RunError, changed_files, discard_commands, fingerprint, git, save_run, state_dir

SUBJECT_RE = re.compile(r"^\[[A-Za-z0-9_.+\-/ ]+\] \S.{3,}$")


def check_subject(subject: str) -> None:
    if "\n" in subject or not SUBJECT_RE.match(subject):
        raise RunError("subject must look like '[mod_x] Summary' (upstream convention)")


def commit(run: dict, subject: str, body: str) -> str:
    """Commit the verified working state; refuse unless every required gate passed."""
    check_subject(subject)
    wt = Path(run["worktree"])
    fp = fingerprint(wt, run["base"])
    summary = summarize(state_dir(wt), fp)
    if not summary["complete"]:
        parts = []
        for key in ("missing", "failing", "stale"):
            if summary[key]:
                parts.append(f"{key}: {', '.join(summary[key])}")
        raise RunError("gates not all passing for the current code — " +
                       ("; ".join(parts) or "no gate selection recorded"))
    if git(wt, "branch", "--show-current") != run["branch"]:
        raise RunError("worktree is not on the run branch")
    paths = changed_files(wt, run["base"])
    if not paths:
        raise RunError("nothing to commit")
    gates = ", ".join(f"{g}={summary['gates'][g]['status']}" for g in summary["required"])
    message = f"{subject}\n\n{body.strip()}\n\nVerified locally by fs-agent gates: {gates}\n"
    # Only the verified changes; build products stay out of the commit. Tracked
    # paths go through `add -u`: a fork may .gitignore a directory that still
    # holds tracked sources (plain `git add` refuses those paths).
    tracked = set(git(wt, "ls-files", "--", *paths).splitlines())
    if tracked:
        git(wt, "add", "-u", "--", *sorted(tracked))
    new = [p for p in paths if p not in tracked]
    if new:
        git(wt, "add", "--", *new)
    proc = subprocess.run(["git", "-C", str(wt), "commit", "--quiet", "-F", "-"],
                          input=message, text=True, capture_output=True)
    if proc.returncode != 0:
        raise RunError(f"git commit failed: {proc.stderr.strip()[:300]}")
    sha = git(wt, "rev-parse", "HEAD")
    run["committed"] = sha
    save_run(run)
    return sha


def _fmt_list(items: list[str]) -> str:
    return "\n".join(f"- {i}" for i in items) if items else "- (none)"


def report(run: dict) -> tuple[dict, str]:
    """Write summary.json and report.md; return both."""
    wt = Path(run["worktree"])
    sd = state_dir(wt)
    base = run["base"]
    summary = summarize(sd, fingerprint(wt, base) if not run.get("committed") else None)
    write_json(sd / "summary.json", summary)
    plan = run["plan"]
    changed = changed_files(wt, base)
    if run.get("committed"):
        outcome = f"COMPLETED — committed {run['committed'][:12]} on `{run['branch']}` (not pushed)"
    elif summary["complete"]:
        outcome = "ALL GATES PASS — not committed yet"
    else:
        outcome = "NOT COMPLETED"
    if run["state"].get("stop_reason"):
        outcome += f" — stopped: {run['state']['stop_reason']}"
    rows = []
    for name, g in summary["gates"].items():
        req = "yes" if g["required"] else "no"
        rows.append(f"| {name} | {req} | {g['status']} | {g.get('reason') or ''} | "
                    f"{g.get('evidence', '')} |")
    for name, why in summary["skipped"].items():
        if name not in summary["gates"]:
            rows.append(f"| {name} | no | not_run | {why} | |")
    lines = [
        f"# fs-agent report: {run['run_id']}",
        "",
        f"**Outcome:** {outcome}",
        "",
        f"- Task: {run['task']}",
        f"- Checkout: `{run['checkout']}` (base `{base[:12]}`)",
        f"- Worktree: `{run['worktree']}`",
        f"- Branch: `{run['branch']}`",
        f"- Iterations: {run['state']['iteration']} / {run['budget']['max_iterations']}",
        "",
        "## Plan",
        "",
        plan.get("summary") or "(no summary recorded)",
        "",
        "Acceptance criteria:",
        _fmt_list(plan.get("acceptance", [])),
        "",
        "Planned files:",
        _fmt_list(plan.get("files", [])),
        "",
        "Context read before editing:",
        _fmt_list(plan.get("context", [])),
        "",
        "## Files changed",
        "",
        _fmt_list(sorted(set(changed)) or ["(see commit)"] if not run.get("committed")
                  else git(wt, "diff", "--name-only", base, "HEAD").splitlines()),
        "",
        "## Gates",
        "",
        "| Gate | Required | Status | Reason | Evidence |",
        "| --- | --- | --- | --- | --- |",
        *rows,
        "",
        "Gates marked `not_run` did not execute and are not counted as passing.",
        "",
        "## Review or discard",
        "",
        "```bash",
        f"git -C {run['checkout']} log -p {base[:12]}..{run['branch']}",
        "```",
        "",
        "Discard this run (removes the worktree and branch only):",
        "",
        "```bash",
        *discard_commands(run),
        "```",
        "",
    ]
    text = "\n".join(lines)
    path = sd / "report.md"
    path.write_text(text, encoding="utf-8")
    path.chmod(0o600)
    return summary, text
