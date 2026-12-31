# 发布

## 版本

统一使用 SemVer。当前版本 `1.6.0`，同时同步 Python、WinUI 程序集和 Windows manifest。

## 便携包

```powershell
packaging/build_portable.ps1 -Version 1.6.0 -PythonDir <embedded-python-dir>
```

脚本会发布 .NET 10 自包含程序、引导 pip、按哈希锁安装 Python 依赖、生成清单并以固定 ZIP 时间戳压缩。`packaging/verify_portable.py <package-dir-or-zip>` 可独立复验；最终交付前校验的是 ZIP 内字节，而不是暂存目录。清单要求完整运行时文件，发现 `.env`、证书、私钥、设置或曲库文件时直接失败。

桌面直接部署使用 `-NoZip`：只生成并校验解压后的文件夹，不创建压缩包。

```powershell
packaging/build_portable.ps1 -Version 1.6.0 -PythonDir <embedded-python-dir> -NoZip
```

## 构建门槛

0. `cargo test --release --manifest-path native/salt-audio/Cargo.toml` 且 `sp/bin/salt_audio.dll` 与 `native/salt-audio/` 源码同步（改 Rust 必重新构建并提交 DLL）。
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

生产证书由发布者通过安全环境变量提供，仓库不保存私钥。EXE/MSIX 使用 `packaging/sign_package.ps1` 与 Authenticode；便携 ZIP 使用 `packaging/sign_release_manifest.py` 生成分离的 RSA-SHA256 `luhui-release-1` 清单。构建时设置 `SALTPLAYER_RELEASE_PRIVATE_KEY` 与 `SALTPLAYER_RELEASE_PUBLISHER` 即自动签名；签名工具需要 OpenSSL。客户端通过 `SALTPLAYER_RELEASE_PUBLIC_KEY` 固定 PEM 公钥，验证包哈希、版本、发布者与 `key_id`，ZIP 内部清单只用于完整性，不作为来源证明。未签名包只允许显式开发模式。

原生 `UpdateService` 只调用带令牌的 `update/prepare`：后端验证并暂存包，写出进程外助手作业。助手等待原生主程序退出后才替换目录，随后重启新版本。应用目录必须由后端环境变量 `SALTPLAYER_INSTALL_DIR` 明确授权。`update/apply` 保留给已停止应用的显式维护流程，运行中的壳不会走它。

## 回滚

便携更新由进程外助手先校验 ZIP 与分离签名清单，解压到同卷暂存目录，再原子替换应用目录；第二步失败时自动把上一版本移回。成功后保留 `install.rollback-*` 副本供人工恢复，并把结果写入 `updates/*.result.json`。数据库升级前自动在线备份，恢复前执行 integrity check。主程序未在 30 秒内退出、助手启动失败或目录仍被占用时，更新安全失败并保留旧版本，不会半写。新版本已替换但重启失败时，助手自动恢复旧目录，并分别记录 applied、relaunched 与 rolled_back，避免把已提交的更新误报为未应用。
