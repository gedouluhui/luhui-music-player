# 音频

## 播放链

文件 → Rust 原生解码（Symphonia：FLAC/WAV/MP3/AAC-M4A/ALAC/Vorbis）+ 多相 sinc 重采样（不可用/不支持时回退 FFmpeg 子进程）→ Rust 核心 DSP（`salt_dsp_process_block`，纯 Python 参考实现可回退）→ PortAudio 共享输出或手写 WASAPI 独占输出。

共享档使用设备混音率；独占档先协商格式，再按协商结果启动解码。EQ 在独占协商后按实际输出率重建。设备选择优先使用持久化 endpoint ID，热插拔后按 ID 重定位，找不到才回退旧索引/系统默认。独占中途失败时，共享回落使用共享端点索引与混音率；率不同则从当前源位置重启解码，并重新启用共享档真峰限幅器。

## 音质功能

- 十段 EQ、响度均衡、等功率平衡、0.5–4× 变速、淡入、耳机交叉馈送。
- ReplayGain 曲轨/专辑模式、preamp 与峰值余量限制。
- 24 位落 16 位独占容器时使用 TPDF dither。
- 共享档真峰限幅；5.1→立体声按实测真峰预留余量。
- 原生 gapless 预解码与 0–20 秒 equal-power crossfade。

## Bit-perfect

只有独占、同率同位深同声道、无 DSP、无重采样、无量化且未执行内部淡入时才报告 true。源位深、源采样率或源声道数未知时同样报告 false。严格逐位模式关闭 8ms 内部防爆音淡入，也不生成淡出块；若设备周期必须填入生成静音，或 priming、暂停、空输入与半拍尾部由引擎补零，状态会明确翻为非 bit-perfect。普通模式保留淡入时，状态也明确报告非 bit-perfect。

交叉淡化的旧曲尾段与新曲头部分别使用各自 DSP 状态处理，再做 equal-power 混合；已处理前缀不会再次经过新曲 EQ 或限幅器。预解码上限与界面承诺一致，为 20 秒。

## 连续性与即时生效

- 起播淡入按「已走帧数 / 总帧数」跨块推进，长淡入不会在每个设备周期开头归零；帧数在起播时按独占协商后的实际输出率重算。
- 播放中修改音量/平衡/EQ 只更新参数：同一曲线同一输出率不重建双二阶、不重置滤波状态；虚拟扬声器只在开关翻面时清状态。
- 播放中的 `configure` 使用引擎当前实际输出率重算 EQ，并给当前曲目重算 ReplayGain，设置切换即时生效；`play` 在旧曲交叉尾段处理完之后才换上新曲 ReplayGain。
- 独占开流失败回落或中途回落共享时保留实测下混真峰与 ReplayGain；`pos` 统一夹在 `[0, duration]`。

## Rust 核心

`native/salt-audio/` 编译为 `sp/bin/salt_audio.dll`（DSP/限幅/打包无外部依赖；解码引入 Symphonia 0.5，MPL-2.0）：

- **块链**：下混余量 → 十段 RBJ 双二阶（DF2T，f64 状态）→ 等功率声像 → 交叉馈电（f32 量化系数与状态，同参考口径）→ ReplayGain → 响度 AGC → 音量 → 跨块淡入 → 限幅/满刻度裁切。滤波器状态仍由引擎持有经指针传入，`configure` 的同曲线同率不重置、播放中不重启淡入等语义原样保留。
- **限幅器**：完整状态机在 Rust 侧；冷段落（无需压缩）延迟 D 帧后**逐位直通**，分块大小不影响输出；热段落与参考误差 ≤ 1 ULP。
- **打包**：16 位 / 24-in-32 量化与 TPDF 抖动；不开抖动时与 numpy 路径逐字节一致。
- **回退**：DLL 缺失、加载失败、参数异常或 `SALTPLAYER_AUDIO_RS=0` 时自动退回 Python 参考实现；`TruePeakLimiter.process` 被替换时块链改走 Python 路径以便诊断插桩生效。
- **性能**（96 kHz / 480 帧）：整链约 38 µs/块（参考约 160 µs），限幅热信号约 19 µs/块（参考约 485 µs）；热路径缓冲线程内复用，稳态零堆分配。
- **原生解码与重采样**：`src/decode.rs`（Symphonia + `enable_gapless`，M4A 自解析 `elst` 编辑列表）+ `src/resample.rs`（K=128 Kaiser-sinc 多相，L 个相位预计算并逐相位直流归一，按采样率对全局缓存）。实测起播首块 0.1–0.4 ms（ffmpeg 子进程 ~28 ms）、15 s 定位 0.6 ms（ffmpeg ~28 ms）；与 `ffmpeg -ss` 输出逐样本对齐（WAV/FLAC/MP3/AAC-M4A/ALAC 偏差 0 帧，Vorbis 中途定位回退 ffmpeg）。重采样与 aresample 的差异约 −101 dB（仅滚降设计不同）；输出帧数 `round(输入×比率)`，M4A/AAC 严格按编辑列表呈现时长。
- **文件头探针**：`salt_probe_file` 进程内返回真实采样率/声道/位深/时长，m4a 首播不再启动 ffmpeg 摘要；Symphonia 不支持的编码（E-AC3 等）回退 ffmpeg。
- **边界**：设备 IO（共享/独占 WASAPI）不在 Rust 核心内；变速（atempo）、多声道下混、Opus/APE/DSD/WMA 等格式仍走 FFmpeg 子进程；`cargo test` 直跑 16 条原生单测。

## 无缝接龙与响度分析（1.6.0）

- **样本级无缝接龙**：`queue_next` 只登记预挂；读线程到本曲 EOF 时认领下一首并继续向同一个 `_chunks` 喂数据；边界标记与 B 首个非空块在 `_feed` 的同一把 `_cond` 锁中落位（`at = _fed_total`）。` _pull_locked` 按标记切分小段分别过 `_process_block`（各自曲目的 ReplayGain/下混预留生效），过界时在锁内原子更新 `path`/`track_id`/`duration`，`track_seq` 加一，不碰设备流、不返回 `paComplete`、不进入 `'eof'`。EQ、交叉馈电与限幅器状态连续跨曲保留，限幅器延迟 D 只在整条流起点补偿一次、尾补零只在最终 EOF 补一次。
- **认领窗口**：读线程读到文件尾后，只要环内剩余未播缓冲 > 0.25 s 就保持待命（句柄已关、睡眠轮询，暂停时不按余量退出）等待 `queue_next`；环尾余量降到 ≤ 0.25 s 才 `_mark_eof`——多跳预挂（B 播到一半再挂 C）不受墙钟窗口限制。
- **ReplayGain 2.0 响度扫描**：`src/loudness.rs` 实现 K 加权与两级门控（−70 LUFS 绝对门、−10 LU 相对门，400 ms 块 75% 重叠）以及 4× 过采样真峰；`sp/loudness.py` 多线程并发扫描并按连续专辑段合并块功率算精确专辑响度，以 −18 LUFS 参考值折算增益写入 `replaygain_track_gain/peak` 与 `replaygain_album_gain/peak`，不修改原文件标签；已有标签走 `_replaygain_db`（含 preamp、正增益峰值上限 0.98 倍与 ±24 dB 限幅）。

## 1.7.0 独占缓冲保护、频谱与 CUE 分轨

- **独占满缓冲保护**：独占泵每次从环里 `_pull_locked` 之前先查 `st.free_frames()`（`GetBufferSize - GetCurrentPadding`）。`free < period` 时不取数、不投满缓冲、不记 `underruns`，仅计数 `_ex_space_skips`；因此驱动偶发节奏抖动不再触发 `GetBuffer` 失败后的共享回落。无 `free_frames` 方法的旧测试替身走 `free = period` 兼容路径。
- **dB 频谱**：环形缓冲按 `_spec_pos` 展开后再加 Hann 窗做 `rfft`，按窗相干增益归一后换算 dBFS（`[-78,-12]` 映射到 `[0,1]`），快起慢落 + 峰值帽，`not active` 直接返回全零。接口返回 `bands` 与 `peaks`。
- **CUE 分轨**：分轨在 DB 中 `is_cue=1`、`path = <真实路径>#cue=N`、`source_path` 为真实音频；播放时引擎以 `ss = start_offset + pos` 起解，段帧数上限 `seg_frames = round((end_offset - start_offset) * rate)`，段尾复用无缝接龙标记切下一轨。`seek` 同样按段起点与段尾帧上限重开。浏览器 `<audio>` 走 `_stream_cue_segment` 的 WAV 字节 Range 流（Rust 精确解码 + 50 ms 预滚滤波器收敛），任意 `Range` 字节与完整流对应字节逐字节一致。

## 待真机验收

- 44.1/48/96/192 kHz × 16/24 bit × 共享/独占。
- USB 声卡拔出、默认设备切换、独占被其他程序占用。
- 自然结束、队列结束、暂停 35 秒、反复 seek、100 次 play/stop。
- 严格逐位旁路采集与 ReplayGain 误差。
