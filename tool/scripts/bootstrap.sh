#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
command -v uv >/dev/null || { echo 'Install uv: https://docs.astral.sh/uv/'; exit 3; }
uv sync --frozen --group native-build
uv run --no-sync fs-sip-test init-token
echo 'Python environment ready. Next: ./scripts/build-pjsip.sh, then ./scripts/start-console.sh'
