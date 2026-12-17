"""Build the official manual and the PKB with one search index per language."""

import argparse
from collections import defaultdict
import fcntl
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory

from markdown_it import MarkdownIt
from markdown_it.tree import SyntaxTreeNode
from myst_parser.mdit_to_docutils.base import compute_unique_slug


PKB = Path(__file__).resolve().parents[1]
UPSTREAM = "https://developer.signalwire.com/freeswitch/"
TOPICS = (
    ("dialplan/xml/index", "XML Dialplan", "1.architecture/04-data-and-api"),
    ("users-and-endpoints/sip-profiles/index", "SIP Profiles", "1.architecture/05-workflows"),
    ("programming/esl-inbound/index", "Inbound ESL", "1.architecture/04-data-and-api"),
    ("integration/event-socket/index", "Event Socket", "1.architecture/04-data-and-api"),
)
HOMES = {
    "en": (
        "# FreeSWITCH Documentation\n\n"
        "- [Official Users Manual](official/index.md) for configuration, modules, and operations.\n"
        "- [Developer Knowledge Base](0.getting-started/index.md) for source code, architecture, "
        "and development workflows.\n"
    ),
    "zh_CN": (
        "# FreeSWITCH 文档\n\n"
        "- [官方用户手册（英文）](official/index.md)涵盖配置、模块和运维。\n"
        "- [开发者知识库](0.getting-started/index.md)涵盖源码、架构和开发流程。\n"
    ),
}
LANDING = """<!doctype html>
<html lang="en">
<meta charset="utf-8">
<meta http-equiv="refresh" content="0; url=en/">
<title>FreeSWITCH Documentation</title>
<a href="en/">English</a> · <a href="zh/" lang="zh-CN">中文</a>
</html>
"""


def copy_sources(source: Path, target: Path, suffixes: set[str]) -> None:
    for directory, children, files in os.walk(source):
        folder = Path(directory)
        children[:] = [
            name for name in children
            if (name == "_template" or not name.startswith((".", "_")))
            and not (folder / name).is_symlink()
        ]
        for name in files:
            original = folder / name
            if original.suffix not in suffixes or original.is_symlink() or not original.is_file():
                continue
            output = target / original.relative_to(source)
            output.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(original, output)


def stage_official_manual(repository: Path, official: Path) -> None:
    docs = repository / "docs"
    docs_root = docs.resolve()
    pages: dict[Path, tuple[Path, str]] = {}
    anchors: dict[Path, dict[str, str]] = {}
    routes: set[Path] = set()
    for path in sorted(docs.rglob("*.mdx")):
        if path.is_symlink() or not path.resolve().is_relative_to(docs_root):
            continue
        frontmatter = re.match(r"---\n(.*?)\n---\n(.*)", path.read_text(encoding="utf-8"), re.S)
        if frontmatter is None:
            raise ValueError(f"Missing front matter: {path.relative_to(docs)}")
        slug = re.search(r"^slug: (/[a-zA-Z0-9_/-]*)$", frontmatter[1], re.M)
        if slug is None:
            raise ValueError(f"Missing or invalid slug: {path.relative_to(docs)}")
        route = Path(slug[1].lstrip("/")) / "index.md"
        if route in routes:
            raise ValueError(f"Duplicate official route: {route}")
        routes.add(route)
        markdown = frontmatter[2].lstrip()
        if not markdown.startswith("# "):
            title = re.search(r"^title: (.+)$", frontmatter[1], re.M)
            if title is None:
                raise ValueError(f"Missing title: {path.relative_to(docs)}")
            heading = title[1].strip('"')
            markdown = f"# {heading}\n\n{markdown}"
        markdown, anchors[route] = convert_heading_ids(markdown)
        pages[path.resolve()] = (route, markdown)

    children: dict[Path, list[Path]] = defaultdict(list)
    for route in sorted(routes):
        if route != Path("index.md"):
            parent = route.parent.parent / "index.md"
            if parent not in routes:
                raise ValueError(f"Missing official section for {route}")
            children[parent].append(route)

    for path, (route, markdown) in pages.items():
        markdown = convert_mdx(markdown, path, route, pages, anchors, docs_root)
        if route == Path("reference/release-notes-enterprise/index.md"):
            markdown = markdown.replace("\n### List of releases:", "\n## List of releases:", 1)
        if route == Path("index.md"):
            markdown = markdown.replace(
                "## How to Use This Manual",
                "(how-to-use-this-manual)=\n## FreeSwitch Offical  Manual",
                1,
            )
        if children[route]:
            entries = "\n".join(
                child.relative_to(route.parent).with_suffix("").as_posix()
                for child in children[route]
            )
            markdown += f"\n\n```{{toctree}}\n:maxdepth: 2\n\n{entries}\n```\n"
        target = official / route
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(markdown, encoding="utf-8")

    copy_sources(repository / "static" / "img", official / "_static" / "img",
                 {".svg", ".png", ".jpg", ".jpeg", ".webp", ".gif"})


def convert_heading_ids(markdown: str) -> tuple[str, dict[str, str]]:
    lines = markdown.splitlines(keepends=True)
    ids = {}
    for heading in SyntaxTreeNode(MarkdownIt().parse(markdown)).walk():
        if heading.type == "heading" and heading.map:
            line = heading.map[0]
            marker = re.search(r"[ \t]+\{#([\w.-]+)\}[ \t]*$", lines[line])
            if marker:
                ids[line] = marker[1]
                lines[line] = lines[line][:marker.start()] + "\n"
    converted = "".join(lines)
    slugs = set()
    aliases = {}
    for heading in SyntaxTreeNode(MarkdownIt().parse(converted)).walk():
        if heading.type == "heading" and heading.map:
            slug = compute_unique_slug(heading, slugs)
            slugs.add(slug)
            if heading.map[0] in ids:
                aliases[ids[heading.map[0]]] = slug
    return converted, aliases


def convert_mdx(
    markdown: str, source: Path, route: Path,
    pages: dict[Path, tuple[Path, str]], anchors: dict[Path, dict[str, str]], docs: Path,
) -> str:
    def relative(target: Path) -> str:
        return Path(os.path.relpath(target, route.parent)).as_posix()

    def rewrite_link(match: re.Match[str]) -> str:
        destination, fragment = match[1], match[2] or ""
        if not destination:
            return f"]({fragment_for(route, fragment)})"
        if destination.startswith("/"):
            target = Path(destination.lstrip("/")) / "index.md"
            if target in anchors:
                return f"]({relative(target)}{fragment_for(target, fragment)})"
            return f"]({UPSTREAM}{destination.lstrip('/')}{fragment})"
        linked = (source.parent / destination).resolve()
        if linked in pages:
            target = pages[linked][0]
            return f"]({relative(target)}{fragment_for(target, fragment)})"
        if linked.is_relative_to(docs):
            upstream_path = linked.relative_to(docs).with_suffix("").as_posix()
            return f"]({UPSTREAM}{upstream_path}{fragment})"
        return match[0]

    def fragment_for(target: Path, fragment: str) -> str:
        return f"#{anchors[target].get(fragment[1:], fragment[1:])}" if fragment else ""

    def render_callout(match: re.Match[str]) -> str:
        attributes, body = match.groups()
        title = re.search(r'title="([^"\n]+)"', attributes)
        url = re.search(r'href="(https://signalwire\.com/[^"\s<>]+)"', attributes)
        label = re.search(r'linkText="([^"\[\]\n]+)"', attributes)
        heading = f"**{title[1]}**\n\n" if title else ""
        link = f"\n\n[{label[1]}](<{url[1]}>)" if label and url else ""
        return f"{heading}{body.strip()}{link}\n"

    def prose(text: str) -> str:
        text = re.sub(r"^(?:import .* from ['\"]@(?:theme|docusaurus)/.*|<DocCardList\s*/>)\n?",
                      "", text, flags=re.M)
        text = re.sub(r"^<SignalWireCallout\b([^>]*)>(.*?)^</SignalWireCallout>",
                      render_callout, text, flags=re.M | re.S)
        logo = relative(Path("_static/img/signalwire-logo-color.svg"))
        text = re.sub(r"<a\b[^>]*>\s*<ThemedImage\b.*?/>\s*</a>", f"![SignalWire]({logo})",
                      text, flags=re.S)
        text = re.sub(r"^:::(note|tip|warning)(?:[ \t]+(.*))?$",
                      lambda m: f":::{{{m[1]}}}\n" + (f"\n**{m[2]}**\n" if m[2] else ""),
                      text, flags=re.M)
        return re.sub(r"\]\(((?:/(?!/)[\w/-]*|[^():#\s]+\.mdx)?)(#[^\s)]+)?\)",
                      lambda m: rewrite_link(m) if m[1] or m[2] else m[0], text)

    lines = markdown.splitlines(keepends=True)
    blocks = []
    start = 0
    for token in MarkdownIt().parse(markdown):
        if token.type in {"fence", "code_block"} and token.map:
            first, end = token.map
            blocks.append(prose("".join(lines[start:first])))
            blocks.append("".join(lines[first:end]))
            start = end
    blocks.append(prose("".join(lines[start:])))
    return "".join(blocks)


def stage_sources(repository: Path, source: Path) -> str:
    for chapter in sorted(PKB.glob("[0-9].*")):
        if chapter.is_dir() and not chapter.is_symlink():
            copy_sources(chapter, source / chapter.name, {".md", ".rst"})
    shutil.copyfile(PKB / "conf.py", source / "conf.py")
    for folder, suffixes in (
        ("_templates", {".html"}),
        ("_static", {".css", ".js"}),
        ("locale", {".po"}),
    ):
        copy_sources(PKB / folder, source / folder, suffixes)

    official = source / "official"
    stage_official_manual(repository, official)
    add_intro(
        official / "index.md",
        f"English edition of the [SignalWire FreeSWITCH Users Manual]({UPSTREAM}).",
    )

    for official_page, title, pkb_page in TOPICS:
        add_intro(
            official / f"{official_page}.md",
            f"{{doc}}`Developer notes and source references </{pkb_page}>`",
        )
        # Resolve the paths with Sphinx so these links also work in the Chinese site.
        add_intro(source / f"{pkb_page}.md", f"{{doc}}`Official {title} </official/{official_page}>`")

    _, _, home = (PKB / "index.md").read_text(encoding="utf-8").partition("\n")
    return "\n```{toctree}\n:maxdepth: 1\n:hidden:\n\nofficial/index\n```\n" + home


def add_intro(page: Path, text: str) -> None:
    title, _, body = page.read_text(encoding="utf-8").partition("\n")
    page.write_text(f"{title}\n\n{text}\n{body}", encoding="utf-8")


def build(repository: Path, site: Path) -> None:
    if repository.is_symlink() or not (repository / "docs" / "docs" / "index.mdx").is_file():
        raise SystemExit("Initialize the official manual with git submodule update --init -- docs.")
    if site != PKB / "_build" / "unified" or site.parent.is_symlink():
        raise SystemExit("The unified output must be man/_build/unified.")
    site.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix="manual-", dir=site.parent) as workdir:
        work = Path(workdir)
        source = work / "source"
        source.mkdir()
        result = work / "site"
        home = stage_sources(repository, source)
        subprocess.run(
            ["sphinx-intl", "build", "-d", str(source / "locale"), "-l", "zh_CN"],
            check=True,
        )
        for language, route in (("en", "en"), ("zh_CN", "zh")):
            (source / "index.md").write_text(HOMES[language] + home, encoding="utf-8")
            subprocess.run(
                [sys.executable, "-m", "sphinx", "-b", "html", "-d", str(work / route),
                 str(source), str(result / route)],
                env={**os.environ, "SPHINX_LANGUAGE": language, "PRIMER_UNIFIED_MANUAL": "1"},
                check=True,
            )
        (result / "index.html").write_text(LANDING, encoding="utf-8")
        previous = work / "previous"
        with (site.parent / ".manual-publish.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            if site.is_symlink() or (site.exists() and not site.is_dir()):
                raise SystemExit("The manual output path must be a directory.")
            if site.exists():
                site.rename(previous)
            try:
                result.rename(site)
            except OSError:
                if previous.exists():
                    previous.rename(site)
                raise


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("repository", type=Path)
    parser.add_argument("site", type=Path)
    args = parser.parse_args()
    build(args.repository.absolute(), args.site.absolute())
