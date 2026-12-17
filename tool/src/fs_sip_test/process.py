"""Native isolation, safe IPC and parent-owned persistent evidence."""

import json
import multiprocessing
import os
import secrets
import threading
import time
from functools import wraps
from pathlib import Path
from typing import Literal

from pydantic import Field

from .models import (
    Action,
    ErrorCode,
    Event,
    Profile,
    SafeError,
    Scenario,
    StrictModel,
    env_value,
    resolve_profile,
    sip_uri,
)
from .storage import Artifacts, media_file, wav_metrics


class Message(StrictModel):
    kind: Literal["event", "done", "command", "stop", "init", "start"]
    event: Event | None = None
    action: Action | None = None
    exit_code: Literal[0, 1, 2, 3, 130] | None = None
    cleanup: bool | None = None
    defer: bool = False
    profile: Profile | None = None
    scenario: Scenario | None = None
    media_root: str | None = Field(default=None, max_length=2048)
    output: str | None = Field(default=None, max_length=2048)


def send(connection, message: Message):
    # SecretStr masks on JSON serialization: explicitly send digits only through private IPC.
    # Preserve explicit nulls: omitting password_env=None would restore its default in a child.
    data = message.model_dump(mode="json", exclude_none=False)
    if message.action and message.action.digits:
        data["action"]["digits"] = message.action.digits.get_secret_value()
    if message.scenario:
        for action, raw in zip(message.scenario.steps, data["scenario"]["steps"], strict=True):
            if action.digits:
                raw["digits"] = action.digits.get_secret_value()
    raw = json.dumps(data, separators=(",", ":")).encode()
    if len(raw) > 65536:
        raise SafeError(ErrorCode.INVALID_CONFIG)
    connection.send_bytes(raw)


def receive(connection):
    try:
        return Message.model_validate_json(connection.recv_bytes(65536))
    except (OSError, ValueError, EOFError):
        raise SafeError(ErrorCode.WORKER_EXITED) from None


def quiet_native():
    os.umask(0o077)
    null_fd = os.open(os.devnull, os.O_WRONLY)
    os.dup2(null_fd, 1)
    os.dup2(null_fd, 2)
    if null_fd > 2:
        os.close(null_fd)


def worker_main(connection):
    quiet_native()
    from .native import NativePhone
    from .runner import Runner

    started = time.monotonic()
    sequence = 0
    phone = None
    exit_code = 0
    clean = False

    def emit(kind, **fields):
        nonlocal sequence
        if sequence >= 4096:
            raise SafeError(ErrorCode.EVENT_LIMIT)
        event = Event(
            seq=sequence, time_ms=int((time.monotonic() - started) * 1000), type=kind, **fields
        )
        sequence += 1
        send(connection, Message(kind="event", event=event))

    def interrupted():
        if connection.poll():
            message = receive(connection)
            return message.kind == "stop"
        return False

    try:
        initial = receive(connection)
        if initial.kind != "init" or not initial.profile:
            raise SafeError(ErrorCode.INVALID_CONFIG)
        phone = NativePhone(initial.profile, emit, Path(initial.media_root), Path(initial.output))
        if initial.scenario:
            while initial.defer:
                phone.tick()
                if time.monotonic() - started > 30:
                    raise SafeError(ErrorCode.TIMEOUT)
                if connection.poll():
                    message = receive(connection)
                    if message.kind == "stop":
                        raise SafeError(ErrorCode.INTERRUPTED)
                    if message.kind == "start":
                        break
            failure = Runner(phone, emit, interrupt=interrupted).run(initial.scenario)
            exit_code = 130 if failure == ErrorCode.INTERRUPTED else (1 if failure else 0)
        else:
            expiry = started + initial.profile.lifetime
            last_stats = started
            while time.monotonic() < expiry:
                phone.tick()
                if time.monotonic() - last_stats > 2:
                    last_stats = time.monotonic()
                    for slot, call in phone.calls.items():
                        if call.media_state == "active" and call.state == "established":
                            value = phone.metric(
                                Action(op="assert", slot=slot, metric="rx_packets")
                            )
                            if value is not None:
                                emit("media", slot=slot, value=value)
                if not connection.poll():
                    continue
                message = receive(connection)
                if message.kind == "stop":
                    break
                if message.kind != "command" or message.action is None:
                    raise SafeError(ErrorCode.INVALID_CONFIG)
                action = message.action
                emit("action", op=action.op, slot=action.slot)
                try:
                    # Interactive actions submit immediately; completion comes via callbacks.
                    phone.execute(action)
                except SafeError as exc:
                    emit("error", code=exc.code, op=action.op, slot=action.slot)
                except Exception:
                    emit("error", code=ErrorCode.NATIVE_ERROR, op=action.op, slot=action.slot)
            else:
                emit("error", code=ErrorCode.TIMEOUT)
                exit_code = 1
    except SafeError as exc:
        emit("error", code=exc.code)
        exit_code = (
            3 if exc.code in (ErrorCode.NATIVE_UNAVAILABLE, ErrorCode.CODEC_UNAVAILABLE) else 1
        )
    except Exception:
        emit("error", code=ErrorCode.NATIVE_ERROR)
        exit_code = 3 if phone is None else 1
    finally:
        if phone:
            clean = phone.close()
        else:
            clean = True
        try:
            emit("cleanup", passed=clean)
            send(
                connection,
                Message(
                    kind="done",
                    cleanup=clean,
                    exit_code=exit_code if clean else (130 if exit_code == 130 else 1),
                ),
            )
        except (OSError, SafeError):
            pass
        connection.close()


def preflight(profile: Profile, scenario: Scenario | None, media_root: Path):
    resolve_profile(profile)
    if scenario:
        for action in scenario.steps:
            if action.target_env:
                sip_uri(env_value(action.target_env))
            if action.digits_env:
                from .native import NativePhone

                NativePhone.digits(action)
            if action.op == "play":
                wav_metrics(media_file(media_root, action.file))


def synchronized(method):
    @wraps(method)
    def guarded(self, *args, **kwargs):
        with self._lock:
            return method(self, *args, **kwargs)

    return guarded


class Session:
    def __init__(
        self,
        profile: Profile,
        artifact_root: Path,
        media_root: Path,
        scenario: Scenario | None = None,
        *,
        target=worker_main,
        defer=False,
    ):
        self._lock = threading.RLock()
        preflight(profile, scenario, media_root)
        self.id = secrets.token_hex(8)
        self.profile = profile
        self.artifacts = Artifacts(artifact_root, self.id)
        self.events: list[dict] = []
        self.states = {"registration": "starting", "primary": "idle", "consult": "idle"}
        self.exit_code = None
        self.cleanup = None
        self.pending_command = False
        self.had_errors = False
        self._closed = False
        self.started = time.monotonic()
        self.deadline = self.started + (scenario.timeout if scenario else profile.lifetime) + 10
        ctx = multiprocessing.get_context("spawn")
        self.connection, child = ctx.Pipe()
        self.process = ctx.Process(target=target, args=(child,), daemon=True)
        try:
            self.process.start()
            child.close()
            send(
                self.connection,
                Message(
                    kind="init",
                    profile=profile,
                    scenario=scenario,
                    defer=defer,
                    media_root=str(media_root.absolute()),
                    output=str(self.artifacts.path),
                ),
            )
        except Exception:
            self.artifacts.close()
            self.connection.close()
            if self.process.is_alive():
                self.process.terminate()
                self.process.join(2)
            raise SafeError(ErrorCode.NATIVE_ERROR) from None

    def _event(self, event: Event):
        if len(self.events) >= 4096 or event.seq != len(self.events):
            raise SafeError(ErrorCode.EVENT_LIMIT)
        safe = event.model_dump(mode="json", exclude_none=True)
        self.events.append(safe)
        self.artifacts.append(safe)
        if event.type == "action":
            self.pending_command = False
        if event.type == "error" or event.passed is False:
            self.had_errors = True
        if event.state:
            if event.type == "registration":
                self.states["registration"] = event.state
            elif event.type == "call" and event.slot:
                self.states[event.slot] = event.state

    @synchronized
    def poll(self):
        if self.exit_code is not None:
            return
        try:
            while self.connection.poll():
                message = receive(self.connection)
                if message.kind == "event" and message.event:
                    self._event(message.event)
                elif message.kind == "done" and message.exit_code is not None:
                    self.finish(message.exit_code, message.cleanup)
                    return
                else:
                    raise SafeError(ErrorCode.WORKER_EXITED)
            if not self.process.is_alive():
                self.finish(1, False, ErrorCode.WORKER_EXITED)
            elif time.monotonic() > self.deadline:
                self.stop(forced_code=1)
        except (SafeError, OSError):
            self.stop(forced_code=1)

    @synchronized
    def command(self, action: Action):
        self.poll()
        if self.exit_code is not None:
            raise SafeError(ErrorCode.INVALID_STATE)
        # One queued command bounds pipe occupancy even if native code stops reading.
        if self.pending_command:
            raise SafeError(ErrorCode.INVALID_STATE)
        if action.target_env:
            sip_uri(env_value(action.target_env))
        self.pending_command = True
        send(self.connection, Message(kind="command", action=action))

    @synchronized
    def start_scenario(self):
        send(self.connection, Message(kind="start"))

    @synchronized
    def finish(self, code, cleanup, error=None):
        if self.exit_code is not None:
            return
        self.exit_code = 1 if code == 0 and self.had_errors else code
        self.cleanup = cleanup
        if error and len(self.events) < 4096:
            self._event(
                Event(
                    seq=len(self.events),
                    time_ms=int((time.monotonic() - self.started) * 1000),
                    type="error",
                    code=error,
                )
            )
        report = self.report()
        try:
            self.artifacts.finish(report)
        except OSError:
            self.exit_code = 1
        finally:
            self.artifacts.close()
        self.process.join(0.2)
        if self.process.is_alive():
            self.process.terminate()
            self.process.join(1)
        if self.process.is_alive():
            self.process.kill()
            self.process.join(1)
        self.connection.close()
        self._closed = True

    @synchronized
    def stop(self, forced_code=0):
        if self.exit_code is not None:
            return
        try:
            send(self.connection, Message(kind="stop"))
        except (OSError, SafeError):
            pass
        end = time.monotonic() + 7
        while self.process.is_alive() and time.monotonic() < end:
            try:
                if self.connection.poll(0.05):
                    message = receive(self.connection)
                    if message.kind == "event" and message.event:
                        self._event(message.event)
                    elif message.kind == "done":
                        self.finish(forced_code or message.exit_code or 0, message.cleanup)
                        return
            except (SafeError, OSError):
                break
        self.finish(forced_code or 1, False, ErrorCode.CLEANUP_FAILED)

    @synchronized
    def report(self):
        return {
            "schema_version": 1,
            "run_id": self.id,
            "exit_code": self.exit_code,
            "cleanup": self.cleanup,
            "states": self.states,
            "events": self.events,
        }

    @synchronized
    def snapshot(self, after=-1):
        self.poll()
        return {
            "id": self.id,
            "states": self.states,
            "exit_code": self.exit_code,
            "cleanup": self.cleanup,
            "events": [e for e in self.events if e["seq"] > after],
        }
