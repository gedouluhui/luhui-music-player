# 第三方组件与许可

LuHui音乐播放器 以 **GNU General Public License v3.0** 发布（见 `LICENSE`）。
下列组件由本项目使用或随便携版分发，其许可如下。版本号是开发机实测值，
不是强制锁定版本。

## 运行时 / 库

| 组件 | 版本（开发机） | 许可 | 说明 |
|---|---|---|---|
| Python | 3.12.3 | PSF License | 本地音频服务解释器。 |
| NumPy | 2.4.6 | BSD 3-Clause | PCM 缓冲、DSP、频谱。 |
| SciPy | 1.17.0 | BSD 3-Clause | EQ 双二阶滤波与重采样辅助。 |
| mutagen | 1.48.1 | GPL 2.0-or-later | 标签/封面/内嵌歌词读取。 |
| Pillow | 12.2.0 | MIT-CMU | 封面缩放与缓存。 |
| PyAudioWPatch | 0.2.12.9 | Apache-2.0 | WASAPI 共享/独占设备枚举与 PortAudio 回调。 |
| imageio-ffmpeg | 0.6.0 | BSD 2-Clause | 提供 FFmpeg 运行时，见下。 |

## 原生外壳

| 组件 | 版本（开发机） | 许可 | 说明 |
|---|---|---|---|
| .NET 10 | 10.0.x | MIT | WinUI 3 应用运行时。 |
| Windows App SDK | 1.8.260921001 | MIT | WinUI 3 控件、窗口与生命周期。 |
| Microsoft.Windows.SDK.BuildTools | 10.0.26100.9457 | MIT | 构建工具。 |

## 旧版 Qt 外壳（可选）

| 组件 | 版本（开发机） | 许可 | 说明 |
|---|---|---|---|
| PyQt5 | 5.15.10 | GPL v3（Riverbank Computing） | 旧外壳。GPL 版 PyQt5 要求衍生作品同样以 GPL 发布，本项目因此选择 GPLv3。 |
| Qt 5 | 5.15.2 | LGPL v3 / GPL v3（The Qt Company） | PyQt5 依赖的 Qt 运行库。 |
| PyQtWebEngine | 5.15.6 | GPL v3 | 旧外壳内嵌 Chromium 87。 |

## Rust 音频核心（`native/salt-audio/` → `sp/bin/salt_audio.dll`）

DSP、限幅、量化/抖动、重采样与封装代码为本项目原创（GPL-3.0-only），无外部依赖；
原生解码使用下列 Rust crate（`Cargo.lock` 锁定版本；每个 crate 的固定版本源码归档 URL 见随包 `SOURCE.txt`，许可文本见 `licenses/`）：

| 组件 | 版本 | 许可 | 说明 |
|---|---|---|---|
| symphonia 及 symphonia-core / format-isomp4 / format-ogg / format-riff / metadata / utils-xiph / codec-aac / codec-alac / codec-pcm / codec-vorbis / bundle-flac / bundle-mp3 | 0.5.5 | MPL-2.0 | 进程内解码（MPL-2.0 与 GPLv3 兼容，文件级 copyleft）。 |
| encoding_rs | 0.8.44 | (Apache-2.0 OR MIT) AND BSD-3-Clause | 文本编码转换。 |
| bitflags 1.3.2、core_detect 1.0.0 | — | MIT/Apache-2.0 | 位标志与 CPU 特性探测。 |
| arrayvec、cfg-if、lazy_static、log、rustversion、scopeguard、simdutf8 | — | MIT OR Apache-2.0 | 通用基础库。 |
| extended、multiversion_no_op | — | MIT / Apache-2.0 OR MIT | 内部辅助。 |
| bytemuck | 1.25.2 | Zlib OR Apache-2.0 OR MIT | 零拷贝视图。 |

## 开发工具（可选）

| 组件 | 许可 | 说明 |
|---|---|---|
| pywin32 | PSF License | `native/run_native_hidden.py` 的无前台审计。 |
| psutil | BSD 3-Clause | 同上，进程树采样。 |

## FFmpeg

本仓库**不提交** FFmpeg 可执行文件。随便携版分发的 `imageio-ffmpeg` 运行时实测为
`ffmpeg 7.1-essentials_build-www.gyan.dev`（`--enable-gpl --enable-version3 --enable-static`，含 libx264/libx265 等 GPL 组件，
**整体按 GPL-3.0-or-later 提供**）。它以**独立子进程**方式被调用，通过 stdin/stdout 管道交换音频数据。

- 许可文本：本包 `LICENSE` 与 `licenses/GPL-3.0.txt`（其余依赖许可文本见 `licenses/`）。
- 对应源码与构建脚本获取方式：见本包根目录 `SOURCE.txt`（FFmpeg n7.1 官方源码归档、gyan 构建脚本仓库与对应版本说明）。
- 闭源商业路线说明：若未来改为闭源授权销售，本组件与 `mutagen`（GPL-2.0+）须按 `docs/commercial-release.md`
  的路线 B 替换/解耦；当前 GPL-3.0 开源路线下收费销售已满足 GPL 合规要求。
- MPL-2.0 提示：Symphonia 0.5.5 为 MPL-2.0（未修改上游文件），许可全文见 `licenses/MPL-2.0.txt`，
  对应 crate 源码归档链接见 `SOURCE.txt`。

## 字体与美术

界面使用 Windows 系统字体，不随仓库分发字体文件。
`native/SaltPlayer.Native/Assets` 与 `web/favicon.svg` 中的图形为本项目自制。
