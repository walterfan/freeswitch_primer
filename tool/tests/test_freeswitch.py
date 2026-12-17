"""External PBX opt-in, never enabled by default."""

import os
import time
from pathlib import Path

import pytest

from fs_sip_test.models import load_scenario
from fs_sip_test.process import Session

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        os.environ.get("FS_TEST_INTEGRATION") != "1", reason="FreeSWITCH opt-in unset"
    ),
]


def test_operator_configured_echo(tmp_path):
    required = ("FS_SIP_HOST", "FS_SIP_USER", "FS_SIP_PASSWORD", "FS_SIP_TARGET")
    if not all(os.environ.get(name) for name in required):
        pytest.skip("not configured: dedicated SIP account and echo target required")
    root = Path(__file__).resolve().parents[1]
    scenario_path = os.environ.get("FS_TEST_SCENARIO")
    scenario = load_scenario(
        Path(scenario_path) if scenario_path else root / "examples/echo-media.json"
    )
    from fs_sip_test.storage import generate_tone

    generate_tone(tmp_path / "media")
    session = Session(scenario.profile, tmp_path / "runs", tmp_path / "media", scenario)
    try:
        deadline = time.monotonic() + scenario.timeout + 12
        while session.exit_code is None and time.monotonic() < deadline:
            session.poll()
            time.sleep(0.03)
        assert session.exit_code == 0, session.report()
        assert session.cleanup is True
    finally:
        session.stop()
