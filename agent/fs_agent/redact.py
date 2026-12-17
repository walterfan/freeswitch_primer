"""Redaction applied to every log excerpt before it is written to evidence."""

from __future__ import annotations

import os
import re

MARK = "[REDACTED]"

# Environment variables whose values must never reach evidence or reports.
_SECRET_ENV = re.compile(
    r"PASSWORD|PASSWD|SECRET|TOKEN|(^|_)(API_)?KEY($|_)|(^|_)PAT($|_)", re.IGNORECASE
)

_PEM = re.compile(
    r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----.*?(-----END [A-Z0-9 ]*PRIVATE KEY-----|\Z)",
    re.DOTALL,
)
_AUTH_HEADER = re.compile(
    r"^(\s*(?:Proxy-)?(?:Authorization|WWW-Authenticate|Proxy-Authenticate)\s*:).*$",
    re.IGNORECASE | re.MULTILINE,
)
_KV_SECRET = re.compile(
    r"(?i)\b(password|passwd|secret|token)(\s*[=:]\s*)(\"[^\"]*\"|'[^']*'|\S+)"
)
# A SIP request/status line followed by headers and an optional body.
_SIP_START = re.compile(r"^(?:[A-Z]+ sips?:\S+ SIP/2\.0|SIP/2\.0 \d{3} .*)$")


def _secret_values(env: dict[str, str] | None) -> list[str]:
    env = os.environ if env is None else env
    values = [v for k, v in env.items() if _SECRET_ENV.search(k) and len(v) >= 4]
    # Longest first so a value containing another is fully replaced.
    return sorted(set(values), key=len, reverse=True)


def _drop_sip_messages(text: str) -> str:
    out: list[str] = []
    in_sip = False
    for line in text.splitlines():
        if _SIP_START.match(line.strip()):
            in_sip = True
            out.append(f"{MARK} SIP message")
            continue
        if in_sip:
            # A SIP message ends at the next log-looking line (timestamp or prefix).
            if re.match(r"^\d{4}-\d{2}-\d{2}|^\[|^[a-z_]+\.c:\d+", line):
                in_sip = False
            else:
                continue
        out.append(line)
    return "\n".join(out)


def redact(text: str, env: dict[str, str] | None = None) -> str:
    """Return ``text`` with secrets, auth headers, keys and SIP messages removed."""
    for value in _secret_values(env):
        text = text.replace(value, MARK)
    text = _PEM.sub(MARK, text)
    text = _AUTH_HEADER.sub(lambda m: f"{m.group(1)} {MARK}", text)
    text = _KV_SECRET.sub(lambda m: f"{m.group(1)}{m.group(2)}{MARK}", text)
    return _drop_sip_messages(text)
