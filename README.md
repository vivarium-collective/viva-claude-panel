# viva-claude-panel

An optional [vivarium-workbench](https://github.com/vivarium-collective/vivarium-workbench)
plugin that docks a **real Claude Code terminal** as a side panel — the actual
`claude` CLI (all tools, slash commands, its own permission prompts), running in
your workspace, one click away inside the dashboard.

Unlike the workbench's built-in **Chat** (a deliberately sandboxed, API-only,
ephemeral assistant), this is Claude Code itself: start a new session, continue the
latest one in this workspace, or resume a specific past session.

## Why

The built-in Chat can only call the workbench's own HTTP API, never touch files or
git, and keeps no persistent transcript. When you want to *read and continue real
agent work* without leaving the dashboard, this panel runs the genuine CLI.

## Install & enable

```bash
# into the venv that runs your workbench
pip install git+https://github.com/vivarium-collective/viva-claude-panel
```

Then enable it for a workspace by adding it to that workspace's `workspace.yaml`:

```yaml
plugins: [claude-panel]
```

(or set `VIVARIUM_WORKBENCH_PLUGINS=claude-panel`), and restart the workbench. A
**Claude Code** panel appears in the left rail.

Requirements: the `claude` CLI must be on `PATH` and signed in (`claude auth
login`). The panel is **local-only** — its endpoints refuse any non-loopback
request, because it runs the real agent with your tools.

## How it works

- Backend spawns `claude` under a **PTY** in the tab's workspace directory
  (`pty_session.py`), streams its output to the browser as base64 **SSE** frames
  (`GET /stream`), and takes keystrokes/resize back as **POST**s — the plugin loader
  only accepts HTTP routes, so SSE+POST stands in for a websocket.
- Frontend renders a vendored **xterm.js** terminal with a small toolbar
  (New / Continue / Resume ▸ / Stop). The fit addon + a `ResizeObserver` keep the
  PTY window size in step.
- The action routes are hidden from the workbench's in-app AI agent
  (`ai_excluded`), so the sandboxed chat model can never open or drive a shell.

## Security

- **Loopback only.** Every route is gated by `require_local`; off-box requests get
  403. Do not expose a workbench running this plugin on a public interface.
- It runs `claude` as *you*, with your credentials and full tools — exactly as if
  you ran it in a terminal. That is the point; treat it accordingly.
- Opt-in: it does nothing until both installed **and** listed in a workspace.

## Develop

```bash
pip install -e ".[dev]" --no-deps    # if the workbench is already in the venv
pytest
```

`xterm.js` (5.5.0) and `@xterm/addon-fit` (0.10.0) are vendored under
`viva_claude_panel/static/vendor/` so the panel works offline.
