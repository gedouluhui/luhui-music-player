# World-Class Depth Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build the first measurable world-class slice: a 100,000-track performance baseline plus a safe rule engine and native smart-playlist workflow.

**Architecture:** A pure Python rule module validates a bounded JSON AST and compiles it to parameterized SQLite predicates. SQLite stores smart-playlist rules, not materialized results; the existing cursor API pages live query results. WinUI gets a small rule-builder dialog and a separate smart-playlist rail without changing the audio engine.

**Tech Stack:** Python 3.12+, SQLite WAL, existing HTTP API, WinUI 3/.NET 10, xUnit-free `unittest`, Node.js only for existing web contracts.

**Spec:** `docs/superpowers/specs/2026-11-27-world-class-depth-design.md`

## Global Constraints

- Windows 10/11 x64; .NET 10 LTS; Python 3.12+.
- All tests use temporary `SALTPLAYER_DATA`; never read or write the user's real library.
- Rules are a bounded JSON AST; never accept SQL, Python, JavaScript, file paths, network operations or arbitrary column names.
- Every new behavior starts with a failing test and a verified RED run.
- Query values are always SQLite parameters; identifiers come only from the fixed field allowlist.
- Smart playlists store rules and query live data; no background materialization in the first slice.
- 100,000-track query p95 must be below 500 ms on the reference machine; benchmark output records environment fingerprints.
- Existing audio, update, security, backup and cursor invariants must remain green.
- Documentation and version anchors are updated in the same task as the behavior they describe.
- Delivery is an unpacked desktop player folder; ZIP creation is optional and off by default for this rollout.

---

### Task 1: 100,000-track benchmark harness

**Files:**
- Create: `tools/benchmark_scale.py`
- Create: `tests/test_benchmark_scale.py`
- Modify: `tools/run_ci.py:90-92`

**Interfaces:**
- Produces: `percentile(values, q) -> float`, `build_fixture(root, count) -> dict`, `run_benchmark(count, repetitions) -> dict`.
- Benchmark JSON keys: `tracks`, `build_seconds`, `query_ms`, `query_p50_ms`, `query_p95_ms`, `environment`.

- [ ] **Step 1: Write failing tests**

```python
# tests/test_benchmark_scale.py
import importlib.util
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("benchmark_scale", ROOT / "tools" / "benchmark_scale.py")
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)

class TestBenchmarkScale(unittest.TestCase):
    def test_percentile_uses_linear_interpolation(self):
        self.assertAlmostEqual(MODULE.percentile([1, 2, 3, 4], 0.5), 2.5)
        self.assertAlmostEqual(MODULE.percentile([1, 2, 3, 4], 0.95), 3.85)

    def test_fixture_is_deterministic_and_isolated(self):
        with tempfile.TemporaryDirectory() as folder:
            result = MODULE.build_fixture(Path(folder), 1000)
            self.assertEqual(result["tracks"], 1000)
            self.assertTrue(result["db_path"].endswith("library.sqlite3"))
```

- [ ] **Step 2: Run RED**

```bash
python -m unittest tests.test_benchmark_scale -v
```

Expected: import fails because `tools/benchmark_scale.py` does not exist.

- [ ] **Step 3: Implement the harness**

Create `tools/benchmark_scale.py` with:

```python
def percentile(values, q):
    values = sorted(float(v) for v in values)
    if not values:
        return 0.0
    pos = (len(values) - 1) * max(0.0, min(1.0, float(q)))
    lo = int(pos)
    hi = min(lo + 1, len(values) - 1)
    return values[lo] + (values[hi] - values[lo]) * (pos - lo)
```

`build_fixture(root, count)` sets `SALTPLAYER_DATA` before importing `sp.db`, resets `_CONN`, `_LOCK`, `_COUNT_CACHE`, `_WRITE_GEN` and `_CATALOG_GEN`, creates one library, and inserts rows in 2,000-track batches using `db.upsert_statements`. Fields are deterministic: `Song %06d`, `Artist %03d`, `Album %04d`, year 1980–2025, duration 30–420 seconds, bitrate 320/1411/2200, sample rate 44100/48000/96000, `missing=0`, `playable=1`.

`run_benchmark(count, repetitions)` times 30 default pages and 30 filtered pages with `db.filter_tracks`, then writes the JSON result. The CLI accepts `--tracks`, `--repetitions`, `--json`, and `--max-p95-ms`; it exits nonzero when p95 exceeds the threshold.

- [ ] **Step 4: Run GREEN and a real 100k measurement**

```bash
python -m unittest tests.test_benchmark_scale -v
python tools/benchmark_scale.py --tracks 100000 --repetitions 30 --json benchmark-100k.json --max-p95-ms 500
```

Expected: tests pass and the real report contains `query_p95_ms < 500`.

- [ ] **Step 5: Add the CI gate**

In `tools/run_ci.py`, replace the `performance` branch with:

```python
elif kind == "performance":
    report = Path(folder) / "benchmark.json"
    ok = run(kind, [sys.executable, "tools/benchmark_scale.py", "--tracks", "100000",
                    "--repetitions", "10", "--json", str(report),
                    "--max-p95-ms", "500"], env)
```

Keep `tests.test_scale` in the normal unit suite.

- [ ] **Step 6: Commit**

```bash
git add tools/benchmark_scale.py tests/test_benchmark_scale.py tools/run_ci.py benchmark-100k.json
git commit -m "perf: add 100k-track query baseline"
```

Do not commit `benchmark-100k.json` if it contains machine-specific absolute paths; store the clean report under `docs/performance/` after redacting paths.

---

### Task 2: Bounded smart-rule AST and SQL compiler

**Files:**
- Create: `sp/rules.py`
- Create: `tests/test_rules.py`

**Interfaces:**
- Produces: `RuleError`, `FIELD_SPECS`, `validate_rule(rule) -> dict`, `compile_rule(rule, alias="t") -> tuple[str, list]`.
- Consumed by Task 3 database queries and Task 4 native preview.

- [ ] **Step 1: Write failing tests**

```python
# tests/test_rules.py
import unittest
from sp.rules import RuleError, compile_rule, validate_rule

class TestRules(unittest.TestCase):
    def test_nested_boolean_rule_compiles_to_parameters(self):
        rule = {"op": "and", "rules": [
            {"field": "artist", "op": "contains", "value": "周"},
            {"field": "year", "op": "gte", "value": 2000},
        ]}
        normalized = validate_rule(rule)
        sql, args = compile_rule(normalized)
        self.assertIn("AND", sql)
        self.assertEqual(args, ["%周%", 2000])

    def test_unknown_field_and_sql_fragment_are_rejected(self):
        with self.assertRaises(RuleError):
            validate_rule({"field": "title; DROP TABLE tracks", "op": "eq", "value": "x"})
        with self.assertRaises(RuleError):
            validate_rule({"field": "title", "op": "eq", "value": "x", "sql": "OR 1=1"})

    def test_depth_and_node_count_are_bounded(self):
        deep = {"field": "title", "op": "eq", "value": "x"}
        for _ in range(10):
            deep = {"op": "not", "rule": deep}
        with self.assertRaises(RuleError):
            validate_rule(deep)
```

- [ ] **Step 2: Run RED**

```bash
python -m unittest tests.test_rules -v
```

Expected: `sp.rules` does not exist.

- [ ] **Step 3: Implement validation and compilation**

`FIELD_SPECS` is a fixed dictionary:

```python
FIELD_SPECS = {
    "title": ("t.title", "text"),
    "artist": ("t.artist", "text"),
    "album": ("t.album", "text"),
    "album_artist": ("t.album_artist", "text"),
    "genre": ("t.genre", "text"),
    "year": ("t.year", "number"),
    "duration": ("t.duration", "number"),
    "bitrate": ("t.bitrate", "number"),
    "sample_rate": ("t.sample_rate", "number"),
    "added_at": ("t.added_at", "number"),
    "favorite": (None, "bool"),
    "play_count": (None, "number"),
}
```

Allowed operators: `eq`, `neq`, `contains`, `gt`, `gte`, `lt`, `lte`, `in`, `is_null`, `not_null`. Boolean nodes: `and`, `or` with 1–8 children, and `not` with one child. Maximum depth 8 and maximum 64 total nodes.

`validate_rule` returns a deep-copied normalized dict and raises `RuleError` with a stable Chinese message. Text `contains` uses escaped `LIKE` with `ESCAPE '\'`; `in` requires 1–64 scalar values. Numeric values must be finite. `favorite` compiles to `EXISTS (SELECT 1 FROM favorites f WHERE f.track_id=t.id)`; `play_count` compiles to `(SELECT COUNT(*) FROM plays p WHERE p.track_id=t.id)`.

- [ ] **Step 4: Add injection and mutation controls**

```python
def test_like_wildcards_are_escaped(self):
    sql, args = compile_rule(validate_rule(
        {"field": "title", "op": "contains", "value": "100%_real"}))
    self.assertEqual(args, ["%100\\%\\_real%"])
    self.assertIn("ESCAPE", sql)
```

Run a temporary mutation that replaces `validate_rule` with a pass-through; the unknown-field and extra-key tests must fail. Revert the mutation and rerun green.

- [ ] **Step 5: Commit**

```bash
git add sp/rules.py tests/test_rules.py
git commit -m "feat: add bounded smart playlist rule engine"
```

---

### Task 3: Smart-playlist schema, repository and HTTP API

**Files:**
- Modify: `sp/db.py:15-113`, `sp/db.py` playlist section
- Modify: `sp/api.py:731-758`, `sp/api.py:929-972`
- Create: `tests/test_smart_playlists.py`

**Interfaces:**
- Produces:
  - `db.list_smart_playlists() -> list[dict]`
  - `db.create_smart_playlist(name, rule) -> int`
  - `db.update_smart_playlist(sid, name, rule) -> None`
  - `db.delete_smart_playlist(sid) -> None`
  - `db.get_smart_playlist(sid) -> dict | None`
  - `db.smart_playlist_count(sid) -> int`
  - `db.smart_playlist_tracks(sid, limit=0, offset=0, cols=None) -> list[dict]`
- API:
  - `GET /api/smart_playlists`
  - `POST /api/smart_playlists` body `{name, rule}`
  - `POST /api/smart_playlists/save` body `{id, name, rule}`
  - `POST /api/smart_playlists/delete` body `{id}`
  - `POST /api/smart_playlists/preview` body `{rule}`
  - `GET /api/smart_playlist/<id>?limit=200&cursor=...`

- [ ] **Step 1: Write failing database/API tests**

```python
# tests/test_smart_playlists.py
import json
import os
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.parse
import urllib.request
from contextlib import ExitStack
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

def isolated_env(root):
    return {"SALTPLAYER_DATA": str(root / "data"), "LOCALAPPDATA": str(root),
            "XDG_DATA_HOME": str(root), "SALTPLAYER_API_TOKEN": ""}

with tempfile.TemporaryDirectory(prefix="salt-smart-import-") as folder:
    with mock.patch.dict(os.environ, isolated_env(Path(folder))):
        from sp import api, db
        from sp.rules import RuleError

class TestSmartPlaylists(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.root = Path(self.stack.enter_context(
            tempfile.TemporaryDirectory(prefix="salt-smart-test-")))
        self.stack.enter_context(mock.patch.dict(os.environ, isolated_env(self.root)))
        for name, value in (("_CONN", None), ("_LOCK", threading.RLock()),
                            ("_COUNT_CACHE", {}), ("_WRITE_GEN", 0),
                            ("_CATALOG_GEN", 0)):
            self.stack.enter_context(mock.patch.object(db, name, value))
        db.conn()
        lid = db.add_library(r"C:\smart-fixture", "smart fixture")
        statements = []
        for i in range(12):
            statements.extend(db.upsert_statements({
                "path": rf"C:\smart-fixture\song-{i:02d}.flac",
                "title": f"Song {i:02d}",
                "artist": "A" if i % 2 == 0 else "B",
                "album": f"Album {i // 2:02d}",
                "year": 1999 + (i // 2) % 3,
                "duration": 60.0 + i,
                "library_id": lid, "playable": 1, "missing": 0,
            }, now=1.0 + i))
        db.batch(statements)
        self.server = api.Server(0)
        self.url = self.server.start()
        self.addCleanup(self._close_db)
        self.addCleanup(self.server.stop)

    def _close_db(self):
        if db._CONN is not None:
            db._CONN.close()
            db._CONN = None

    def get(self, path):
        request = urllib.request.Request(self.url + path,
            headers={"X-Salt-Token": self.server.api_token})
        with urllib.request.urlopen(request, timeout=10) as response:
            return json.loads(response.read())

    def get_status(self, path):
        request = urllib.request.Request(self.url + path,
            headers={"X-Salt-Token": self.server.api_token})
        try:
            with urllib.request.urlopen(request, timeout=10) as response:
                return response.status, json.loads(response.read())
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read())

    def test_rule_query_returns_live_matches_and_cursor(self):
        sid = db.create_smart_playlist("2000+ A", {
            "op": "and", "rules": [
                {"field": "artist", "op": "eq", "value": "A"},
                {"field": "year", "op": "gte", "value": 2000},
            ]})
        first = self.get(f"/api/smart_playlist/{sid}?limit=2")
        self.assertEqual(first["total"], 4)
        self.assertEqual(len(first["items"]), 2)
        self.assertTrue(first["next_cursor"])

    def test_invalid_rule_and_duplicate_name_are_rejected(self):
        with self.assertRaises(RuleError):
            db.create_smart_playlist("bad", {"field": "nope", "op": "eq", "value": 1})
        db.create_smart_playlist("dup", {"field": "year", "op": "gt", "value": 0})
        with self.assertRaises(ValueError):
            db.create_smart_playlist("dup", {"field": "year", "op": "gt", "value": 0})

    def test_rule_save_invalidates_existing_cursor(self):
        sid = db.create_smart_playlist("old", {"field": "year", "op": "gt", "value": 0})
        first = self.get(f"/api/smart_playlist/{sid}?limit=2")
        cursor = urllib.parse.quote(first["next_cursor"], safe="")
        db.update_smart_playlist(sid, "new", {"field": "year", "op": "lt", "value": 0})
        status, payload = self.get_status(f"/api/smart_playlist/{sid}?limit=2&cursor={cursor}")
        self.assertEqual(status, 409)
        self.assertEqual(payload["error"], "cursor_stale")
```

- [ ] **Step 2: Run RED**

```bash
python -m unittest tests.test_smart_playlists -v
```

Expected: smart-playlist functions/endpoints are missing.

- [ ] **Step 3: Add schema v2 and pre-migration backup**

Add to `SCHEMA`:

```sql
CREATE TABLE IF NOT EXISTS smart_playlists (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    name       TEXT NOT NULL UNIQUE,
    rule_json  TEXT NOT NULL,
    sort_order INTEGER NOT NULL DEFAULT 0,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    pinned     INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_smart_playlists_order
    ON smart_playlists(pinned DESC, sort_order, id);
```

Set `SCHEMA_VERSION = 2` and extend `_CATALOG_SQL` with `smart_playlists`. In `conn()`, when upgrading from version 1, create a consistent SQLite backup named `pre-v2-<time_ns>.sqlite3` under `data_root()/backups/` before changing `user_version`. The backup uses the source connection's `.backup(destination)` API, not a raw file copy.

- [ ] **Step 4: Implement repository functions**

`create_smart_playlist` validates the rule with `rules.validate_rule`, serializes canonical JSON, checks duplicate names in both `playlists` and `smart_playlists`, and inserts in one transaction. `update_smart_playlist` uses the same validation and a single `batch()` call. `delete_smart_playlist` uses `batch()` so the catalog generation increments.

`smart_playlist_tracks` compiles the stored rule, adds `missing=0`, orders by `t.artist, t.album, t.disc_no, t.track_no, t.id`, and applies `LIMIT/OFFSET`. `smart_playlist_count` uses the same predicate. A deterministic random option is deferred until the basic rule path is green.

- [ ] **Step 5: Implement API routes and validation**

Import `rules` in `sp/api.py`. All rule bodies pass through `rules.validate_rule`; `RuleError` returns HTTP 400 with the validation message. Duplicate names return 409. The paged GET uses `db.read_snapshot()`, `_track_page`, `_track_cursor`, and the same response shape as `/api/playlist/<id>`.

`POST /api/smart_playlists/preview` returns `{ok:true,total,items}` with at most 20 rows and does not write to the database.

- [ ] **Step 6: Add migration regression tests**

```python
def test_v1_database_upgrades_with_backup_and_keeps_playlists(self):
    # Create a v1 database, close it, reopen through db.conn(), assert user_version=2,
    # the original playlist still exists, and one pre-v2 backup is present.
```

Add an injected failure test for the backup step: migration must fail without changing `user_version` or losing existing rows.

- [ ] **Step 7: Commit**

```bash
git add sp/db.py sp/api.py tests/test_smart_playlists.py
git commit -m "feat: persist and query smart playlists"
```

---

### Task 4: Native smart-playlist models, rail and rule builder

**Files:**
- Modify: `native/SaltPlayer.Native/Models/Models.cs`
- Modify: `native/SaltPlayer.Native/MainWindow.xaml:201-240`
- Modify: `native/SaltPlayer.Native/MainWindow.xaml.cs` playlist/navigation/dialog sections
- Create: `native/SaltPlayer.Native/MainWindow.SmartPlaylists.cs`
- Modify: `tests/native-contract/FrameworkStubs.cs`
- Modify: `tests/native-contract/Program.cs`

**Interfaces:**
- Produces:
  - `SmartPlaylistInfo { Id, Name, TrackCount, Rule, Pinned, SortOrder }`
  - `SmartPlaylistsResponse { Ok, Items }`
  - `SmartPlaylistPreviewResponse { Ok, Total, Items, Error }`
- Native methods:
  - `RefreshSmartPlaylistsAsync()`
  - `ShowSmartPlaylistAsync(SmartPlaylistInfo playlist)`
  - `CreateSmartPlaylistAsync()`
  - `EditSmartPlaylistAsync(SmartPlaylistInfo playlist)`

- [ ] **Step 1: Write failing native contract tests**

Add `SmartPlaylistInfo`, `SmartPlaylistsResponse` and `SmartPlaylistPreviewResponse` test doubles to `FrameworkStubs.cs`, then add:

```csharp
Test("smart playlist JSON preserves nested rule", () =>
{
    var item = JsonSerializer.Deserialize<SaltPlayer.Native.Models.SmartPlaylistInfo>(
        "{\"id\":1,\"name\":\"favorites\",\"track_count\":2,\"rule\":{\"op\":\"and\",\"rules\":[]}}");
    Check(item!.Id == 1 && item.Name == "favorites" && item.Rule.ValueKind == JsonValueKind.Object,
        "smart playlist rule was lost");
});
```

Run `python tests/run_native_contracts.py --dotnet <dotnet>` and verify RED because the production model is missing.

- [ ] **Step 2: Add production models**

`SmartPlaylistInfo.Rule` is `JsonElement?` so nested rules survive without a fragile C# mirror model. `SmartPlaylistPreviewResponse.Items` is `List<Track>`.

- [ ] **Step 3: Add a separate smart-playlist rail**

In `MainWindow.xaml`, under the regular `PlaylistNav`, add:

```xml
<Grid Margin="13,10,6,3">
    <TextBlock Text="智能歌单" Style="{StaticResource CaptionText}" CharacterSpacing="60" />
    <Button x:Name="SmartPlaylistAddButton" Style="{StaticResource IconButtonStyle}"
            Width="24" Height="24" HorizontalAlignment="Right"
            Click="SmartPlaylistAdd_Click" AutomationProperties.Name="新建智能歌单"
            ToolTipService.ToolTip="新建智能歌单">
        <FontIcon Glyph="&#xE710;" FontSize="11" />
    </Button>
</Grid>
<ItemsControl x:Name="SmartPlaylistNav">
    <ItemsControl.ItemTemplate>
        <DataTemplate x:DataType="models:SmartPlaylistInfo">
            <Button Style="{StaticResource NavPlaylistButtonStyle}"
                    Click="SmartPlaylistNav_Click" RightTapped="SmartPlaylistNav_RightTapped">
                <Grid ColumnDefinitions="Auto,*">
                    <FontIcon Glyph="&#xE81E;" FontSize="13" />
                    <TextBlock Grid.Column="1" Text="{x:Bind Name}" />
                </Grid>
            </Button>
        </DataTemplate>
    </ItemsControl.ItemTemplate>
</ItemsControl>
```

- [ ] **Step 4: Implement navigation and paging**

`RefreshSmartPlaylistsAsync` calls `GET smart_playlists` and binds `SmartPlaylistNav.ItemsSource`. `ShowSmartPlaylistAsync` sets `_viewMode="smart_playlist"`, stores `_smartPlaylistId`, and reuses `LoadAllTracksAsync($"smart_playlist/{playlist.Id}")` for play-all and full view. Existing stale-cursor restart in `LoadAllTracksAsync` applies automatically.

- [ ] **Step 5: Implement the rule-builder dialog**

Create `MainWindow.SmartPlaylists.cs` as a partial class. The dialog contains:

- name `TextBox`;
- a vertical `StackPanel` of rule rows;
- each row: field `ComboBox`, operator `ComboBox`, value `TextBox`, remove button;
- “添加条件” and “全部满足 / 任一满足” selector;
- preview text and “预览” button;
- primary “保存” button.

Supported fields are exactly `rules.FIELD_SPECS`; operators are the fixed list from Task 2. The dialog builds JSON only; it never sends SQL. Empty value is allowed only for `is_null`/`not_null`. Preview calls `POST smart_playlists/preview` and displays total plus the first five titles. Save calls create or save, refreshes the rail, and opens the resulting smart playlist.

- [ ] **Step 6: Add keyboard/accessibility contracts**

Every row control gets `AutomationProperties.Name`; the dialog supports Tab order, Enter on preview/save, and Escape to cancel. Extend `tests/test_accessibility_contract.py` to require `SmartPlaylistAddButton` and `AutomationProperties.Name="新建智能歌单"`.

- [ ] **Step 7: Commit**

```bash
git add native/SaltPlayer.Native/Models/Models.cs native/SaltPlayer.Native/MainWindow.xaml \
  native/SaltPlayer.Native/MainWindow.xaml.cs native/SaltPlayer.Native/MainWindow.SmartPlaylists.cs \
  tests/native-contract/FrameworkStubs.cs tests/native-contract/Program.cs \
  tests/test_accessibility_contract.py
git commit -m "feat: add native smart playlist builder"
```

---

### Task 5: 100k rule benchmark, CI, UI audit and documentation

**Files:**
- Modify: `tools/benchmark_scale.py`
- Modify: `tools/run_ci.py`
- Modify: `native/SaltPlayer.Native/MainWindow.xaml.cs` audit scenario
- Modify: `native/run_native_hidden.py`
- Modify: `docs/architecture.md`, `docs/testing.md`, `CHANGELOG.md`, `README.md`, `README.en.md`

**Interfaces:**
- Benchmark additionally reports `rule_count`, `rule_query_p50_ms`, `rule_query_p95_ms`.
- UI audit adds `18-smart-playlist.png` to `REQUIRED_AUDIT_SHOTS`.

- [ ] **Step 1: Extend benchmark tests and implementation**

Add a fixture smart playlist with an AND rule on artist/year and time `smart_playlist_count` plus 30 paged queries. The CLI fails if either default query p95 or rule query p95 exceeds 500 ms.

- [ ] **Step 2: Add a real native UI scenario**

In the audit, click `SmartPlaylistAddButton`, create a temporary smart playlist named `audit-smart`, preview it, save it, open it, then delete it through the API. Capture `18-smart-playlist.png`. Any exception writes `audit-error` and fails the audit; cleanup runs in `finally`.

- [ ] **Step 3: Strengthen CI**

`performance` now runs the 100k benchmark including rule queries. `unit` includes `tests.test_rules` and `tests.test_smart_playlists`. `a11y` includes the new smart-playlist button contract. `ui` requires the new screenshot and a clean `audit-done`.

- [ ] **Step 4: Update documentation**

Document the rule AST, supported fields/operators, live-query semantics, 500 ms gate, schema v2 backup, and smart-playlist UI. Add a 1.2.0 changelog entry. Keep the existing “no arbitrary SQL/code/network” guarantee explicit.

- [ ] **Step 5: Run focused gates**

```bash
python -m unittest tests.test_rules tests.test_smart_playlists tests.test_benchmark_scale tests.test_scale -v
python tests/run_native_contracts.py --dotnet <dotnet>
python tools/benchmark_scale.py --tracks 100000 --repetitions 30 --json docs/performance/100k-rules.json --max-p95-ms 500
```

- [ ] **Step 6: Commit**

```bash
git add tools/benchmark_scale.py tools/run_ci.py native/SaltPlayer.Native/MainWindow.xaml.cs \
  native/run_native_hidden.py docs/architecture.md docs/testing.md CHANGELOG.md README.md README.en.md \
  docs/performance/100k-rules.json
git commit -m "test: gate smart playlists on 100k-track performance"
```

---

### Task 6: Version, folder-only packaging and desktop deployment

**Files:**
- Modify: `sp/__init__.py`
- Modify: `native/SaltPlayer.Native/SaltPlayer.Native.csproj`
- Modify: `native/SaltPlayer.Native/app.manifest`
- Modify: `packaging/build_portable.ps1`
- Modify: `docs/release.md`

**Interfaces:**
- `build_portable.ps1 -NoZip` creates and verifies an unpacked folder only.
- Deployment target: `C:\Users\lyj20\Desktop\LuHui音乐播放器`.

- [ ] **Step 1: Bump version to 1.2.0**

Update Python `__version__`, `<Version>`, `<AssemblyVersion>`, `<FileVersion>`, Windows manifest, README and changelog to `1.2.0`.

- [ ] **Step 2: Add folder-only build mode**

Add `[switch]$NoZip` to `build_portable.ps1`. When set, skip `verify_portable.py --zip` and final ZIP verification; still create the manifest and run `verify_portable.py $Stage`. Print the unpacked stage path.

- [ ] **Step 3: Full verification**

```bash
python tools/run_ci.py --kinds static,unit,contracts,audio,lyrics,sbom,docs,update,performance,a11y,ui --dotnet <dotnet>
```

All gates must pass with zero warnings/errors. Run an independent code review of the complete diff.

- [ ] **Step 4: Deploy without creating a ZIP**

Build to a fresh `dist-folder/LuHuiMusic-Portable-1.2.0` stage, back up the current desktop folder to `%TEMP%`, remove only the managed `backend` directory, overlay the new stage, and preserve `使用说明.txt`, `示例曲库`, `截图`, `data`, `logs`, `backups`, `updates`, settings and SQLite files.

Verify SHA256 equality for `LuHuiMusic.exe`, `LuHuiMusic.dll`, `backend/sp/rules.py`, `backend/sp/db.py`, `backend/sp/api.py`, and `backend/web/app.js`. Launch the deployed EXE on the private desktop and require `ready` plus a valid screenshot.

- [ ] **Step 5: Commit and push**

```bash
git add sp/__init__.py native/SaltPlayer.Native/SaltPlayer.Native.csproj \
  native/SaltPlayer.Native/app.manifest packaging/build_portable.ps1 docs/release.md
git commit -m "release: ship smart playlists and measured 100k baseline"
git push origin main
```

---

## Self-Review

- Spec coverage: stage A baseline is Task 1/5; stage B rules and smart playlists are Task 2–4; documentation and release are Task 5/6.
- Deferred deliberately: normalized multi-value metadata, bulk tag editing, DSD/ASIO, plugin runtime, crash telemetry and localization matrix. They require separate specs after this slice proves the rule/query path.
- Type consistency: `SmartPlaylistInfo.Rule` is `JsonElement?`; Python uses plain validated dictionaries; the HTTP boundary is canonical JSON.
- Safety: no arbitrary SQL, no automatic deletion, no real-user-data tests, no audio-engine changes in this slice.
- Verification: every task ends with a command and expected result; final deployment is folder-only and preserves user data.
