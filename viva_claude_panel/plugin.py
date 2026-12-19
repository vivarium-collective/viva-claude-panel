"""The claude-panel plugin — wires its router, static assets, and panel into the workbench."""
from vivarium_workbench.plugins import WorkbenchPlugin

from viva_claude_panel.api import router


class ClaudePanelPlugin(WorkbenchPlugin):
    name = "claude-panel"

    def register(self, reg):
        reg.api_router(router)        # routes → /api/plugins/claude-panel/*
        reg.static_dir("static")      # assets → /plugins/claude-panel/*
        reg.ui("static/plugin.json")  # panels + assets to load (below)
        # The panel spawns a real terminal; keep these off the in-app AI agent's tool
        # surface so the sandboxed chat model can never open or drive a shell.
        reg.ai_excluded(["/sessions", "/stream", "/input", "/resize", "/kill"])
