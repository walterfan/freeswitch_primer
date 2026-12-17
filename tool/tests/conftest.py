from pathlib import Path

import pytest

from fs_sip_test.models import Profile


@pytest.fixture
def direct_profile(monkeypatch):
    monkeypatch.setenv("FS_SIP_HOST", "127.0.0.1")
    monkeypatch.setenv("FS_SIP_USER", "synthetic-user")
    return Profile(register=False, password_env=None, lab_mode=True)


@pytest.fixture
def project_root():
    return Path(__file__).resolve().parents[1]
