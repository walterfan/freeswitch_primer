"""Native TLS verification and digest-challenge smoke against a local test registrar."""

import importlib.util
import shutil
import socket
import ssl
import subprocess
import threading
import time

import pytest

from fs_sip_test.models import Profile
from fs_sip_test.process import Session

pytestmark = [
    pytest.mark.native,
    pytest.mark.skipif(
        importlib.util.find_spec("pjsua2") is None or not shutil.which("openssl"),
        reason="native PJSUA2 and OpenSSL required",
    ),
]


class Registrar:
    def __init__(self, cert, key, challenge=False):
        self.socket = socket.socket()
        self.socket.bind(("127.0.0.1", 0))
        self.socket.listen(4)
        self.socket.settimeout(0.2)
        self.port = self.socket.getsockname()[1]
        self.ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self.ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        self.ctx.load_cert_chain(cert, key)
        self.stop = threading.Event()
        self.challenge = challenge
        self.auth_seen = False
        self.thread = threading.Thread(target=self.run, daemon=True)
        self.thread.start()

    def run(self):
        while not self.stop.is_set():
            try:
                connection, _ = self.socket.accept()
                connection.settimeout(0.2)
            except TimeoutError:
                continue
            except OSError:
                return
            try:
                with self.ctx.wrap_socket(connection, server_side=True) as secured:
                    pending = b""
                    while not self.stop.is_set():
                        try:
                            chunk = secured.recv(16384)
                        except TimeoutError:
                            continue
                        if not chunk:
                            break
                        pending += chunk
                        if len(pending) > 65536:
                            break
                        while b"\r\n\r\n" in pending:
                            raw, pending = pending.split(b"\r\n\r\n", 1)
                            lines = raw.decode("ascii").split("\r\n")
                            headers = {}
                            for line in lines[1:]:
                                name, _, value = line.partition(":")
                                headers[name.lower()] = value.strip()
                            if not lines[0].startswith("REGISTER "):
                                continue
                            authorized = "authorization" in headers
                            self.auth_seen |= authorized
                            challenge = self.challenge and not authorized
                            status = "401 Unauthorized" if challenge else "200 OK"
                            response = [f"SIP/2.0 {status}"]
                            for name in ("via", "from", "to", "call-id", "cseq"):
                                response.append(f"{name}: {headers[name]}")
                            if challenge:
                                response.append(
                                    'WWW-Authenticate: Digest realm="synthetic-lab", '
                                    'nonce="synthetic-test-nonce", algorithm=MD5, qop="auth"'
                                )
                            else:
                                response.append("Contact: " + headers.get("contact", ""))
                                response.append("Expires: " + headers.get("expires", "120"))
                            response += ["Content-Length: 0", "", ""]
                            secured.sendall("\r\n".join(response).encode())
            except (OSError, ValueError, KeyError):
                connection.close()

    def close(self):
        self.stop.set()
        self.socket.close()
        self.thread.join(1)


@pytest.mark.parametrize(
    "hostname,challenge,accepted,trusted",
    [
        ("localhost", True, True, True),
        ("wrong.example.invalid", False, False, True),
        ("localhost", False, False, False),
    ],
)
def test_tls_chain_hostname_and_digest(
    hostname, challenge, accepted, trusted, monkeypatch, tmp_path
):
    cert, key = tmp_path / "cert.pem", tmp_path / "key.pem"
    subprocess.run(
        [
            shutil.which("openssl"),
            "req",
            "-x509",
            "-newkey",
            "rsa:2048",
            "-nodes",
            "-keyout",
            str(key),
            "-out",
            str(cert),
            "-days",
            "1",
            "-subj",
            "/CN=" + hostname,
            "-addext",
            "subjectAltName=DNS:" + hostname,
        ],
        check=True,
        capture_output=True,
    )
    key.chmod(0o600)
    server = Registrar(str(cert), str(key), challenge=challenge)
    monkeypatch.setenv("FS_SIP_HOST", "localhost")
    monkeypatch.setenv("FS_SIP_USER", "synthetic-tls-user")
    monkeypatch.setenv("FS_SIP_PASSWORD", "synthetic-tls-password")
    profile = Profile(
        lab_mode=True,
        transport="tls",
        server_port=server.port,
        ca_file=str(cert) if trusted else None,
    )
    session = Session(profile, tmp_path / "runs", tmp_path / "media")
    try:
        end = time.monotonic() + 8
        while time.monotonic() < end:
            session.poll()
            if (
                session.states["registration"] in ("registered", "failed")
                or session.exit_code is not None
            ):
                break
            time.sleep(0.02)
        assert (session.states["registration"] == "registered") is accepted
        if accepted:
            assert server.auth_seen
        else:
            assert session.states["registration"] == "failed" or session.exit_code is not None
    finally:
        session.stop()
        server.close()
