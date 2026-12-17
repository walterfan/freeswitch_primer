"""Real PJSUA2 on loopback. These tests never contact an external PBX."""

import importlib.util
import json
import socket
import time

import pytest

from fs_sip_test.models import Action, Profile
from fs_sip_test.process import Session
from fs_sip_test.storage import generate_tone

pytestmark = [
    pytest.mark.native,
    pytest.mark.skipif(
        importlib.util.find_spec("pjsua2") is None, reason="native unavailable; build PJSUA2 first"
    ),
]


def free_port():
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def until(sessions, predicate, timeout=8):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        for session in sessions:
            session.poll()
        if predicate():
            return
        if any(session.exit_code is not None for session in sessions):
            break
        time.sleep(0.02)
    evidence = [
        {"states": s.states, "exit_code": s.exit_code, "events": s.events[-8:]} for s in sessions
    ]
    pytest.fail(f"Native condition not satisfied: {evidence}")


@pytest.fixture
def pair(monkeypatch, tmp_path, request):
    params = getattr(request, "param", ("udp", "PCMU"))
    transport, codec = params[:2]
    max_calls = params[2] if len(params) == 3 else 1
    port = free_port()
    monkeypatch.setenv("FS_SIP_HOST", "127.0.0.1")
    monkeypatch.setenv("FS_SIP_USER", "synthetic-user")
    monkeypatch.setenv(
        "FS_NATIVE_TARGET", f"sip:synthetic-user@127.0.0.1:{port};transport={transport}"
    )
    common = dict(
        register=False,
        password_env=None,
        lab_mode=True,
        transport=transport,
        codec=codec,
        max_calls=max_calls,
    )
    receiver = Session(
        Profile(**common, bind_port=port, auto_answer=True), tmp_path / "runs", tmp_path / "media"
    )
    caller = None
    try:
        until([receiver], lambda: any(e.get("state") == "ready" for e in receiver.events))
        caller = Session(Profile(**common, server_port=port), tmp_path / "runs", tmp_path / "media")
        until([caller, receiver], lambda: any(e.get("state") == "ready" for e in caller.events))
        caller.command(Action(op="dial", target_env="FS_NATIVE_TARGET"))
        until(
            [caller, receiver],
            lambda: all(s.states["primary"] == "established" for s in (caller, receiver)),
        )
        until(
            [caller, receiver],
            lambda: all(
                any(e["type"] == "media" and e.get("state") == "active" for e in s.events)
                for s in (caller, receiver)
            ),
        )
        yield caller, receiver, tmp_path
    finally:
        if caller:
            caller.stop()
        receiver.stop()


@pytest.mark.parametrize("pair", [("udp", "PCMU"), ("tcp", "PCMA")], indirect=True)
def test_real_call_media_hold_dtmf_and_cleanup(pair):
    caller, receiver, root = pair
    sessions = [caller, receiver]
    for mode in ("rtp", "info"):
        before = sum(e["type"] == "dtmf" for e in receiver.events)
        caller.command(Action(op="dtmf", digits="5", dtmf_mode=mode))
        until(
            sessions,
            lambda before=before: sum(e["type"] == "dtmf" for e in receiver.events) > before,
        )
    caller.command(Action(op="hold"))
    until(
        sessions,
        lambda: any(e["type"] == "media" and e.get("state") == "held" for e in caller.events),
    )
    caller.command(Action(op="resume"))
    until(
        sessions,
        lambda: (
            [e for e in caller.events if e["type"] == "media" and "state" in e][-1]["state"]
            == "active"
        ),
    )
    generate_tone(root / "media")
    receiver.command(Action(op="record_start"))
    until(
        sessions,
        lambda: any(
            e["type"] == "recording" and e.get("state") == "active" for e in receiver.events
        ),
    )
    caller.command(Action(op="play", file="tone.wav"))
    until(sessions, lambda: any(e["type"] == "playback" and e.get("passed") for e in caller.events))
    receiver.command(Action(op="record_stop"))
    until(
        sessions,
        lambda: any(
            e["type"] == "recording" and e.get("state") == "stopped" for e in receiver.events
        ),
    )
    from fs_sip_test.storage import wav_metrics

    recordings = list(receiver.artifacts.path.glob("audio-*.wav"))
    assert len(recordings) == 1
    assert wav_metrics(recordings[0])["record_rms"] > 0.01
    caller.command(Action(op="hangup"))
    until(sessions, lambda: receiver.states["primary"] == "disconnected")
    caller.stop()
    receiver.stop()
    assert caller.cleanup and receiver.cleanup
    assert not caller.process.is_alive() and not receiver.process.is_alive()
    assert not any(e["type"] == "error" for s in sessions for e in s.events)


def test_unsolicited_refer_is_rejected_and_reported(pair, monkeypatch):
    caller, receiver, _ = pair
    monkeypatch.setenv("FS_NATIVE_REFER", "sip:unwanted@127.0.0.1:5099")
    # Worker inherits the environment at spawn time; reuse the known target env already inherited.
    caller.command(Action(op="transfer", target_env="FS_NATIVE_TARGET"))
    until(
        [caller, receiver],
        lambda: any(e["type"] == "transfer" and e.get("passed") is False for e in caller.events),
    )
    assert all(s.states["primary"] == "established" for s in (caller, receiver))


def test_second_incoming_call_returns_busy_without_replacing_original(pair):
    caller, receiver, root = pair
    second = Session(
        Profile(
            register=False, password_env=None, lab_mode=True, server_port=receiver.profile.bind_port
        ),
        root / "runs",
        root / "media",
    )
    sessions = [caller, receiver, second]
    try:
        until(sessions, lambda: any(e.get("state") == "ready" for e in second.events))
        second.command(Action(op="dial", target_env="FS_NATIVE_TARGET"))
        until(sessions, lambda: second.states["primary"] == "disconnected")
        assert any(e.get("sip_status") == 486 for e in second.events)
        assert caller.states["primary"] == receiver.states["primary"] == "established"
    finally:
        second.stop()


@pytest.mark.parametrize("pair", [("udp", "PCMU", 2)], indirect=True)
def test_real_two_dialog_attended_refer_negative(pair):
    caller, receiver, _ = pair
    sessions = [caller, receiver]
    caller.command(Action(op="hold"))
    until(sessions, lambda: any(e.get("state") == "held" for e in caller.events))
    caller.command(Action(op="dial", slot="consult", target_env="FS_NATIVE_TARGET"))
    until(sessions, lambda: all(s.states["consult"] == "established" for s in sessions))
    caller.command(Action(op="attended_transfer"))
    until(
        sessions,
        lambda: any(e["type"] == "transfer" and e.get("passed") is False for e in caller.events),
    )
    assert caller.states["primary"] == "established"
    assert caller.states["consult"] == "established"


def test_real_batch_registration_barrier_and_early_events(monkeypatch, tmp_path):
    from fs_sip_test.cli import main

    port = free_port()
    monkeypatch.setenv("FS_SIP_HOST", "127.0.0.1")
    monkeypatch.setenv("FS_SIP_USER", "synthetic-batch")
    monkeypatch.setenv("FS_BATCH_TARGET", f"sip:synthetic-batch@127.0.0.1:{port}")
    common = dict(register=False, password_env=None, lab_mode=True, server_port=port)
    receiver = {
        "profile": {**common, "bind_port": port},
        "steps": [
            {"op": "wait_state", "state": "incoming"},
            {"op": "answer"},
            {"op": "wait_media"},
            {"op": "assert", "metric": "dtmf", "digits": "5"},
            {"op": "wait_state", "state": "disconnected"},
        ],
    }
    caller = {
        "profile": common,
        "steps": [
            {"op": "dial", "target_env": "FS_BATCH_TARGET"},
            {"op": "wait_media"},
            {"op": "dtmf", "digits": "5"},
            {"op": "wait", "duration": 1.0},
            {"op": "hangup"},
        ],
    }
    paths = [tmp_path / "receive.json", tmp_path / "send.json"]
    for path, data in zip(paths, [receiver, caller], strict=True):
        path.write_text(json.dumps(data))
    assert main(["batch", *map(str, paths), "--output-dir", str(tmp_path / "runs")]) == 0
    assert len(list((tmp_path / "runs").glob("*/report.json"))) == 2
