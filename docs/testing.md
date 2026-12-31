# 测试

## 本地运行

```bash
python tools/run_ci.py --kinds static,unit,contracts,audio,lyrics,sbom,docs,update,performance,a11y --dotnet /path/to/dotnet
```

- `static`：Python 编译检查。
- `unit`：全部 unittest，包括协议、事务、扫描、分页、ReplayGain、备份、诊断、安全、智能歌单规则/迁移/API、冷启动导入边界与 Node.js Web 游标契约。
- `contracts`：把生产 C# 模型与 PlayerService 复制到独立测试项目执行，不启动 WinUI。
- `audio`：`tools/test_audioplay.py`，离线 PCM、fake stream、变异对照，不开真实设备。
- `lyrics`：示例 LRC 解析。
- `sbom`：运行时依赖与许可证清单。
- `docs`：文档非空、无旧 Runtime/占位符、版本一致且关键主题齐全。
- `update`：更新清单、发布者指纹、分离 RSA 签名、进程外作业、原子替换与失败回滚。
- `performance`：10 万首真实 SQLite 夹具上的默认/筛选/智能歌单查询，p95 硬门 500ms；另测 20 条规则栏冷加载（硬门 2s）与宽规则连续 20 页导航（硬门 3s）。1200 首功能夹具仍覆盖分页、排序、收藏过滤与长队列恢复。
- `a11y`：主要控件读屏名称、系统焦点视觉与高对比配色契约。
- `ui`：.NET 10 Release 构建、生成示例曲库、私有桌面启动与截图，不抢用户前台。

## 冷启动回归

```bash
python -m unittest tests.test_startup_imports -v
```

测试在独立子进程和临时 `SALTPLAYER_DATA` 中导入真实启动入口，并实际请求 `/api/bootstrap`；两者都不得把 NumPy、SciPy、Pillow、mutagen、PortAudio 或 imageio-ffmpeg 载入 `sys.modules`。另覆盖扫描封面清理的原签名和延迟代理的属性补丁转发。

2026-11-28 本机使用桌面便携版 Python 实测：修复前热路径端口握手 1.2–1.3 秒，修复后三次为 0.141–0.147 秒；修复后健康检查三次为 0.144–0.231 秒。另有冷文件缓存基线 10.55 秒（`backend.log`）和一次新解释器路径 14.746 秒；这些是单次观测，不当作稳定分位数。

原生壳在端口握手后后台预热音频栈。同一打包 Python 下，端口报告后立即请求首次 `/api/playback` 三次为 0.078/0.003/0.021 秒；等待 1.5 秒后请求为 0.026/0.003/0.003 秒。预热只导入模块，不打开设备。若用户在预热完成的瞬间点击，Python 导入锁仍可能让该次请求短暂等待；这些读数不是整机重启后的冷盘保证。

## 设置持久化回归

```bash
python -m unittest tests.test_native_boot_contract -v
```

2026-11-28 隔离私有桌面复现：初始 `rate=1.0` 曾在新版快速启动后被写成 `0.5`；1.2.3 增加初始化回调抑制和 pre-API 保存拒绝后，同一夹具启动落盘仍为 `rate=1.0`。

## 完整播放队列回归

```bash
python -m unittest tests.test_native_boot_contract -v
```

2026-11-28 本机 1792 首曲库实测：点击“全部歌曲”中的曲目会先补齐当前搜索/排序下的全部分页，再建立队列；9 页加载耗时 0.191–0.290 秒。私有桌面 `queueall` 场景记录 `play-from n=1792` 与 `queue-all count=1792 total=1792`。分页失败时中止起播并提示，不静默截断为第一页 200 首，也不无限重试。

## A–Z 拼音索引回归

```bash
python -m unittest discover -s tests -p "test_native_boot_contract.py" -v
python -m unittest discover -s tests -p "test_index_and_text.py" -v
```

契约锁住：切字母必须同时替换 `_base` 与可见列表；离开歌曲视图统一释放 A–Z 状态；搜索退出字母过滤；审计场景核对字母块计数与成员；首字母忽略前导标点；Big5/Shift_JIS/GBK 歌词按可读性择优解码。

设置自愈回归：

```bash
python -m unittest discover -s tests -p "test_settings_hygiene.py" -v
```

损坏的 `settings.json`（非对象 JSON、错误类型、越界值、不足 10 项的 `eq_gains`）必须回退默认值或逐字段收敛，合法窗口位置保持不变。

## 1.3.0 音频与交互回归

```bash
python -m unittest discover -s tests -p "test_audio_quality_regressions.py" -v
python -m unittest discover -s tests -p "test_web_queue.py" -v
python -m unittest discover -s tests -p "test_cache_hygiene.py" -v
python -m unittest discover -s tests -p "test_playlist_edges.py" -v
```

锁住：多块淡入单调连续且按实际输出率换算；播放中 `configure` 不重启淡入、不重置 EQ/交叉馈电状态；`configure` 用当前输出率并给当前曲目重算 ReplayGain；`play` 把 ReplayGain 交给起播而不是提前改引擎；网页分页行点击先 `fetchAll` 再按 id 定位队列；封面缓存命中刷新 mtime；歌单重命名冲突 409/空名 400；`LIKE` 反斜杠转义。

## 1.4.0 Rust 音频核心回归

```bash
cargo test --release --manifest-path native/salt-audio/Cargo.toml
python -m unittest discover -s tests -p "test_rust_audio_core.py" -v
python tools/test_audioplay.py
```

- Rust 侧 11 条单测：限幅器冷路径逐位延迟、分块不变性、热信号 ceiling 与无平顶、NaN/Inf 净化；打包边界/ties-to-even/24-in-32 对齐；TPDF 抖动范围与无偏；xoshiro 均匀性。
- Python 侧 16 条对照：块链在 EQ / 声像 / 交叉馈电 / RG / 响度 / 淡入 / 限幅各场景与参考实现误差 ≤ 1 ULP（f32）；淡入跨块单调连续；限幅器冷路径逐位相同、热信号 stats 与参考一致；打包不开抖动与 numpy 逐字节一致；抖动统计；Rust 异常时一次性回退并记录 `_rust_note`；`TruePeakLimiter.process` 被替换时块链走 Python 路径（保证旧变异测试仍然有牙）。
- 便携包清单新增 `backend/sp/bin/salt_audio.dll` 必需项；缺少该文件的包在 `verify_portable.py` 直接判失败。
- DLL 未构建时对照用例整类跳过（不把跳过写成通过）；CI 在 Windows 作业里先 `cargo build` 再跑单元测试。

## 1.5.0 原生解码/重采样与接口边界回归

```bash
cargo test --release --manifest-path native/salt-audio/Cargo.toml
python -m unittest discover -s tests -p "test_native_decoder.py" -v
python -m unittest discover -s tests -p "test_cover_pipeline.py" -v
python -m unittest discover -s tests -p "test_api_hardening.py" -v
```

- 解码矩阵：WAV/FLAC/MP3/AAC-M4A/ALAC/Ogg 在原生率与重采样率下帧数精确等于呈现时长（0.6s → ±2 帧）、与 FFmpeg 解码对齐且窗口 SNR 达标（无损同率 ≥100 dB、重采样 ≥60 dB）；AAC 编辑列表尾垫差异不在窗口内。
- 定位：WAV/FLAC/MP3/M4A/ALAC 在 0.234s 处定位与 `ffmpeg -ss` 逐样本对齐；Vorbis 中途定位返回 None（回退 FFmpeg）；坏文件/缺文件返回 None。
- 引擎：`_reader_loop` 原生路径把 `ffmpeg_exe` 换成抛错哨兵仍能完整解码 0.6s FLAC（证明进程内解码）；`_decode` 在 `open_decoder` 返回 None 时回退 FFmpeg 且结果一致；变速 2× 必须走 FFmpeg 滤镜（`open_decoder` 被调用即失败）。
- 探针：六种格式真实采样率/声道/位深/时长；坏文件返回 None；`probe_stream_facts` 原生命中时不调用 `subprocess.run`，回退时解析 ffmpeg 摘要。
- 接口边界：非对象 JSON 根→空请求；`/api/playback`/`/api/settings` 非对象 400；歌单/智能歌单名与歌词/曲库路径类型校验；越界 `track_id` 不写入播放快照。全量 POST 字段类型模糊测试（817 例）无 500。
- 封面：EXIF orientation=6 的 800×400 封面派生为 120×240（摆正后再缩放）；alpha PNG 保持 PNG；小图不放大；坏图回退原图。

## 1.6.0 无缝接龙、响度扫描与歌单导入回归

```bash
cargo test --release --manifest-path native/salt-audio/Cargo.toml
python -m unittest discover -s tests -p "test_gapless_chain.py"
python -m unittest discover -s tests -p "test_loudness_scan.py"
python -m unittest discover -s tests -p "test_m3u_import.py"
```

- 无缝接龙：非整数块分块喂入、不规则块长拉取下输出与手拼参考**逐位相等**且中途无 `'eof'`；单次 6000 帧拉取内前 5000 帧用 A 增益、后 1000 帧切 B 增益；限幅器尾零只在最终 EOF 补一次（总长 = len(A)+len(B)+D）；真读线程接龙与独立解码拼接误差 < 2e-3；A 解码到 EOF 后 40 ms 才到的迟到 `queue_next` 仍能交棒；下一首不存在时本曲 24000 帧完整播完且 `_error` 不被污染；`expect_path` 不匹配的迟到请求不改引擎预挂。
- 真机硬件验收（`SALTPLAYER_SILENCE=1` 静音、真实 WASAPI 共享 96 kHz）：A 2.5 s + B 2.0 s 总墙钟 4.496 s，交接前后 `ended` 未变真、`track_seq` 1→2、`underrun` 增量 0。
- 响度扫描：Rust 测量与 `ffmpeg ebur128=peak=true` 在立体声/单声道/多采样率/粉噪/AAC 下对齐；端到端扫描给出随电平单调变化的增益（10 dB 电平差对应约 10 dB 增益差）与一致专辑增益，`_replaygain_db` 正确读取。
- M3U：UTF-8/GB18030/UTF-16 编码与 BOM、相对路径/`file://`/`#EXTINF`、去重与重名自动加序号；导入接口不提供服务端任意文件读取。

## 1.7.0 CUE 分轨、外部文件拉起、频谱与安装/许可门禁回归

```bash
python tools/test_audioplay.py
python -m unittest discover -s tests -p "test_cue_and_open.py"
python -m unittest discover -s tests -p "test_spectrum_and_space.py"
python -m unittest discover -s tests -p "test_installer_and_commercial.py"
python tools/audit_commercial_licenses.py <便携包目录>
```

- 物理信号标尺：5 段频率分别为 200/400/600/800/1000 Hz 的正弦拼成 10 s FLAC，配 GBK 编码且 `FILE` 故意写成 `album.wav` 的 CUE（测试同名换后缀解析）：扫描后只有 5 首有效 CUE 分轨、原始大文件 `missing=1` 隐藏；重扫 ID 不变；删除 `.cue` 后大文件复活。第 2 轨单播样本与源 `[2s:4s]` 完全一致且主频 400 Hz；段 2 接龙段 3 的输出与源 `[2s:6s]` 连续切片在容差内一致（无缝分轨接龙）。
- 外部文件直开：`/api/open_files` 打开曲库外 FLAC 得到负 ID 临时曲目、幂等同 ID、可直接 `POST /api/native {action:'play'}` 播放出声推进；`.cue` 直接展开 5 轨；第一轨/第二轨 WAV 流主频分别 200/400 Hz；`Range` 206 响应字节与完整流对应切片**逐字节相等**；越界 Range 返回 416。
- 独占空间保护：自检泵测试用前 3 拍 `free_frames()=0` 的假流验证跳过了 3 次取数且环内帧减少量与 `consumed` 严格守恒；`ExclusiveStream.free_frames` 单测覆盖 `buffer-padding` 与下限 0。
- 频谱与安装/许可：频谱 1 kHz 段高于 60 Hz 段、峰值帽 ≥ 柱高、流消失全零、bands 参数夹取；`.iss` 版本同步、无 `UserChoice` 篡改、卸载不清数据目录、扩展名与图标齐全；`build_installer.ps1` 与 `sign_package.ps1` 参数契约一致；许可审计能识别 mutagen GPL 与 ffmpeg `--enable-gpl` 并给出 `--strict-closed-source` 退出码 2/0。

- **1.7.0 打包产物真机验收补充**：CUE 5 分轨 FLAC 在打包后端真 WASAPI（静音旗标）上从第 2 曲连跳第 3、第 4 曲：交棒墙钟 2.002 s / 3.993 s、结束 5.998 s（理论 2/4/6 s），曲目 ID 序列 `[2,3,4]`、交棒 `ended` 不变真；外部 FLAC 负 ID 播放通过。打包版 WinUI 在独立桌面实测：实例 1 带命令行参数启动直接播放；实例 2 带另一文件启动后 **0.42 s** 以退出码 0 自行退出（trace 为空，未进主窗口双开），实例 1 的 trace 中「外部打开」播放记录增至 2 条（命名管道转发成功）。UI 静音审计 36 张截图与全部无障碍契约通过；1.7.0 许可审计实测阻塞项仅 `mutagen`、gyan GPLv3 ffmpeg 与项目 GPL 授权（SciPy 长许可文本中的 GCC 运行库例外不再误判）。

## 验收纪律

- 新行为先写失败测试，再实现。
- 测试使用临时 `SALTPLAYER_DATA`，不接触真实曲库。
- 测试必须命中生产函数；mock 只替代设备、网络或文件选择器。
- 关键判据配变异对照，注坏后必须翻红。
- 通过日志区分「已测」「未测」「环境阻塞」，不把跳过写成通过。
