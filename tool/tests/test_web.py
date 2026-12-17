import json

import pytest
from fastapi.testclient import TestClient

from fs_sip_test.web import create_app

TOKEN = "synthetic-test-token-for-local-api-only-0123456789"


class StubSession:
    def __init__(self, profile, artifact_root, media_root, scenario=None):
        self.id = "a" * 16
        self.states = {"registration": "ready", "primary": "idle", "consult": "idle"}
        self.exit_code = None
        self.cleanup = None
        self.events = []

    def poll(self):
        pass

    def stop(self, code=0):
        self.exit_code, self.cleanup = code, True

    def command(self, action):
        self.events.append(
            {"seq": len(self.events), "time_ms": 1, "type": "action", "op": action.op}
        )

    def snapshot(self, after=-1):
        return {
            "id": self.id,
            "states": self.states,
            "exit_code": self.exit_code,
            "cleanup": self.cleanup,
            "events": [e for e in self.events if e["seq"] > after],
        }

    def report(self):
        return self.snapshot()


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("FS_CONSOLE_TOKEN", TOKEN)
    app = create_app(tmp_path / "data", tmp_path / "media", session_factory=StubSession)
    with TestClient(app, base_url="http://127.0.0.1:7010") as client:
        yield client


def auth():
    return {"Authorization": "Bearer " + TOKEN}


def test_auth_host_origin_and_csp(client):
    assert client.get("/api/status").status_code == 401
    assert client.get("/api/status?token=" + TOKEN).status_code == 401
    assert client.get("/api/status", headers=auth()).status_code == 200
    assert (
        client.get("/api/status", headers={**auth(), "Host": "attacker.example"}).status_code == 403
    )
    assert (
        client.post(
            "/api/sessions", headers={**auth(), "Origin": "https://attacker.example"}, json={}
        ).status_code
        == 403
    )
    response = client.get("/")
    assert response.status_code == 200
    assert "frame-ancestors 'none'" in response.headers["content-security-policy"]
    assert response.headers["cache-control"] == "no-store"
    assert "localStorage" not in client.get("/static/app.js").text
    assert "innerHTML" not in client.get("/static/app.js").text


def test_create_actions_events_stop_and_safe_report(client):
    created = client.post("/api/sessions", headers=auth(), json={"lab_mode": True})
    identifier = created.json()["id"]
    base = f"/api/sessions/{identifier}"
    response = client.post(base + "/actions", headers=auth(), json={"op": "dtmf", "digits": "123#"})
    assert response.json() == {"submitted": True}
    report = client.get(base + "/report", headers=auth()).text
    assert "123#" not in report
    assert TOKEN not in report
    assert len(client.get(base, headers=auth()).json()["events"]) == 1
    assert client.get(base + "?after=0", headers=auth()).json()["events"] == []
    assert client.delete(base, headers=auth()).json()["cleanup"] is True


def test_invalid_body_and_validation_do_not_echo_inputs(client):
    marker = "synthetic-sensitive-body-marker"
    response = client.post("/api/sessions", headers=auth(), json={"password": marker})
    assert response.status_code == 400
    assert marker not in response.text
    response = client.post("/api/sessions", headers=auth(), content=b"x" * 262145)
    assert response.status_code == 413
    response = client.post(
        "/api/sessions", headers=auth(), content=b'{"lab_mode":true,"lab_mode":false}'
    )
    assert response.status_code == 400


def test_check_is_offline_and_run_uses_same_contract(client, project_root):
    scenario = json.loads((project_root / "examples/call.json").read_text())
    assert client.post("/api/scenarios/check", headers=auth(), json=scenario).json() == {
        "valid": True
    }
    assert client.post("/api/scenarios/run", headers=auth(), json=scenario).status_code == 200


def test_rate_limit_before_sip_mutation(client):
    codes = [
        client.post("/api/scenarios/check", headers=auth(), json={}).status_code for _ in range(121)
    ]
    assert codes[-1] == 429


def test_ui_does_not_ship_external_dependencies(client):
    html = client.get("/").text
    assert '<html lang="zh-CN">' in html
    assert 'id="attended-transfer"' in html
    assert "https://" not in html
    assert "http://" not in html


def test_explicit_local_token_permissions(tmp_path, monkeypatch):
    from fs_sip_test.web import local_token

    monkeypatch.delenv("FS_CONSOLE_TOKEN", raising=False)
    token = local_token(tmp_path)
    assert len(token) == 64
    assert local_token(tmp_path) == token
    (tmp_path / "console.token").chmod(0o644)
    from fs_sip_test.models import SafeError

    with pytest.raises(SafeError):
        local_token(tmp_path)
