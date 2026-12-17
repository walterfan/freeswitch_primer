"""Versioned evidence records, run summary and iteration budget."""

from __future__ import annotations

import hashlib
import json
import os
import re
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path

from . import SCHEMA_VERSION

STATUSES = ("pass", "fail", "not_run", "error")


@dataclass
class Record:
    gate: str
    status: str
    reason: str = ""
    command: list[str] = field(default_factory=list)
    exit_code: int | None = None
    duration: float = 0.0
    base: str = ""
    head: str = ""
    fingerprint: str = ""
    iteration: int = 0
    log_excerpt: str = ""
    details: dict = field(default_factory=dict)
    schema: int = SCHEMA_VERSION
    recorded_at: float = 0.0

    def __post_init__(self) -> None:
        if self.status not in STATUSES:
            raise ValueError(f"invalid gate status: {self.status}")


def private_dirs(directory: Path) -> None:
    """Create ``directory`` and any missing parents with mode 0700."""
    missing = []
    d = directory
    while not d.exists():
        missing.append(d)
        d = d.parent
    for d in reversed(missing):
        d.mkdir(mode=0o700)
        os.chmod(d, 0o700)


def write_json(path: Path, data: dict) -> None:
    """Write JSON with owner-only permissions, atomically."""
    private_dirs(path.parent)
    tmp = path.with_suffix(path.suffix + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2, ensure_ascii=False)
        fh.write("\n")
    os.replace(tmp, path)


def read_json(path: Path) -> dict:
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def evidence_dir(state_dir: Path) -> Path:
    return state_dir / "evidence"


def save_record(state_dir: Path, record: Record) -> Path:
    record.recorded_at = record.recorded_at or time.time()
    path = evidence_dir(state_dir) / f"{record.iteration:03d}" / f"{record.gate}.json"
    write_json(path, asdict(record))
    return path


def save_selection(state_dir: Path, iteration: int, selection: dict) -> None:
    write_json(evidence_dir(state_dir) / f"{iteration:03d}" / "selection.json", selection)


def latest_iteration(state_dir: Path) -> int:
    root = evidence_dir(state_dir)
    if not root.is_dir():
        return 0
    numbers = [int(p.name) for p in root.iterdir() if p.is_dir() and p.name.isdigit()]
    return max(numbers, default=0)


def latest_records(state_dir: Path) -> dict[str, tuple[dict, Path]]:
    """Most recent record of each gate across all iterations."""
    found: dict[str, tuple[dict, Path]] = {}
    root = evidence_dir(state_dir)
    if not root.is_dir():
        return found
    for it_dir in sorted(p for p in root.iterdir() if p.is_dir() and p.name.isdigit()):
        for path in sorted(it_dir.glob("*.json")):
            if path.name == "selection.json":
                continue
            data = read_json(path)
            prev = found.get(data["gate"])
            if prev is None or data.get("recorded_at", 0) >= prev[0].get("recorded_at", 0):
                found[data["gate"]] = (data, path)
    return found


def latest_selection(state_dir: Path) -> dict | None:
    it = latest_iteration(state_dir)
    path = evidence_dir(state_dir) / f"{it:03d}" / "selection.json"
    return read_json(path) if it and path.is_file() else None


def summarize(state_dir: Path, fingerprint: str | None = None) -> dict:
    """Aggregate latest records; complete only if every required gate passed.

    When ``fingerprint`` is given, a pass recorded for a different working state
    does not count: the code changed after the gate ran.
    """
    selection = latest_selection(state_dir)
    records = latest_records(state_dir)
    required = list(selection["required"]) if selection else []
    gates = {}
    missing, failing, stale = [], [], []
    for name in sorted(set(required) | set(records)):
        rec = records.get(name)
        entry = {"required": name in required}
        if rec:
            data, path = rec
            entry.update(status=data["status"], reason=data.get("reason", ""),
                         evidence=str(path), iteration=data.get("iteration", 0),
                         fingerprint=data.get("fingerprint", ""))
        else:
            entry.update(status="missing", reason="no evidence recorded")
        gates[name] = entry
        if name not in required:
            continue
        if not rec:
            missing.append(name)
        elif entry["status"] != "pass":
            failing.append(name)
        elif fingerprint is not None and entry["fingerprint"] != fingerprint:
            stale.append(name)
    complete = bool(selection) and not (missing or failing or stale)
    return {
        "schema": SCHEMA_VERSION,
        "complete": complete,
        "iteration": latest_iteration(state_dir),
        "required": required,
        "skipped": selection.get("skipped", {}) if selection else {},
        "missing": missing,
        "failing": failing,
        "stale": stale,
        "gates": gates,
    }


# --- failure signatures and budget -------------------------------------------------

_ERROR_LINE = re.compile(r"error|fail|assert|undefined reference|not found", re.IGNORECASE)


def failure_signature(gate: str, log: str) -> str:
    """Stable hash of the first error-looking line, ignoring numbers and addresses."""
    first = next((ln for ln in log.splitlines() if _ERROR_LINE.search(ln)), "")
    norm = re.sub(r"0x[0-9a-fA-F]+|\d+", "N", first.strip())
    return hashlib.sha256(f"{gate}\0{norm}".encode()).hexdigest()[:16]


def budget_check(run: dict, now: float | None = None) -> str | None:
    """Return a reason string when the run must stop, else None."""
    now = time.time() if now is None else now
    budget = run["budget"]
    state = run["state"]
    if state["iteration"] >= budget["max_iterations"]:
        return f"iteration budget exhausted ({budget['max_iterations']})"
    started = state.get("loop_started_at")
    if started and now - started > budget["max_minutes"] * 60:
        return f"time budget exhausted ({budget['max_minutes']} min)"
    history: list[list[str]] = state.get("failure_history", [])
    limit = budget["max_repeat_failures"]
    if len(history) > limit:
        tail = history[-(limit + 1):]
        if tail[0] and all(sigs == tail[0] for sigs in tail):
            return f"stuck: same failure repeated {limit + 1} times"
    return None
