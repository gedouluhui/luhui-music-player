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

    def test_az_letter_jump_updates_visible_catalog(self):
        source = CODE.read_text(encoding="utf-8")
        start = source.index("private async Task<bool> LoadAzLetterAsync")
        end = source.index("private async void AzLetter_Click", start)
        block = source[start:end]
        # 旧实现只换 _azTracks 不换 _base：标题和气泡变了，RefreshTracks 仍画旧字母块。
        self.assertIn("_base = _azTracks;", block)
        self.assertIn("RefreshTracks();", block)
        refresh = source[source.index("private void RefreshTracks()"):]
        refresh = refresh[:refresh.index("private async Task<bool> RefreshSongCatalogAsync")]
        self.assertIn("_viewMode == \"songs\" && _azMode ? _azTracks : _base", refresh)

    def test_az_same_letter_click_scrolls_back_to_top(self):
        source = CODE.read_text(encoding="utf-8")
        start = source.index("private async void AzLetter_Click")
        end = source.index("private void SetAzActive", start)
        handler = source[start:end]
        self.assertIn("ReferenceEquals(_azActive, letter)", handler)
        self.assertIn("ScrollAzTracksToTop();", handler)

    def test_leaving_songs_resets_az_state_for_every_entry_path(self):
        source = CODE.read_text(encoding="utf-8")
        smart = (CODE.parent / "MainWindow.SmartPlaylists.cs").read_text(encoding="utf-8")
        self.assertIn("if (_viewMode == \"songs\" && mode != \"songs\") ResetAzState();", source)
        self.assertIn("SetViewMode(\"playlist\");", source)
        self.assertIn("SetViewMode(\"album\");", source)
        self.assertIn("SetViewMode(\"smart_playlist\");", smart)
        self.assertNotIn("_viewMode = \"playlist\";", source)
        self.assertNotIn("_viewMode = \"smart_playlist\";", smart)

    def test_search_in_az_mode_returns_to_full_library(self):
        source = CODE.read_text(encoding="utf-8")
        start = source.index("private void SearchBox_TextChanged")
        end = source.index("private void ExitAzForSearch", start)
        handler = source[start:end]
        self.assertIn("_azMode && SearchBox.Text.Trim().Length > 0", handler)
        self.assertIn("ExitAzForSearch();", handler)
        self.assertIn("_base = _catalog?.Items.ToList() ?? _allTracks;", source)

    def test_ui_audit_asserts_az_jump_visible_rows(self):
        source = CODE.read_text(encoding="utf-8")
        start = source.index("private async Task AuditScenarioAsync")
        block = source[start:start + 5000]
        self.assertIn("A-Z jump mismatch", block)
        self.assertIn("_view.Any(t => !_azTracks.Contains(t))", block)

    def test_song_catalog_assigns_visible_row_numbers_and_clear_search_subtitle(self):
        source = CODE.read_text(encoding="utf-8")
        start = source.index("private async Task<bool> RefreshSongCatalogAsync")
        end = source.index("private async Task<bool> EnsureSongCatalogCompleteAsync", start)
        block = source[start:end]
        self.assertIn("track.RowNumber = ++number;", block)
        self.assertIn("added[i].RowNumber = before + i + 1;", block)
        self.assertIn("SearchSubtitle(_view.Count, _catalog.Total)", block)
        self.assertIn("0 / 0 首", source)  # comment documents the old bug, not emitted text
        self.assertIn('$"{_subPrefix}{total:N0} 首 · 搜索“{term}”"', source)

    def test_sidebar_selection_follows_detail_views(self):
        source = CODE.read_text(encoding="utf-8")
        start = source.index("private void SetViewMode(string mode)")
        end = source.index("private void ResetAzState", start)
        block = source[start:end]
        for pair in ('case "album": SetNavChecked("albums")',
                     'case "artist": SetNavChecked("artists")',
                     'case "folder": SetNavChecked("folders")',
                     'case "genre": SetNavChecked("genres")'):
            self.assertIn(pair, block)
        self.assertIn("ClearNavChecks();", block)
        self.assertIn("private void ClearNavChecks()", source)

    def test_back_targets_return_to_origin_view(self):
        source = CODE.read_text(encoding="utf-8")
        self.assertIn('_backTarget = _activeNav is "home" or "albums" ? _activeNav : "albums";', source)
        self.assertIn('_backTarget = _activeNav is "home" or "artists" ? _activeNav : "artists";', source)

    def test_smart_playlist_search_uses_server_results_without_double_count(self):
        source = CODE.read_text(encoding="utf-8")
        start = source.index("if (_viewMode == \"smart_playlist\")")
        end = source.index("if (_viewMode == \"songs\" && !_azMode && _catalog is not null)", start)
        block = source[start:end]
        self.assertNotIn("_base.Where", block)
        self.assertIn("TrackList.ItemsSource = _smartCatalog.Items;", block)
        self.assertIn('$"{_subPrefix}{smartTotal:N0} 首 · 搜索“{smartTerm}”"', block)
        self.assertNotIn('filtered.Count:N0} / {_smartCatalog?.Total:N0} 首', block)

    def test_replaygain_changes_apply_while_playing(self):
        source = CODE.read_text(encoding="utf-8")
        self.assertIn('QueueSave("replaygain_mode", mode, configure: true);', source)
        self.assertIn('QueueSave("replaygain_preamp", e.NewValue, configure: true);', source)
        xaml = (CODE.parent / "MainWindow.xaml").read_text(encoding="utf-8")
        self.assertIn("按曲轨或专辑标签统一响度 · 即时生效", xaml)


if __name__ == "__main__":
    unittest.main()
