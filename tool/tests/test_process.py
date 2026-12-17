import importlib.util
import json
import os
import signal
import subprocess
import sys
import time

import pytest

from fs_sip_test.models import Action, Event
from fs_sip_test.process import Message, Session, quiet_native, receive, send


def controlled_worker(pipe):
    quiet_native()
    receive(pipe)
    os.write(1, b"synthetic-native-stdout-secret")
    os.write(2, b"synthetic-native-stderr-secret")
    send(pipe, Message(kind="event", event=Event(seq=0, time_ms=0, type="runtime", state="ready")))
    receive(pipe)
    send(pipe, Message(kind="done", exit_code=0, cleanup=True))
    pipe.close()


def broken_worker(pipe):
    quiet_native()
    receive(pipe)
    pipe.send_bytes(b'{"kind":"event","event":{"password":"synthetic-ipc-secret"}}')
    pipe.close()


def hung_worker(pipe):
    quiet_native()
    receive(pipe)
    send(pipe, Message(kind="event", event=Event(seq=0, time_ms=0, type="runtime", state="ready")))
    while True:
        time.sleep(0.1)


def test_supervisor_filters_output_and_finishes_report(direct_profile, tmp_path, capfd):
    session = Session(
        direct_profile, tmp_path / "runs", tmp_path / "media", target=controlled_worker
    )
    try:
        deadline = time.monotonic() + 5
        while not session.events and time.monotonic() < deadline:
            session.poll()
            time.sleep(0.02)
        assert session.events[0]["state"] == "ready"
        session.stop()
        assert session.exit_code == 0 and session.cleanup
        report = json.loads((session.artifacts.path / "report.json").read_text())
        assert report["exit_code"] == 0
    finally:
        session.stop()
    assert "synthetic-native" not in "".join(capfd.readouterr())


def test_bad_ipc_cannot_become_report_content(direct_profile, tmp_path):
    session = Session(direct_profile, tmp_path / "runs", tmp_path / "media", target=broken_worker)
    try:
        deadline = time.monotonic() + 5
        while session.exit_code is None and time.monotonic() < deadline:
            session.poll()
            time.sleep(0.02)
        assert session.exit_code == 1
        assert "synthetic-ipc-secret" not in json.dumps(session.report())
    finally:
        session.stop()


def test_private_ipc_preserves_dtmf_only_for_execution():
    import multiprocessing

    first, second = multiprocessing.Pipe()
    try:
        send(first, Message(kind="command", action=Action(op="dtmf", digits="123#")))
        assert receive(second).action.digits.get_secret_value() == "123#"
    finally:
        first.close()
        second.close()


def test_hung_worker_is_forcibly_reaped_with_bounded_command_queue(direct_profile, tmp_path):
    from fs_sip_test.models import SafeError

    session = Session(direct_profile, tmp_path / "runs", tmp_path / "media", target=hung_worker)
    try:
        end = time.monotonic() + 5
        while not session.events and time.monotonic() < end:
            session.poll()
            time.sleep(0.01)
        session.command(Action(op="hangup"))
        try:
            session.command(Action(op="hangup"))
        except SafeError:
            pass
        else:
            raise AssertionError("unbounded command queue")
        start = time.monotonic()
        session.stop()
        assert time.monotonic() - start < 10
        assert session.exit_code == 1 and session.cleanup is False
        assert not session.process.is_alive()
    finally:
        session.stop()


@pytest.mark.native
@pytest.mark.skipif(importlib.util.find_spec("pjsua2") is None, reason="native unavailable")
@pytest.mark.parametrize("signum", [signal.SIGINT, signal.SIGTERM])
def test_cli_signal_produces_interrupted_report(signum, direct_profile, tmp_path):
    scenario = tmp_path / "signal.json"
    scenario.write_text(
        json.dumps(
            {"profile": direct_profile.model_dump(), "steps": [{"op": "wait", "duration": 60.0}]}
        )
    )
    output = tmp_path / "runs"
    process = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "fs_sip_test.cli",
            "run",
            str(scenario),
            "--output-dir",
            str(output),
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            paths = list(output.glob("*/events.jsonl"))
            if paths and '"ready"' in paths[0].read_text():
                break
            time.sleep(0.02)
        else:
            pytest.fail("CLI never became ready")
        process.send_signal(signum)
        assert process.wait(timeout=12) == 130
        report = json.loads(next(output.glob("*/report.json")).read_text())
        assert report["exit_code"] == 130
        assert report["cleanup"] is True
    finally:
        if process.poll() is None:
            process.kill()
        process.wait(timeout=2)


def test_event_ledger_limit_is_enforced():
    from fs_sip_test.models import SafeError

    session = Session.__new__(Session)
    session.events = [None] * 4096
    with pytest.raises(SafeError):
        session._event(Event(seq=4096, time_ms=0, type="runtime"))
