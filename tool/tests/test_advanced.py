from types import SimpleNamespace

import pytest

from fs_sip_test.models import Action, Profile, SafeError
from fs_sip_test.native import NativePhone


class Call:
    def __init__(self, held=False):
        self.state = "established"
        self.media_state = "held" if held else "active"
        self.operations = []

    def setHold(self, op):
        self.operations.append("hold")

    def reinvite(self, op):
        self.operations.append(("resume", op.opt.flag))

    def xfer(self, target, op):
        self.operations.append("blind")

    def xferReplaces(self, peer, op):
        self.operations.append(("attended", peer))


def adapter():
    phone = NativePhone.__new__(NativePhone)
    phone.pj = SimpleNamespace(
        CallOpParam=lambda _=None: SimpleNamespace(
            opt=SimpleNamespace(audioCount=1, videoCount=0, flag=0)
        ),
        PJSUA_CALL_UNHOLD=8,
    )
    phone.calls = {"primary": Call(held=True), "consult": Call()}
    phone.profile = Profile(register=False, max_calls=2)
    phone.pending_transfers = {}
    return phone


def test_attended_transfer_uses_replaces_and_both_dialogs():
    phone = adapter()
    phone.execute(Action(op="attended_transfer"))
    assert phone.calls["primary"].operations == [("attended", phone.calls["consult"])]
    assert not phone.calls["primary"].transfer_final
    assert phone.pending_transfers["primary"][2] == "attended_transfer"


def test_consultation_requires_held_primary_and_confirmed_peer():
    phone = adapter()
    phone.calls["primary"].media_state = "active"
    with pytest.raises(SafeError):
        phone.execute(Action(op="attended_transfer"))
    phone.calls["primary"].media_state = "held"
    phone.calls["consult"].state = "calling"
    with pytest.raises(SafeError):
        phone.execute(Action(op="attended_transfer"))


def test_resume_sets_unhold_flag():
    phone = adapter()
    phone.execute(Action(op="resume"))
    assert phone.calls["primary"].operations == [("resume", 8)]


def test_media_cleanup_failure_is_reported_but_endpoint_is_still_destroyed():
    phone = adapter()
    destroyed = []
    phone._closing = False
    phone.ep = SimpleNamespace(libDestroy=lambda: destroyed.append(True))
    phone.account = None
    phone.retired = []
    phone.pending_answers = []
    phone.release_media = []
    phone.resolved = {}

    def failed_release(call):
        raise RuntimeError("synthetic cleanup failure")

    phone.stop_media = failed_release
    assert phone.close() is False
    assert destroyed == [True]
