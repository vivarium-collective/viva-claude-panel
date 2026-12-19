"""The PTY session core: spawn a real child under a pseudo-terminal, stream its
output to subscribers, write keystrokes back, resize, and reap."""
from __future__ import annotations

import queue
import time

import pytest

from viva_claude_panel.pty_session import SessionLimit, SessionManager, PtySession


def _drain(q, needle=b"", timeout=3.0) -> bytes:
    out = bytearray()
    end = time.time() + timeout
    while time.time() < end:
        try:
            chunk = q.get(timeout=0.1)
        except queue.Empty:
            continue
        if chunk is None:
            break
        out += chunk
        if needle and needle in out:
            break
    return bytes(out)


def test_pty_streams_child_output(tmp_path):
    s = PtySession("t1", ["/bin/echo", "HELLO-PTY"], cwd=str(tmp_path))
    s.start()
    hist, q = s.subscribe()
    out = hist + _drain(q, needle=b"HELLO-PTY")
    assert b"HELLO-PTY" in out
    s.kill()


def test_pty_write_reaches_child(tmp_path):
    s = PtySession("t2", ["/bin/cat"], cwd=str(tmp_path))
    s.start()
    _, q = s.subscribe()
    s.write(b"PING-123\n")
    out = _drain(q, needle=b"PING-123")
    assert b"PING-123" in out  # tty echo + cat
    s.kill()


def test_pty_runs_in_requested_cwd(tmp_path):
    s = PtySession("t3", ["/bin/pwd"], cwd=str(tmp_path))
    s.start()
    hist, q = s.subscribe()
    out = (hist + _drain(q, needle=str(tmp_path).encode())).decode(errors="replace")
    # tmp_path may be a /var symlink to /private/var on macOS; match the leaf
    assert tmp_path.name in out
    s.kill()


def test_resize_and_reap(tmp_path):
    s = PtySession("t4", ["/bin/cat"], cwd=str(tmp_path))
    s.start()
    s.resize(120, 40)
    assert s.alive
    s.kill()
    time.sleep(0.2)
    assert not s.alive


def test_manager_create_list_kill_and_cap(tmp_path):
    m = SessionManager(max_sessions=2)
    a = m.create_raw(["/bin/cat"], cwd=str(tmp_path))
    b = m.create_raw(["/bin/cat"], cwd=str(tmp_path))
    assert {s.sid for s in m.list()} == {a.sid, b.sid}
    with pytest.raises(SessionLimit):
        m.create_raw(["/bin/cat"], cwd=str(tmp_path))
    assert m.get(a.sid) is a
    m.kill(a.sid)
    assert m.get(a.sid) is None
    # with one freed, a new one fits
    c = m.create_raw(["/bin/cat"], cwd=str(tmp_path))
    assert m.get(c.sid) is c
    m.kill(b.sid)
    m.kill(c.sid)
