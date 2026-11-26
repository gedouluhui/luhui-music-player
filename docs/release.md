# 发布

## 版本

统一使用 SemVer。当前版本 `1.1.0`，同时同步 Python、WinUI 程序集和 Windows manifest。

## 便携包

```powershell
packaging/build_portable.ps1 -Version 1.1.0 -PythonDir <embedded-python-dir>
```

脚本会发布 .NET 10 自包含程序、引导 pip、按哈希锁安装 Python 依赖、生成清单并压缩。`packaging/verify_portable.py <package-dir>` 可独立复验。

## 构建门槛

1. `python tools/run_ci.py --kinds static,unit,contracts,audio,lyrics,sbom,docs`
2. .NET 10 Release 构建零警告零错误。
3. Windows 私有桌面 UI 巡检通过。
4. 运行时依赖按 `requirements.lock` 安装并生成 SBOM。
5. 更新 `CHANGELOG.md`、README 与第三方许可。

## 诊断

日志位于 `%LOCALAPPDATA%\SaltPlayerPro\logs\`。生成诊断包：

```bash
python tools/diagnostic_bundle.py --output diag.zip
```

诊断包只含环境信息与最近日志，不含曲库、歌词、设置值或令牌。

## 签名与更新

生产证书由发布者通过安全环境变量提供，仓库不保存私钥。`packaging/sign_package.ps1` 使用 `signtool`；`sp/update.py` 校验 SHA256 与 Authenticode。未签名包只允许显式开发模式，不允许生产静默安装。便携包用 `packaging/build_portable.ps1` 构建，并由 `packaging/verify_portable.py` 校验清单。

## 回滚

更新采用暂存目录与原子替换；失败时保留上一版本。数据库升级前自动在线备份，恢复前执行 integrity check。
