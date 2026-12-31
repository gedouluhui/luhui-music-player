# 商业发行指南（安装包、文件关联、签名与“能卖钱”合规）

本文对应 **1.7.1**。所有许可证结论均由 `tools/audit_commercial_licenses.py` 对**实际打包产物**读取 `.dist-info` METADATA 与 `ffmpeg -version` 编译参数实测得出，不是凭印象写的。本文是工程合规清单，不替代律师的正式法律意见。

## 一、两条商业路线：先把“卖钱”说清楚

### 路线 A：开源许可（GPL-3.0）下收费销售 —— **合法、现在就能做**

GPL-3.0 **明确允许收费销售**（FSF 官方立场：你可以为 GPL 软件收取任意价格）。卖的是「开箱即用的安装包、自动更新、客服支持、保修承诺」，同时必须履行：

1. **提供对应完整源码（Corresponding Source）**：向购买者随附源码，或提供同一份代码的公开可下载链接（并写进 About 页、README、安装包内 `SOURCE.txt`）。源码必须包含你实际编译发布的全部对应版本源码（含 Rust `native/salt-audio/`、Python `sp/`、C# `native/SaltPlayer.Native/`）以及构建脚本。
2. **附带 GPL-3.0 许可证文本**：安装脚本已把 `LICENSE` 与 `THIRD_PARTY_NOTICES.md` 打进 `{app}`。
3. **不加额外限制（§10）**：不能加 DRM、加密锁、禁止逆向、禁止再分发的 EULA 条款去限制 GPL 授予的自由。可以提供付费序列号来解锁**官方更新服务/云曲库备份服务**，而不是用 DRM 限制软件本身的运行。
4. **FFmpeg GPLv3 二进制**：我们打包里的 `imageio_ffmpeg` 自带的是 `gyan.dev` `ffmpeg 7.1 essentials` 构建，`ffmpeg -version` 实测配置含 **`--enable-gpl --enable-version3 --enable-static`**（内含 libx264、libx265 等 GPL 组件）。它是以**独立子进程**通过管道调用的，本应用按其独立程序提供：
   - 在 `THIRD_PARTY_NOTICES.md` / About 页注明 FFmpeg 版本与 GPL-3.0 许可；
   - 提供该 FFmpeg 构建对应源码的获取方式（如指向官方构建对应版本源码包链接或随附源码包）；
   - 若想让合规更干净，可在官网单独提供该 FFmpeg 源码包下载页。

**这一路线今天就是合规可交付的。**

### 路线 B：闭源商业授权（卖授权码、不公开自家源码）—— **需要先换掉 3 个组件并改授权**

由审计脚本实测（1.6.0/1.7.0 便携包），闭源阻塞项非常明确：

| 组件 | 实测许可证 | 闭源商用问题 | 处理方案 |
|---|---|---|---|
| 项目自有代码 | 当前仓库声明 `GPL-3.0-only` | GPL 不允许闭源再分发 | 若全部代码版权归你（无第三方 GPL 代码片段混入），作为版权人你有权双许可/改闭源授权；混入他人 GPL 代码的部分须重写或取得书面授权 |
| **`mutagen` 1.48.1**（标签读取） | **GPL-2.0-or-later** | 纯 Python 包被 import 进进程，闭源集成不兼容 | 保留 GPL 路线；闭源路线需重写纯 Python 标签读取（ID3v2 / Vorbis comment / MP4 ilst / RIFF INFO，格式规范公开）或取得作者商业授权 |
| **`ffmpeg.exe`（gyan essentials）** | **GPLv3（`--enable-gpl`）** | GPLv3 独立二进制随闭源商业软件捆绑存在合规争议与源码披露义务 | 换成 `--disable-gpl` 的 **LGPLv3 构建**（如 BtbN 的 `lgpl` 构建）以独立子进程调用；**更干净的方案**：主格式 FLAC/WAV/MP3/AAC/ALAC/Vorbis 已由内置 Rust Symphonia 解码覆盖，闭源版**不预装 ffmpeg**，只在遇到 APE/Opus/DSD 时提示用户自行安装 FFmpeg（用户自装组件与软件解耦） |

**其余组件对闭源都是友好的（实测/核对）**：
- `numpy`（BSD-3-Clause 等）、`scipy`（BSD-3-Clause）、`Pillow`（MIT-CMU）、`PyAudioWPatch`（Apache-2.0）、`imageio-ffmpeg` Python 封装本身（BSD-2-Clause）——均可商用闭源（保留版权 Notice）。
- **Symphonia 0.5.5** 为 **MPL-2.0**：MPL-2.0 是文件级弱传染许可证，允许与闭源商业软件静态链接进同一二进制；只要你不修改 Symphonia 的源文件，就只需注明版本、附 MPL-2.0 许可证文本与对应源码获取方式（本包已随附 `licenses/MPL-2.0.txt` 全文与 `SOURCE.txt` 中每个 Symphonia crate 的固定版本源码归档 URL，安装脚本亦会打入 `{app}`）。若修改了 Symphonia 自身 `.rs` 文件，则需公开那些**被修改的 MPL 文件**源码（不需要公开你自己的代码）。
- Symphonia 的传递依赖（`encoding_rs` BSD-3-Clause/Apache/MIT、`bytemuck` Zlib/MIT/Apache、其余 `arrayvec/lazy_static/log` 等）均为 MIT/Apache/BSD/Zlib，可闭源商用。
- 商标与专利提醒：软件名称 `LuHui` 为自有品牌；不要未经授权贴「Dolby / DTS / Hi-Res Audio」认证金标 Logo；AAC-LC 核心专利大部分已到期，但面向全球闭源商业发售前建议就目标销售国家做一次专利自由实施（FTO）快速核查。

## 二、一键许可证审计（CI 可接）

```bash
# 报告模式（永远退出 0）
python tools/audit_commercial_licenses.py <便携包目录> --json license-audit.json --md LICENSE-AUDIT.md

# 闭源门禁模式：检测到闭源阻塞项时返回退出码 2，防止误把 GPL 组件打进闭源包
python tools/audit_commercial_licenses.py <便携包目录> --strict-closed-source
```

## 三、专业安装包（Inno Setup 6）

### 构建流程

先跑便携包构建，再编译安装器（仓库脚本 `packaging/build_installer.ps1` 一条命令串起来）：

```powershell
# 在本机装有 Inno Setup 6 (jrsoftware.org/isdl.php) 后执行：
packaging\build_installer.ps1 -Version 1.7.0 -PythonDir <内嵌Python目录> -OutputRoot <输出目录>
# 有 PFX 代码签名证书时顺带签名（同时签安装器与主程序并 signtool verify）：
#   先 $env:SALTPLAYER_CERT_PASSWORD="..." 再传 -CertificatePath <cert.pfx>
```

产物：`LuHuiMusic-Setup-<版本>.exe`（LZMA2 ultra 固实压缩），脚本同时输出 SHA256。

### 安装器行为（`packaging/installer.iss`）

- **免管理员权限**：默认安装到 `%LOCALAPPDATA%\Programs\LuHuiMusic`（程序目录），用户数据则在 `%LOCALAPPDATA%\SaltPlayerPro`，程序与数据彻底分离——以后覆盖升级不会碰用户的歌单与设置。
- **Windows 10/11 官方默认应用注册**：写入 `HKCU\Software\Classes\Applications\LuHuiMusic.exe\Capabilities`、`Software\RegisteredApplications` 与各扩展名的 `OpenWithProgids`；**绝不篡改 `UserChoice` 哈希**（那会触发 Windows 自我保护导致关联失效甚至系统重置提示）。用户在「设置 → 应用 → 默认应用」里搜「LuHui音乐」即可一键设为默认。
- **双击/「打开方式」播放**：注册扩展 `.flac .mp3 .wav .m4a .aac .ogg .opus .ape .alac .wv .aiff .aif .dsf .dff`（ProgID `LuHuiMusic.Audio`）与 `.cue .m3u .m3u8`（ProgID `LuHuiMusic.Playlist`）。命令行参数经单实例命名管道（`CurrentUserOnly` ACL，拒绝其他 Windows 用户连入）转发给已运行实例播放。
- **卸载干净且保留用户资产**：卸载删除程序目录与注册项，保留 `%LOCALAPPDATA%\SaltPlayerPro` 的曲库数据库、歌单与配置。

### 代码签名（降低 SmartScreen 拦截的关键）

未签名的商业软件安装包在 Windows SmartScreen 上会弹蓝色警告，直接影响付费转化：
- 商业发售建议购买 **OV 代码签名证书**（或 Azure Trusted Signing），把证书密码放环境变量 `SALTPLAYER_CERT_PASSWORD`，通过 `-CertificatePath` 传入。
- 签名后验证：`signtool verify /pa LuHuiMusic-Setup-1.7.0.exe`（`sign_package.ps1` 已自动执行 verify，签名失败会直接报错中断）。
- SmartScreen 信誉按证书累积，同一证书持续签名发布 1–2 个版本后蓝色拦截显著减少；**不要用个人自签名证书对外售卖**（用户机器不信任根证书）。
