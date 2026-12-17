# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this repo is

A **learning companion** for FreeSWITCH — not the FreeSWITCH source tree. There is no `src/`, `conf/`, or `libs/` here. Upstream source (`github.com/signalwire/freeswitch`) and the official Users Manual stay authoritative; content here explains and exercises them.

`AGENTS.md` is the shared map for other agent clients; keep it and this file consistent when commands or layout change.

Most prose is Chinese-first (tutorial, `tool/README.md`, `example/`); the PKB under `man/` is English with zh_CN translation catalogs.

## Independent sub-projects

Each top-level directory has its own toolchain. Run commands from the directory they belong to.

| Dir | What | Toolchain |
|---|---|---|
| `man/` | Sphinx Project Knowledge Base (PKB): architecture, SIP/Sofia, media flow, runbooks | Poetry (`man/pyproject.toml` is docs-only, not FreeSWITCH deps) |
| `tutorial/` | 30-day Chinese developer course: `content/` lessons + `manifest.json`, `site/` (C++/Crow teaching site, Conan), `module/mod_tutorial/` (out-of-tree FS module), `labs/`, `deploy/` | CMake + ctest; Python unittest for content contracts |
| `tool/` | SIP Lab: PJSUA2-based test phone, CLI `fs-sip-test`, JSON scenario runner, FastAPI Web Console | uv (`tool/uv.lock`, Python 3.11), ruff, pytest |
| `snippet/` | Small C demos of FS runtime (threads, memory pools, audio bridge) linked against an installed `freeswitch.pc` | CMake/Make |
| `lab/` | Docker Compose stack: OpenResty → OpenSIPS → FreeSWITCH, plus SIP.js web-phone; only route is echo test 9196 | Docker Compose v2, mkcert |
| `example/` | Voice-tutor demo (dial 7700): outbound ESL + sherpa-onnx ASR/TTS + local Ollama Qwen | uv venv, Python 3.12 |
| `doc/` | Standalone deep-dive notes (thread model, memory model, function extension) | — |
| `notebook/` | Jupyter notebooks; root `pyproject.toml` only holds jupyter/pandas/matplotlib for these | uv, Python 3.11 |
| `agent/` | `fs-agent` CLI behind the `fs-auto-code` skill: runs coding tasks on the upstream checkout (`~/workspace/rtc/freeswitch`) in an `agent/*` worktree, gated by diff-hygiene/build/unit/SIP checks | Python 3.11 stdlib, unittest (`make agent-test`) |
| `openspec/` | OpenSpec change proposals (`changes/<id>/{proposal,design,tasks}.md`, `specs/`) | `/opsx:*` / `openspec-*` skills |

## Commands

Top level (`make help` lists all):

```bash
make deps              # poetry install in man/
make build-manual      # Sphinx EN + zh → man/_build/site/{en,zh}
make start-manual      # serve on 127.0.0.1:7008 (stop-manual)
make build-tutorial    # cmake build + ctest targets + site build
make start-tutorial    # teaching site on 127.0.0.1:7009 (stop-tutorial)
make sip-tools         # tool/: create .venv via uv, generate console token
make sip-native        # tool/: build pinned PJSIP/PJSUA2 binding from verified source
make sip-console       # SIP Lab Web Console on 127.0.0.1:7010
make sip-test          # tool/: ruff + pytest -m 'not native'
make agent-test        # agent/: fs-agent unit tests (single: cd agent/tests && python3 -m unittest test_gates.HygieneTest)
agent/bin/fs-agent tui # curses TUI over runs in ~/workspace/rtc/freeswitch-agent (watch/rerun gates, evidence, commit, discard)
make code-browser-serve # FreeSWITCH source browser (codebrowser) on 127.0.0.1:7013; build first with `make code-browser`
make agent-web         # same as a web UI on 127.0.0.1:7011; open the printed URL with #token=...
```

PKB (`cd man`): `make html-en`, `make pkb-check-links` (in-tree links/numbering), `make pkb-check` (staleness), `make pkb-check-i18n`, `make intl-update` / `make compile-intl` for zh_CN catalogs.

Tutorial (`cd tutorial`): `make test` (ctest), `make validate` (lesson content against `content/manifest.json`). Module: `cmake -S module/mod_tutorial -B module/mod_tutorial/build -DFREESWITCH_PC_FILE="$HOME/fs/lib/pkgconfig/freeswitch.pc"` then build + ctest.

SIP Lab (`cd tool`):

```bash
./scripts/test.sh                                   # ruff check src tests && pytest (all)
./scripts/test.sh -m 'not native'                   # no PJSUA2 needed
uv run --frozen pytest tests/test_runner.py::test_name   # single test
uv run --frozen fs-sip-test check examples/call.json     # offline scenario validation
uv run --frozen --env-file .local/lab.env fs-sip-test run examples/hold-resume.json
```

pytest markers: `native` (needs locally built PJSUA2), `integration` (opt-in, needs an external FreeSWITCH). Always use `uv run --frozen`; a plain `uv sync` removes the locally built native wheel (re-run `scripts/build-pjsip.sh` after it). PJSIP 2.17 needs OpenSSL **3**, not 4.

C code in `snippet/` and `tutorial/module/` requires an installed FreeSWITCH (default `$HOME/fs`, set via `FREESWITCH_PC_FILE`).

## Domain rules (for lesson, lab, and module content)

- `modules.conf` (build-time `src/mod/...` list) ≠ `modules.conf.xml` (runtime `<load module=.../>`).
- `$${name}` is a preprocessor var from `vars.xml`; `${name}` is a call-time channel variable.
- Don't edit `freeswitch.xml.fsxml` while FreeSWITCH is running.
- Tutorial/lab content must not add files to upstream `conf/vanilla`; tutorial XML is mounted separately (`tutorial/deploy/`).
- Vanilla `ClueCon` / `default_password=1234` are demo values only; all labs assume an isolated network.

## Repo-specific guardrails

- `tool/` must stay self-contained: never copy a reference project's native SIP binary (`.so`/`.dylib`), runtime profile, credentials, or raw traces into the repo. Real accounts live in env vars / `tool/.local/lab.env` (0600, git-ignored); JSON profiles reference **variable names** like `FS_SIP_USER`, never values.
- `agent/fs_agent/web.py` (fs-agent web UI) keeps the same properties: loopback-only bind, per-process token header, Host/Origin checks, JSON-only POST, run lookup by id (no client paths), CSP without inline script, DOM via textContent, no push action.
- The SIP Lab console binds loopback only, authenticates with `tool/.local/console.token`, checks Host/Origin, and has no recording download API — preserve these properties when changing `tool/src/fs_sip_test/web.py`.
- `lab/.env`, `lab/certs/`, `tool/.local/`, `tool/.native/` are git-ignored and hold secrets/keys — don't print or commit them.
- When `man/` pages move, update links (README, AGENTS.md, tutorial) rather than duplicating content.

- Upstream FreeSWITCH coding uses the `fs-auto-code` skill: never push/PR, never run `make` in the user's checkout (it reconfigures when autotools outputs are stale), never install into `$HOME/fs` (runs use `$HOME/fs-agent`). Done means `fs-agent` gates pass, not that the code looks right. Edit the skill in `.claude/skills/fs-auto-code/` and copy it to `.agents/`, `.cursor/`, `.opencode/`.

## Knowledge graph

`graphify-out/` holds a graphify graph of the repo. For codebase questions, try `graphify query "<question>"` (or `graphify path` / `graphify explain`) before broad grepping; `graphify-out/wiki/index.md` is the navigation entry if present. After modifying code, run `graphify update .`.
