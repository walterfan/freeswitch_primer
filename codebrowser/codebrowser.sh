#!/usr/bin/env bash
# Browsable FreeSWITCH source (KDAB codebrowser) in a separate worktree. Never touches
# the user's checkout except for `git worktree add --detach`; never runs make there.
# Usage: codebrowser.sh {deps|tree|compiledb|generate|serve|all}
set -euo pipefail

CHECKOUT="${FS_CHECKOUT:-$HOME/workspace/rtc/freeswitch}"
HOME_DIR="${CB_HOME:-$HOME/workspace/rtc/freeswitch-codebrowser}"
LLVM="${LLVM_PREFIX:-/opt/homebrew/opt/llvm}"
PORT="${CB_PORT:-7013}"
JOBS="${JOBS:-$(sysctl -n hw.ncpu 2>/dev/null || nproc)}"
HERE="$(cd "$(dirname "$0")" && pwd)"
AGENT="$HERE/../agent"
SRC="$HOME_DIR/src"          # detached worktree (build happens here)
GEN="$HOME_DIR/build/generator/codebrowser_generator"
IDX="$HOME_DIR/build/indexgenerator/codebrowser_indexgenerator"
OUT="$HOME_DIR/html"
DATA="../data"               # relative URL of the shared css/js under $OUT/data
PROJECT=freeswitch

deps() {  # build the generator (CC BY-NC-SA 3.0: non-commercial use only)
  mkdir -p "$HOME_DIR"
  [ -d "$HOME_DIR/codebrowser-src" ] || git clone -q --branch 2.1 https://github.com/KDAB/codebrowser.git "$HOME_DIR/codebrowser-src"
  # Clang >= 23 renamed PrintingPolicy::AnonymousTagLocations.
  if grep -q 'policy.AnonymousTagLocations = false;' "$HOME_DIR/codebrowser-src/generator/annotator.cpp"; then
    sed -i.bak 's|policy.AnonymousTagLocations = false;|policy.AnonymousTagNameStyle = llvm::to_underlying(clang::PrintingPolicy::AnonymousTagMode::Plain);|' \
      "$HOME_DIR/codebrowser-src/generator/annotator.cpp"
  fi
  cmake -S "$HOME_DIR/codebrowser-src" -B "$HOME_DIR/build" -DCMAKE_BUILD_TYPE=Release \
    -DCMAKE_PREFIX_PATH="$LLVM" -DCMAKE_CXX_COMPILER="$LLVM/bin/clang++" -DCMAKE_C_COMPILER="$LLVM/bin/clang" >/dev/null
  cmake --build "$HOME_DIR/build" -j"$JOBS"
}

tree() {  # detached worktree at the checkout's HEAD
  [ -d "$SRC" ] || git -C "$CHECKOUT" worktree add -q --detach "$SRC" HEAD
  echo "source: $SRC @ $(git -C "$SRC" rev-parse --short HEAD)"
}

compiledb() {  # bootstrap + configure + full build under bear -> compile_commands.json
  [ -d "$SRC" ] || tree
  eval "$(python3 -I - "$CHECKOUT" "$HOME_DIR/prefix" "$AGENT" <<'PY'
import shlex, sys
sys.path.insert(0, sys.argv[3])
from pathlib import Path
from fs_agent import configure
args, env, _ = configure.plan_configure(Path(sys.argv[1]), sys.argv[2], configure.detect_openssl3())
print("CFG_ARGS=(" + " ".join(shlex.quote(a) for a in args) + ")")
for k, v in env.items():
    print(f"export {k}={shlex.quote(v)}")
PY
)"
  cd "$SRC"
  [ -x configure ] || ./bootstrap.sh -j"$JOBS"
  [ -f Makefile ] || ./configure "${CFG_ARGS[@]}"
  rm -f compile_commands.json
  # make may fail in unrelated modules (e.g. mod_av vs. current FFmpeg): keep going.
  bear --output compile_commands.json -- make -k -j"$JOBS" || echo "make reported errors (continuing with what compiled)"
  test -s compile_commands.json
  echo "compile entries: $(grep -c '"file"' compile_commands.json)"
}

generate() {
  [ -s "$SRC/compile_commands.json" ] || { echo "run compiledb first" >&2; exit 2; }
  rm -rf "$OUT"; mkdir -p "$OUT"
  cp -R "$HOME_DIR/codebrowser-src/data" "$OUT/data"
  "$GEN" -b "$SRC/compile_commands.json" -a -o "$OUT" -p "$PROJECT:$SRC:$(git -C "$SRC" rev-parse --short HEAD)" \
    -d "$DATA" -e "$PROJECT:$LLVM/lib/clang" 2>&1 | tail -5 || true
  "$IDX" "$OUT" -d "$DATA" -p "$PROJECT:$SRC" | tail -2 || true
  echo "html: $OUT"
}

serve() {
  [ -d "$OUT" ] || { echo "run generate first" >&2; exit 2; }
  echo "open: http://127.0.0.1:$PORT/$PROJECT/  (loopback only; Ctrl-C stops)"
  exec python3 -m http.server "$PORT" --bind 127.0.0.1 --directory "$OUT"
}

case "${1:-}" in
  deps) deps ;; tree) tree ;; compiledb) compiledb ;; generate) generate ;; serve) serve ;;
  all) deps; tree; compiledb; generate ;;
  *) echo "usage: $0 {deps|tree|compiledb|generate|serve|all}" >&2; exit 2 ;;
esac
