"""Reuse the main checkout's configure arguments for a worktree with a lab prefix."""

from __future__ import annotations

import os
import re
import shlex
import sys
from pathlib import Path

_DROP = {"--no-create", "--no-recursion"}
# FreeSWITCH's configure *derives* these from CFLAGS/CPPFLAGS/LDFLAGS to pass to
# sub-configures; config.log shows them only because of a recheck. Replaying them
# has no effect, so they are dropped and compiler flags come from the environment.
_DERIVED = ("CONFIGURE_CFLAGS=", "CONFIGURE_CXXFLAGS=", "CONFIGURE_LDFLAGS=")
_HOMEBREW_OPENSSL3 = Path("/opt/homebrew/opt/openssl@3")


def parse_config_log(text: str) -> list[str]:
    """Return configure arguments from the ``$ ./configure ...`` line of config.log."""
    for line in text.splitlines()[:40]:
        m = re.match(r"^\s*\$\s+(?:\S*/)?configure(?:\s+(.*))?$", line)
        if m:
            return [a for a in shlex.split(m.group(1) or "")
                    if a not in _DROP and not a.startswith(_DERIVED)]
    raise ValueError("no configure command line found in config.log")


def _option(args: list[str], name: str) -> str | None:
    for a in args:
        if a.startswith(name + "="):
            return a.split("=", 1)[1]
    return None


def _replace_path(value: str, old: str, new: str) -> str:
    # Replace ``old`` only as a whole path (followed by '/', a separator, or end).
    return re.sub(re.escape(old) + r"(?=/|\s|'|\"|:|$)", new, value)


def rewrite_prefix(args: list[str], lab_prefix: str) -> list[str]:
    """Point --prefix and --with-modinstdir at ``lab_prefix``; keep everything else."""
    old = _option(args, "--prefix")
    out: list[str] = []
    for a in args:
        if a.startswith("--prefix=") or a.startswith("--with-modinstdir="):
            continue
        out.append(_replace_path(a, old, lab_prefix) if old else a)
    return [f"--prefix={lab_prefix}", f"--with-modinstdir={lab_prefix}/mod", *out]


def pin_openssl(prefix: str, base_env: dict[str, str] | None = None) -> dict[str, str]:
    """Environment that puts an OpenSSL install ahead of generic include/lib dirs.

    configure.ac *appends* ``-I/opt/homebrew/include`` and ``-L/opt/homebrew/lib``
    on macOS, where ``include/openssl`` may point at OpenSSL 4 (rejected by the
    ``DTLSv1_method`` check). Flags given in CPPFLAGS/LDFLAGS come first and win.
    """
    base = os.environ if base_env is None else base_env

    def front(var: str, flag: str) -> str:
        current = base.get(var, "")
        return flag if not current else f"{flag} {current}"

    pkg = f"{prefix}/lib/pkgconfig"
    current_pkg = base.get("PKG_CONFIG_PATH", "")
    return {
        "CPPFLAGS": front("CPPFLAGS", f"-I{prefix}/include"),
        "LDFLAGS": front("LDFLAGS", f"-L{prefix}/lib"),
        "PKG_CONFIG_PATH": pkg + (os.pathsep + current_pkg if current_pkg else ""),
    }


def detect_openssl3() -> str | None:
    if sys.platform == "darwin" and (_HOMEBREW_OPENSSL3 / "lib" / "pkgconfig").is_dir():
        return str(_HOMEBREW_OPENSSL3)
    return None


def plan_configure(
    checkout: Path, lab_prefix: str, openssl_prefix: str | None
) -> tuple[list[str], dict[str, str], str]:
    """Configure args/env for a worktree. Returns (args, env, source description)."""
    log = checkout / "config.log"
    if log.is_file():
        args = parse_config_log(log.read_text(encoding="utf-8", errors="replace"))
        source = "config.log"
    else:
        args, source = ["--disable-fhs"], "default"
    args = rewrite_prefix(args, lab_prefix)
    env: dict[str, str] = {}
    if openssl_prefix:
        env = pin_openssl(openssl_prefix)
    return args, env, source
