#!/usr/bin/env bash
# Native builds stay in this project; never installs into system site-packages.
set -euo pipefail
cd "$(dirname "$0")/.."
umask 077
uv sync --frozen --group native-build
export PATH="$PWD/.venv/bin:$PATH"
mkdir -p .native
archive="$PWD/.native/pjproject-2.17.tar.gz"
if [[ ! -f "$archive" ]]; then
  curl --fail --location --proto '=https' --tlsv1.2 \
    'https://codeload.github.com/pjsip/pjproject/tar.gz/refs/tags/2.17' --output "$archive"
fi
python - "$archive" <<'PY'
import hashlib
import json
import pathlib
import sys
manifest = json.loads(pathlib.Path('native-source.json').read_text())
if hashlib.sha256(pathlib.Path(sys.argv[1]).read_bytes()).hexdigest() != manifest['sha256']:
    raise SystemExit('Native source checksum mismatch; build stopped.')
PY
if [[ ! -d .native/pjproject-2.17 ]]; then
  tar -xzf "$archive" -C .native
fi
task_jobs="${FS_BUILD_JOBS:-4}"
[[ "$task_jobs" =~ ^[1-9][0-9]?$ ]] || { echo 'Invalid FS_BUILD_JOBS'; exit 2; }
# PJSIP 2.17 targets OpenSSL 3, not the incompatible OpenSSL 4 API.
if [[ -z "${FS_OPENSSL_PREFIX:-}" && -d /opt/homebrew/opt/openssl@3 ]]; then
  export FS_OPENSSL_PREFIX=/opt/homebrew/opt/openssl@3
fi
if [[ -n "${FS_OPENSSL_PREFIX:-}" ]]; then
  export PKG_CONFIG_PATH="$FS_OPENSSL_PREFIX/lib/pkgconfig${PKG_CONFIG_PATH:+:$PKG_CONFIG_PATH}"
fi
pkg-config --exists openssl || { echo 'Install OpenSSL development files and pkg-config.'; exit 3; }
[[ "$(pkg-config --modversion openssl)" == 3.* ]] || {
  echo 'OpenSSL 3 required. Set FS_OPENSSL_PREFIX to a compatible installation.'; exit 3;
}
tls_prefix="$(pkg-config --variable=prefix openssl)"
cd .native/pjproject-2.17
if [[ -f build.mak ]]; then make clean >/dev/null; fi
./configure --prefix="$PWD/../prefix" --with-ssl="$tls_prefix" \
  --disable-video --disable-sound --disable-opencore-amr --disable-silk --disable-libyuv \
  CFLAGS='-fPIC -O2 -fstack-protector-strong' CXXFLAGS='-fPIC -O2 -fstack-protector-strong'
make dep
make -j"$task_jobs"
cd pjsip-apps/src/swig/python
make PYTHON_EXE="$(command -v python)"
python setup.py bdist_wheel
wheel_file=(dist/*.whl)
uv pip install --python "$(command -v python)" --reinstall "${wheel_file[0]}"
cd ../../../../../..
python - <<'PY'
import json
import platform
import subprocess
import sys
from pathlib import Path
record = json.loads(Path('native-source.json').read_text())
record.update(python=sys.version.split()[0], platform=platform.system(), arch=platform.machine())
record['swig'] = subprocess.run(['swig', '-version'], check=True, capture_output=True, text=True).stdout.strip()
record['openssl'] = subprocess.run(['pkg-config', '--modversion', 'openssl'], check=True, capture_output=True, text=True).stdout.strip()
Path('.native/build-record.json').write_text(json.dumps(record, indent=2))
PY
uv run --no-sync fs-sip-test doctor
