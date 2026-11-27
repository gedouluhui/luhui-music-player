"""Native boot must restore both regular and smart playlist rails."""
from __future__ import annotations

import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CODE = ROOT / "native" / "SaltPlayer.Native" / "MainWindow.xaml.cs"


class TestNativeBootContract(unittest.TestCase):
    def test_sort_controls_reload_smart_catalog(self):
        source = CODE.read_text(encoding="utf-8")
        self.assertGreaterEqual(source.count("_ = RefreshSmartCatalogAsync();"), 2)
        self.assertIn("_ = LoadMoreSmartAsync();", source)

    def test_boot_loads_smart_playlists_before_ready(self):
        source = CODE.read_text(encoding="utf-8")
        start = source.index("private async Task BootAsync()")
        end = source.index("private async Task AutoskipScenarioAsync", start)
        boot = source[start:end]
        self.assertIn("await RefreshSmartPlaylistsAsync()", boot)
        self.assertLess(boot.index("await RefreshSmartPlaylistsAsync()"),
                        boot.index("SetBootStatus(\"正在恢复播放队列…\")"))


if __name__ == "__main__":
    unittest.main()
