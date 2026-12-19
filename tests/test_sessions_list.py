"""Listing a workspace's past Claude Code sessions for the resume picker."""
from __future__ import annotations

import json
from pathlib import Path

from viva_claude_panel.sessions import list_sessions, project_dir_for


def test_project_dir_for_maps_slashes_to_dashes():
    d = project_dir_for("/Users/x/code/ws")
    assert d.name == "-Users-x-code-ws"
    assert d.parent.name == "projects"


def test_list_sessions_empty_when_no_project_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    assert list_sessions("/Users/x/code/never-used") == []


def _write(pdir: Path, name: str, recs: list[dict]):
    (pdir / name).write_text("\n".join(json.dumps(r) for r in recs), encoding="utf-8")


def test_list_sessions_extracts_first_real_prompt_and_sorts(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    cwd = "/Users/x/code/ws"
    pdir = tmp_path / ".claude" / "projects" / "-Users-x-code-ws"
    pdir.mkdir(parents=True)
    # session A: a system reminder, a skill body, then the real first message
    _write(pdir, "aaaa1111.jsonl", [
        {"type": "user", "message": {"role": "user", "content": [
            {"type": "text", "text": "<system-reminder>noise</system-reminder>"}]}},
        {"type": "user", "message": {"role": "user", "content": [
            {"type": "text", "text": "Base directory for this skill: /x\n# foo"}]}},
        {"type": "user", "message": {"role": "user", "content": [
            {"type": "text", "text": "wrap the fortran BATS model"}]}},
    ])
    _write(pdir, "bbbb2222.jsonl", [
        {"type": "user", "message": {"role": "user", "content": "compare the engines"}},
    ])
    import os
    os.utime(pdir / "aaaa1111.jsonl", (1000, 1000))
    os.utime(pdir / "bbbb2222.jsonl", (2000, 2000))  # newer

    out = list_sessions(cwd)
    assert [r["id"] for r in out] == ["bbbb2222", "aaaa1111"]  # newest first
    assert out[0]["first_prompt"] == "compare the engines"
    assert out[1]["first_prompt"] == "wrap the fortran BATS model"
    assert all("mtime" in r for r in out)
