"""Terminal UI over fs-agent runs: watch gates, rerun them, read evidence, commit/discard.

Stdlib only (curses). The TUI never decides anything itself: every action runs the
same ``fs-agent`` subcommand a human or the skill would run, in a background job,
and every status shown is read back from the run's evidence files. There is no push
action.
"""

from __future__ import annotations

import curses
import locale
import os
import sys
import threading
import time
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from . import runs
from .deliver import report
from .view import (  # noqa: F401  (re-exported for callers and tests)
    BIN,
    Job,
    RunView,
    ago,
    clean,
    discover_runs,
    evidence_lines,
    fs_agent_argv,
    gate_rows,
    header_lines,
    load_view,
    outcome,
)

REFRESH_SECONDS = 5.0
GATE_KEYS = {"H": "diff-hygiene", "B": "build", "U": "unit", "S": "sip-runtime"}
HELP = [
    "Keys",
    "",
    "  j/k, Up/Down   move in the focused pane       Tab   switch runs / gates pane",
    "  Enter          gate evidence (gates pane)     v     diff against base",
    "  r              report (writes report.md)      o     full job output",
    "  g              gate auto (one iteration)      H B U S  rerun one gate",
    "  c              commit (subject, body, confirm; refused unless all gates pass)",
    "  D              discard run (type the run id to confirm)",
    "  x              cancel the running job         R     refresh now",
    "  ?              this help                      q     quit / close view",
    "",
    "Every action runs `fs-agent <command> --worktree <run>`; nothing is pushed.",
]


# --- text helpers ------------------------------------------------------------------

def width_of(ch: str) -> int:
    if unicodedata.combining(ch):
        return 0
    return 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1


def fit(text: str, width: int) -> str:
    """Cut ``text`` to ``width`` display columns (wide CJK characters count as 2)."""
    out, used = [], 0
    for ch in clean(text):
        w = width_of(ch)
        if used + w > width:
            if width > 0 and out:
                while out and used + 1 > width:
                    used -= width_of(out.pop())
                out.append("…")
            break
        out.append(ch)
        used += w
    return "".join(out)


# --- application state (curses-free, so it can be tested) --------------------------

@dataclass
class Pager:
    title: str
    lines: list[str]
    top: int = 0


@dataclass
class Prompt:
    label: str
    on_submit: Callable[[str], None]
    text: str = ""


class App:
    def __init__(self, root: Path, job_factory: Callable[..., Job] = Job):
        self.root = Path(root).expanduser()
        self.job_factory = job_factory
        self.views: list[RunView] = []
        self.selected = 0
        self.gate_index = 0
        self.focus = "runs"
        self.pager: Pager | None = None
        self.prompt: Prompt | None = None
        self.job: Job | None = None
        self.message = ""
        self.quit = False
        self.last_refresh = 0.0
        self._lock = threading.Lock()
        self._dirty = False
        self.refresh()

    # data
    def refresh(self) -> None:
        current = self.current.worktree if self.current else None
        self.views = discover_runs(self.root)
        if current is not None:
            for i, v in enumerate(self.views):
                if v.worktree == current:
                    self.selected = i
                    break
        self.selected = min(self.selected, max(len(self.views) - 1, 0))
        if self.current and not self.current.error:
            self.views[self.selected] = load_view(self.current.worktree, with_fingerprint=True)
        self.gate_index = min(self.gate_index, max(len(self.rows()) - 1, 0))
        self.last_refresh = time.time()

    def tick(self) -> None:
        with self._lock:
            dirty, self._dirty = self._dirty, False
        if dirty or time.time() - self.last_refresh >= REFRESH_SECONDS:
            self.refresh()

    @property
    def current(self) -> RunView | None:
        return self.views[self.selected] if self.views else None

    def rows(self) -> list[dict]:
        return gate_rows(self.current) if self.current else []

    # jobs
    def _job_done(self, job: Job) -> None:
        with self._lock:
            self._dirty = True
        self.message = f"{job.label} finished: exit {job.returncode} ({job.elapsed()})"

    def launch(self, label: str, *args: str) -> None:
        view = self.current
        if view is None:
            self.message = "no run selected"
            return
        if self.job and self.job.running:
            self.message = f"busy: {self.job.label} is still running (x cancels it)"
            return
        argv = fs_agent_argv(*args, "--worktree", str(view.worktree))
        self.job = self.job_factory(label, argv, view.worktree, self._job_done).start()
        self.message = f"started {label}"

    # actions
    def open_report(self) -> None:
        view = self.current
        if not view or view.error:
            self.message = "no readable run selected"
            return
        try:
            _, text = report(runs.load_run(view.worktree))
        except (runs.RunError, OSError, ValueError, KeyError) as exc:
            self.message = f"report failed: {exc}"
            return
        self.pager = Pager(f"report: {view.run_id}", text.splitlines())

    def open_diff(self) -> None:
        view = self.current
        if not view or view.error:
            self.message = "no readable run selected"
            return
        base = view.run["base"]
        try:
            wt = Path(view.run["worktree"])
            if view.run.get("committed"):
                text = runs.git(wt, "diff", base, view.run["branch"])
            else:
                untracked = runs.untracked_files(wt)
                text = runs.diff_text(wt, base)
                if untracked:
                    text += "\n\nuntracked (not shown above):\n" + "\n".join(untracked)
        except (runs.RunError, OSError) as exc:
            self.message = f"diff failed: {exc}"
            return
        self.pager = Pager(f"diff {base[:12]}..working tree: {view.run_id}",
                           text.splitlines() or ["(no changes)"])

    def open_gate(self) -> None:
        rows = self.rows()
        if not rows:
            self.message = "no gates recorded yet (g runs one iteration)"
            return
        row = rows[self.gate_index]
        if not row["evidence"]:
            self.message = f"{row['gate']}: {row['status']} - {row['reason']}"
            return
        self.pager = Pager(f"evidence: {row['gate']}", evidence_lines(row["evidence"]))

    def open_output(self) -> None:
        if not self.job:
            self.message = "no job has run in this session"
            return
        self.pager = Pager(f"output: {self.job.label}", list(self.job.lines))
        self.pager.top = max(len(self.pager.lines) - 1, 0)

    def start_commit(self) -> None:
        view = self.current
        if not view or view.error:
            self.message = "no readable run selected"
            return
        if view.run.get("committed"):
            self.message = f"already committed {view.run['committed'][:12]}"
            return
        if not view.summary.get("complete"):
            self.message = "commit needs every required gate to pass for the current code"
            return

        def got_body(body: str) -> None:
            if not body.strip():
                self.message = "commit cancelled: empty body"
                return
            self.prompt = Prompt(f"Commit '{subject}' on {view.run['branch']}? [y/N]",
                                 lambda a: self._confirm_commit(a, subject, body))

        def got_subject(text: str) -> None:
            nonlocal subject
            subject = text.strip()
            if not subject:
                self.message = "commit cancelled"
                return
            self.prompt = Prompt("Body (why and how, one line):", got_body)

        subject = ""
        self.prompt = Prompt("Subject ([component] Summary):", got_subject)

    def _confirm_commit(self, answer: str, subject: str, body: str) -> None:
        if answer.strip().lower() not in ("y", "yes"):
            self.message = "commit cancelled"
            return
        self.launch("commit", "commit", "--subject", subject, "--body", body)

    def start_discard(self) -> None:
        view = self.current
        if not view or view.error:
            self.message = "no readable run selected"
            return

        def confirm(text: str) -> None:
            if text.strip() != view.run_id:
                self.message = "discard cancelled (run id did not match)"
                return
            self.launch("discard", "discard")

        self.prompt = Prompt(f"Discard worktree and branch {view.run.get('branch')}? "
                             f"Type the run id ({view.run_id}):", confirm)

    def cancel_job(self) -> None:
        if not (self.job and self.job.running):
            self.message = "no job running"
            return

        def confirm(answer: str) -> None:
            if answer.strip().lower() in ("y", "yes") and self.job:
                self.job.cancel()
                self.message = f"cancelling {self.job.label}"

        self.prompt = Prompt(f"Cancel {self.job.label}? [y/N]", confirm)

    def request_quit(self) -> None:
        if self.job and self.job.running:
            def confirm(answer: str) -> None:
                if answer.strip().lower() in ("y", "yes") and self.job:
                    self.job.cancel()
                    self.quit = True
            self.prompt = Prompt(f"{self.job.label} is running; cancel it and quit? [y/N]",
                                 confirm)
        else:
            self.quit = True

    # keys
    def handle_key(self, key: int | str, page: int = 10) -> None:
        if self.prompt:
            self._prompt_key(key)
            return
        if self.pager:
            self._pager_key(key, page)
            return
        ch = key if isinstance(key, str) else (chr(key) if 0 <= key < 256 else "")
        if key in (curses.KEY_DOWN,) or ch == "j":
            self._move(1)
        elif key in (curses.KEY_UP,) or ch == "k":
            self._move(-1)
        elif ch == "\t":
            self.focus = "gates" if self.focus == "runs" else "runs"
        elif ch in ("\n", "\r") or key == curses.KEY_ENTER:
            if self.focus == "gates":
                self.open_gate()
            else:
                self.focus = "gates"
        elif ch == "g":
            self.launch("gate auto", "gate", "auto")
        elif ch in GATE_KEYS:
            self.launch(f"gate {GATE_KEYS[ch]}", "gate", GATE_KEYS[ch])
        elif ch == "r":
            self.open_report()
        elif ch == "v":
            self.open_diff()
        elif ch == "o":
            self.open_output()
        elif ch == "c":
            self.start_commit()
        elif ch == "D":
            self.start_discard()
        elif ch == "x":
            self.cancel_job()
        elif ch == "R":
            self.refresh()
            self.message = "refreshed"
        elif ch == "?":
            self.pager = Pager("help", HELP)
        elif ch == "q":
            self.request_quit()

    def _move(self, delta: int) -> None:
        if self.focus == "gates":
            n = len(self.rows())
            if n:
                self.gate_index = (self.gate_index + delta) % n
        elif self.views:
            self.selected = (self.selected + delta) % len(self.views)
            self.gate_index = 0
            self.views[self.selected] = load_view(self.views[self.selected].worktree,
                                                  with_fingerprint=True)

    def _pager_key(self, key: int | str, page: int) -> None:
        p = self.pager
        assert p is not None
        ch = key if isinstance(key, str) else (chr(key) if 0 <= key < 256 else "")
        last = max(len(p.lines) - 1, 0)
        if ch in ("q", "\x1b") or key == curses.KEY_LEFT:
            self.pager = None
        elif key == curses.KEY_DOWN or ch == "j":
            p.top = min(p.top + 1, last)
        elif key == curses.KEY_UP or ch == "k":
            p.top = max(p.top - 1, 0)
        elif key == curses.KEY_NPAGE or ch == " ":
            p.top = min(p.top + page, last)
        elif key == curses.KEY_PPAGE or ch == "b":
            p.top = max(p.top - page, 0)
        elif key == curses.KEY_HOME or ch == "g":
            p.top = 0
        elif key == curses.KEY_END or ch == "G":
            p.top = last

    def _prompt_key(self, key: int | str) -> None:
        p = self.prompt
        assert p is not None
        if isinstance(key, str):
            ch = key
        elif key in (curses.KEY_BACKSPACE, 127, 8):
            p.text = p.text[:-1]
            return
        elif key == curses.KEY_ENTER:
            ch = "\n"
        elif 0 <= key < 0x110000:
            ch = chr(key)
        else:
            return
        if ch == "\x1b":
            self.prompt = None
            self.message = "cancelled"
        elif ch in ("\n", "\r"):
            self.prompt = None
            p.on_submit(p.text)
        elif ch in ("\x7f", "\b"):
            p.text = p.text[:-1]
        elif ch >= " " and len(p.text) < 500:
            p.text += ch


# --- curses rendering --------------------------------------------------------------

STATUS_COLORS = {"pass": 1, "committed": 1, "fail": 2, "error": 2, "stopped": 2,
                 "not_run": 3, "stale": 3, "incomplete": 3, "missing": 3, "running": 4}


def _put(win, y: int, x: int, text: str, attr: int = 0, width: int | None = None) -> None:
    h, w = win.getmaxyx()
    if y < 0 or y >= h or x >= w:
        return
    room = (w - x) if width is None else min(width, w - x)
    if y == h - 1:
        room -= 1  # writing the bottom-right cell raises in curses
    if room <= 0:
        return
    try:
        win.addstr(y, x, fit(text, room), attr)
    except curses.error:
        pass


class Screen:
    def __init__(self, stdscr, app: App):
        self.scr = stdscr
        self.app = app
        self.colors = curses.has_colors()
        if self.colors:
            curses.use_default_colors()
            for pair, color in ((1, curses.COLOR_GREEN), (2, curses.COLOR_RED),
                                (3, curses.COLOR_YELLOW), (4, curses.COLOR_CYAN)):
                curses.init_pair(pair, color, -1)

    def status_attr(self, status: str) -> int:
        pair = STATUS_COLORS.get(status)
        return curses.color_pair(pair) if self.colors and pair else 0

    def draw(self) -> None:
        s, app = self.scr, self.app
        s.erase()
        h, w = s.getmaxyx()
        if h < 12 or w < 60:
            _put(s, 0, 0, "fs-agent tui: terminal too small (need 60x12)")
            s.refresh()
            return
        job = app.job
        jobtxt = (f"  [{job.label} {'running' if job.running else f'exit {job.returncode}'}"
                  f" {job.elapsed()}]" if job else "")
        _put(s, 0, 0, f" fs-agent  {app.root}  {len(app.views)} run(s){jobtxt}".ljust(w),
             curses.A_REVERSE)
        if app.pager:
            self.draw_pager(h, w)
        else:
            self.draw_main(h, w)
        self.draw_footer(h, w)
        s.refresh()

    def draw_main(self, h: int, w: int) -> None:
        s, app = self.scr, self.app
        left = min(36, w // 3)
        for i, v in enumerate(app.views[: h - 3]):
            sel = i == app.selected
            attr = curses.A_REVERSE if sel and app.focus == "runs" else (
                curses.A_BOLD if sel else 0)
            _put(s, 1 + i, 0, f"{v.outcome[:9]:9}", self.status_attr(v.outcome) | attr, 10)
            _put(s, 1 + i, 10, f" {v.run_id}".ljust(left - 10), attr, left - 10)
        for y in range(1, h - 2):
            _put(s, y, left, "│")
        x = left + 2
        view = app.current
        if not view:
            _put(s, 1, 1, "(no runs)", curses.A_DIM, left - 2)
            for i, line in enumerate([
                f"No fs-agent runs under {app.root}",
                "",
                "Start one (or ask the fs-auto-code skill to):",
                "  agent/bin/fs-agent start --checkout ~/workspace/rtc/freeswitch \\",
                "      --task \"Add a unit test for switch_xxx\"",
                "",
                "It appears here within a few seconds; R refreshes now.",
            ]):
                _put(s, 1 + i, x, line)
            return
        y = 1
        for line in header_lines(view):
            _put(s, y, x, line)
            y += 1
        y += 1
        _put(s, y, x, f"{'gate':13} {'req':4} {'status':10} {'it':>3}  reason", curses.A_BOLD)
        y += 1
        rows = app.rows()
        if not rows:
            _put(s, y, x, "(no gates run yet - press g)")
            y += 1
        for i, r in enumerate(rows):
            sel = app.focus == "gates" and i == app.gate_index
            base = curses.A_REVERSE if sel else 0
            _put(s, y, x, f"{r['gate']:13} {'yes' if r['required'] else 'no':4} ", base)
            _put(s, y, x + 19, f"{r['status']:10}", self.status_attr(r["status"]) | base)
            _put(s, y, x + 30, f"{r['iteration'] or '-':>3}  {r['reason']}", base)
            y += 1
        if view.summary and not view.checked_fingerprint and not view.run.get("committed"):
            _put(s, y, x, "(passes not checked against the current code)", curses.A_DIM)
            y += 1
        y += 1
        if app.job and y < h - 3:
            _put(s, y, x, f"output: {app.job.label}  (o for all)", curses.A_BOLD)
            lines = list(app.job.lines)[-(h - 3 - y):]
            for line in lines:
                y += 1
                _put(s, y, x, line)

    def draw_pager(self, h: int, w: int) -> None:
        p = self.app.pager
        assert p is not None
        _put(self.scr, 1, 0, f" {p.title}  ({p.top + 1}/{max(len(p.lines), 1)})",
             curses.A_BOLD)
        for i, line in enumerate(p.lines[p.top: p.top + h - 4]):
            _put(self.scr, 2 + i, 1, line)

    def draw_footer(self, h: int, w: int) -> None:
        app = self.app
        if app.prompt:
            text = f" {app.prompt.label} {app.prompt.text}"
            _put(self.scr, h - 1, 0, text.ljust(w), curses.A_REVERSE)
            try:
                curses.curs_set(1)
                self.scr.move(h - 1, min(len(fit(text, w - 1)), w - 2))
            except curses.error:
                pass
            return
        try:
            curses.curs_set(0)
        except curses.error:
            pass
        _put(self.scr, h - 2, 0, app.message)
        keys = (" q back  j/k scroll  space/b page  g/G top/bottom" if app.pager else
                " g gate auto  H/B/U/S gate  Enter evidence  v diff  r report  "
                "c commit  D discard  x cancel  ? help  q quit")
        _put(self.scr, h - 1, 0, keys.ljust(w), curses.A_REVERSE)


def _loop(stdscr, app: App) -> None:
    screen = Screen(stdscr, app)
    stdscr.keypad(True)
    stdscr.timeout(500)
    while not app.quit:
        app.tick()
        screen.draw()
        try:
            key = stdscr.get_wch()
        except curses.error:
            continue  # timeout
        except KeyboardInterrupt:
            app.request_quit()
            continue
        if key == curses.KEY_RESIZE:
            continue
        h, _ = stdscr.getmaxyx()
        app.handle_key(key, page=max(h - 5, 1))


def run_tui(root: Path) -> int:
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        raise runs.RunError("tui needs an interactive terminal")
    locale.setlocale(locale.LC_ALL, "")
    os.environ.setdefault("ESCDELAY", "25")
    app = App(root)
    curses.wrapper(_loop, app)
    if app.job and app.job.running:
        app.job.cancel()
    return 0
