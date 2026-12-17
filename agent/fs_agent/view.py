"""Read-only view of fs-agent runs and background fs-agent jobs, shared by the TUI and web UI.

Nothing here decides a gate result: statuses are read back from evidence files and
actions are the same ``fs-agent`` subcommands a human would run.
"""

from __future__ import annotations

import collections
import json
import os
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from . import evidence, gates, runs

BIN = Path(__file__).resolve().parents[1] / "bin" / "fs-agent"
OUTPUT_LINES = 2000


def clean(text: str) -> str:
    """Drop control characters (incl. ESC) so tool output cannot drive the terminal."""
    return "".join(ch if ch == "\t" or (ch >= " " and ch != "\x7f") else "?"
                   for ch in text).replace("\t", "    ")



def ago(ts: float | None, now: float | None = None) -> str:
    if not ts:
        return "-"
    secs = int((now or time.time()) - ts)
    for unit, size in (("d", 86400), ("h", 3600), ("m", 60)):
        if secs >= size:
            return f"{secs // size}{unit} ago"
    return f"{max(secs, 0)}s ago"


# --- model -------------------------------------------------------------------------

@dataclass
class RunView:
    worktree: Path
    run: dict = field(default_factory=dict)
    summary: dict = field(default_factory=dict)
    error: str = ""
    checked_fingerprint: bool = False

    @property
    def run_id(self) -> str:
        return self.run.get("run_id") or self.worktree.name

    @property
    def outcome(self) -> str:
        return outcome(self.run, self.summary) if not self.error else "error"


def outcome(run: dict, summary: dict) -> str:
    """One word for the run list: committed, stopped, pass, stale, fail, new, running."""
    if run.get("committed"):
        return "committed"
    if run.get("state", {}).get("stop_reason"):
        return "stopped"
    if summary.get("complete"):
        return "pass"
    if summary.get("stale"):
        return "stale"
    if summary.get("failing"):
        return "fail"
    if not run.get("state", {}).get("iteration"):
        return "new"
    return "incomplete"


def load_view(worktree: Path, with_fingerprint: bool = False) -> RunView:
    """Read one run. ``with_fingerprint`` also marks passes recorded for older code."""
    try:
        run = runs.load_run(worktree)
        wt = Path(run["worktree"])
        fp = None
        if with_fingerprint and not run.get("committed"):
            try:
                fp = runs.fingerprint(wt, run["base"])
            except (runs.RunError, OSError):
                fp = None
        summary = evidence.summarize(runs.state_dir(wt), fp)
        return RunView(Path(worktree), run, summary, checked_fingerprint=fp is not None)
    except (runs.RunError, OSError, ValueError, KeyError) as exc:
        return RunView(Path(worktree), error=str(exc))


def discover_runs(root: Path) -> list[RunView]:
    """Runs under ``root`` (one directory per worktree), newest activity first."""
    root = Path(root).expanduser()
    if not root.is_dir():
        return []
    found = []
    for child in root.iterdir():
        rf = child / runs.STATE_DIRNAME / "run.json"
        if rf.is_file():
            try:
                found.append((rf.stat().st_mtime, child))
            except OSError:
                continue
    return [load_view(wt) for _, wt in sorted(found, key=lambda t: (-t[0], t[1].name))]


def gate_rows(view: RunView) -> list[dict]:
    """Gate table in pipeline order: required gates, recorded gates, then skipped ones."""
    rows = []
    gates_seen = view.summary.get("gates", {})
    skipped = view.summary.get("skipped", {})
    stale = set(view.summary.get("stale", []))
    for name in gates.GATES:
        if name in gates_seen:
            g = gates_seen[name]
            status = "stale" if name in stale else g["status"]
            rows.append({"gate": name, "required": g["required"], "status": status,
                         "iteration": g.get("iteration", 0), "reason": g.get("reason", ""),
                         "evidence": g.get("evidence", "")})
        elif name in skipped:
            rows.append({"gate": name, "required": False, "status": "skipped",
                         "iteration": 0, "reason": skipped[name], "evidence": ""})
    return rows


def evidence_lines(path: str) -> list[str]:
    """Human-readable view of one evidence record (already redacted when written)."""
    try:
        data = evidence.read_json(Path(path))
    except (OSError, ValueError) as exc:
        return [f"cannot read {path}: {exc}"]
    lines = [
        f"gate:        {data.get('gate')}",
        f"status:      {data.get('status')}",
        f"reason:      {data.get('reason') or '-'}",
        f"iteration:   {data.get('iteration')}",
        f"command:     {' '.join(data.get('command') or []) or '-'}",
        f"exit code:   {data.get('exit_code')}",
        f"duration:    {data.get('duration', 0):.1f}s",
        f"head:        {str(data.get('head', ''))[:12]}",
        f"fingerprint: {str(data.get('fingerprint', ''))[:16]}",
        f"recorded:    {ago(data.get('recorded_at'))}",
        f"file:        {path}",
        "",
    ]
    details = data.get("details") or {}
    if details:
        lines.append("details:")
        lines += ["  " + ln for ln in json.dumps(details, indent=2,
                                                 ensure_ascii=False).splitlines()]
        lines.append("")
    lines.append("log excerpt:")
    lines += (data.get("log_excerpt") or "(empty)").splitlines()
    return lines


def header_lines(view: RunView) -> list[str]:
    if view.error:
        return [f"Run: {view.worktree}", f"Error: {view.error}"]
    run, state, budget = view.run, view.run.get("state", {}), view.run.get("budget", {})
    out = outcome(run, view.summary).upper()
    if run.get("committed"):
        out += f" {run['committed'][:12]} (local, not pushed)"
    if state.get("stop_reason"):
        out += f" - {state['stop_reason']}"
    plan = run.get("plan", {})
    return [
        f"Task:      {run.get('task', '').splitlines()[0] if run.get('task') else '-'}",
        f"Branch:    {run.get('branch')}   base {str(run.get('base', ''))[:12]}",
        f"Worktree:  {run.get('worktree')}",
        f"Iteration: {state.get('iteration', 0)}/{budget.get('max_iterations', '?')}"
        f"   budget {budget.get('max_minutes', '?')} min,"
        f" stop after {budget.get('max_repeat_failures', '?')} repeats"
        f"   loop started {ago(state.get('loop_started_at'))}",
        f"Plan:      {', '.join(plan.get('files', [])) or '(no files planned)'}"
        f"{'   +sip-runtime' if plan.get('runtime') else ''}",
        f"Outcome:   {out}",
    ]


# --- background jobs ---------------------------------------------------------------

class Job:
    """One fs-agent subprocess with its merged output collected line by line."""

    def __init__(self, label: str, argv: list[str], worktree: Path,
                 on_done: Callable[[Job], None] | None = None):
        self.label = label
        self.argv = argv
        self.worktree = worktree
        self.lines: collections.deque[str] = collections.deque(maxlen=OUTPUT_LINES)
        self.returncode: int | None = None
        self.started = time.time()
        self.ended: float | None = None
        self._on_done = on_done
        self._proc: subprocess.Popen | None = None
        self._thread = threading.Thread(target=self._run, daemon=True)

    def start(self) -> Job:
        self.lines.append("$ fs-agent " + " ".join(self.argv[2:]))
        self._thread.start()
        return self

    def _run(self) -> None:
        try:
            self._proc = subprocess.Popen(
                self.argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT, text=True, errors="replace",
                start_new_session=True)
            assert self._proc.stdout is not None
            for line in self._proc.stdout:
                self.lines.append(clean(line.rstrip("\n")))
            self.returncode = self._proc.wait()
        except OSError as exc:
            self.lines.append(f"cannot start fs-agent: {exc.strerror}")
            self.returncode = -1
        self.ended = time.time()
        self.lines.append(f"[exit {self.returncode}]")
        if self._on_done:
            self._on_done(self)

    @property
    def running(self) -> bool:
        return self.returncode is None

    def cancel(self) -> None:
        """SIGINT the fs-agent process: it stops its gate command and exits 130."""
        if self._proc and self.running:
            try:
                os.killpg(self._proc.pid, signal.SIGINT)
            except ProcessLookupError:
                pass

    def elapsed(self) -> str:
        secs = int((self.ended or time.time()) - self.started)
        return f"{secs // 60:02d}:{secs % 60:02d}"


def fs_agent_argv(*args: str) -> list[str]:
    return [sys.executable, str(BIN), *args]
