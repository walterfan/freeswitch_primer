from types import SimpleNamespace

import pytest

from fs_sip_test.models import Action, ErrorCode, SafeError, Scenario
from fs_sip_test.runner import Runner


class FakePhone:
    def __init__(self):
        self.calls = {
            "primary": SimpleNamespace(
                state="established",
                seen_states={"incoming", "ringing", "established"},
                media_state="active",
                transfer_final=True,
                transfer_status=486,
                play_done=True,
            )
        }
        self.registration = "registered"
        self.executed = []
        self.values = {"state": "established", "sip_status": 486, "rx_packets": 0}

    def tick(self):
        pass

    def execute(self, action):
        self.executed.append(action.op)

    def metric(self, action):
        return self.values.get(action.metric)


def test_wait_matches_early_event_from_same_call():
    runner = Runner(FakePhone(), lambda *a, **kw: None)
    runner.action(Action(op="wait_state", state="incoming", timeout=0.05))


def test_negative_sip_assertion_is_supported():
    runner = Runner(FakePhone(), lambda *a, **kw: None)
    runner.action(Action(op="assert", metric="sip_status", expected=486, timeout=0.05))


def test_zero_media_packets_fails_even_when_call_established():
    runner = Runner(FakePhone(), lambda *a, **kw: None)
    with pytest.raises(SafeError) as exc:
        runner.action(Action(op="assert", metric="rx_packets", minimum=10.0, timeout=0.05))
    assert exc.value.code == ErrorCode.TIMEOUT


def test_failed_transfer_never_counts_as_success():
    runner = Runner(FakePhone(), lambda *a, **kw: None)
    with pytest.raises(SafeError) as exc:
        runner.action(Action(op="transfer", target_env="FS_SIP_TARGET"))
    assert exc.value.code == ErrorCode.ASSERTION_FAILED


def test_failure_skips_dependent_steps(direct_profile):
    events = []
    runner = Runner(FakePhone(), lambda kind, **kw: events.append((kind, kw)))
    result = runner.run(
        Scenario(
            profile=direct_profile,
            steps=[
                Action(op="assert", metric="rx_packets", minimum=10.0, timeout=0.05),
                Action(op="wait", duration=0.0),
            ],
        )
    )
    assert result == ErrorCode.TIMEOUT
    assert events[-1] == ("step", {"step": 1, "op": "wait"})


def test_interrupt_terminates_pending_step():
    runner = Runner(FakePhone(), lambda *a, **kw: None, interrupt=lambda: True)
    with pytest.raises(SafeError) as exc:
        runner.action(Action(op="wait", duration=60.0))
    assert exc.value.code == ErrorCode.INTERRUPTED


def test_requested_but_unavailable_metric_is_explicit_failure():
    phone = FakePhone()
    phone.values["rx_packets"] = None
    runner = Runner(phone, lambda *a, **kw: None)
    with pytest.raises(SafeError) as exc:
        runner.action(Action(op="assert", metric="rx_packets", minimum=1.0, timeout=0.05))
    assert exc.value.code == ErrorCode.METRIC_UNAVAILABLE
