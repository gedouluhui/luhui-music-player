# 规模、音频完整性与无障碍 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 移除 5000 首限制，补齐原生音频能力，并让纯键盘、读屏、高对比和 DPI 场景可用。

**Architecture:** 后端提供稳定游标分页和服务端搜索；原生端引入轻量曲库目录与按页加载，不把全曲库常驻 UI。音频设置通过同一 manifest 下发到原生引擎。无障碍优先修复焦点、名称、键盘入口和系统主题。

**Tech Stack:** SQLite、Python、Mutagen、FFmpeg、WASAPI、C# / WinUI 3 / XAML。

**Spec:** `docs/superpowers/specs/2026-11-26-world-class-hardening-design.md`

## Global Constraints

- 分页响应保持现有字段兼容，新增 `next_cursor`。
- 单页默认 200，最大 1000；旧 `limit=5000` 请求被夹到 1000 并返回 `truncated=true`。
- 测试使用合成数据库，不访问真实曲库。
- 所有新增设置必须同时出现在 Python 默认值、C# 模型和协议 manifest。
- 无障碍改造不得移除现有鼠标交互。

---

### Task 1: 游标分页与服务端搜索

**Files:**
- Modify: `sp/api.py:868-921`
- Modify: `sp/db.py`
- Test: `tests/test_scale.py`

**Interfaces:**
- Produces: `GET /api/tracks?limit=200&cursor=<opaque>`
- Produces: response `{items, total, next_cursor, truncated}`
- Produces: `GET /api/search?q=<term>&limit=200&cursor=<opaque>`

- [ ] **Step 1: 添加失败测试**

```python
def test_tracks_cursor_walks_twenty_thousand_without_loss(tmp_path, monkeypatch):
    seed_tracks(tmp_path, 20000)
    first = api_get("/api/tracks?limit=200")
    second = api_get("/api/tracks?limit=200&cursor=" + first["next_cursor"])
    assert len(first["items"]) == len(second["items"]) == 200
    assert first["items"][-1]["id"] != second["items"][0]["id"]
    assert first["truncated"] is False
```

- [ ] **Step 2: 运行测试确认失败**

Run: `python -m unittest tests.test_scale -v`
Expected: FAIL，当前没有 cursor。

- [ ] **Step 3: 实现**

游标使用 base64 编码的排序键元组；默认排序为 `(missing, playable, artist, album, disc_no, track_no, id)`。搜索在 SQL 中对 title/artist/album/filename 做参数化 `LIKE`，返回相同分页形状。保留旧 offset 接口用于网页兼容，但产品默认使用 cursor。

- [ ] **Step 4: 运行测试确认通过**

Run: `python -m unittest tests.test_scale -v`
Expected: OK。

- [ ] **Step 5: 提交**

```bash
git add sp/api.py sp/db.py tests/test_scale.py
git commit -m "feat: add cursor pagination and server-side library search"
```

### Task 2: 原生曲库按页加载

**Files:**
- Create: `native/SaltPlayer.Native/Services/LibraryCatalog.cs`
- Modify: `native/SaltPlayer.Native/MainWindow.xaml.cs`
- Modify: `native/SaltPlayer.Native/Models/Models.cs`
- Test: `tests/native-contract/Program.cs`

**Interfaces:**
- Produces: `LibraryCatalog.LoadFirstPageAsync(string query)`
- Produces: `LibraryCatalog.LoadNextPageAsync()`
- Produces: `LibraryCatalog.SearchAsync(string query)`

- [ ] **Step 1: 添加失败测试**

```csharp
[Fact]
public async Task CatalogLoadsAllPagesWithoutKeepingFullTracks()
{
    var api = new FakeApi(total: 10000, pageSize: 200);
    var catalog = new LibraryCatalog(api);
    await catalog.LoadFirstPageAsync("");
    Assert.Equal(200, catalog.Items.Count);
    await catalog.LoadNextPageAsync();
    Assert.Equal(400, catalog.Items.Count);
    Assert.Equal(10000, catalog.Total);
}
```

- [ ] **Step 2: 运行测试确认失败**

Run: `python tests/run_native_contracts.py --output tests/out/native-contract`
Expected: FAIL，类型不存在。

- [ ] **Step 3: 实现**

`LibraryCatalog` 只保存当前页、下一页 cursor 和总数。歌曲列表滚动到底部触发 `LoadNextPageAsync`；搜索框防抖后调用 `SearchAsync`。A–Z 使用 `/api/index` 的轻量 blocks，点击字母后加载对应页。播放“全部”使用服务端队列接口或分批入队，不依赖 `_allTracks` 全量。

- [ ] **Step 4: 运行测试确认通过**

Run: `python tests/run_native_contracts.py --output tests/out/native-contract`
Expected: PASS。

- [ ] **Step 5: 提交**

```bash
git add native/SaltPlayer.Native/Services/LibraryCatalog.cs native/SaltPlayer.Native/MainWindow.xaml.cs native/SaltPlayer.Native/Models/Models.cs tests/native-contract/Program.cs
git commit -m "feat: load native library incrementally"
```

### Task 3: ReplayGain 曲轨与专辑模式

**Files:**
- Modify: `sp/metadata.py`
- Modify: `sp/db.py`
- Modify: `sp/api.py`
- Modify: `sp/audioplay.py`
- Modify: `native/SaltPlayer.Native/Models/Models.cs`
- Test: `tests/test_replaygain.py`

**Interfaces:**
- Produces: track columns `replaygain_track_gain`, `replaygain_track_peak`, `replaygain_album_gain`, `replaygain_album_peak`
- Produces: setting `replaygain_mode: off|track|album`, `replaygain_preamp: float`

- [ ] **Step 1: 添加失败测试**

```python
def test_replaygain_track_mode_applies_gain_and_prevents_clipping():
    meta = read_track_metadata(replaygain_fixture())
    assert meta["replaygain_track_gain"] == -3.0
    eng = NativeEngine()
    eng.configure(rate=44100, replaygain_db=-3.0, replaygain_preamp=0.0)
    y = eng._process_block(np.full((64, 2), 0.5, np.float32))
    assert np.max(np.abs(y)) < 0.5
```

- [ ] **Step 2: 运行测试确认失败**

Run: `python -m unittest tests.test_replaygain -v`
Expected: FAIL，字段和参数不存在。

- [ ] **Step 3: 实现**

Mutagen 读取 `TXXX`/`RVA2` ReplayGain 标签；数据库增加四列；播放前按模式计算 gain，叠加 preamp，并用峰值保护限制到安全上限。设置页增加关闭/曲轨/专辑和 preamp。

- [ ] **Step 4: 运行测试确认通过**

Run: `python -m unittest tests.test_replaygain tests.test_review_transactions -v`
Expected: OK。

- [ ] **Step 5: 提交**

```bash
git add sp/metadata.py sp/db.py sp/api.py sp/audioplay.py native/SaltPlayer.Native/Models/Models.cs tests/test_replaygain.py
git commit -m "feat: add ReplayGain track and album modes"
```

### Task 4: 原生 gapless 与 crossfade

**Files:**
- Modify: `sp/audioplay.py`
- Modify: `sp/api.py`
- Modify: `native/SaltPlayer.Native/Services/PlayerService.cs`
- Test: `tools/test_audioplay.py`

**Interfaces:**
- Produces: `NativeEngine.prepare_next(path, duration, source_facts)`
- Produces: `NativeEngine.play(..., crossfade_sec=0.0, gapless=True)`

- [ ] **Step 1: 添加失败测试**

```python
def test_crossfade_overlaps_next_track_without_clock_jump():
    eng = NativeEngine()
    eng.prepare_next(next_wav(), duration=1.0, source_rate=44100, source_bits=16, source_ch=2)
    eng.play(next_wav(), crossfade_sec=0.5, gapless=True)
    assert eng.state()["crossfade_active"] is True
    assert eng.state()["position"] >= 0.0
```

- [ ] **Step 2: 运行测试确认失败**

Run: `python tools/test_audioplay.py`
Expected: FAIL，没有 prepare_next。

- [ ] **Step 3: 实现**

在自然结束前预解码下一首头部到独立环形缓冲；切歌时按 equal-power 曲线混合旧尾与新头，时钟以新曲起点连续推进。`gapless=False` 时取消预解码；`crossfade_sec` 限制 0–20s。C# 在自动 next 前提交下一首路径与 source facts。

- [ ] **Step 4: 运行测试确认通过**

Run: `python tools/test_audioplay.py`
Expected: PASS。

- [ ] **Step 5: 提交**

```bash
git add sp/audioplay.py sp/api.py native/SaltPlayer.Native/Services/PlayerService.cs tools/test_audioplay.py
git commit -m "feat: add native gapless and crossfade"
```

### Task 5: 设备 endpoint ID 与实际输出率 EQ

**Files:**
- Modify: `sp/wasapi.py`
- Modify: `sp/api.py:1397-1426,1482-1484`
- Modify: `sp/audioplay.py`
- Test: `tests/test_audio_devices.py`

**Interfaces:**
- Produces: device dict `endpoint_id`
- Produces: setting `audio_device_id`
- Produces: EQ 在 `play()` 独占协商后按 `_rate` 重建。

- [ ] **Step 1: 添加失败测试**

```python
def test_device_setting_uses_endpoint_id_and_survives_index_change():
    devs = [{"index": 0, "endpoint_id": "usb-a", "name": "USB A"},
            {"index": 1, "endpoint_id": "builtin", "name": "Built-in"}]
    assert resolve_device(devs, "usb-a")["index"] == 0
    assert resolve_device(list(reversed(devs)), "usb-a")["index"] == 1
```

- [ ] **Step 2: 运行测试确认失败**

Run: `python -m unittest tests.test_audio_devices -v`
Expected: FAIL，没有 endpoint ID。

- [ ] **Step 3: 实现**

WASAPI 枚举时保存 endpoint ID；设置优先按 ID 解析，找不到再回退系统默认并提示。`configure()` 只保存 EQ 曲线，真正开流后按实际 `_rate` 重建 SOS。

- [ ] **Step 4: 运行测试确认通过**

Run: `python -m unittest tests.test_audio_devices -v`
Expected: OK。

- [ ] **Step 5: 提交**

```bash
git add sp/wasapi.py sp/api.py sp/audioplay.py tests/test_audio_devices.py
git commit -m "fix: persist audio endpoint IDs and rebuild EQ at output rate"
```

### Task 6: 键盘焦点、名称与上下文菜单

**Files:**
- Modify: `native/SaltPlayer.Native/App.xaml`
- Modify: `native/SaltPlayer.Native/MainWindow.xaml`
- Modify: `native/SaltPlayer.Native/MainWindow.xaml.cs`
- Test: `tests/test_theme_contrast.py`
- Test: `tests/native-contract/Program.cs`

**Interfaces:**
- Produces: 所有自定义按钮 `AutomationProperties.Name`
- Produces: `Shift+F10` 与菜单键打开当前行/歌单菜单。

- [ ] **Step 1: 添加失败测试**

```csharp
[Fact]
public void TrackRowMenuOpensFromKeyboard()
{
    var row = TrackRow(1);
    row.RaiseKeyDown(VirtualKey.Menu, shift: true);
    Assert.True(row.ContextFlyout.IsOpen);
}
```

- [ ] **Step 2: 运行测试确认失败**

Run: `python tests/run_native_contracts.py --output tests/out/native-contract`
Expected: FAIL，当前只有 RightTapped。

- [ ] **Step 3: 实现**

自定义模板增加 `Focused` 视觉状态；为图标按钮和 ToggleSwitch 补 Name/HelpText；`Root_KeyDown` 在 Shift+F10 或 Menu 键时按焦点元素打开对应 Flyout；设置页开关播报 On/Off。

- [ ] **Step 4: 运行测试确认通过**

Run: `python tests/run_native_contracts.py --output tests/out/native-contract`
Expected: PASS。

- [ ] **Step 5: 提交**

```bash
git add native/SaltPlayer.Native/App.xaml native/SaltPlayer.Native/MainWindow.xaml native/SaltPlayer.Native/MainWindow.xaml.cs tests/native-contract/Program.cs
git commit -m "a11y: add visible focus and keyboard context menus"
```

### Task 7: 高对比、DPI 与沉浸歌词

**Files:**
- Modify: `native/SaltPlayer.Native/Services/ThemePalette.cs`
- Modify: `native/SaltPlayer.Native/MainWindow.xaml.cs:330-355,475-518`
- Modify: `native/SaltPlayer.Native/MainWindow.xaml`
- Test: `tests/test_theme_contrast.py`

**Interfaces:**
- Produces: 高对比时使用系统颜色与不透明背景。
- Produces: 初始窗口尺寸受工作区约束。
- Produces: 沉浸歌词进入窗口全屏或文档明确其边界。

- [ ] **Step 1: 添加失败测试**

```python
def test_high_contrast_palette_has_no_low_contrast_glass():
    palette = ThemePalette.for_high_contrast()
    assert palette.glass_opacity == 1.0
    assert contrast(palette.text, palette.background) >= 7.0
```

- [ ] **Step 2: 运行测试确认失败**

Run: `python -m unittest tests.test_theme_contrast -v`
Expected: FAIL，没有高对比调色板。

- [ ] **Step 3: 实现**

监听 `UISettings.ColorValuesChanged` 与系统高对比设置；高对比时关闭噪点/透明玻璃，使用 `SystemControlForeground*` 资源。初始 Resize 前读取 WorkArea 并夹取宽高；窄于 960 DIP 时折叠侧栏。沉浸歌词调用 `OverlappedPresenter.EnterFullScreen()`，Esc 退出。

- [ ] **Step 4: 运行测试确认通过**

Run: `python -m unittest tests.test_theme_contrast -v`
Expected: OK。

- [ ] **Step 5: 提交**

```bash
git add native/SaltPlayer.Native/Services/ThemePalette.cs native/SaltPlayer.Native/MainWindow.xaml.cs native/SaltPlayer.Native/MainWindow.xaml tests/test_theme_contrast.py
git commit -m "a11y: support high contrast DPI and fullscreen lyrics"
```
