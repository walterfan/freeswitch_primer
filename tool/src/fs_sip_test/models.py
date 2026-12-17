"""Strict public contracts. Runtime secrets never enter event/report models."""

import ipaddress
import json
import os
import re
from enum import StrEnum
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator, model_validator

EnvName = Annotated[str, Field(pattern=r"^[A-Z][A-Z0-9_]{0,79}$")]
Slot = Literal["primary", "consult"]


class ErrorCode(StrEnum):
    INVALID_CONFIG = "invalid_config"
    MISSING_ENV = "missing_env"
    NATIVE_UNAVAILABLE = "native_unavailable"
    NATIVE_ERROR = "native_error"
    CODEC_UNAVAILABLE = "codec_unavailable"
    INVALID_STATE = "invalid_state"
    REGISTRATION_REJECTED = "registration_rejected"
    TIMEOUT = "timeout"
    ASSERTION_FAILED = "assertion_failed"
    MEDIA_ERROR = "media_error"
    METRIC_UNAVAILABLE = "metric_unavailable"
    PATH_REJECTED = "path_rejected"
    CAPACITY = "capacity"
    CLEANUP_FAILED = "cleanup_failed"
    WORKER_EXITED = "worker_exited"
    INTERRUPTED = "interrupted"
    EVENT_LIMIT = "event_limit"


class SafeError(Exception):
    def __init__(self, code: ErrorCode):
        self.code = code
        super().__init__(code.value)


class StrictModel(BaseModel):
    model_config = ConfigDict(
        extra="forbid", strict=True, hide_input_in_errors=True, serialize_by_alias=True
    )


class Profile(StrictModel):
    schema_version: Literal[1] = 1
    server_host_env: EnvName = "FS_SIP_HOST"
    sip_domain_env: EnvName | None = None
    username_env: EnvName = "FS_SIP_USER"
    auth_username_env: EnvName | None = None
    password_env: EnvName | None = "FS_SIP_PASSWORD"
    server_port: int = Field(default=5060, ge=1, le=65535)
    transport: Literal["udp", "tcp", "tls"] = "udp"
    bind_address: str = "127.0.0.1"
    bind_port: int = Field(default=0, ge=0, le=65535)
    rtp_port: int = Field(default=0, ge=0, le=65000)
    registration_enabled: bool = Field(default=True, alias="register")
    lab_mode: bool = False
    codec: Literal["PCMU", "PCMA"] = "PCMU"
    max_calls: int = Field(default=1, ge=1, le=2)
    auto_answer: bool = False
    answer_delay: float = Field(default=0.0, ge=0, le=30)
    ca_file: str | None = Field(default=None, max_length=1024, repr=False)
    lifetime: float = Field(default=600.0, ge=1, le=3600)

    @field_validator("bind_address")
    @classmethod
    def valid_bind(cls, value: str) -> str:
        ipaddress.ip_address(value)
        return value


def env_value(name: str | None, *, fallback: str | None = None) -> str:
    if name is None:
        if fallback is not None:
            return fallback
        raise SafeError(ErrorCode.MISSING_ENV)
    value = os.environ.get(name)
    if not value or len(value) > 2048 or any(ord(c) < 32 or ord(c) == 127 for c in value):
        raise SafeError(ErrorCode.MISSING_ENV)
    return value


def host_value(value: str) -> str:
    try:
        ipaddress.ip_address(value)
    except ValueError:
        if not re.fullmatch(r"(?=.{1,253}$)[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?", value):
            raise SafeError(ErrorCode.INVALID_CONFIG) from None
        if any(not label or len(label) > 63 for label in value.split(".")):
            raise SafeError(ErrorCode.INVALID_CONFIG) from None
    return value


def sip_uri(value: str) -> str:
    # Deliberately limited addr-spec grammar, no display names, URI headers or passwords.
    if not re.fullmatch(
        r"sips?:[A-Za-z0-9_.!~*'()+%-]{1,128}@"
        r"(?:[A-Za-z0-9.-]{1,253}|\[[0-9A-Fa-f:]{2,45}\])"
        r"(?::[0-9]{1,5})?(?:;transport=(?:udp|tcp|tls))?",
        value,
    ):
        raise SafeError(ErrorCode.INVALID_CONFIG)
    # Reject URI-encoded controls and malformed %-escapes too.
    from urllib.parse import unquote

    decoded = unquote(value)
    if any(ord(c) < 32 or ord(c) == 127 for c in decoded) or "%" in decoded:
        raise SafeError(ErrorCode.INVALID_CONFIG)
    authority = value.split("@", 1)[1].split(";", 1)[0]
    if authority.startswith("["):
        end = authority.index("]")
        host_value(authority[1:end])
        port = authority[end + 2 :] if authority[end + 1 :].startswith(":") else ""
    else:
        host, _, port = authority.partition(":")
        host_value(host)
    if port and not 1 <= int(port) <= 65535:
        raise SafeError(ErrorCode.INVALID_CONFIG)
    return value


def resolve_profile(profile: Profile) -> dict:
    if not profile.lab_mode:
        raise SafeError(ErrorCode.INVALID_CONFIG)
    host = host_value(env_value(profile.server_host_env))
    domain = host_value(env_value(profile.sip_domain_env, fallback=host))
    user = env_value(profile.username_env)
    if not re.fullmatch(r"[A-Za-z0-9_.+%-]{1,128}", user):
        raise SafeError(ErrorCode.INVALID_CONFIG)
    auth_user = env_value(profile.auth_username_env, fallback=user)
    password = env_value(profile.password_env) if profile.password_env else ""
    if profile.registration_enabled and not password:
        raise SafeError(ErrorCode.MISSING_ENV)
    return {
        "host": host,
        "domain": domain,
        "user": user,
        "auth_user": auth_user,
        "password": password,
    }


Op = Literal[
    "register",
    "unregister",
    "dial",
    "answer",
    "reject",
    "hangup",
    "hold",
    "resume",
    "transfer",
    "attended_transfer",
    "dtmf",
    "play",
    "record_start",
    "record_stop",
    "wait",
    "wait_state",
    "wait_media",
    "assert",
]
State = Literal[
    "idle",
    "starting",
    "ready",
    "registering",
    "registered",
    "unregistered",
    "calling",
    "incoming",
    "ringing",
    "early",
    "established",
    "disconnected",
    "active",
    "held",
    "inactive",
    "stopped",
    "failed",
]
Metric = Literal[
    "state",
    "registration",
    "sip_status",
    "transfer_status",
    "rx_packets",
    "dtmf",
    "record_duration",
    "record_rms",
]


class Action(StrictModel):
    op: Op
    slot: Slot = "primary"
    target_env: EnvName | None = None
    timeout: float = Field(default=15.0, ge=0.05, le=600)
    duration: float = Field(default=1.0, ge=0, le=60)
    state: State | None = None
    digits: SecretStr | None = Field(default=None, repr=False)
    digits_env: EnvName | None = None
    dtmf_mode: Literal["rtp", "info"] = "rtp"
    file: str | None = Field(default=None, pattern=r"^[A-Za-z0-9_-]{1,80}\.wav$")
    metric: Metric | None = None
    expected: str | int | float | None = Field(default=None, repr=False)
    minimum: float = Field(default=0.0, ge=0, le=1e9)

    @field_validator("expected")
    @classmethod
    def bounded_expected(cls, value):
        if isinstance(value, str) and (len(value) > 64 or any(ord(c) < 32 for c in value)):
            raise ValueError("expected value too large")
        return value

    @field_validator("digits")
    @classmethod
    def valid_digits(cls, value: SecretStr | None) -> SecretStr | None:
        if value and not re.fullmatch(r"[0-9A-D*#]{1,64}", value.get_secret_value()):
            raise ValueError("invalid digits")
        return value

    @model_validator(mode="after")
    def required_fields(self):
        if self.op in ("dial", "transfer") and not self.target_env:
            raise ValueError("target_env required")
        if self.op == "dtmf" and not (self.digits or self.digits_env):
            raise ValueError("digits required")
        if self.op == "play" and not self.file:
            raise ValueError("file required")
        if self.op == "wait_state" and not self.state:
            raise ValueError("state required")
        if self.op == "assert" and not self.metric:
            raise ValueError("metric required")
        if self.metric in ("state", "registration", "sip_status", "transfer_status"):
            if self.expected is None:
                raise ValueError("expected required")
        if self.metric == "dtmf" and not (self.digits or self.digits_env):
            raise ValueError("expected digits required")
        return self


class Scenario(StrictModel):
    schema_version: Literal[1] = 1
    profile: Profile
    timeout: float = Field(default=120.0, ge=1, le=600)
    steps: list[Action] = Field(min_length=1, max_length=100)

    @model_validator(mode="after")
    def ordering(self):
        calls: set[str] = set()
        media: set[str] = set()
        for step in self.steps:
            if step.op in ("dial", "answer") or (
                step.op == "wait_state" and step.state == "incoming"
            ):
                calls.add(step.slot)
            if step.op == "wait_media":
                if step.slot not in calls:
                    raise ValueError("call required before media")
                media.add(step.slot)
            if step.op in ("play", "record_start", "dtmf") and step.slot not in media:
                raise ValueError("wait_media required")
            if step.op in ("hold", "resume", "transfer", "hangup") and step.slot not in calls:
                raise ValueError("call required")
            if step.op == "attended_transfer" and (
                self.profile.max_calls != 2 or calls != {"primary", "consult"}
            ):
                raise ValueError("two calls required")
        return self


class Event(StrictModel):
    seq: int = Field(ge=0)
    time_ms: int = Field(ge=0)
    type: Literal[
        "runtime",
        "registration",
        "call",
        "media",
        "dtmf",
        "transfer",
        "action",
        "step",
        "cleanup",
        "error",
        "result",
        "playback",
        "recording",
    ]
    slot: Slot | None = None
    state: State | None = None
    op: Op | None = None
    code: ErrorCode | None = None
    sip_status: int | None = Field(default=None, ge=0, le=999)
    step: int | None = Field(default=None, ge=0, le=100)
    passed: bool | None = None
    value: float | None = Field(default=None, ge=0, le=1e12, allow_inf_nan=False)


def parse_json(raw: bytes):
    if len(raw) > 262144:
        raise SafeError(ErrorCode.INVALID_CONFIG)

    def pairs(items):
        result = {}
        for key, value in items:
            if key in result:
                raise ValueError("duplicate key")
            result[key] = value
        return result

    def constant(_):
        raise ValueError("invalid constant")

    try:
        return json.loads(raw, object_pairs_hook=pairs, parse_constant=constant)
    except (ValueError, UnicodeError, RecursionError):
        raise SafeError(ErrorCode.INVALID_CONFIG) from None


def load_scenario(path: Path) -> Scenario:
    try:
        with path.open("rb") as stream:
            return Scenario.model_validate(parse_json(stream.read(262145)))
    except (OSError, ValueError):
        raise SafeError(ErrorCode.INVALID_CONFIG) from None
