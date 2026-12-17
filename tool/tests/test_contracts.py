import json
import os
import stat

import pytest
from pydantic import ValidationError

from fs_sip_test.cli import main
from fs_sip_test.models import (
    Action,
    Event,
    Profile,
    SafeError,
    Scenario,
    load_scenario,
    parse_json,
    resolve_profile,
    sip_uri,
)
from fs_sip_test.storage import Artifacts, generate_tone, media_file, wav_metrics


@pytest.mark.parametrize(
    "raw", [b'{"a":1,"a":2}', b'{"x":NaN}', b'{"x":Infinity}', b"[" * 5000, b"x" * 262145]
)
def test_strict_json_rejects_malformed_and_unbounded(raw):
    with pytest.raises(SafeError):
        parse_json(raw)


def test_unknown_fields_literal_passwords_and_unsafe_action_order_are_rejected():
    with pytest.raises(ValidationError):
        Profile(password="synthetic-secret")
    with pytest.raises(ValidationError):
        Action(op="shell")
    with pytest.raises(ValidationError):
        Scenario(profile=Profile(), steps=[Action(op="play", file="tone.wav")])
    with pytest.raises(ValidationError):
        Profile(server_port="5060")


@pytest.mark.parametrize(
    "uri",
    ["sip:u@host\r\nX:1", "sip:u%0a@host", "sip:u:p@host", "sip:u@host?header=x", "<sip:u@host>"],
)
def test_uri_injection_rejected(uri):
    with pytest.raises(SafeError):
        sip_uri(uri)


def test_credentials_runtime_only_and_no_environment_dump(monkeypatch, direct_profile):
    assert resolve_profile(direct_profile)["host"] == "127.0.0.1"
    monkeypatch.setenv("FS_SIP_PASSWORD", "synthetic-password-marker")
    profile = Profile(lab_mode=True)
    assert resolve_profile(profile)["password"] == "synthetic-password-marker"
    assert "synthetic-password-marker" not in profile.model_dump_json()
    monkeypatch.delenv("FS_SIP_PASSWORD")
    with pytest.raises(SafeError) as exc:
        resolve_profile(profile)
    assert str(exc.value) == "missing_env"


def test_secret_digits_masked_and_safe_events_cannot_carry_content():
    action = Action(op="dtmf", digits="123#")
    assert "123#" not in repr(action)
    assert "123#" not in action.model_dump_json()
    for payload in ({"password": "marker"}, {"reason": "marker"}, {"target": "sip:x@host"}):
        with pytest.raises(ValidationError):
            Event(seq=0, time_ms=0, type="error", **payload)


def test_artifacts_are_private_exclusive_and_media_confined(tmp_path):
    store = Artifacts(tmp_path / "runs")
    store.append({"type": "cleanup", "passed": True})
    store.finish({"exit_code": 0})
    assert stat.S_IMODE(store.path.stat().st_mode) == 0o700
    assert stat.S_IMODE((store.path / "report.json").stat().st_mode) == 0o600
    with pytest.raises(FileExistsError):
        store.finish({"exit_code": 0})
    store.close()
    outside = tmp_path / "outside"
    outside.mkdir()
    (tmp_path / "escape").symlink_to(outside, target_is_directory=True)
    with pytest.raises(SafeError):
        Artifacts(tmp_path / "escape")
    with pytest.raises(SafeError):
        media_file(tmp_path, "../outside.wav")


def test_synthetic_audio_and_silence_are_different(tmp_path):
    tone = generate_tone(tmp_path / "media")
    silence = generate_tone(tmp_path / "media", silent=True)
    assert wav_metrics(tone)["record_rms"] > 0.1
    assert wav_metrics(silence)["record_rms"] == 0
    assert wav_metrics(tone)["record_duration"] == 2
    tone.write_bytes(b"malformed")
    with pytest.raises(SafeError):
        wav_metrics(tone)


def test_all_examples_check_offline_without_environment(project_root, monkeypatch):
    for name in list(os.environ):
        if name.startswith("FS_SIP_"):
            monkeypatch.delenv(name)
    paths = list((project_root / "examples").glob("*.json"))
    assert len(paths) >= 12
    for path in paths:
        if path.name != "profile.json":
            assert load_scenario(path).steps
            assert main(["check", str(path)]) == 0


def test_bad_cli_input_does_not_echo_credentials(capsys):
    with pytest.raises(SystemExit) as exc:
        main(["--password", "synthetic-secret-cli-marker"])
    assert exc.value.code == 2
    captured = capsys.readouterr()
    assert "synthetic-secret-cli-marker" not in captured.out + captured.err


def test_freeswitch_lab_xml_is_well_formed(project_root):
    from xml.etree import ElementTree

    root = ElementTree.parse(project_root / "examples/freeswitch/sip-lab.xml")
    assert len(root.findall("extension")) == 3
    assert "password" not in json.dumps([e.attrib for e in root.iter()])
