# salt-audio · Rust 音频核心

`sp/bin/salt_audio.dll` 的源码。原生播放链路里最需要确定性、最吃 CPU 的部分都在这里：

| 模块 | 文件 | 职责 |
| --- | --- | --- |
| 原生解码 | `src/decode.rs` | Symphonia 0.5 进程内解码 FLAC/WAV/MP3/AAC(M4A)/ALAC/Vorbis；`enable_gapless` + 自解析 MP4 `elst` 编辑列表；`SeekMode::Accurate` 样本级定位；`salt_probe_file` 文件头探针 |
| 重采样 | `src/resample.rs` | 多相 Kaiser-sinc（K=128、β=10、cutoff 0.96）：按 `dst/src=L/M` 预计算 L 相位权重、逐相位直流归一、按采样率对全局缓存；相位 >2048 拒绝并回退 FFmpeg |
| DSP 块链 | `src/dsp.rs` | 下混余量 → 十段 RBJ 双二阶（DF2T）→ 等功率平衡 → 虚拟扬声器交叉馈电 → ReplayGain → 响度 AGC → 音量 → 跨块淡入 → 限幅/裁切 |
| 真峰值限幅器 | `src/limiter.rs` | Catmull-Rom 4× 真峰、5 ms 前视、linked 声道、0.6 ms/120 ms 平滑、冷段落逐位直通、NaN/Inf 净化 |
| 打包 / 抖动 | `src/pack.rs` | 16 位与 24-in-32 量化、ties-to-even、非对称边界、TPDF 抖动（`src/rng.rs` xoshiro256** 线程局部 RNG） |
| 响度/真峰 | `src/loudness.rs` | BS.1770 K 加权与两级门控（-70 LUFS / -10 LU）、4× 多相 Kaiser-sinc 真峰、导出 100 ms 块功率供专辑合并 |

**依赖**：DSP / 限幅 / 打包 / 重采样只用 `std`，无外部依赖；解码引入 `symphonia 0.5.5`
（MPL-2.0）及其少量 MIT/Apache/BSD 传递依赖（见仓库 `THIRD_PARTY_NOTICES.md`）。
产物约 1.8 MB，无额外 DLL 依赖（`x86_64-pc-windows-gnu` 自包含链接）。

## 构建与测试

```bat
cargo test --release --manifest-path native\salt-audio\Cargo.toml
cargo build --release --manifest-path native\salt-audio\Cargo.toml
copy native\salt-audio\target\release\salt_audio.dll sp\bin\salt_audio.dll
```

- 工具链：Rust 1.77+（开发机 1.101，`x86_64-pc-windows-gnu` 自包含链接即可，无需 MSVC；
  MSVC 宿主同样能编出 `salt_audio.dll`）。
- 源码路径含非 ASCII 字符（如中文目录）时，mingw 链接器可能无法写产物；
  用 `--target-dir C://some//ascii//path` 或把 `CARGO_TARGET_DIR` 指到纯 ASCII 路径即可。
- `sp/bin/salt_audio.dll` 入库随源码分发：没有 Rust 工具链的用户/便携包也能直接用；
  修改 Rust 源码后必须重新构建并提交该 DLL。CI 两个作业都会先 `cargo build` + `cargo test`。
- 依赖拉取：仓库不强制镜像；国内网络可在 `~/.cargo/config.toml` 配 `rsproxy.cn` 稀疏索引。

## C ABI（`src/lib.rs`）

| 符号 | 用途 |
| --- | --- |
| `salt_audio_version()` | 版本字符串（静态存储） |
| `salt_limiter_new / free / process / stats / latency` | 限幅器状态机（不透明句柄） |
| `salt_dsp_process_block(cfg, src, dst, frames, ch)` | 完整 DSP 块链；`src == dst` 允许 |
| `salt_pack_pcm_f64(src, samples, bits, container, dither, dst, cap)` | 整型容器打包 + TPDF 抖动 |
| `salt_dec_open / read / info / last_error / free` | 进程内解码器（目标采样率/声道，float32 交织） |
| `salt_probe_file(path, out)` | 文件头/首包流事实（采样率/声道/位深/时长） |
| `salt_loudness_scan(path, out, blocks, cap)` | BS.1770 响度 + 4× 真峰 + 块功率序列（ReplayGain 扫描） |

Python 侧封装在 `sp/audio_rs.py`，由 `sp/audioplay.py`（`_process_block`、`_decode`、`_reader_loop`）、
`sp/limiter.py`、`sp/wasapi.py`、`sp/metadata.py` 调用。滤波器状态由 Python 引擎持有并经指针传入，
`configure` 的「同曲线同率不重置状态」语义、白盒自检与冷路径逐位直通都与参考实现同源。

## 与 Python 参考实现 / FFmpeg 的数值约定

- **DSP/限幅**：冷段落延迟 D 帧后逐位相同；分块大小不影响输出；热段落与参考实现误差 ≤ 1 ULP(f32)。
- **打包**：不开抖动时与 numpy 路径逐字节一致；抖动为 TPDF（网格点 ±1 LSB、无直流偏置）。
- **解码**：同率透传与 FFmpeg 解码逐位一致（无损）/ 误差 ≤ −118 dB（MP3 等有损解码器实现差异）；
  重采样与 FFmpeg `aresample` 的差异约 −101 dB（滤波器滚降设计不同）；帧数 `round(输入×比率)`；
  AAC-M4A 按编辑列表呈现时长精确裁剪，Vorbis 中途定位明确回退 FFmpeg。
- **回退**：DLL 缺失、格式不支持、多声道源、变速、坏文件或任一调用异常 → Python 侧自动回退
  FFmpeg 子进程与纯 Python 参考实现；`SALTPLAYER_AUDIO_RS=0` 可整体关闭 Rust 核心；
  `SALTPLAYER_AUDIO_RS_DLL` 可覆盖 DLL 路径。

## 实测（2026-12-31，本机 96 kHz / 480 帧块）

| 场景 | Python 参考 | Rust 核心 | 对比 |
| --- | --- | --- | --- |
| 限幅器热信号 | ~485 µs/块 | ~19 µs/块 | ~25× |
| 整链（4 段 EQ+交叉馈电+RG+声像+限幅） | ~160 µs/块 | ~38 µs/块 | ~4.2× |
| FLAC 起播首块 | — | 0.1–0.4 ms | ffmpeg 子进程 ~28 ms（约 70–280×） |
| FLAC 15 s 处定位 | — | 0.6 ms | ffmpeg 子进程 ~28 ms（约 47×） |
| 30 s FLAC 全解码（44.1k 同率） | — | ~10 ms | ffmpeg 子进程 ~60 ms（约 6×） |
| 30 s FLAC 44.1k→96k（重采样） | — | ~0.40 s | 实时余量 75×；ffmpeg ~0.10 s |

## 设计边界

- **不**接管设备 IO：共享/独占 WASAPI 仍由 `sp/wasapi.py`（事件驱动独占流）负责；
- 变速（atempo）、多声道下混、Opus/APE/DSD/WMA 等仍由 FFmpeg 子进程负责；
- 不改 DSP 的行为契约（只做等价加速与精度对齐），因此没有引入新的 UI 设置。
