"""Map changed paths to build targets and related unit tests (design D5).

Test lists are parsed from Makefile.am files. ``make`` is never run here: in a
checkout with stale autotools outputs even ``make print_tests`` reconfigures.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

_MOD_RE = re.compile(r"^src/mod/([^/]+)/(mod_[^/]+)/")
_DOC_SUFFIXES = {".md", ".txt", ".rst", ".html", ".adoc"}


@dataclass(frozen=True)
class Test:
    name: str          # e.g. "switch_utils" or "test/test_nuafail"
    directory: str     # repo-relative directory containing the Makefile, e.g. "tests/unit"

    @property
    def id(self) -> str:
        return f"{self.directory}/{self.name}"


@dataclass
class Selection:
    build_targets: list[tuple[str, str]] = field(default_factory=list)  # (dir, target)
    tests: list[Test] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "build_targets": [{"dir": d, "target": t} for d, t in self.build_targets],
            "tests": [t.id for t in self.tests],
            "notes": self.notes,
        }


def _am_variable(text: str, var: str) -> list[str]:
    """Values assigned to ``var`` (=, +=) in a Makefile.am, across continuations."""
    text = re.sub(r"\\\n", " ", text)
    values: list[str] = []
    for line in text.splitlines():
        m = re.match(rf"^\s*{re.escape(var)}\s*\+?=\s*(.*)$", line)
        if m:
            values += [v for v in m.group(1).split() if not v.startswith("$(")]
    return values


def unit_tests(tree: Path) -> list[str]:
    am = tree / "tests" / "unit" / "Makefile.am"
    if not am.is_file():
        return []
    return _am_variable(am.read_text(errors="replace"), "noinst_PROGRAMS")


def module_tests(tree: Path, moddir: str) -> list[str]:
    am = tree / moddir / "Makefile.am"
    if not am.is_file():
        return []
    return _am_variable(am.read_text(errors="replace"), "TESTS")


def related_core_tests(stem: str, available: list[str]) -> list[str]:
    """Same-name test, else the longest underscore prefix (>= 2 parts) with matches."""
    if stem in available:
        return [stem]
    parts = stem.split("_")
    for n in range(len(parts) - 1, 1, -1):
        prefix = "_".join(parts[:n])
        matches = [t for t in available if t == prefix or t.startswith(prefix + "_")]
        if matches:
            return sorted(matches)
    return []


def select(tree: Path, changed: list[str], extra_tests: list[str] | None = None) -> Selection:
    sel = Selection()
    available = unit_tests(tree)
    tests: dict[str, Test] = {}
    core_build = False
    modules: dict[str, None] = {}
    unit_targets: dict[str, None] = {}

    for path in changed:
        p = Path(path)
        mod = _MOD_RE.match(path)
        if mod:
            moddir = f"src/mod/{mod.group(1)}/{mod.group(2)}"
            modules[moddir] = None
            for name in module_tests(tree, moddir):
                tests[f"{moddir}/{name}"] = Test(name, moddir)
        elif path.startswith("tests/unit/") and p.suffix == ".c":
            stem = p.stem
            unit_targets[stem] = None
            if stem in available:
                tests[f"tests/unit/{stem}"] = Test(stem, "tests/unit")
            else:
                sel.notes.append(f"{path}: not listed in tests/unit/Makefile.am noinst_PROGRAMS")
        elif path == "tests/unit/Makefile.am":
            pass
        elif (path.startswith("src/") and p.suffix in {".c", ".h", ".cpp"}
              and not path.startswith("src/mod/")):
            core_build = True
            for name in related_core_tests(p.stem, available):
                tests[f"tests/unit/{name}"] = Test(name, "tests/unit")
        elif p.suffix in _DOC_SUFFIXES or path.startswith(("docs/", "man/")):
            sel.notes.append(f"{path}: documentation, no build or tests")
        else:
            sel.notes.append(f"{path}: no build/test mapping")

    for name in extra_tests or []:
        if "/" in name:
            directory, _, base = name.rpartition("/")
            if directory.startswith("src/mod/"):
                moddir = "/".join(directory.split("/")[:4])
                tests[name] = Test(name[len(moddir) + 1:], moddir)
                continue
            tests[name] = Test(base, directory)
        else:
            tests[f"tests/unit/{name}"] = Test(name, "tests/unit")

    if core_build:
        sel.build_targets.append((".", "libfreeswitch.la"))
    sel.build_targets += [(m, "all") for m in modules]
    for stem in unit_targets:
        sel.build_targets.append(("tests/unit", stem))
    sel.tests = sorted(tests.values(), key=lambda t: t.id)
    return sel
