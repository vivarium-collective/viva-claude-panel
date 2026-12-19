"""The plugin's HTTP surface: loopback guard, session lifecycle, resume validation.

Drives the router on a bare FastAPI app with the workspace dependency overridden,
and uses ``/bin/cat`` in place of ``claude`` so no real agent is spawned.
"""
from __future__ import annotations

from pathlib import Path

import pytest
from fastapi import FastAPI
from starlette.testclient import TestClient

from vivarium_workbench.api.deps import get_workspace

import viva_claude_panel.api as api


def test_is_loopback():
    assert api.is_loopback("127.0.0.1")
    assert api.is_loopback("::1")
    assert not api.is_loopback("10.0.0.5")
    assert not api.is_loopback("example.com")


@pytest.fixture
def client(tmp_path, monkeypatch):
    # stand in for the `claude` binary so a session spawns a harmless echoer
    monkeypatch.setattr(api, "claude_exe", lambda: "/bin/cat")
    app = FastAPI()
    app.include_router(api.router, prefix="/api/plugins/claude-panel")
    app.dependency_overrides[get_workspace] = lambda: tmp_path
    # TestClient's client host is "testclient", not loopback → allow it for the test
    app.dependency_overrides[api.require_local] = lambda: None
    with TestClient(app) as c:
        yield c
    api.MANAGER.shutdown()


def test_ping_reports_claude_presence(client):
    r = client.get("/api/plugins/claude-panel/ping")
    assert r.status_code == 200 and r.json()["plugin"] == "claude-panel"


def test_session_lifecycle(client):
    r = client.post("/api/plugins/claude-panel/sessions", json={"mode": "new"})
    assert r.status_code == 200, r.text
    sid = r.json()["sid"]
    assert r.json()["alive"] is True

    # it shows up in status
    live = client.get("/api/plugins/claude-panel/status").json()["live"]
    assert sid in [s["sid"] for s in live]

    # input to it is accepted; input to a bogus id is 404
    assert client.post("/api/plugins/claude-panel/input",
                       json={"sid": sid, "data": "hi\n"}).status_code == 200
    assert client.post("/api/plugins/claude-panel/input",
                       json={"sid": "nope", "data": "x"}).status_code == 404

    # resize ok
    assert client.post("/api/plugins/claude-panel/resize",
                       json={"sid": sid, "cols": 100, "rows": 30}).status_code == 200

    # kill removes it
    assert client.post("/api/plugins/claude-panel/kill", json={"sid": sid}).json()["ok"] is True
    live2 = client.get("/api/plugins/claude-panel/status").json()["live"]
    assert sid not in [s["sid"] for s in live2]


def test_resume_requires_valid_id(client):
    r = client.post("/api/plugins/claude-panel/sessions",
                    json={"mode": "resume", "resume_id": "../etc/passwd"})
    assert r.status_code == 422
    r2 = client.post("/api/plugins/claude-panel/sessions", json={"mode": "resume"})
    assert r2.status_code == 422


def test_unknown_mode_rejected(client):
    r = client.post("/api/plugins/claude-panel/sessions", json={"mode": "bogus"})
    assert r.status_code == 422


def test_past_sessions_empty_for_fresh_workspace(client):
    r = client.get("/api/plugins/claude-panel/past-sessions")
    assert r.status_code == 200
    assert r.json()["sessions"] == []


def test_stream_delivers_echoed_input(client):
    sid = client.post("/api/plugins/claude-panel/sessions", json={"mode": "new"}).json()["sid"]
    import base64
    client.post("/api/plugins/claude-panel/input", json={"sid": sid, "data": "ZAP42\n"})
    seen = b""
    with client.stream("GET", f"/api/plugins/claude-panel/stream?sid={sid}") as r:
        assert r.status_code == 200
        for line in r.iter_lines():
            if line.startswith("data: "):
                try:
                    seen += base64.b64decode(line[6:])
                except Exception:
                    pass
                if b"ZAP42" in seen:
                    break
    assert b"ZAP42" in seen
    client.post("/api/plugins/claude-panel/kill", json={"sid": sid})
