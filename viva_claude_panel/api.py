"""HTTP routes for the claude-panel plugin, served under ``/api/plugins/claude-panel/``.

A live terminal needs bidirectional streaming, but the plugin loader only accepts
plain HTTP routes (no websockets), so output streams over **SSE** (``GET /stream``)
and input/resize come back as **POST**s. Everything is gated to a **loopback**
server — this runs the real ``claude`` with your tools, so it must never be
reachable off-box.
"""
from __future__ import annotations

import asyncio
import base64
import functools
import json
import queue
import re
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from vivarium_workbench.api.deps import get_workspace

from viva_claude_panel.pty_session import SessionLimit, SessionManager, claude_exe
from viva_claude_panel.sessions import list_sessions

router = APIRouter()

#: one manager per workbench process (sessions are keyed by opaque id, not workspace)
MANAGER = SessionManager()

_LOOPBACK = {"127.0.0.1", "::1", "localhost"}
_SAFE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{7,63}$")

#: reviewer-feedback briefings land here, written by the workbench "Send to agent" button
_INBOX_SUBDIR = (".pbg", "agent-inbox")
#: sidecar recording which inbox ids have already been delivered into a panel session
_DELIVERED_FILE = ".claude-panel-delivered.json"
#: a safe inbox id: no slashes, no leading dot, so it can never escape the inbox dir
_INBOX_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")


def is_loopback(host: str) -> bool:
    return host in _LOOPBACK


def require_local(request: Request) -> None:
    """Refuse unless the request comes from the loopback interface. The panel runs a
    full ``claude`` with file/shell tools; it must never be exposed off-box."""
    host = request.client.host if request.client else ""
    if not is_loopback(host):
        raise HTTPException(
            status_code=403,
            detail="claude-panel is available only on a local (loopback) workbench server",
        )


def _sse(data: bytes) -> str:
    """One SSE ``data:`` frame carrying base64 so arbitrary terminal bytes survive."""
    return "data: " + base64.b64encode(data).decode("ascii") + "\n\n"


@router.get("/ping")
def ping():
    return {"ok": True, "plugin": "claude-panel", "claude": bool(claude_exe())}


@router.get("/status")
def status(_: None = Depends(require_local)):
    """Is ``claude`` available, and how many terminals are open."""
    return {"claude_available": bool(claude_exe()),
            "live": [s.info() for s in MANAGER.list()],
            "max_sessions": MANAGER.max_sessions}


@router.get("/past-sessions")
def past_sessions(ws: Path = Depends(get_workspace), _: None = Depends(require_local)):
    """Past Claude Code sessions recorded for this workspace's directory (for Resume)."""
    return {"cwd": str(ws), "sessions": list_sessions(str(ws))}


class CreateReq(BaseModel):
    mode: str = "new"            # new | continue | resume
    resume_id: str | None = None
    cols: int = 80
    rows: int = 24


@router.post("/sessions")
def create_session(req: CreateReq, ws: Path = Depends(get_workspace),
                   _: None = Depends(require_local)):
    exe = claude_exe()
    if not exe:
        raise HTTPException(503, "the `claude` CLI is not on PATH on this machine; "
                                 "install Claude Code and run `claude auth login`")
    argv = [exe]
    title = "claude"
    if req.mode == "continue":
        argv += ["--continue"]
        title = "claude --continue"
    elif req.mode == "resume":
        if not req.resume_id or not _SAFE_ID.match(req.resume_id):
            raise HTTPException(422, "resume requires a valid session id")
        argv += ["--resume", req.resume_id]
        title = f"resume {req.resume_id[:8]}"
    elif req.mode != "new":
        raise HTTPException(422, f"unknown mode {req.mode!r} (new | continue | resume)")
    try:
        s = MANAGER.create_raw(argv, cwd=str(ws), cols=req.cols, rows=req.rows, title=title)
    except SessionLimit as e:
        raise HTTPException(429, str(e))
    return s.info()


@router.get("/stream")
async def stream(sid: str, _: None = Depends(require_local)):
    s = MANAGER.get(sid)
    if not s:
        raise HTTPException(404, "no such terminal session")
    hist, q = s.subscribe()

    async def gen():
        loop = asyncio.get_running_loop()
        try:
            if hist:
                yield _sse(hist)
            while True:
                try:
                    chunk = await loop.run_in_executor(
                        None, functools.partial(q.get, True, 15))
                except queue.Empty:
                    yield ": ping\n\n"          # keep proxies from dropping the stream
                    if not s.alive:
                        break
                    continue
                if chunk is None:
                    yield "event: end\ndata: {}\n\n"
                    break
                yield _sse(chunk)
        finally:
            s.unsubscribe(q)

    return StreamingResponse(
        gen(), media_type="text/event-stream",
        headers={"Content-Encoding": "identity", "Cache-Control": "no-cache",
                 "X-Accel-Buffering": "no"})


class InputReq(BaseModel):
    sid: str
    data: str


@router.post("/input")
def send_input(req: InputReq, _: None = Depends(require_local)):
    s = MANAGER.get(req.sid)
    if not s:
        raise HTTPException(404, "no such terminal session")
    s.write(req.data.encode("utf-8"))
    return {"ok": True}


class ResizeReq(BaseModel):
    sid: str
    cols: int
    rows: int


@router.post("/resize")
def resize(req: ResizeReq, _: None = Depends(require_local)):
    s = MANAGER.get(req.sid)
    if not s:
        raise HTTPException(404, "no such terminal session")
    s.resize(req.cols, req.rows)
    return {"ok": True}


class KillReq(BaseModel):
    sid: str


@router.post("/kill")
def kill(req: KillReq, _: None = Depends(require_local)):
    return {"ok": MANAGER.kill(req.sid)}


# ── reviewer-feedback inbox ───────────────────────────────────────────────────
# The workbench "Send to agent" button drops a Markdown briefing into the per-tab
# workspace at ``.pbg/agent-inbox/<timestamp>-<slug>.md``. The panel polls these and
# inserts undelivered ones into the live PTY (the user presses Enter to send).


def _inbox_dir(ws: Path) -> Path:
    return ws.joinpath(*_INBOX_SUBDIR)


def _valid_inbox_id(item_id: str) -> bool:
    """A filename stem safe to read/write inside the inbox dir (no traversal)."""
    return bool(_INBOX_ID.match(item_id)) and ".." not in item_id


def _read_delivered(ws: Path) -> set[str]:
    try:
        data = json.loads((_inbox_dir(ws) / _DELIVERED_FILE).read_text("utf-8"))
    except (OSError, ValueError):
        return set()
    return {str(x) for x in data} if isinstance(data, list) else set()


def _write_delivered(ws: Path, ids: set[str]) -> None:
    d = _inbox_dir(ws)
    d.mkdir(parents=True, exist_ok=True)
    (d / _DELIVERED_FILE).write_text(json.dumps(sorted(ids)), "utf-8")


def _inbox_title(text: str, fallback: str) -> str:
    for line in text.splitlines():
        s = line.strip()
        if s.startswith("# "):
            return s[2:].strip() or fallback
    return fallback


@router.get("/inbox")
def inbox(ws: Path = Depends(get_workspace), _: None = Depends(require_local)):
    """List agent-inbox briefings for this workspace, oldest first, with delivered state."""
    d = _inbox_dir(ws)
    if not d.is_dir():
        return {"items": []}
    delivered = _read_delivered(ws)
    files = sorted((p for p in d.glob("*.md") if p.is_file()),
                   key=lambda p: p.stat().st_mtime)
    items = []
    for p in files:
        stem = p.stem
        if not _valid_inbox_id(stem):
            continue
        try:
            text = p.read_text("utf-8")
        except OSError:
            continue
        items.append({
            "id": stem,
            "mtime": p.stat().st_mtime,
            "title": _inbox_title(text, stem),
            "text": text,
            "delivered": stem in delivered,
        })
    return {"items": items}


class AckReq(BaseModel):
    ids: list[str] = []


@router.post("/inbox/ack")
def inbox_ack(req: AckReq, ws: Path = Depends(get_workspace),
              _: None = Depends(require_local)):
    """Mark inbox ids as delivered so they are never re-inserted (persisted in the sidecar)."""
    valid = {i for i in req.ids if _valid_inbox_id(i)}
    if valid:
        _write_delivered(ws, _read_delivered(ws) | valid)
    return {"ok": True}
