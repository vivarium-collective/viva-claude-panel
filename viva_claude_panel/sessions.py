"""Discover a workspace's past Claude Code sessions, for the panel's resume picker.

Claude Code stores each session as ``~/.claude/projects/<slug>/<session-id>.jsonl``,
where ``<slug>`` is the working directory with every ``/`` turned into ``-`` (e.g.
``/Users/x/code/ws`` → ``-Users-x-code-ws``). We read only enough of each file to show
a human-recognisable first line; the ``--resume <id>`` is what actually reloads it.
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Optional

#: a block is not a genuine first user message if it is reminder/notification/skill noise
_SKIP_SUBSTR = ("[SYSTEM NOTIFICATION", "This session is being continued",
                "SessionStart hook", "Base directory for this skill:",
                "was loaded earlier (see the invoked-skills")
_SKIP_PREFIX = ("Base directory for this skill:", "<local-command-", "<command-name>", "Skill ")


def project_dir_for(cwd: str) -> Path:
    """The ``~/.claude/projects/<slug>`` directory Claude Code uses for ``cwd``."""
    slug = str(Path(cwd).resolve()).replace("/", "-")
    return Path.home() / ".claude" / "projects" / slug


def _clean(text: str) -> str:
    text = re.sub(r"<system-reminder>.*?</system-reminder>", "", text, flags=re.S)
    text = re.sub(r"<task-notification>.*?</task-notification>", "", text, flags=re.S)
    text = re.sub(r"<local-command-[^>]*>.*?</local-command-[^>]*>", "", text, flags=re.S)
    return text.strip()


def _first_prompt(path: Path, maxlen: int = 100, max_lines: int = 400) -> str:
    try:
        with path.open(encoding="utf-8", errors="replace") as fh:
            for i, line in enumerate(fh):
                if i >= max_lines:
                    break
                try:
                    d = json.loads(line)
                except Exception:
                    continue
                msg = d.get("message") or {}
                if d.get("type") != "user" or msg.get("role") != "user":
                    continue
                content = msg.get("content")
                blocks = content if isinstance(content, list) else [{"type": "text", "text": content or ""}]
                for b in blocks:
                    if not isinstance(b, dict) or b.get("type") != "text":
                        continue
                    t = _clean(b.get("text", ""))
                    if not t:
                        continue
                    if any(s in t for s in _SKIP_SUBSTR) or any(t.startswith(p) for p in _SKIP_PREFIX):
                        continue
                    t = " ".join(t.split())
                    return t[:maxlen]
    except OSError:
        return ""
    return ""


def list_sessions(cwd: str, limit: int = 40) -> list[dict]:
    """Past sessions for ``cwd``, newest first: ``{id, first_prompt, mtime, size}``."""
    d = project_dir_for(cwd)
    if not d.is_dir():
        return []
    rows: list[dict] = []
    for f in d.glob("*.jsonl"):
        try:
            st = f.stat()
        except OSError:
            continue
        rows.append({"id": f.stem, "first_prompt": _first_prompt(f),
                     "mtime": st.st_mtime, "size": st.st_size})
    rows.sort(key=lambda r: r["mtime"], reverse=True)
    return rows[:limit]
