"""The reviewer-feedback inbox surface: listing, title parsing, mtime ordering,
delivered sidecar, id validation, and the loopback guard.

Mirrors ``tests/test_api.py``: the router runs on a bare FastAPI app with the
workspace dependency overridden to a temp dir.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
from fastapi import FastAPI
from starlette.testclient import TestClient

from vivarium_workbench.api.deps import get_workspace

import viva_claude_panel.api as api

PREFIX = "/api/plugins/claude-panel"


def _write_item(ws: Path, name: str, text: str, mtime: float | None = None) -> Path:
    d = ws / ".pbg" / "agent-inbox"
    d.mkdir(parents=True, exist_ok=True)
    p = d / name
    p.write_text(text, encoding="utf-8")
    if mtime is not None:
        os.utime(p, (mtime, mtime))
    return p


@pytest.fixture
def ws(tmp_path):
    return tmp_path


@pytest.fixture
def client(ws):
    app = FastAPI()
    app.include_router(api.router, prefix=PREFIX)
    app.dependency_overrides[get_workspace] = lambda: ws
    # TestClient's host is "testclient", not loopback → allow it for the normal fixture
    app.dependency_overrides[api.require_local] = lambda: None
    with TestClient(app) as c:
        yield c


def test_inbox_empty_when_dir_absent(client):
    r = client.get(f"{PREFIX}/inbox")
    assert r.status_code == 200
    assert r.json() == {"items": []}


def test_inbox_lists_items_title_and_mtime_order(client, ws):
    # written out of order; mtimes force the expected ordering
    _write_item(ws, "20261219-120000-b.md",
                "# Second briefing\n\nbody b\n", mtime=2000)
    _write_item(ws, "20261219-110000-a.md",
                "# First briefing\n\nbody a\n", mtime=1000)
    # no heading → title falls back to the id (stem)
    _write_item(ws, "20261219-130000-c.md",
                "no heading here\n", mtime=3000)

    items = client.get(f"{PREFIX}/inbox").json()["items"]
    assert [it["id"] for it in items] == [
        "20261219-110000-a", "20261219-120000-b", "20261219-130000-c"]
    assert [it["title"] for it in items] == [
        "First briefing", "Second briefing", "20261219-130000-c"]
    assert items[0]["text"] == "# First briefing\n\nbody a\n"
    assert [it["mtime"] for it in items] == [1000.0, 2000.0, 3000.0]
    assert all(it["delivered"] is False for it in items)


def test_delivered_flag_reflects_sidecar(client, ws):
    _write_item(ws, "20261219-110000-a.md", "# A\n", mtime=1000)
    _write_item(ws, "20261219-120000-b.md", "# B\n", mtime=2000)
    (ws / ".pbg" / "agent-inbox" / api._DELIVERED_FILE).write_text(
        json.dumps(["20261219-110000-a"]), encoding="utf-8")

    items = client.get(f"{PREFIX}/inbox").json()["items"]
    by_id = {it["id"]: it["delivered"] for it in items}
    assert by_id == {"20261219-110000-a": True, "20261219-120000-b": False}


def test_ack_persists_and_flips_delivered(client, ws):
    _write_item(ws, "20261219-110000-a.md", "# A\n", mtime=1000)
    _write_item(ws, "20261219-120000-b.md", "# B\n", mtime=2000)

    r = client.post(f"{PREFIX}/inbox/ack", json={"ids": ["20261219-110000-a"]})
    assert r.status_code == 200 and r.json() == {"ok": True}

    # sidecar on disk
    sidecar = ws / ".pbg" / "agent-inbox" / api._DELIVERED_FILE
    assert json.loads(sidecar.read_text()) == ["20261219-110000-a"]

    # reflected by GET /inbox
    by_id = {it["id"]: it["delivered"]
             for it in client.get(f"{PREFIX}/inbox").json()["items"]}
    assert by_id["20261219-110000-a"] is True
    assert by_id["20261219-120000-b"] is False

    # a second ack unions, doesn't clobber
    client.post(f"{PREFIX}/inbox/ack", json={"ids": ["20261219-120000-b"]})
    assert set(json.loads(sidecar.read_text())) == {
        "20261219-110000-a", "20261219-120000-b"}


def test_ack_creates_dir_when_absent(client, ws):
    r = client.post(f"{PREFIX}/inbox/ack", json={"ids": ["aaaaaaaa-slug"]})
    assert r.status_code == 200
    sidecar = ws / ".pbg" / "agent-inbox" / api._DELIVERED_FILE
    assert json.loads(sidecar.read_text()) == ["aaaaaaaa-slug"]


def test_ack_ignores_bad_ids(client, ws):
    # traversal / slashes / leading dot / empty must be dropped, not persisted
    r = client.post(f"{PREFIX}/inbox/ack",
                    json={"ids": ["../etc/passwd", "a/b", ".hidden", "", "..",
                                  "good-id-01"]})
    assert r.status_code == 200
    sidecar = ws / ".pbg" / "agent-inbox" / api._DELIVERED_FILE
    assert json.loads(sidecar.read_text()) == ["good-id-01"]


def test_id_validation_unit():
    assert api._valid_inbox_id("20261219-120000-mcv-01")
    assert api._valid_inbox_id("a")
    assert not api._valid_inbox_id("../etc/passwd")
    assert not api._valid_inbox_id("a/b")
    assert not api._valid_inbox_id(".hidden")
    assert not api._valid_inbox_id("")
    assert not api._valid_inbox_id("..")
    assert not api._valid_inbox_id("a" * 129)


def test_inbox_skips_traversal_named_files(client, ws):
    # a file whose stem is a bad id is never surfaced
    _write_item(ws, "20261219-110000-ok.md", "# ok\n", mtime=1000)
    d = ws / ".pbg" / "agent-inbox"
    (d / ".sneaky.md").write_text("# nope\n", encoding="utf-8")  # leading-dot stem
    items = client.get(f"{PREFIX}/inbox").json()["items"]
    assert [it["id"] for it in items] == ["20261219-110000-ok"]


def _offbox_client(ws):
    """A client that exercises the real ``require_local`` guard against a non-loopback host."""
    app = FastAPI()
    app.include_router(api.router, prefix=PREFIX)
    app.dependency_overrides[get_workspace] = lambda: ws
    return TestClient(app, client=("10.0.0.5", 9999))


def test_loopback_guard_blocks_inbox_offbox(ws):
    c = _offbox_client(ws)
    assert c.get(f"{PREFIX}/inbox").status_code == 403
    assert c.post(f"{PREFIX}/inbox/ack", json={"ids": []}).status_code == 403
