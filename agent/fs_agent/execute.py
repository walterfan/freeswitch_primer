"""Bounded, non-interactive command execution for gates."""

from __future__ import annotations

import os
import signal
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path

from .redact import redact

MAX_LINES = 200
MAX_LINE_CHARS = 500


@dataclass
class Result:
    command: list[str]
    cwd: str
    exit_code: int | None
    duration: float
    timed_out: bool
    output: str = field(repr=False)

    @property
    def ok(self) -> bool:
        return self.exit_code == 0 and not self.timed_out


def excerpt(text: str, env: dict[str, str] | None = None) -> str:
    """Redacted tail of ``text``: last MAX_LINES lines, each cut to MAX_LINE_CHARS."""
    lines = redact(text, env).splitlines()[-MAX_LINES:]
    return "\n".join(
        line if len(line) <= MAX_LINE_CHARS else line[:MAX_LINE_CHARS] + "…" for line in lines
    )


def _kill_group(proc: subprocess.Popen) -> bytes:
    """SIGTERM the child's process group, SIGKILL after 10 s; return remaining output."""
    try:
        os.killpg(proc.pid, signal.SIGTERM)
        out, _ = proc.communicate(timeout=10)
    except (subprocess.TimeoutExpired, ProcessLookupError):
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        out, _ = proc.communicate()
    return out or b""


def run(
    command: list[str],
    cwd: str | Path,
    timeout: float,
    env: dict[str, str] | None = None,
) -> Result:
    """Run ``command`` without a shell, killing its process group on timeout."""
    full_env = dict(os.environ)
    if env:
        full_env.update(env)
    start = time.monotonic()
    try:
        proc = subprocess.Popen(
            command,
            cwd=str(cwd),
            env=full_env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
    except OSError as exc:
        return Result(command, str(cwd), None, time.monotonic() - start, False,
                      f"cannot start {command[0]}: {exc.strerror}")
    timed_out = False
    try:
        out, _ = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        timed_out = True
        out = _kill_group(proc)
    except KeyboardInterrupt:
        # The child runs in its own session, so Ctrl-C (or a TUI cancel) does not
        # reach it; stop it before propagating instead of leaving `make` behind.
        _kill_group(proc)
        raise
    text = out.decode("utf-8", errors="replace") if out else ""
    return Result(command, str(cwd), proc.returncode, time.monotonic() - start, timed_out, text)
