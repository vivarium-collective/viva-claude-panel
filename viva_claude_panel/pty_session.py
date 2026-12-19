"""Run a child process under a pseudo-terminal and fan its output out to one or
more subscribers, so the browser's xterm.js can be a real terminal.

Deliberately dependency-free (stdlib ``pty``/``termios``/``fcntl``): the plugin
installs with nothing beyond the workbench itself. A :class:`SessionManager` keeps
the live sessions, capped, and reaps the dead.
"""
from __future__ import annotations

import errno
import fcntl
import os
import pty
import queue
import shutil
import signal
import struct
import termios
import threading
import time
import uuid
from typing import Optional

#: cap the replayed scrollback handed to a late subscriber (bytes)
HISTORY_CAP = 256 * 1024
#: default terminal geometry until the client reports its real size
DEFAULT_COLS, DEFAULT_ROWS = 80, 24


class SessionLimit(RuntimeError):
    """Raised when the per-server session cap is reached."""


def claude_exe() -> Optional[str]:
    """Absolute path to the ``claude`` CLI, or ``None`` if it isn't on PATH."""
    return shutil.which("claude")


class PtySession:
    """One child process on its own PTY. Thread-safe for the small surface used here."""

    def __init__(self, sid: str, argv: list[str], cwd: str,
                 env: Optional[dict] = None, cols: int = DEFAULT_COLS,
                 rows: int = DEFAULT_ROWS, title: str = "") -> None:
        self.sid = sid
        self.argv = list(argv)
        self.cwd = str(cwd)
        self.title = title or (argv[0].rsplit("/", 1)[-1] if argv else "session")
        self.created = time.time()
        self.pid: Optional[int] = None
        self._fd: Optional[int] = None
        self._env = env
        self._cols, self._rows = int(cols), int(rows)
        self._alive = False
        self._lock = threading.Lock()
        self._history = bytearray()
        self._subs: list[queue.Queue] = []
        self._reader: Optional[threading.Thread] = None

    # -- lifecycle ---------------------------------------------------------
    def start(self) -> "PtySession":
        pid, fd = pty.fork()
        if pid == 0:  # child: stdio is already the slave tty
            try:
                os.chdir(self.cwd)
            except Exception:
                pass
            env = dict(os.environ)
            env.update(self._env or {})
            env.setdefault("TERM", "xterm-256color")
            try:
                os.execvpe(self.argv[0], self.argv, env)
            except Exception:
                os._exit(127)
        self.pid = pid
        self._fd = fd
        self._alive = True
        self._set_winsize(self._rows, self._cols)
        self._reader = threading.Thread(target=self._read_loop, name=f"pty-{self.sid}",
                                        daemon=True)
        self._reader.start()
        return self

    @property
    def alive(self) -> bool:
        return self._alive

    def _read_loop(self) -> None:
        fd = self._fd
        assert fd is not None
        try:
            while True:
                try:
                    data = os.read(fd, 65536)
                except OSError as e:
                    if e.errno in (errno.EIO, errno.EBADF):
                        break  # child exited / fd closed
                    raise
                if not data:
                    break
                with self._lock:
                    self._history += data
                    if len(self._history) > HISTORY_CAP:
                        del self._history[:-HISTORY_CAP]
                    subs = list(self._subs)
                for q in subs:
                    q.put(data)
        finally:
            self._close(signal_child=False)

    def subscribe(self) -> "tuple[bytes, queue.Queue]":
        """Register a live subscriber. Returns (scrollback-so-far, queue). The queue
        receives live output as ``bytes`` and a final ``None`` when the session ends."""
        q: queue.Queue = queue.Queue()
        with self._lock:
            hist = bytes(self._history)
            self._subs.append(q)
            dead = not self._alive
        if dead:
            q.put(None)
        return hist, q

    def unsubscribe(self, q: queue.Queue) -> None:
        with self._lock:
            if q in self._subs:
                self._subs.remove(q)

    def write(self, data: bytes) -> None:
        fd = self._fd
        if fd is not None and self._alive:
            try:
                os.write(fd, data)
            except OSError:
                pass

    def resize(self, cols: int, rows: int) -> None:
        self._cols, self._rows = int(cols), int(rows)
        self._set_winsize(self._rows, self._cols)

    def _set_winsize(self, rows: int, cols: int) -> None:
        fd = self._fd
        if fd is None:
            return
        try:
            fcntl.ioctl(fd, termios.TIOCSWINSZ,
                        struct.pack("HHHH", max(rows, 1), max(cols, 1), 0, 0))
        except OSError:
            pass

    def kill(self) -> None:
        self._close(signal_child=True)

    def _close(self, *, signal_child: bool) -> None:
        with self._lock:
            if not self._alive and self._fd is None:
                return
            self._alive = False
            subs = list(self._subs)
            self._subs.clear()
            fd, self._fd = self._fd, None
        if signal_child and self.pid:
            for sig in (signal.SIGTERM, signal.SIGKILL):
                try:
                    os.kill(self.pid, sig)
                except ProcessLookupError:
                    break
                try:
                    pid, _ = os.waitpid(self.pid, os.WNOHANG)
                    if pid:
                        break
                except ChildProcessError:
                    break
                time.sleep(0.05)
        if self.pid:
            try:
                os.waitpid(self.pid, os.WNOHANG)
            except (ChildProcessError, OSError):
                pass
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass
        for q in subs:
            q.put(None)

    def info(self) -> dict:
        return {"sid": self.sid, "pid": self.pid, "cwd": self.cwd,
                "title": self.title, "created": self.created, "alive": self._alive}


class SessionManager:
    """Owns the live PTY sessions for one workbench process, capped and reapable."""

    def __init__(self, max_sessions: int = 8) -> None:
        self.max_sessions = int(max_sessions)
        self._sessions: dict[str, PtySession] = {}
        self._lock = threading.Lock()

    def _reap(self) -> None:
        for sid, s in list(self._sessions.items()):
            if not s.alive:
                self._sessions.pop(sid, None)

    def create_raw(self, argv: list[str], cwd: str, *, env: Optional[dict] = None,
                   cols: int = DEFAULT_COLS, rows: int = DEFAULT_ROWS,
                   title: str = "") -> PtySession:
        with self._lock:
            self._reap()
            if len(self._sessions) >= self.max_sessions:
                raise SessionLimit(
                    f"too many terminals open ({self.max_sessions}); close one first")
            sid = uuid.uuid4().hex[:16]
            s = PtySession(sid, argv, cwd, env=env, cols=cols, rows=rows, title=title)
            self._sessions[sid] = s
        s.start()
        return s

    def get(self, sid: str) -> Optional[PtySession]:
        with self._lock:
            self._reap()
            return self._sessions.get(sid)

    def kill(self, sid: str) -> bool:
        with self._lock:
            s = self._sessions.pop(sid, None)
        if s:
            s.kill()
            return True
        return False

    def list(self) -> list[PtySession]:
        with self._lock:
            self._reap()
            return list(self._sessions.values())

    def shutdown(self) -> None:
        for s in self.list():
            self.kill(s.sid)
