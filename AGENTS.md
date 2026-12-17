# AGENTS.md - FreeSWITCH Primer

Learning companion for FreeSWITCH: a Sphinx knowledge base, a Chinese
30-day developer tutorial, a SIP test phone, C runtime snippets, and
Docker labs. This is **not** the FreeSWITCH source tree — there is no
`src/`, `conf/`, or `libs/` here. Upstream
[source](https://github.com/signalwire/freeswitch) and the
[Users Manual](https://developer.signalwire.com/freeswitch/) stay
authoritative.

This file is the operating map, not the manual.

freeswitch code: ~/workspace/rtc/freeswitch

## Context Map

- README: [`README.md`](README.md) — learning path and quick start
- PKB: [`man/index.md`](man/index.md) — start here; do not copy its content. Next: [`quick start`](man/0.getting-started/02-quick-start.md), [`repo map`](man/1.architecture/03-repo-map.md), [`conventions`](man/4.development/01-conventions.md), [`runbook`](man/5.operations/01-runbook.md). C runtime (`switch_*` / pools): [`06-c-runtime.md`](man/1.architecture/06-c-runtime.md). SIP packet path: [`05-workflows.md`](man/1.architecture/05-workflows.md); Sofia-SIP: [`02-tech-stack.md`](man/1.architecture/02-tech-stack.md)
- ADRs: [`man/7.appendix/6.decisions/adr/`](man/7.appendix/6.decisions/adr/index.md)
- Tutorial: [`tutorial/README.md`](tutorial/README.md), [syllabus](tutorial/content/zh-CN/syllabus.md)
- SIP Lab: [`tool/README.md`](tool/README.md)
- Auto coding agent (upstream FreeSWITCH): skill `fs-auto-code`, CLI [`agent/README.md`](agent/README.md)

Repo layout — each directory has its own toolchain:

- `docs/` — official Users Manual source submodule, initialized with `git submodule update --init -- docs`
- `man/` — Sphinx PKB (EN + zh_CN catalogs) and unified manual build; Poetry, docs-only deps
- `tutorial/` — `content/` lessons + `manifest.json`, `site/` (C++/Crow, Conan), `module/mod_tutorial/` (out-of-tree module), `labs/`, `deploy/`, `tests/`; CMake + ctest
- `tool/` — SIP Lab: PJSUA2 test phone, `fs-sip-test` CLI, JSON scenarios, local Web Console; uv, Python 3.11
- `snippet/` — C demos against an installed `freeswitch.pc`
- `lab/` — Docker Compose: OpenResty → OpenSIPS → FreeSWITCH + SIP.js web-phone
- `example/` — voice-tutor demo (outbound ESL + local ASR/TTS + Ollama)
- `doc/` — deep-dive notes; `notebook/` — Jupyter (root `pyproject.toml`)
- `agent/` — `fs-agent` CLI for the `fs-auto-code` skill: isolated worktree runs and gates on the upstream checkout; Python stdlib + unittest
- `openspec/` — OpenSpec change proposals and specs

## Commands

FreeSWITCH itself must be built and installed separately (default
`$HOME/fs`); see the PKB quick start. C code here links via
`FREESWITCH_PC_FILE="$HOME/fs/lib/pkgconfig/freeswitch.pc"`.

```bash
make help                                  # all top-level targets
make deps && make build-manual             # official submodule + PKB → man/_build/unified/{en,zh}
make start-manual                          # 127.0.0.1:7008 (stop-manual)
make -C man pkb-check-links                # in-tree PKB links and numbering
make build-tutorial                        # cmake build + site build
make -C tutorial test                      # ctest
make -C tutorial validate                  # lesson content vs manifest
make start-tutorial                        # 127.0.0.1:7009 (stop-tutorial)
make sip-tools && make sip-native          # uv env + pinned PJSUA2 build
make sip-test                              # ruff + pytest -m 'not native'
make sip-console                           # 127.0.0.1:7010
make -C snippet build                      # C runtime demos
make agent-test                            # fs-agent unit tests
agent/bin/fs-agent tui                     # terminal UI over fs-agent runs
make agent-web                             # web UI over fs-agent runs (127.0.0.1:7011)
make code-browser / code-browser-serve     # browsable upstream source, see codebrowser/README.md
```

Single SIP Lab test: `cd tool && uv run --frozen pytest tests/<file>.py::<name>`.
Markers: `native` (needs built PJSUA2), `integration` (external FreeSWITCH).
Always `uv run --frozen`; plain `uv sync` removes the local native wheel.
PJSIP 2.17 needs OpenSSL 3, not 4.

No tree-wide lint gate. `tool/` uses ruff (line length 100). Match
surrounding C style; do not reformat unrelated lines.

## Harness Rules

- Never fabricate paths, APIs, commands, tests, or results; inspect the
  repo or run the command first.
- Ask when ambiguity changes the output; otherwise resolve uncertainty
  by reading files and existing patterns.
- Think before coding: state assumptions, tradeoffs, and success
  criteria before non-trivial edits.
- Keep it simple: solve the requested problem without speculative
  features, one-off abstractions, or future-proofing.
- Make surgical changes: every changed line should trace to the request;
  leave unrelated code and formatting alone.
- Verify before reporting done; a plausible diff is not proof. Tests that
  need a live FreeSWITCH, browser audio, or Docker must be reported as
  not run rather than assumed passing.

## FreeSWITCH Rules (for lesson, lab, and module content)

- Do not mix `modules.conf` (build: `src/mod/...` lines) with
  `modules.conf.xml` (runtime: `<load module="mod_…"/>`).
- Use `$${name}` only for preprocessor vars (`vars.xml`); `${name}` is
  a call-time channel variable.
- Do not edit `freeswitch.xml.fsxml` while the process is running.
- Do not add files to upstream `conf/vanilla` for a module; tutorial XML
  is mounted from `tutorial/deploy/`.
- Vanilla `ClueCon` / `default_password=1234` are demo values; all labs
  assume an isolated network.

## Project Rules

- Do not commit SIP/ESL passwords, API tokens, TLS keys, or SignalWire
  PATs. `lab/.env`, `lab/certs/`, `tool/.local/`, `tool/.native/` are
  git-ignored secret/build locations — don't print or commit them.
- `tool/` profiles reference env var **names** (`FS_SIP_USER`, …), never
  values; real values live in env or `tool/.local/lab.env` (0600).
- Never copy a reference project's native SIP binary, runtime profile,
  credentials, or raw traces into this repository.
- Keep the SIP Lab Web Console loopback-only with token + Host/Origin
  checks and no recording download API.
- Do not treat `man/pyproject.toml` or the root `pyproject.toml` as
  FreeSWITCH runtime dependencies.
- Redact SIP traces and logs before adding them to docs.
- Upstream code changes go through `fs-auto-code` / `agent/bin/fs-agent`:
  work only in its `agent/*` worktree, never push or open PRs, never run
  `make` in the user's checkout (stale autotools outputs reconfigure it),
  and never install into `$HOME/fs` (runs use `$HOME/fs-agent`).

## AI Tooling

Cursor, Claude Code (`CLAUDE.md`), OpenCode, and other AGENTS.md-aware
clients. Skills are mirrored under `.cursor/`, `.claude/`, `.agents/`,
and `.opencode/`. OpenSpec ones are generated per client; `fs-auto-code`
is one identical file in all four — edit `.claude/skills/fs-auto-code/`
and copy it to the others.

## Keeping Current

Update this file when commands, layout, guardrails, or linked docs
move. If `man/` changes, update links here instead of copying content.
After a user correction, add or tighten one concrete rule, then prune.

## graphify

This project has a knowledge graph at graphify-out/ with god nodes, community structure, and cross-file relationships.

When the user types `/graphify`, use the installed graphify skill or instructions before doing anything else.

Rules:
- For codebase questions, first run `graphify query "<question>"` when graphify-out/graph.json exists. Use `graphify path "<A>" "<B>"` for relationships and `graphify explain "<concept>"` for focused concepts. These return a scoped subgraph, usually much smaller than GRAPH_REPORT.md or raw grep output.
- Dirty graphify-out/ files are expected after hooks or incremental updates; dirty graph files are not a reason to skip graphify. Only skip graphify if the task is about stale or incorrect graph output, or the user explicitly says not to use it.
- If graphify-out/wiki/index.md exists, use it for broad navigation instead of raw source browsing.
- Read graphify-out/GRAPH_REPORT.md only for broad architecture review or when query/path/explain do not surface enough context.
- After modifying code, run `graphify update .` to keep the graph current (AST-only, no API cost).
