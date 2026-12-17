"""Exercise the public CLI with a deliberately unusable native module."""

import os
import subprocess
import sys

import pytest


@pytest.mark.parametrize("failure", ["ImportError", "OSError"])
def test_missing_or_bad_abi_keeps_offline_commands_available(failure, tmp_path, project_root):
    marker = "synthetic-native-abi-secret-marker"
    (tmp_path / "pjsua2.py").write_text(f"raise {failure}('{marker}')\n")
    env = {**os.environ, "PYTHONPATH": str(tmp_path)}
    for args in (["--help"], ["check", str(project_root / "examples/call.json")]):
        result = subprocess.run(
            [sys.executable, "-m", "fs_sip_test.cli", *args],
            check=True,
            capture_output=True,
            env=env,
        )
        assert marker.encode() not in result.stdout + result.stderr
    with pytest.raises(subprocess.CalledProcessError) as exc:
        subprocess.run(
            [sys.executable, "-m", "fs_sip_test.cli", "doctor"],
            check=True,
            capture_output=True,
            env=env,
        )
    assert exc.value.returncode == 3
    assert marker.encode() not in exc.value.stdout + exc.value.stderr
