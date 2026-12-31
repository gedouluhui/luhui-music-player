# salt-audio · Rust 实时 DSP 核心

`sp/bin/salt_audio.dll` 的源码。把原生播放链路里最吃 CPU、最需要确定性的三段放进 Rust：

| 模块 | 文件 | 职责 |
| --- | --- | --- |
| DSP 块链 | `src/dsp.rs` | 单块处理：下混余量 → 十段均衡（RBJ 双二阶，DF2T 级联）→ 等功率平衡 → 虚拟扬声器交叉馈电 → ReplayGain → 响度 AGC → 音量 → 跨块淡入 → 限幅/裁切 |
| 真峰值限幅器 | `src/limiter.rs` | Catmull-Rom 4× 真峰估计、5 ms 前视、linked 声道、0.6 ms 攻击 / 120 ms 释放、冷段落逐位直通、NaN/Inf 净化 |
| 打包 / 抖动 | `src/pack.rs` | 16 位与 24-in-32 整型容器量化、ties-to-even 舍入、非对称整型边界、TPDF 抖动（`src/rng.rs` xoshiro256**，线程局部 RNG） |

**零第三方依赖**：只用 `std`；离线可构建，产物约 260 KB，无额外 DLL 依赖。

## 构建与测试

```powershell
cargo test --release --manifest-path native/salt-audio/Cargo.toml
cargo build --release --manifest-path native/salt-audio/Cargo.toml
Copy-Item native/salt-audio/target/release/salt_audio.dll sp/bin/salt_audio.dll -Force
```

- 工具链：Rust 1.77+（开发机 1.101，`x86_64-pc-windows-gnu` 自包含链接即可，无需 MSVC；
  MSVC 宿主同样能编出 `salt_audio.dll`）。
- 源码路径含非 ASCII 字符（如中文目录）时，mingw 链接器可能无法写产物；
  用 `--target-dir C:\some\ascii\path` 或把 `CARGO_TARGET_DIR` 指到纯 ASCII 路径即可。
- `sp/bin/salt_audio.dll` 入库随源码分发：没有 Rust 工具链的用户/便携包也能直接用；
  修改 Rust 源码后必须重新构建并提交该 DLL。

## C ABI（`src/lib.rs`）

| 符号 | 用途 |
| --- | --- |
| `salt_audio_version()` | 版本字符串（静态存储） |
| `salt_limiter_new / free / process / stats / latency` | 限幅器状态机（不透明句柄） |
| `salt_dsp_process_block(cfg, src, dst, frames, ch)` | 完整 DSP 块链；`src == dst` 允许 |
| `salt_pack_pcm_f64(src, samples, bits, container, dither, dst, cap)` | 整型容器打包 + TPDF 抖动 |

Python 侧封装在 `sp/audio_rs.py`，由 `sp/audioplay.py::_process_block`、`sp/limiter.py`、
`sp/wasapi.py::frames_to_device` 调用。滤波器状态由 Python 引擎持有并经指针传入，
因此 `configure` 的「同曲线同率不重置状态」语义、白盒自检与冷路径逐位直通都与参考实现同源。

## 与 Python 参考实现的数值约定

Python 实现（`NativeEngine._process_block_py` 与 `TruePeakLimiter` 的纯 Python 分支）仍是
**可执行的规范**：

- 冷段落（无需限幅）延迟 D 帧后**逐位相同**；分块大小不影响输出（Rust 单测与 Python 回归双重覆盖）。
- 热段落（触发限幅）与参考实现误差 ≤ 1 ULP（f32）：`_tp_new` 立方插值按参考实现的 f32
  运算顺序计算，平滑递推、增益量化、输出乘法口径一致。
- 打包不开抖动时与 numpy 路径逐字节一致；抖动开启时分布一致（TPDF，网格点 ±1 LSB，
  无直流偏置）。
- 关闭方式：`SALTPLAYER_AUDIO_RS=0` 纯 Python 回退；`SALTPLAYER_AUDIO_RS_DLL=<path>`
  覆盖 DLL 路径。DLL 缺失或加载失败时自动回退，功能不受影响。

## 实测（2026-12-31，本机 96 kHz / 480 帧块）

| 场景 | Python 参考 | Rust 核心 | 加速 |
| --- | --- | --- | --- |
| 限幅器（热信号触发压缩） | ~485 µs/块 | ~19 µs/块 | ~25× |
| 整链（4 段 EQ + 交叉馈电 + RG + 声像 + 限幅） | ~160 µs/块 | ~38 µs/块 | ~4.2× |
| 整链（EQ + 交叉馈电，无限幅） | ~66 µs/块 | ~24 µs/块 | ~2.8× |

实时回调里不再走 SciPy/NumPy、不逐样本跑 Python 循环；热路径缓冲区在线程内复用，
稳态下每块无堆分配。数值上整条链内部为 f64（参考实现 EQ 后为 f64、无限幅路径部分为 f32），
定位与参考实现一致或更精细。

## 设计边界

- **不**接管设备 IO：共享/独占 WASAPI 仍由 `sp/wasapi.py`（事件驱动独占流）负责；
- **不**接管解码：FFmpeg 子进程（256 抽头 / 24 相位 / cutoff 0.98 重采样）仍由
  `sp/audioplay.py` 的读线程负责；
- 不改 DSP 的行为契约（只做等价加速与精度对齐），因此没有引入新的 UI 设置。
