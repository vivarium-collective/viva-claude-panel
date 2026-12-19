"""The claude-panel plugin registers its router, static dir, and UI manifest."""
from vivarium_workbench.plugins import PluginRegistry

from viva_claude_panel.plugin import ClaudePanelPlugin


def test_claude_panel_registers():
    plugin = ClaudePanelPlugin()
    assert plugin.name == "claude-panel"
    reg = PluginRegistry(plugin)
    plugin.register(reg)
    c = reg.contributions()
    assert c.routers
    assert c.static_dir and c.static_dir.is_dir()
    assert c.ui_manifest and c.ui_manifest.is_file()
