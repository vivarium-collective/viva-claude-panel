"""The UI manifest and plugin registration are internally consistent."""
from __future__ import annotations

import json
from pathlib import Path

from vivarium_workbench.plugins import PluginRegistry

from viva_claude_panel.plugin import ClaudePanelPlugin

STATIC = Path(__file__).resolve().parent.parent / "viva_claude_panel" / "static"


def test_manifest_assets_exist():
    man = json.loads((STATIC / "plugin.json").read_text())
    for rel in man["css"] + man["js"]:
        assert (STATIC / rel).is_file(), f"manifest references missing asset {rel}"


def test_panel_entry_is_defined_in_js():
    man = json.loads((STATIC / "plugin.json").read_text())
    entry = man["panels"][0]["entry"]
    panel_js = (STATIC / "panel.js").read_text()
    assert f"window.{entry} =" in panel_js


def test_vendored_xterm_present():
    assert (STATIC / "vendor" / "xterm.js").stat().st_size > 50_000
    assert (STATIC / "vendor" / "addon-fit.js").is_file()
    assert (STATIC / "vendor" / "xterm.css").is_file()


def test_action_routes_are_ai_excluded():
    reg = PluginRegistry(ClaudePanelPlugin())
    ClaudePanelPlugin().register(reg)
    excluded = set(reg.contributions().ai_excluded)
    for p in ("/sessions", "/stream", "/input", "/resize", "/kill"):
        assert p in excluded, f"{p} should be hidden from the in-app AI agent"
