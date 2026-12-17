#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
uv build --out-dir dist
echo 'Application wheel built. The target host still needs scripts/build-pjsip.sh.'
