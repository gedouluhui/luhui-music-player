"""Native boot must restore both regular and smart playlist rails."""
from __future__ import annotations

import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CODE = ROOT / "native" / "SaltPlayer.Native" / "MainWindow.xaml.cs"


class TestNativeBootContract(unittest.TestCase):
    def test_smart_play_all_aborts_cleanly_on_paging_failure(self):
        main = CODE.read_text(encoding="utf-8")
        smart = (CODE.parent / "MainWindow.SmartPlaylists.cs").read_text(encoding="utf-8")
        start = smart.index("private async Task<bool> EnsureSmartCatalogCompleteAsync")
        block = smart[start:start + 700]
        self.assertIn("catch (Exception ex)", smart)
        self.assertIn("return false", block)
        self.assertIn("if (!await EnsureSmartCatalogCompleteAsync()) return;", main)

    def test_sort_controls_reload_smart_catalog(self):
        source = CODE.read_text(encoding="utf-8")
        self.assertGreaterEqual(source.count("_ = RefreshSmartCatalogAsync();"), 2)
        self.assertIn("_ = LoadMoreSmartAsync();", source)

    def test_initialization_suppresses_settings_callbacks(self):
        source = CODE.read_text(encoding="utf-8")
        start = source.index("public MainWindow()")
        end = source.index("private void HeroCard_SizeChanged", start)
        constructor = source[start:end]
        self.assertIn("_settingsPopulating = true;", constructor)
        self.assertIn("_settingsPopulating = false;", constructor)
        self.assertLess(constructor.index("_settingsPopulating = true;"),
                        constructor.index("InitializeComponent();"))
        self.assertLess(constructor.index("InitializeComponent();"),
                        constructor.index("_settingsPopulating = false;"))

    def test_pre_api_settings_changes_are_not_queued(self):
        source = CODE.read_text(encoding="utf-8")
        start = source.index("private void QueueSave(")
        end = source.index("private bool? _settingsWide", start)
        queue_save = source[start:end]
        self.assertIn("if (_api is null) return;", queue_save)
        self.assertLess(queue_save.index("if (_api is null) return;"),
                        queue_save.index("_pendingPatch[key] = value!;"))

    def test_song_track_click_builds_complete_queue(self):
        source = CODE.read_text(encoding="utf-8")
        start = source.index("private async void TrackList_ItemClick")
        end = source.index("private async void QueueList_ItemClick", start)
        handler = source[start:end]
        self.assertIn("if (_viewMode == \"songs\" && !_azMode && !await EnsureSongCatalogCompleteAsync()) return;",
                      handler)
        self.assertLess(handler.index("EnsureSongCatalogCompleteAsync"),
                        handler.index("PlayFromAsync(_view"))

    def test_complete_song_catalog_reports_paging_failure(self):
        source = CODE.read_text(encoding="utf-8")
        start = source.index("private async Task<bool> EnsureSongCatalogCompleteAsync")
        end = source.index("private void TrackScroll_ViewChanged", start)
        method = source[start:end]
        self.assertIn("private async Task<bool> EnsureSongCatalogCompleteAsync", method)
        self.assertIn("if (!await LoadMoreSongsAsync()) return false;", method)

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
