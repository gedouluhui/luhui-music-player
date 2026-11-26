# 可靠性与音频数据 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 消除数据丢失、播放状态竞态、错误 bit-perfect 声明和原生队列/离线状态缺陷。

**Architecture:** 保留 WinUI 3 + Python 回环服务。扫描与清理串行，音频生命周期统一串行，`state()` 变为只读视图，严格逐位模式关闭内部淡入。原生壳通过现有 API 契约修复状态持久化。

**Tech Stack:** Python 3.12+、SQLite、NumPy/SciPy、FFmpeg、WASAPI、C# / WinUI 3 / .NET 10 LTS。

**Spec:** `docs/superpowers/specs/2026-11-26-world-class-hardening-design.md`

## Global Constraints

- 不访问真实用户曲库；测试使用 `SALTPLAYER_DATA` 临时目录。
- 不在本机打开真实声音设备；音频测试使用 fake stream 和离线 PCM。
- 所有生产变更必须有失败测试、实现、通过测试三步骤。
- 不删除历史文档；新增当前状态与迁移说明。
- Python 最低 3.12；原生目标 .NET 10 LTS。

---

### Task 1: 扫描与失效清理串行化

**Files:**
- Modify: `sp/scanner.py`
- Modify: `sp/db.py:449-474`
- Modify: `sp/api.py:743-744`
- Test: `tests/test_review_transactions.py`

**Interfaces:**
- Produces: `scanner.purge_missing_safe() -> int`
- Produces: `db.purge_missing() -> int` 继续保留，但只删除扫描锁外仍不存在的路径。

- [ ] **Step 1: 添加失败测试**

```python
def test_purge_waits_for_scan_and_preserves_restored_track(self):
    self.seed(1)
    known = scanner._known_index()
    self.assertEqual(db.purge_missing(), 1)
    path = Path(self.paths[0])
    path.write_bytes(b"fake")
    os.utime(path, (known[str(path).lower()][0],) * 2)
    scanner._ingest(self.lib, [str(path)], known, False, grand, False)
    scanner._reconcile(self.lib, [str(path)], grand)
    self.assertIsNotNone(db.query_one("SELECT id FROM tracks WHERE path = ?", (str(path),)))
```

- [ ] **Step 2: 运行测试确认失败**

Run: `python -m unittest tests.test_review_transactions.TestPurgeTransactions.test_purge_waits_for_scan_and_preserves_restored_track -v`
Expected: FAIL，复现行被清理后无法复活。

- [ ] **Step 3: 实现扫描锁与安全清理**

```python
# sp/scanner.py
_SCAN_LOCK = threading.RLock()

def _scan_locked(fn):
    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        with _SCAN_LOCK:
            return fn(*args, **kwargs)
    return wrapper

@_scan_locked
def scan_library(...):
    ...

def purge_missing_safe() -> int:
    with _SCAN_LOCK:
        return db.purge_missing()
```

`db.purge_missing()` 选择 `id,path`，删除前再次执行 `os.path.isfile(path)`；存在的路径保留。`/api/purge` 改调 `scanner.purge_missing_safe()`。

- [ ] **Step 4: 运行测试确认通过**

Run: `python -m unittest tests.test_review_transactions -v`
Expected: OK。

- [ ] **Step 5: 提交**

```bash
git add sp/scanner.py sp/db.py sp/api.py tests/test_review_transactions.py
git commit -m "fix: serialize library scans with missing-track purge"
```

### Task 2: 音频生命周期串行化与 EOF 只读状态

**Files:**
- Modify: `sp/audioplay.py:372-386,1441-1443,2167-2243,2368-2384`
- Test: `tools/test_audioplay.py`

**Interfaces:**
- Produces: `NativeEngine.stop()` 与 `play/seek` 共用 `_ctl`。
- Produces: `NativeEngine.state()` 不修改 `_ended`。

- [ ] **Step 1: 添加失败测试**

```python
def test_state_does_not_preempt_exclusive_eof_pump():
    eng = NativeEngine()
    eng._paused = False
    eng._ended = False
    eng._eof = True
    eng._frames_avail = 0
    st = eng.state()
    assert st["ended"] is True
    assert eng._ended is False
    _, filled, kind = eng._pull_locked(10)
    assert kind == "eof" and filled == 0
    assert eng._ended is True
```

- [ ] **Step 2: 运行测试确认失败**

Run: `python tools/test_audioplay.py`
Expected: FAIL，`state()` 已把 `_ended` 写成 True，下一拍只能 idle。

- [ ] **Step 3: 实现**

```python
@_serialized_control
def stop(self) -> None:
    ...

# state(): 只计算展示值，不写生命周期
ended = self._ended or (self._eof and self._frames_avail == 0)
playing = (not self._paused) and (not ended)
```

- [ ] **Step 4: 运行测试确认通过**

Run: `python tools/test_audioplay.py`
Expected: PASS。

- [ ] **Step 5: 提交**

```bash
git add sp/audioplay.py tools/test_audioplay.py
git commit -m "fix: serialize audio lifecycle and keep state read-only"
```

### Task 3: 严格 bit-perfect 与内部淡入判定

**Files:**
- Modify: `sp/audioplay.py:1827-1930,2267-2324`
- Modify: `sp/api.py:44-80,1475-1506`
- Modify: `native/SaltPlayer.Native/Models/Models.cs`
- Test: `tools/test_audioplay.py`

**Interfaces:**
- Produces: setting `audio_strict_bit_perfect: bool = true`
- Produces: `NativeEngine.play(..., strict_bit_perfect: bool = False)`
- Produces: `_bit_perfect_locked()` 将内部淡入历史纳入判断。

- [ ] **Step 1: 添加失败测试**

```python
def test_strict_bit_perfect_disables_internal_fade_and_reports_true():
    eng = NativeEngine()
    eng.configure(rate=44100, volume=1.0, gains_db=[0.0] * 10)
    eng._mode = "exclusive"
    eng._source_bits, eng._source_rate, eng._source_ch = 16, 44100, 2
    eng._fade_in_sec = 0.0
    eng._fade_in_frames = 0
    x = np.full((64, 2), 0.5, np.float32)
    y = eng._process_block(x)
    assert np.array_equal(x, y)
    assert eng._bit_perfect_locked({"device_bit_perfect": True, "rate": 44100, "ch": 2})[0]
```

- [ ] **Step 2: 运行测试确认失败**

Run: `python tools/test_audioplay.py`
Expected: FAIL，当前内部淡入会改样本且判据仍为 True。

- [ ] **Step 3: 实现**

- 在 `play()` 初始化 `_internal_fade_used = False`。
- 仅当 `not strict_bit_perfect` 时叠加 `_ANTI_CLICK_S` 淡入。
- `_process_block()` 执行内部淡入时设置 `_internal_fade_used = True`。
- `_bit_perfect_locked()` 增加 `if self._internal_fade_used: reasons.append("内部防爆音淡入已处理样本")`。
- API 从设置读取 `audio_strict_bit_perfect` 并传给 `play()`。

- [ ] **Step 4: 运行测试确认通过**

Run: `python tools/test_audioplay.py`
Expected: PASS。

- [ ] **Step 5: 提交**

```bash
git add sp/audioplay.py sp/api.py native/SaltPlayer.Native/Models/Models.cs tools/test_audioplay.py
git commit -m "fix: make strict bit-perfect byte-transparent"
```

### Task 4: 原生队列与离线状态修复

**Files:**
- Modify: `native/SaltPlayer.Native/Services/PlayerService.cs:425-435,568-577,599-611`
- Modify: `native/SaltPlayer.Native/MainWindow.xaml.cs:4136-4175`
- Test: `tests/native-contract/Program.cs`

**Interfaces:**
- Produces: 空队列 `POST /api/queue` 正常执行。
- Produces: 离线后 `IsPlaying=false`、`_poll.Stop()`、`_saveTick.Stop()`。

- [ ] **Step 1: 添加失败测试**

```csharp
[Fact]
public void EmptyQueueIsStillPersisted()
{
    var api = new FakeApi();
    var player = new PlayerService(api);
    player.Queue.Add(Track(1));
    player.SaveForTest();
    player.Queue.Clear();
    player.SaveForTest();
    Assert.Contains(api.Calls, c => c.Path == "queue" && c.Items.Length == 0);
}
```

- [ ] **Step 2: 运行测试确认失败**

Run: `python tests/run_native_contracts.py --output tests/out/native-contract`
Expected: FAIL，当前 `SaveQueueAsync()` 在空队列直接返回。

- [ ] **Step 3: 实现**

```csharp
private async Task SaveQueueAsync()
{
    try
    {
        await _api.PostAsync("queue", new
        {
            items = Queue.Select(t => t.Id).ToArray(),
            index = Index,
            context = Context,
            track_id = Current?.Id,
            position = Position,
        }).ConfigureAwait(true);
    }
    catch { }
}
```

轮询连续失败达到阈值后设置 `IsPlaying=false`、`Position` 不再外推、停止 `_poll` 与 `_saveTick`，保留错误与重连入口。`StartScanPoll()` 入口设置 `_scanBusy=true`。

- [ ] **Step 4: 运行测试确认通过**

Run: `python tests/run_native_contracts.py --output tests/out/native-contract`
Expected: PASS。

- [ ] **Step 5: 提交**

```bash
git add native/SaltPlayer.Native/Services/PlayerService.cs native/SaltPlayer.Native/MainWindow.xaml.cs tests/native-contract/Program.cs
git commit -m "fix: persist empty queues and stop stale playback state"
```

### Task 5: 统一 API token 与单实例锁

**Files:**
- Modify: `sp/api.py:450-490,495-559`
- Modify: `sp/app.py:24-47,1058-1082`
- Modify: `native/SaltPlayer.Native/App.xaml.cs:13-82`
- Test: `tests/test_protocol_contract.py`

**Interfaces:**
- Produces: `Global\LuHuiMusic.SingleInstance.<sha256-prefix>`
- Produces: 同源页面通过 HttpOnly cookie 携带 token；原生/CLI 使用 `X-Salt-Token`。

- [ ] **Step 1: 添加失败测试**

```python
def test_guard_rejects_missing_token_in_standalone_mode(monkeypatch):
    monkeypatch.setenv("SALTPLAYER_API_TOKEN", "secret")
    handler = make_handler("/api/tracks", headers={"Host": "127.0.0.1:1234"})
    assert handler._guard() is False
```

- [ ] **Step 2: 运行测试确认失败**

Run: `python -m unittest tests.test_protocol_contract -v`
Expected: FAIL 或现有测试未覆盖独立模式。

- [ ] **Step 3: 实现**

- `run_server_only()` 在没有 token 时生成随机 token，并写 `SALTPLAYER_TOKEN` 到启动输出。
- 服务首页设置 `Salt-Token=<token>; HttpOnly; SameSite=Strict`。
- `_guard()` 接受 `X-Salt-Token` 或同名 cookie；独立模式同样强制。
- C# 与 Python 使用同一数据根规范化、SHA256 前缀和 mutex 名称；headless 启动也获取同一锁。

- [ ] **Step 4: 运行测试确认通过**

Run: `python -m unittest tests.test_protocol_contract tests.test_review_fixes -v`
Expected: OK。

- [ ] **Step 5: 提交**

```bash
git add sp/api.py sp/app.py native/SaltPlayer.Native/App.xaml.cs tests/test_protocol_contract.py
git commit -m "security: require API tokens and unify single-instance lock"
```

### Task 6: SQLite 备份、完整性检查与恢复接口

**Files:**
- Create: `sp/backup.py`
- Modify: `sp/api.py`
- Modify: `native/SaltPlayer.Native/MainWindow.xaml.cs`
- Test: `tests/test_backup.py`

**Interfaces:**
- Produces: `backup.create_backup() -> Path`
- Produces: `backup.integrity_check() -> dict`
- Produces: `POST /api/backup/create`、`GET /api/backup/status`、`POST /api/backup/restore`

- [ ] **Step 1: 添加失败测试**

```python
def test_backup_contains_tracks_and_passes_integrity_check(tmp_path, monkeypatch):
    monkeypatch.setenv("SALTPLAYER_DATA", str(tmp_path))
    db.conn()
    db.write("INSERT INTO playlists(name, created_at, updated_at) VALUES('p',1,1)")
    out = backup.create_backup()
    assert out.exists()
    assert backup.integrity_check(out)["ok"] is True
```

- [ ] **Step 2: 运行测试确认失败**

Run: `python -m unittest tests.test_backup -v`
Expected: FAIL，模块不存在。

- [ ] **Step 3: 实现**

使用 `sqlite3.Connection.backup()` 创建时间戳备份；恢复前对候选文件执行 `PRAGMA integrity_check`，关闭当前连接，替换数据库后重新打开并保留原坏库为 `.corrupt-<timestamp>`。设置页增加“备份曲库”“检查完整性”“恢复备份”入口。

- [ ] **Step 4: 运行测试确认通过**

Run: `python -m unittest tests.test_backup tests.test_review_transactions -v`
Expected: OK。

- [ ] **Step 5: 提交**

```bash
git add sp/backup.py sp/api.py native/SaltPlayer.Native/MainWindow.xaml.cs tests/test_backup.py
git commit -m "feat: add library backup integrity and recovery"
```

### Task 7: Runtime 支持线升级

**Files:**
- Modify: `native/SaltPlayer.Native/SaltPlayer.Native.csproj`
- Modify: `requirements.txt`
- Modify: `README.md`
- Modify: `README.en.md`
- Modify: `.github/workflows/ci.yml`

**Interfaces:**
- Produces: `net10.0-windows10.0.19041.0`
- Produces: Python `>=3.12` 支持说明与 3.12/3.13/3.14 CI 矩阵。

- [ ] **Step 1: 添加失败检查**

Run: `dotnet --version`
Expected: 当前无 SDK 或版本低于 10；记录为环境缺口。

- [ ] **Step 2: 安装用户级 .NET 10 SDK 并升级项目**

使用官方 `dotnet-install` 安装到用户目录，不修改系统 PATH；构建时显式传入 SDK 路径。csproj 目标改为 `net10.0-windows10.0.19041.0`，保留 WinUI 与 Windows App SDK 包。

- [ ] **Step 3: 更新 Python 与文档**

`requirements.txt` 注释改为 Python 3.12+；README 删除 3.10 支持承诺；CI 增加 3.12/3.13/3.14。

- [ ] **Step 4: 构建与测试**

Run: `dotnet build native/SaltPlayer.Native/SaltPlayer.Native.csproj -c Release -p:Platform=x64`
Run: `python -m unittest discover -s tests -p "test_*.py"`
Expected: 构建成功，测试 OK。

- [ ] **Step 5: 提交**

```bash
git add native/SaltPlayer.Native/SaltPlayer.Native.csproj requirements.txt README.md README.en.md .github/workflows/ci.yml
git commit -m "build: move to supported .NET and Python runtimes"
```
