# 发布工程 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 建立可复现构建、完整 CI、诊断、版本、签名更新和现行文档体系。

**Architecture:** 构建与发布脚本位于 `tools/` 与 `packaging/`；CI 按 Python、C# 契约、音频自检、原生私有桌面巡检、文档链接检查分段执行。生产签名通过环境变量注入，仓库不保存证书。

**Tech Stack:** GitHub Actions、.NET 10、Python 3.12–3.14、PowerShell 7、SQLite、WinUI 3。

**Spec:** `docs/superpowers/specs/2026-11-26-world-class-hardening-design.md`

## Global Constraints

- Actions 固定到提交 SHA。
- 不在日志打印 token、证书密码或用户路径。
- 所有发布步骤在干净输出目录运行，失败不留半成品。
- 生产证书与发布凭据由发布者提供；无凭据时构建可产出未签名开发包，但 CI 必须明确标记 `unsigned-dev`。
- 文档中的数字必须来自脚本输出，不手抄估计值。

---

### Task 1: 锁定依赖与 SBOM

**Files:**
- Modify: `requirements.txt`
- Create: `requirements.lock`
- Create: `tools/generate_sbom.py`
- Modify: `.github/workflows/ci.yml`

**Interfaces:**
- Produces: `requirements.lock` 固定版本与 SHA256。
- Produces: `sbom.json` 包含运行时依赖、版本、许可证来源。

- [ ] **Step 1: 添加失败检查**

Run: `python tools/generate_sbom.py --check`
Expected: FAIL，脚本不存在。

- [ ] **Step 2: 生成锁定依赖**

在当前 Python 3.12 环境安装项目运行依赖，使用 `pip freeze` 与 wheel hash 生成 `requirements.lock`。`requirements.txt` 保留语义最低版本，安装命令改为 `pip install -r requirements.lock`。

- [ ] **Step 3: 实现 SBOM**

```python
from importlib.metadata import distributions
rows = [{"name": d.metadata["Name"], "version": d.version,
         "license": d.metadata.get("License") or "UNKNOWN"} for d in distributions()]
```

输出按名称排序，许可证未知项进入 `needs_review`，不静默通过。

- [ ] **Step 4: 验证**

Run: `python tools/generate_sbom.py --check`
Expected: PASS。

- [ ] **Step 5: 提交**

```bash
git add requirements.txt requirements.lock tools/generate_sbom.py .github/workflows/ci.yml
git commit -m "build: lock dependencies and generate SBOM"
```

### Task 2: 完整 CI 门禁

**Files:**
- Modify: `.github/workflows/ci.yml`
- Create: `tools/run_ci.py`

**Interfaces:**
- Produces: `tools/run_ci.py --kinds static,unit,contracts,audio,ui,docs`

- [ ] **Step 1: 添加失败检查**

Run: `python tools/run_ci.py --kinds contracts,audio,ui,docs`
Expected: FAIL，runner 不存在。

- [ ] **Step 2: 实现 runner**

按 kind 调用现有命令；任何子进程非零立即失败；输出每个 kind 的 command、returncode、日志路径。UI kind 在 Windows runner 构建后运行 `native/run_native_hidden.py`，使用示例曲库与 `SALTPLAYER_SILENCE=1`。

- [ ] **Step 3: 更新 Actions**

- checkout/setup-python/setup-dotnet 固定 SHA。
- Python 3.12、3.13、3.14 矩阵运行 unit/audio。
- Windows 单独运行 contracts 与 ui。
- docs kind 检查 README、CHANGELOG、spec、plan 和本地链接目标存在。

- [ ] **Step 4: 验证**

Run: `python tools/run_ci.py --kinds static,unit,contracts,audio,docs`
Expected: PASS。

- [ ] **Step 5: 提交**

```bash
git add .github/workflows/ci.yml tools/run_ci.py
git commit -m "ci: gate contracts audio native UI and docs"
```

### Task 3: 可复现便携包

**Files:**
- Create: `packaging/build_portable.ps1`
- Create: `packaging/verify_portable.py`
- Modify: `README.md`

**Interfaces:**
- Produces: `dist/LuHuiMusic-Portable-<version>.zip`
- Produces: `manifest.json` 记录每个文件的 SHA256。

- [ ] **Step 1: 添加失败检查**

Run: `python packaging/verify_portable.py --help`
Expected: FAIL，脚本不存在。

- [ ] **Step 2: 实现构建脚本**

- 清理 `dist/`。
- `dotnet publish` 自包含 win-x64 Release。
- 使用用户指定或官方下载的 Python embeddable 3.12。
- 安装 `requirements.lock` 到包内 Python。
- 复制 `salt_player.py`、`sp/`、示例曲库、许可文本。
- 生成 `manifest.json`，不把缓存、测试数据、token 或用户曲库打入包。

- [ ] **Step 3: 实现校验**

校验必需文件存在、所有 SHA256 匹配、包内无 `.env`/token/私钥、Python 可执行、后端源码与 Git 基线一致。

- [ ] **Step 4: 验证**

Run: `powershell -File packaging/build_portable.ps1 -Version 1.1.0`
Run: `python packaging/verify_portable.py dist/LuHuiMusic-Portable-1.1.0.zip`
Expected: PASS。

- [ ] **Step 5: 提交**

```bash
git add packaging/build_portable.ps1 packaging/verify_portable.py README.md
git commit -m "build: add reproducible portable packaging"
```

### Task 4: 统一版本、变更日志与诊断

**Files:**
- Modify: `sp/__init__.py`
- Modify: `native/SaltPlayer.Native/app.manifest`
- Modify: `native/SaltPlayer.Native/App.xaml.cs`
- Modify: `sp/app.py`
- Create: `CHANGELOG.md`
- Create: `tools/diagnostic_bundle.py`

**Interfaces:**
- Produces: `tools/diagnostic_bundle.py --output <zip>`
- Produces: 默认轮转日志 `%LOCALAPPDATA%\SaltPlayerPro\logs\`

- [ ] **Step 1: 添加失败测试**

```python
def test_diagnostic_bundle_excludes_library_and_settings(tmp_path):
    data = tmp_path / "SaltPlayerPro"
    (data / "logs").mkdir(parents=True)
    (data / "logs" / "backend.log").write_text("ok")
    (data / "settings.json").write_text('{"token":"secret"}')
    out = diagnostic_bundle.create(tmp_path / "diag.zip")
    names = zipfile.ZipFile(out).namelist()
    assert "logs/backend.log" in names
    assert not any("settings.json" in n or "library.sqlite3" in n for n in names)
```

- [ ] **Step 2: 运行测试确认失败**

Run: `python -m unittest tests.test_diagnostics -v`
Expected: FAIL。

- [ ] **Step 3: 实现**

- 版本统一为 `1.1.0` / `1.1.0.0`。
- 未处理异常默认写轮转日志，不再要求审计环境变量。
- 诊断包只含版本、OS、设备名、最近日志、设置键名（不含值）、数据库 integrity 结果；明确排除曲库、歌词、token、证书和用户路径。
- CHANGELOG 使用 Keep a Changelog 结构。

- [ ] **Step 4: 验证**

Run: `python -m unittest tests.test_diagnostics -v`
Expected: PASS。

- [ ] **Step 5: 提交**

```bash
git add sp/__init__.py native/SaltPlayer.Native/app.manifest native/SaltPlayer.Native/App.xaml.cs sp/app.py CHANGELOG.md tools/diagnostic_bundle.py tests/test_diagnostics.py
git commit -m "feat: unify versioning and add safe diagnostics"
```

### Task 5: 签名、验签更新与回滚接口

**Files:**
- Create: `tools/sign_package.ps1`
- Create: `sp/update.py`
- Modify: `native/SaltPlayer.Native/Services/UpdateService.cs`
- Test: `tests/test_update.py`

**Interfaces:**
- Produces: `update.verify_package(path, expected_sha256, signature_path) -> bool`
- Produces: `UpdateService.CheckAndApplyAsync(UpdateInfo)`

- [ ] **Step 1: 添加失败测试**

```python
def test_update_rejects_tampered_package(tmp_path):
    package = tmp_path / "app.zip"
    package.write_bytes(b"good")
    expected = hashlib.sha256(b"good").hexdigest()
    assert update.verify_package(package, expected, None, allow_unsigned=False) is False
    package.write_bytes(b"evil")
    assert update.verify_package(package, expected, None, allow_unsigned=False) is False
```

- [ ] **Step 2: 运行测试确认失败**

Run: `python -m unittest tests.test_update -v`
Expected: FAIL。

- [ ] **Step 3: 实现**

- `sign_package.ps1` 从环境变量读取证书路径与密码，调用 `signtool`，不在命令行回显密码。
- `sp/update.py` 校验 SHA256、Authenticode 签名、包 manifest，再原子替换；保留上一版本用于回滚。
- 无签名时只允许显式 `allow_unsigned=True` 的开发更新，生产默认拒绝。
- C# 设置页显示当前版本、检查更新、应用更新、回滚；下载地址由发布者配置，不内置第三方服务器。

- [ ] **Step 4: 验证**

Run: `python -m unittest tests.test_update -v`
Expected: PASS。

- [ ] **Step 5: 提交**

```bash
git add tools/sign_package.ps1 sp/update.py native/SaltPlayer.Native/Services/UpdateService.cs tests/test_update.py
git commit -m "feat: add signed update verification and rollback"
```

### Task 6: 模块拆分与现行文档

**Files:**
- Create: `docs/architecture.md`
- Create: `docs/audio.md`
- Create: `docs/testing.md`
- Create: `docs/accessibility.md`
- Create: `docs/release.md`
- Modify: `README.md`
- Modify: `README.en.md`
- Modify: `THIRD_PARTY_NOTICES.md`
- Modify: `功能对照表.md`

**Interfaces:**
- Produces: 现行文档入口与历史档案边界。

- [ ] **Step 1: 添加失败检查**

Run: `python tools/run_ci.py --kinds docs`
Expected: FAIL，现行文档不存在。

- [ ] **Step 2: 实现文档与拆分**

- `MainWindow.xaml.cs` 中扫描、收藏、歌词、设置等逻辑按职责提取 partial class 文件；不改变公开事件名。
- `web/app.js` 优先按现有函数边界拆模块；若拆分风险高，至少建立单一 `SHORTCUTS`/settings manifest 并记录后续计划，不把未完成项写成完成。
- README 删除过时 Runtime 承诺，增加安装、备份、诊断、更新、无障碍和已知限制。
- `功能对照表.md` 顶部新增“当前状态以 docs/ 与 CI 为准”，保留历史正文。

- [ ] **Step 3: 验证文档**

Run: `python tools/run_ci.py --kinds docs`
Expected: PASS。

- [ ] **Step 4: 提交**

```bash
git add docs README.md README.en.md THIRD_PARTY_NOTICES.md 功能对照表.md native/SaltPlayer.Native
git commit -m "docs: publish current architecture testing accessibility and release guides"
```
