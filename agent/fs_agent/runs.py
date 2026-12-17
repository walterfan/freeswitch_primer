"""Run lifecycle: isolated worktree + local branch, run state, discard."""

from __future__ import annotations

import hashlib
import os
import re
import subprocess
import time
from pathlib import Path

from . import SCHEMA_VERSION
from .configure import detect_openssl3, plan_configure
from .evidence import private_dirs, read_json, write_json

STATE_DIRNAME = ".fs-agent"
BRANCH_PREFIX = "agent/"
DEFAULT_WORKTREE_ROOT = Path.home() / "workspace" / "rtc" / "freeswitch-agent"
DEFAULT_LAB_PREFIX = str(Path.home() / "fs-agent")
DEFAULT_BUDGET = {"max_iterations": 6, "max_minutes": 90, "max_repeat_failures": 2}
# A remote name that cannot exist, so a bare ``git push`` has nowhere to go.
NO_PUSH_REMOTE = "fs-agent-no-push"


class RunError(Exception):
    """User-facing error; message is safe to print."""


def git(cwd: Path | str, *args: str, check: bool = True) -> str:
    proc = subprocess.run(
        ["git", "-C", str(cwd), *args],
        stdin=subprocess.DEVNULL, capture_output=True, text=True,
    )
    if check and proc.returncode != 0:
        raise RunError(f"git {' '.join(args[:2])} failed: {proc.stderr.strip()[:300]}")
    return proc.stdout.strip()


# --- checkout validation ------------------------------------------------------------

def validate_checkout(checkout: Path) -> Path:
    checkout = checkout.expanduser().resolve()
    if not checkout.is_dir():
        raise RunError(f"checkout does not exist: {checkout}")
    top = git(checkout, "rev-parse", "--show-toplevel", check=False)
    if not top:
        raise RunError(f"not a git repository: {checkout}")
    top_path = Path(top).resolve()
    if top_path != checkout:
        raise RunError(f"pass the repository root ({top_path}), not a subdirectory")
    if not (checkout / "src" / "switch.c").is_file():
        raise RunError(f"not a FreeSWITCH tree (missing src/switch.c): {checkout}")
    return checkout


# --- naming ---------------------------------------------------------------------------

def slugify(text: str, limit: int = 40) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return (slug[:limit].rstrip("-")) or "task"


def unique_branch(checkout: Path, base_name: str) -> str:
    existing = set(git(checkout, "for-each-ref", "--format=%(refname:short)",
                       "refs/heads/").splitlines())
    name, n = base_name, 2
    while name in existing:
        name, n = f"{base_name}-{n}", n + 1
    return name


# --- state ----------------------------------------------------------------------------

def state_dir(worktree: Path) -> Path:
    return worktree / STATE_DIRNAME


def run_file(worktree: Path) -> Path:
    return state_dir(worktree) / "run.json"


def load_run(worktree: Path) -> dict:
    path = run_file(Path(worktree).expanduser().resolve())
    if not path.is_file():
        raise RunError(f"no fs-agent run in {worktree} (missing {STATE_DIRNAME}/run.json)")
    return read_json(path)


def save_run(run: dict) -> None:
    write_json(run_file(Path(run["worktree"])), run)


def _protect_worktree(worktree: Path) -> None:
    sd = state_dir(worktree)
    sd.mkdir(mode=0o700, exist_ok=True)
    os.chmod(sd, 0o700)
    # Self-ignoring state dir: no change to the shared info/exclude or .gitignore.
    (sd / ".gitignore").write_text("*\n")
    # Push guard scoped to the agent branch only; git removes the entry when the
    # branch is deleted, so the checkout's own config is otherwise untouched.
    branch = git(worktree, "branch", "--show-current")
    if branch.startswith(BRANCH_PREFIX):
        git(worktree, "config", f"branch.{branch}.pushRemote", NO_PUSH_REMOTE)


def _new_run(checkout: Path, worktree: Path, branch: str, base: str, task: str,
             task_source: str, lab_prefix: str, openssl_prefix: str | None,
             budget: dict, reused_from: str | None) -> dict:
    args, env, source = plan_configure(checkout, lab_prefix, openssl_prefix)
    return {
        "schema": SCHEMA_VERSION,
        "run_id": worktree.name,
        "task": task,
        "task_source": task_source,
        "checkout": str(checkout),
        "worktree": str(worktree),
        "branch": branch,
        "base": base,
        "created_at": time.time(),
        "reused_from": reused_from,
        "lab_prefix": lab_prefix,
        "configure": {"args": args, "env": env, "source": source,
                      "openssl_prefix": openssl_prefix},
        "plan": {"files": [], "tests": [], "scenarios": [], "runtime": False,
                 "allowed_hosts": [], "summary": "", "acceptance": []},
        "budget": dict(budget),
        "state": {"iteration": 0, "loop_started_at": None, "failure_history": []},
        "committed": None,
    }


def start(checkout: Path, task: str, *, task_source: str = "text", base: str = "HEAD",
          worktree_root: Path = DEFAULT_WORKTREE_ROOT, lab_prefix: str = DEFAULT_LAB_PREFIX,
          openssl_prefix: str | None = "auto", budget: dict | None = None,
          today: str | None = None) -> dict:
    """Create a fresh worktree and branch from ``base`` without touching the checkout."""
    checkout = validate_checkout(checkout)
    worktree_root = worktree_root.expanduser().resolve()
    if worktree_root == checkout or checkout in worktree_root.parents:
        raise RunError("worktree root must not be inside the checkout")
    base_sha = git(checkout, "rev-parse", "--verify", f"{base}^{{commit}}")
    day = today or time.strftime("%Y%m%d")
    branch = unique_branch(checkout, f"{BRANCH_PREFIX}{day}-{slugify(task)}")
    run_id = branch[len(BRANCH_PREFIX):].replace("/", "-")
    worktree = worktree_root / run_id
    n = 2
    while worktree.exists():
        worktree, n = worktree_root / f"{run_id}-{n}", n + 1
    worktree_root.mkdir(parents=True, exist_ok=True)
    git(checkout, "worktree", "add", "-b", branch, str(worktree), base_sha)
    _protect_worktree(worktree)
    if openssl_prefix == "auto":
        openssl_prefix = detect_openssl3()
    run = _new_run(checkout, worktree, branch, base_sha, task, task_source, lab_prefix,
                   openssl_prefix, {**DEFAULT_BUDGET, **(budget or {})}, None)
    save_run(run)
    return run


def reuse(worktree: Path, task: str, *, task_source: str = "text",
          budget: dict | None = None, today: str | None = None) -> dict:
    """Start a new run on a clean, already-built worktree of a previous run."""
    worktree = worktree.expanduser().resolve()
    old = load_run(worktree)
    if old.get("committed") is None and git(worktree, "rev-parse", "HEAD") != old["base"]:
        raise RunError("worktree branch has commits that were not delivered by fs-agent")
    if changed_files(worktree, "HEAD"):
        raise RunError("worktree has uncommitted changes; discard or commit them first")
    checkout = Path(old["checkout"])
    day = today or time.strftime("%Y%m%d")
    branch = unique_branch(checkout, f"{BRANCH_PREFIX}{day}-{slugify(task)}")
    git(worktree, "switch", "--quiet", "-c", branch, old["base"])
    _protect_worktree(worktree)
    run = _new_run(checkout, worktree, branch, old["base"], task, task_source,
                   old["lab_prefix"], old["configure"].get("openssl_prefix"),
                   {**DEFAULT_BUDGET, **(budget or {})}, old["branch"])
    run["configure"] = old["configure"]
    # Archive the previous run's state so its evidence cannot satisfy this run.
    sd = state_dir(worktree)
    archive = sd / "previous" / old["branch"].replace("/", "-")
    private_dirs(archive)
    for name in ("evidence", "summary.json", "report.md", "run.json"):
        src = sd / name
        if src.exists():
            src.rename(archive / name)
    save_run(run)
    return run


def discard_commands(run: dict) -> list[str]:
    return [
        f"git -C {run['checkout']} worktree remove --force {run['worktree']}",
        f"git -C {run['checkout']} branch -D {run['branch']}",
    ]


def discard(worktree: Path) -> list[str]:
    """Remove the run's worktree and branch. Refuses anything not created by fs-agent."""
    worktree = worktree.expanduser().resolve()
    run = load_run(worktree)
    checkout = Path(run["checkout"])
    if not run["branch"].startswith(BRANCH_PREFIX):
        raise RunError(f"refusing to delete non-agent branch {run['branch']}")
    listed = git(checkout, "worktree", "list", "--porcelain")
    if f"worktree {worktree}" not in listed.splitlines():
        raise RunError(f"{worktree} is not a registered worktree of {checkout}")
    current = git(worktree, "branch", "--show-current")
    git(checkout, "worktree", "remove", "--force", str(worktree))
    for br in dict.fromkeys([run["branch"], current]):
        if br and br.startswith(BRANCH_PREFIX):
            git(checkout, "branch", "-D", br)
    return discard_commands(run)


# --- working-state fingerprint ----------------------------------------------------------

PRODUCTS_FILE = "build-products.txt"


def build_products(worktree: Path) -> set[str]:
    """Paths the build itself created or rewrote (not changes made by the agent).

    Upstream's .gitignore does not cover every artifact, and a fork may even track
    a generated file; a build would otherwise look like an out-of-scope change,
    churn the fingerprint, and end up in the commit.
    """
    path = state_dir(worktree) / PRODUCTS_FILE
    if not path.is_file():
        return set()
    return {ln for ln in path.read_text(encoding="utf-8").splitlines() if ln}


def add_build_products(worktree: Path, paths: set[str]) -> None:
    if not paths:
        return
    merged = build_products(worktree) | paths
    path = state_dir(worktree) / PRODUCTS_FILE
    path.write_text("\n".join(sorted(merged)) + "\n", encoding="utf-8")
    path.chmod(0o600)


def _raw_changed(worktree: Path, base: str) -> tuple[list[str], list[str]]:
    tracked = git(worktree, "diff", "--name-only", base).splitlines()
    untracked = git(worktree, "ls-files", "--others", "--exclude-standard").splitlines()
    return [f for f in tracked if f], [f for f in untracked if f]


def untracked_files(worktree: Path) -> list[str]:
    products = build_products(worktree)
    return [f for f in git(worktree, "ls-files", "--others", "--exclude-standard").splitlines()
            if f and f not in products]


def changed_files(worktree: Path, base: str) -> list[str]:
    """Files differing from ``base`` (committed, staged, unstaged, untracked),
    excluding build products."""
    tracked, untracked = _raw_changed(worktree, base)
    products = build_products(worktree)
    return sorted({f for f in tracked + untracked if f not in products})


def _file_hash(path: Path) -> str:
    if path.is_symlink():
        return "link:" + os.readlink(path)
    if not path.is_file():
        return "absent"
    return hashlib.sha256(path.read_bytes()).hexdigest()


def snapshot(worktree: Path, base: str) -> dict[str, str]:
    """Content hash of every path that differs from ``base`` right now."""
    tracked, untracked = _raw_changed(worktree, base)
    return {f: _file_hash(worktree / f) for f in set(tracked + untracked)}


def record_build_products(worktree: Path, before: dict[str, str], base: str) -> set[str]:
    """Mark paths that appeared or changed between ``before`` and now as products."""
    after = snapshot(worktree, base)
    products = {f for f, h in after.items() if before.get(f) != h}
    add_build_products(worktree, products)
    return products


def diff_text(worktree: Path, base: str, *args: str) -> str:
    """``git diff <args> base`` limited to non-product paths."""
    paths = [f for f in _raw_changed(worktree, base)[0] if f not in build_products(worktree)]
    if not paths:
        return ""
    return git(worktree, "diff", *args, base, "--", *paths)


def fingerprint(worktree: Path, base: str) -> str:
    """Hash of the diff from ``base`` plus untracked file contents (no build products)."""
    h = hashlib.sha256()
    h.update(diff_text(worktree, base, "--binary").encode())
    for rel in untracked_files(worktree):
        path = worktree / rel
        h.update(b"\0" + rel.encode() + b"\0")
        if path.is_file() and not path.is_symlink():
            h.update(path.read_bytes())
    return h.hexdigest()[:20]
