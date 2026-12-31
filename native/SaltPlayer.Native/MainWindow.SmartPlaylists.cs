using System.Text.Json;
using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Automation;
using Microsoft.UI.Xaml.Controls;
using Microsoft.UI.Xaml.Controls.Primitives;
using Microsoft.UI.Xaml.Input;
using Microsoft.UI.Xaml.Media;
using SaltPlayer.Native.Models;
using SaltPlayer.Native.Services;
using Windows.Foundation;

namespace SaltPlayer.Native;

public partial class MainWindow
{
    private readonly List<SmartPlaylistInfo> _smartPlaylists = new();
    private LibraryCatalog? _smartCatalog;
    private long _smartPlaylistId;
    private SmartPlaylistInfo? _menuSmartPlaylist;

    private async Task RefreshSmartPlaylistsAsync()
    {
        var response = await _api!.GetAsync<SmartPlaylistsResponse>("smart_playlists");
        _smartPlaylists.Clear();
        _smartPlaylists.AddRange(response.Items);
        SmartPlaylistNav.ItemsSource = _smartPlaylists.ToList();
    }

    private async void SmartPlaylistAdd_Click(object sender, RoutedEventArgs e)
    {
        if (!_ready) return;
        var saved = await EditSmartRuleAsync(null);
        if (saved is not null)
        {
            await RefreshSmartPlaylistsAsync();
            await ShowSmartPlaylistAsync(saved);
            ShowToast($"已创建智能歌单「{saved.Name}」");
        }
    }

    private async void SmartPlaylistNav_Click(object sender, RoutedEventArgs e)
    {
        if (!_ready || (sender as FrameworkElement)?.DataContext is not SmartPlaylistInfo playlist) return;
        try
        {
            await ShowSmartPlaylistAsync(playlist);
        }
        catch (Exception ex)
        {
            ShowToast("智能歌单加载失败：" + ex.Message);
        }
    }

    private void SmartPlaylistNav_RightTapped(object sender, RightTappedRoutedEventArgs e)
    {
        if (sender is not FrameworkElement { DataContext: SmartPlaylistInfo playlist }) return;
        e.Handled = true;
        OpenSmartPlaylistMenu(playlist, (FrameworkElement)sender,
            e.GetPosition((UIElement)sender));
    }

    private void SmartPlaylistNav_ContextRequested(object sender, ContextRequestedEventArgs e)
    {
        if (sender is not FrameworkElement { DataContext: SmartPlaylistInfo playlist }) return;
        e.Handled = true;
        OpenSmartPlaylistMenu(playlist, (FrameworkElement)sender);
    }

    private void OpenSmartPlaylistMenu(SmartPlaylistInfo playlist, FrameworkElement anchor, Point? position = null)
    {
        _menuSmartPlaylist = playlist;
        var menu = new MenuFlyout { MenuFlyoutPresenterStyle = GlassMenuPresenterStyle() };
        var edit = new MenuFlyoutItem
        {
            Text = "编辑规则…",
            Icon = new FontIcon { Glyph = "\uE70F", FontSize = 14 },
        };
        edit.Click += async (_, _) =>
        {
            var saved = await EditSmartRuleAsync(playlist);
            if (saved is null) return;
            await RefreshSmartPlaylistsAsync();
            if (_viewMode == "smart_playlist" && _smartPlaylistId == saved.Id)
                await ShowSmartPlaylistAsync(saved);
            ShowToast($"已保存「{saved.Name}」");
        };
        var delete = new MenuFlyoutItem
        {
            Text = "删除智能歌单",
            Icon = new FontIcon { Glyph = "\uE74D", FontSize = 14 },
        };
        delete.Click += async (_, _) =>
        {
            var confirm = NewDialog("删除智能歌单", "删除");
            confirm.Content = new TextBlock
            {
                Text = $"只删除规则「{playlist.Name}」，不会删除任何音乐文件。",
                TextWrapping = TextWrapping.Wrap,
            };
            if (await confirm.ShowAsync() != ContentDialogResult.Primary) return;
            await _api!.PostAsync("smart_playlists/delete", new { id = playlist.Id });
            await RefreshSmartPlaylistsAsync();
            if (_viewMode == "smart_playlist" && _smartPlaylistId == playlist.Id)
                await GoToAsync(_backTarget);
            ShowToast($"已删除「{playlist.Name}」");
        };
        menu.Items.Add(edit);
        menu.Items.Add(delete);
        if (position is { } point)
            menu.ShowAt(anchor, new FlyoutShowOptions { Position = point });
        else
            menu.ShowAt(anchor);
    }

    private async Task ShowSmartPlaylistAsync(SmartPlaylistInfo playlist)
    {
        SetViewMode("smart_playlist");
        _smartPlaylistId = playlist.Id;
        _smartCatalog ??= new LibraryCatalog(_api!, Unify);
        if (!await RefreshSmartCatalogAsync().ConfigureAwait(true)) return;
        if (_viewMode != "smart_playlist" || _smartPlaylistId != playlist.Id) return;
        _context = playlist.Name;
        _subPrefix = "智能歌单 · ";
        _backTarget = string.IsNullOrEmpty(_activeNav) ? "home" : _activeNav;
        ShowOnly(TracksView);
        ConfigureHeader(playlist.Name, "", sort: true, actions: true);
        BackButton.Visibility = Visibility.Visible;
        ShowDetailHero("智能歌单", playlist.Name,
            $"{_smartCatalog.Total:N0} 首 · {TotalDuration(_base)}", _api!.TextCover(playlist.Name, "smart"));
        RefreshTracks();
    }

    private string SmartCatalogPath(long id)
    {
        var path = $"smart_playlist/{id}?order={Uri.EscapeDataString(_sortMode)}" +
                   (_sortDesc ? "&dir=desc" : "");
        var term = SearchBox.Text.Trim();
        if (term.Length > 0) path += "&q=" + Uri.EscapeDataString(term);
        return path;
    }

    private async Task<bool> RefreshSmartCatalogAsync()
    {
        if (_smartCatalog is null || _smartPlaylistId <= 0) return false;
        try
        {
            await _smartCatalog.LoadFirstPageUrlAsync(SmartCatalogPath(_smartPlaylistId)).ConfigureAwait(true);
            if (_viewMode != "smart_playlist") return false;
            _base = _smartCatalog.Items.ToList();
            foreach (var track in _base) PrepareTrack(track);
            TrackList.ItemsSource = _smartCatalog.Items;
            ViewSub.Text = $"{_subPrefix}{_smartCatalog.Total:N0} 首";
            RefreshTracks();
            return true;
        }
        catch (Exception ex)
        {
            ShowToast("智能歌单加载失败：" + ex.Message);
            return false;
        }
    }

    private async Task<bool> LoadMoreSmartAsync()
    {
        if (_smartCatalog is null || _smartCatalog.IsLoading || string.IsNullOrEmpty(_smartCatalog.NextCursor)) return false;
        var before = _smartCatalog.Items.Count;
        try
        {
            await _smartCatalog.LoadNextPageAsync().ConfigureAwait(true);
            if (_viewMode != "smart_playlist" || _smartCatalog.Items.Count == before) return false;
            var added = _smartCatalog.Items.Skip(before).ToList();
            foreach (var track in added) PrepareTrack(track);
            _base.AddRange(added);
            RefreshTracks();
            ViewSub.Text = $"{_subPrefix}{_smartCatalog.Total:N0} 首";
            return true;
        }
        catch (Exception ex)
        {
            ShowToast("智能歌单继续加载失败：" + ex.Message);
            return false;
        }
    }

    private async Task<bool> EnsureSmartCatalogCompleteAsync()
    {
        if (_smartCatalog is null) return false;
        if (!await RefreshSmartCatalogAsync().ConfigureAwait(true)) return false;
        while (!string.IsNullOrEmpty(_smartCatalog.NextCursor))
            if (!await LoadMoreSmartAsync().ConfigureAwait(true)) return false;
        return true;
    }

    private async Task<SmartPlaylistInfo?> EditSmartRuleAsync(SmartPlaylistInfo? existing)
    {
        if (existing?.Rule is { } existingRule && !SmartRuleEditing.IsEditable(existingRule))
        {
            ShowToast("该规则包含 NOT、IN 或嵌套条件，暂不支持图形化编辑；原始规则未修改。");
            return null;
        }
        var name = new TextBox
        {
            Text = existing?.Name ?? "",
            PlaceholderText = "智能歌单名称",
        };
        AutomationProperties.SetName(name, "智能歌单名称");
        var match = new ComboBox
        {
            SelectedIndex = 0,
            MinWidth = 120,
        };
        AutomationProperties.SetName(match, "条件组合方式");
        match.Items.Add(new ComboBoxItem { Content = "全部满足" });
        match.Items.Add(new ComboBoxItem { Content = "任一满足" });
        var rows = new StackPanel { Spacing = 8 };
        var add = new Button
        {
            Content = "添加条件",
            Style = (Style)Application.Current.Resources["GhostButtonStyle"],
        };
        AutomationProperties.SetName(add, "添加智能歌单条件");
        var preview = new TextBlock
        {
            Text = "尚未预览",
            TextWrapping = TextWrapping.Wrap,
            Style = (Style)Application.Current.Resources["CaptionText"],
        };
        var previewButton = new Button
        {
            Content = "预览",
            Style = (Style)Application.Current.Resources["GhostButtonStyle"],
        };
        AutomationProperties.SetName(previewButton, "预览智能歌单结果");

        void AddRow(SmartRuleRow? row = null)
        {
            var item = row ?? new SmartRuleRow();
            AutomationProperties.SetName(item, "智能歌单条件");
            rows.Children.Add(item);
        }

        add.Click += (_, _) => AddRow();
        if (existing?.Rule is { } rule)
        {
            if (rule.ValueKind == JsonValueKind.Object)
            {
                var root = rule.Clone();
                if (root.TryGetProperty("op", out var op) && op.ValueKind == JsonValueKind.String
                    && (op.GetString() is "and" or "or"))
                {
                    match.SelectedIndex = op.GetString() == "or" ? 1 : 0;
                    if (root.TryGetProperty("rules", out var children) && children.ValueKind == JsonValueKind.Array)
                    {
                        foreach (var child in children.EnumerateArray())
                            AddRow(SmartRuleRow.FromJson(child));
                    }
                }
                else
                {
                    AddRow(SmartRuleRow.FromJson(root));
                }
            }
        }
        if (rows.Children.Count == 0) AddRow();

        JsonElement BuildRule()
        {
            var children = rows.Children.OfType<SmartRuleRow>().Select(row => row.ToJson()).ToArray();
            if (children.Length == 1) return children[0];
            return JsonSerializer.SerializeToElement(new
            {
                op = match.SelectedIndex == 1 ? "or" : "and",
                rules = children,
            });
        }

        previewButton.Click += async (_, _) =>
        {
            try
            {
                var response = await _api!.PostAsync<SmartPlaylistPreviewResponse>(
                    "smart_playlists/preview", new { rule = BuildRule() });
                if (!response.Ok)
                {
                    preview.Text = response.Error ?? "预览失败";
                    return;
                }
                var sample = response.Items.Take(5).Select(track => track.TitleText);
                preview.Text = $"匹配 {response.Total:N0} 首" +
                    (response.Items.Count > 0 ? " · " + string.Join(" / ", sample) : "");
            }
            catch (Exception ex)
            {
                preview.Text = "预览失败：" + ex.Message;
            }
        };

        var layout = new StackPanel { Spacing = 12, MinWidth = 560, MaxWidth = 720 };
        layout.Children.Add(name);
        layout.Children.Add(new TextBlock
        {
            Text = "规则实时查询曲库；保存的是条件，不是曲目副本。",
            Style = (Style)Application.Current.Resources["CaptionText"],
        });
        var matchPanel = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 10 };
        matchPanel.Children.Add(new TextBlock { Text = "条件关系", VerticalAlignment = VerticalAlignment.Center });
        matchPanel.Children.Add(match);
        layout.Children.Add(matchPanel);
        layout.Children.Add(rows);
        var actions = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 8 };
        actions.Children.Add(add);
        actions.Children.Add(previewButton);
        layout.Children.Add(actions);
        layout.Children.Add(preview);

        var dialog = NewDialog(existing is null ? "新建智能歌单" : "编辑智能歌单", "保存");
        dialog.Content = layout;
        var saveRequested = false;
        dialog.PrimaryButtonClick += (_, args) =>
        {
            if (string.IsNullOrWhiteSpace(name.Text))
            {
                args.Cancel = true;
                ShowToast("请输入智能歌单名称");
                return;
            }
            saveRequested = true;
        };
        var result = await dialog.ShowAsync();
        if (result != ContentDialogResult.Primary || !saveRequested) return null;
        try
        {
            var response = existing is null
                ? await _api!.PostAsync<SmartPlaylistsResponse>("smart_playlists",
                    new { name = name.Text.Trim(), rule = BuildRule() })
                : await _api!.PostAsync<SmartPlaylistsResponse>("smart_playlists/save",
                    new { id = existing.Id, name = name.Text.Trim(), rule = BuildRule() });
            if (!response.Ok)
            {
                ShowToast(response.Error ?? "保存失败");
                return null;
            }
            return response.Items.FirstOrDefault(item => item.Name == name.Text.Trim());
        }
        catch (Exception ex)
        {
            ShowToast("保存失败：" + ex.Message);
            return null;
        }
    }

    private sealed class SmartRuleRow : StackPanel
    {
        private readonly ComboBox _field = new() { MinWidth = 130 };
        private readonly ComboBox _op = new() { MinWidth = 120 };
        private readonly TextBox _value = new() { MinWidth = 180 };

        public SmartRuleRow()
        {
            Orientation = Orientation.Horizontal;
            Spacing = 6;
            _field.Items.Add(new ComboBoxItem { Content = "标题", Tag = "title" });
            _field.Items.Add(new ComboBoxItem { Content = "艺人", Tag = "artist" });
            _field.Items.Add(new ComboBoxItem { Content = "专辑", Tag = "album" });
            _field.Items.Add(new ComboBoxItem { Content = "专辑艺人", Tag = "album_artist" });
            _field.Items.Add(new ComboBoxItem { Content = "流派", Tag = "genre" });
            _field.Items.Add(new ComboBoxItem { Content = "年份", Tag = "year" });
            _field.Items.Add(new ComboBoxItem { Content = "时长（秒）", Tag = "duration" });
            _field.Items.Add(new ComboBoxItem { Content = "码率", Tag = "bitrate" });
            _field.Items.Add(new ComboBoxItem { Content = "采样率", Tag = "sample_rate" });
            _field.Items.Add(new ComboBoxItem { Content = "收藏", Tag = "favorite" });
            _field.SelectedIndex = 0;
            AutomationProperties.SetName(_field, "条件字段");
            AutomationProperties.SetName(_op, "条件运算符");
            AutomationProperties.SetName(_value, "条件值");
            _field.SelectionChanged += (_, _) => RebuildOperators();
            _op.SelectionChanged += OpChanged;
            RebuildOperators();
            var remove = new Button
            {
                Content = new FontIcon { Glyph = "\uE711", FontSize = 12 },
                Width = 32,
                Height = 32,
                Style = (Style)Application.Current.Resources["IconButtonStyle"],
            };
            AutomationProperties.SetName(remove, "删除条件");
            remove.Click += (_, _) => ((Panel)Parent).Children.Remove(this);
            Children.Add(_field);
            Children.Add(_op);
            Children.Add(_value);
            Children.Add(remove);
        }

        private string Field => ((ComboBoxItem)_field.SelectedItem).Tag as string ?? "title";

        private void RebuildOperators()
        {
            var selected = ((ComboBoxItem)_op.SelectedItem)?.Tag as string;
            _op.Items.Clear();
            void Add(string tag, string text) => _op.Items.Add(new ComboBoxItem { Content = text, Tag = tag });
            Add("eq", Field == "favorite" ? "是" : "等于");
            Add("neq", Field == "favorite" ? "否" : "不等于");
            if (Field is not "favorite")
            {
                if (Field is "title" or "artist" or "album" or "album_artist" or "genre")
                    Add("contains", "包含");
                else
                {
                    Add("gt", "大于");
                    Add("gte", "大于等于");
                    Add("lt", "小于");
                    Add("lte", "小于等于");
                }
                Add("is_null", "为空");
                Add("not_null", "不为空");
            }
            _op.SelectedItem = _op.Items.Cast<ComboBoxItem>().FirstOrDefault(item => item.Tag as string == selected)
                ?? _op.Items[0];
            _value.Visibility = ((ComboBoxItem)_op.SelectedItem).Tag as string is "is_null" or "not_null"
                ? Visibility.Collapsed : Visibility.Visible;
            UpdateValueVisibility();
        }

        private void OpChanged(object sender, SelectionChangedEventArgs e) => UpdateValueVisibility();

        private void UpdateValueVisibility()
        {
            var op = ((ComboBoxItem)_op.SelectedItem)?.Tag as string;
            _value.Visibility = Field == "favorite" || op is "is_null" or "not_null"
                ? Visibility.Collapsed : Visibility.Visible;
        }

        public JsonElement ToJson()
        {
            var field = Field;
            var op = ((ComboBoxItem)_op.SelectedItem).Tag as string ?? "eq";
            if (op is "is_null" or "not_null")
                return JsonSerializer.SerializeToElement(new { field, op });
            if (field == "favorite")
                return JsonSerializer.SerializeToElement(new { field, op, value = op == "eq" });
            if (field is "year" or "duration" or "bitrate" or "sample_rate")
            {
                if (!double.TryParse(_value.Text, System.Globalization.CultureInfo.InvariantCulture,
                        out var number))
                    throw new InvalidOperationException("数值条件需要有效数字");
                return JsonSerializer.SerializeToElement(new { field, op, value = number });
            }
            return JsonSerializer.SerializeToElement(new { field, op, value = _value.Text });
        }

        public static SmartRuleRow FromJson(JsonElement rule)
        {
            if (rule.ValueKind != JsonValueKind.Object || !rule.TryGetProperty("field", out var field)
                || !rule.TryGetProperty("op", out var op))
                throw new InvalidOperationException("不支持编辑这种规则结构");
            var row = new SmartRuleRow();
            var fieldName = field.GetString() ?? "title";
            row._field.SelectedItem = row._field.Items.Cast<ComboBoxItem>()
                .FirstOrDefault(item => item.Tag as string == fieldName) ?? row._field.Items[0];
            row.RebuildOperators();
            var opName = op.GetString() ?? "eq";
            row._op.SelectedItem = row._op.Items.Cast<ComboBoxItem>()
                .FirstOrDefault(item => item.Tag as string == opName) ?? row._op.Items[0];
            if (rule.TryGetProperty("value", out var value) && value.ValueKind != JsonValueKind.Null)
                row._value.Text = value.ValueKind == JsonValueKind.Number ? value.GetRawText() : value.ToString();
            row.UpdateValueVisibility();
            return row;
        }
    }
}
