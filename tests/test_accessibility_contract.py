"""Static accessibility contracts for the native shell's primary controls."""
from __future__ import annotations

import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
XAML = ROOT / "native" / "SaltPlayer.Native" / "MainWindow.xaml"
PRESENTATION = "{http://schemas.microsoft.com/winfx/2006/xaml/presentation}"
XAML_NS = "{http://schemas.microsoft.com/winfx/2006/xaml}"


class TestAccessibilityContract(unittest.TestCase):
    def test_primary_controls_have_stable_automation_names(self):
        root = ET.parse(XAML).getroot()
        controls = {node.get(XAML_NS + "Name"): node for node in root.iter()
                    if node.get(XAML_NS + "Name")}
        required = ("SearchBox", "AzToggle", "PlayAllButton", "ShuffleButton",
                    "QueueButton", "PrevButton", "PlayButton", "NextButton",
                    "LyricsButton", "SmartPlaylistAddButton")
        code = (XAML.parent / "MainWindow.xaml.cs").read_text(encoding="utf-8")
        for name in required:
            self.assertIn(name, controls)
            if name == "PlayButton":
                self.assertIn("AutomationProperties.SetName(PlayButton", code)
            else:
                self.assertTrue(controls[name].get("AutomationProperties.Name")
                                or controls[name].get(PRESENTATION + "AutomationProperties.Name"),
                                f"{name} has no automation name")

    def test_az_lazy_load_rejects_stale_requests(self):
        code = (XAML.parent / "MainWindow.xaml.cs").read_text(encoding="utf-8")
        start = code.index("private async Task<bool> LoadAzLetterAsync")
        block = code[start:start + 1800]
        self.assertIn("_azGeneration", block)
        self.assertIn("request != _azGeneration", block)
        self.assertIn("_viewMode != \"songs\"", block)
        self.assertIn("generation is null || generation != _azGeneration", code)
        self.assertIn("if (await LoadAzLetterAsync(letter)) ShowAzBubble", code)

    def test_smart_playlist_actions_are_keyboard_reachable(self):
        xaml = XAML.read_text(encoding="utf-8")
        code = (XAML.parent / "MainWindow.SmartPlaylists.cs").read_text(encoding="utf-8")
        self.assertIn("ContextRequested=\"SmartPlaylistNav_ContextRequested\"", xaml)
        self.assertIn("SmartPlaylistNav_ContextRequested", code)
        self.assertIn("OpenSmartPlaylistMenu", code)

    def test_playlist_actions_are_keyboard_reachable(self):
        xaml = XAML.read_text(encoding="utf-8")
        code = (XAML.parent / "MainWindow.xaml.cs").read_text(encoding="utf-8")
        self.assertIn("ContextRequested=\"PlaylistNav_ContextRequested\"", xaml)
        self.assertIn("PlaylistNav_ContextRequested", code)
        self.assertIn("OpenPlaylistMenu(PlaylistInfo playlist, FrameworkElement anchor, Point? position = null)", code)

    def test_custom_controls_restore_system_focus_visuals(self):
        app = (XAML.parent / "App.xaml").read_text(encoding="utf-8")
        self.assertGreaterEqual(app.count('Property="UseSystemFocusVisuals" Value="True"'), 3)


if __name__ == "__main__":
    unittest.main()
