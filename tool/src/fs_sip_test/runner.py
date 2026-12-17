"""Event-driven bounded actions shared by CLI scenarios and native test harnesses."""

import time

from .models import Action, ErrorCode, SafeError, Scenario


class Runner:
    def __init__(self, phone, emit, *, interrupt=lambda: False):
        self.phone, self.emit, self.interrupt = phone, emit, interrupt
        self.deadline = float("inf")

    def wait_for(self, predicate, timeout, *, slot=None, allow_disconnect=False):
        end = min(self.deadline, time.monotonic() + timeout)
        while True:
            if self.interrupt():
                raise SafeError(ErrorCode.INTERRUPTED)
            if time.monotonic() >= end:
                raise SafeError(ErrorCode.TIMEOUT)
            self.phone.tick()
            if predicate():
                return
            if slot and not allow_disconnect:
                call = self.phone.calls.get(slot)
                if call and call.state == "disconnected":
                    raise SafeError(ErrorCode.ASSERTION_FAILED)

    def action(self, step: Action):
        phone, slot = self.phone, step.slot
        if step.op == "wait":
            end = time.monotonic() + step.duration
            self.wait_for(lambda: time.monotonic() >= end, max(step.timeout, step.duration + 0.1))
        elif step.op == "wait_state":
            self.wait_for(
                lambda: slot in phone.calls and step.state in phone.calls[slot].seen_states,
                step.timeout,
                slot=slot,
                allow_disconnect=step.state == "disconnected",
            )
        elif step.op == "wait_media":
            self.wait_for(
                lambda: slot in phone.calls and phone.calls[slot].media_state == "active",
                step.timeout,
                slot=slot,
            )
        elif step.op == "assert":

            def matches():
                observed = phone.metric(step)
                if observed is None:
                    return False
                if step.metric == "dtmf":
                    return observed == phone.digits(step)
                if step.expected is not None:
                    return observed == step.expected
                return isinstance(observed, (int, float)) and observed >= step.minimum

            try:
                self.wait_for(
                    matches,
                    step.timeout,
                    slot=slot,
                    allow_disconnect=step.metric
                    in (
                        "sip_status",
                        "transfer_status",
                        "state",
                        "record_duration",
                        "record_rms",
                        "registration",
                    ),
                )
            except SafeError as exc:
                if exc.code == ErrorCode.TIMEOUT and phone.metric(step) is None:
                    raise SafeError(ErrorCode.METRIC_UNAVAILABLE) from None
                raise
        else:
            phone.execute(step)
            if step.op in ("register", "unregister"):
                expected = "registered" if step.op == "register" else "unregistered"

                def registered():
                    if phone.registration == "failed":
                        raise SafeError(ErrorCode.REGISTRATION_REJECTED)
                    return phone.registration == expected

                self.wait_for(registered, step.timeout)
            elif step.op in ("hangup", "reject"):
                self.wait_for(
                    lambda: phone.calls[slot].state == "disconnected",
                    step.timeout,
                    allow_disconnect=True,
                )
            elif step.op in ("hold", "resume"):
                state = "held" if step.op == "hold" else "active"
                self.wait_for(
                    lambda: phone.calls[slot].media_state == state, step.timeout, slot=slot
                )
            elif step.op in ("transfer", "attended_transfer"):
                self.wait_for(
                    lambda: phone.calls[slot].transfer_final, step.timeout, allow_disconnect=True
                )
                if not 200 <= phone.calls[slot].transfer_status < 300:
                    raise SafeError(ErrorCode.ASSERTION_FAILED)
            elif step.op == "play":
                self.wait_for(lambda: phone.calls[slot].play_done, step.timeout, slot=slot)

    def run(self, scenario: Scenario):
        self.deadline = time.monotonic() + scenario.timeout
        failed = None
        for index, step in enumerate(scenario.steps):
            if failed:
                self.emit("step", step=index, op=step.op)
                continue
            self.emit("action", step=index, slot=step.slot, op=step.op)
            try:
                self.action(step)
                self.emit("step", step=index, op=step.op, passed=True)
            except SafeError as exc:
                failed = exc.code
                self.emit("step", step=index, op=step.op, passed=False, code=failed)
            except Exception:
                failed = ErrorCode.NATIVE_ERROR
                self.emit("step", step=index, op=step.op, passed=False, code=failed)
        return failed
