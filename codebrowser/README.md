# FreeSWITCH code browser (KDAB codebrowser)

Source-Insight-style browsing in a web page: hover/click any symbol to jump to its
definition or list its uses, file tree, and function search. Compiler-accurate (Clang),
so FreeSWITCH's macros resolve correctly.

```bash
make code-browser         # first run: build generator, bootstrap+configure+bear make, generate (long)
make code-browser-serve   # http://127.0.0.1:7013/freeswitch/  (loopback only)
```

Steps individually: `codebrowser/codebrowser.sh {deps|tree|compiledb|generate|serve}`.

Layout (default `~/workspace/rtc/freeswitch-codebrowser/`, override with `CB_HOME`):
`src/` detached worktree of your checkout's HEAD (the build happens here), `codebrowser-src/`
and `build/` the generator, `html/` the output (~300 MB), `prefix/` configure prefix (never installed).

Notes:
- Your checkout is only touched by `git worktree add --detach`; `make` never runs there. Remove with
  `git -C ~/workspace/rtc/freeswitch worktree remove --force ~/workspace/rtc/freeswitch-codebrowser/src`.
- Needs `brew install llvm bear cmake`. The generator source is patched for Clang 23
  (`PrintingPolicy::AnonymousTagLocations` was renamed); `deps` applies it.
- `make -k` is used under `bear`: modules that fail to build (e.g. `mod_av` with current Homebrew FFmpeg)
  are missing from the browse index, and code in them shows without cross-references.
- To refresh after your branch moves: delete `src/` (remove the worktree), rerun `make code-browser`.
- **License:** codebrowser is CC BY-NC-SA 3.0 (commercial use needs a license from KDAB/Woboq).
  This is a local, personal learning setup; do not publish the output or use it commercially without one.
