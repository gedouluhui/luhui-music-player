# 发布

## 版本

统一使用 SemVer。当前版本 `1.1.0`，同时同步 Python、WinUI 程序集和 Windows manifest。

## 便携包

```powershell
packaging/build_portable.ps1 -Version 1.1.0 -PythonDir <embedded-python-dir>
```

脚本会发布 .NET 10 自包含程序、引导 pip、按哈希锁安装 Python 依赖、生成清单并以固定 ZIP 时间戳压缩。`packaging/verify_portable.py <package-dir-or-zip>` 可独立复验；最终交付前校验的是 ZIP 内字节，而不是暂存目录。清单要求完整运行时文件，发现 `.env`、证书、私钥、设置或曲库文件时直接失败。

## 构建门槛

1. `python tools/run_ci.py --kinds static,unit,contracts,audio,lyrics,sbom,docs,update,performance,a11y`
2. .NET 10 Release 构建零警告零错误。
3. Windows 私有桌面 UI 巡检通过。
4. 运行时依赖按 `requirements.lock` 安装并生成 SBOM。
5. 更新 `CHANGELOG.md`、README 与第三方许可。

## 诊断

日志位于 `%LOCALAPPDATA%\SaltPlayerPro\logs\`。生成诊断包：

```bash
python tools/diagnostic_bundle.py --output diag.zip
```

诊断包只含环境信息与最近日志，不含曲库、歌词、设置值或令牌。写入 ZIP 前会脱敏查询令牌、请求头令牌、Cookie 和绝对用户路径。

## 签名与更新

生产证书由发布者通过安全环境变量提供，仓库不保存私钥。`packaging/sign_package.ps1` 使用 `signtool`；`sp/update.py` 校验 SHA256、Authenticode 与可选发布者证书指纹，并校验 `luhui-update-1` 清单。未签名包只允许显式开发模式，不允许生产静默安装。原生 `UpdateService` 只通过带令牌的 `update/stage` 与 `update/apply` 接口操作；应用目录必须由后端环境变量 `SALTPLAYER_INSTALL_DIR` 明确授权。

## 回滚

便携更新先校验 ZIP 清单并解压到同卷暂存目录，再原子替换应用目录；第二步失败时自动把上一版本移回。成功后保留 `install.rollback-*` 副本供人工恢复。数据库升级前自动在线备份，恢复前执行 integrity check。Windows 正在运行的文件可能阻止目录替换；此时更新安全失败并保留旧版本，不会半写。
