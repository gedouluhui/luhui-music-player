# Changelog

所有显著变更记录在此。版本遵循 SemVer。

## [1.7.1] - 2027-01-01

### 可靠性（Rust FFI 崩溃隔离）
- `salt_audio.dll` 移除 release `panic = "abort"`，恢复 unwind 并在全部 12 个既有 C ABI 导出 + 新增区间响度导出上统一 `ffi_guard`（`catch_unwind` + 单行紧凑 panic hook）：损坏/畸形媒体触发 Symphonia 或内部代码 panic 时只返回错误码并走既有 FFmpeg 回退，绝不直接终止整个播放器进程。
- 新增 Rust 单测覆盖 panic 拦截恢复与空指针参数安全返回。

### 音质功能（CUE 分轨 ReplayGain 2.0）
- 原生响度核心新增 `salt_loudness_scan_range` / `measure_file_range`：精确 seek + 250 ms K 加权预滚（预滚只推进滤波器不进积分功率与真峰），输出严格限定 `[start_offset, end_offset)`。
- 后台响度扫描不再排除 `is_cue=1` 虚拟分轨：逐曲精确测量分轨区间写入 `replaygain_track_gain/peak`，同一 CUE 的分轨合并 100ms 块功率做 BS.1770 双门控写入统一 `replaygain_album_gain/peak`（与 foobar2000 的 track+album gain 口径一致）。原生不支持的分轨编码宁可跳过也不拿整轨响度冒充。
- 实测 Rust 区间 LUFS 与 ffmpeg `atrim` 精确采样帧裁剪结果误差 < 0.05 LU（区间边界非整秒亦验证）。

### 商业合规（许可文本与源码获取随包交付）
- 新增 `licenses/` 标准许可全文目录（MPL-2.0、GPL-2.0、GPL-3.0、MIT、BSD-2/3-Clause、Apache-2.0、Zlib、ISC、Python PSF）与根目录 `SOURCE.txt`（本项目精确 commit 获取方式、Symphonia 全部 crate 固定版本源码归档 URL、FFmpeg n7.1 源码与 gyan 构建脚本来源），随便携包与 Inno Setup 安装包分发并纳入 `manifest.json` SHA256 校验与 `portable.REQUIRED`。
- 修正 `THIRD_PARTY_NOTICES.md` 中 FFmpeg 许可描述为实测 GPLv3 构建事实（原「LGPL 2.1+ 或 GPL 2+」模板话术已替换为精确构建与源码链接说明）。

## [1.7.0] - 2027-01-01

面向「能直接卖钱的商业桌面播放器」的四项硬能力升级（1.6.0 的真无缝接龙、ReplayGain 2.0 扫描、M3U 导入、413 排干全部保留）。

### 独占输出空间保护与原生频谱呈现

- **独占 WASAPI 满缓冲保护**：新增 `ExclusiveStream.free_frames()`（`GetBufferSize - GetCurrentPadding`），独占事件泵在每次 `_pull_locked` 取数前先检查设备缓冲是否有至少一个周期的空位；满缓冲时只跳过本拍取数（不记丢帧、不推进时钟、不先拉后丢），杜绝驱动偶发调度差异导致 `GetBuffer` 撞满抛错、进而把独占误判为「投递异常」回落到共享档。自检新增「满空间跳过时环内减少量与 consumed 严格守恒」断言；`tools/test_audioplay.py` 同时验证了无 `free_frames` 的旧测试替身完全不受影响。
- **频谱升级（dB 标定 + 峰值保持）**：旧实现直接把环形缓冲未展开加 Hann 窗、按 mean/400 线性映射。现先按 `_spec_pos` 展开成连续时序再做 FFT，按窗函数相干增益归一到真实正弦幅值并换算 dBFS 映射到 `[-78, -12]` → `[0,1]`，配快起慢落平滑与峰值帽；暂停/流不在场立即精确归零；`/api/native/spectrum` 同时返回 `bands` 与 `peaks`（网页端沿用 `bands` 不变）。
- **WinUI 原生频谱条**：此前后端一直算频谱，但原生壳完全没画。现在播放条质量徽标旁新增 `SpectrumCanvas`（24 根圆角柱 + 峰值帽，使用主题 Accent 色，65 ms 刷新、拖动无阻塞；暂停后平滑收零即停表，空闲零 HTTP 请求）。

### CUE 整轨分轨（含分轨间样本级无缝）

- 新增 `sp/cue.py`：支持 GBK/GB18030/UTF-8(BOM)/UTF-16 与 `CHARSET` 指令，引号内 `""` 转义，`mm:ss:ff`（75 帧/秒）精确换算，`INDEX 01` 分轨点、`INDEX 00` 预读跳过、多 `FILE` 分文件映射、非 AUDIO 轨（数据轨）跳过、曲目 `PERFORMER` 覆盖专辑 `PERFORMER`。针对国内无损库最常见情况——CUE 里 `FILE "album.wav"` 而磁盘实为 `album.flac`/`album.ape`——自动按同名换后缀解析。
- **数据库增量迁移（不改 `user_version`，走既有 `_MIGRATIONS`）**：新增 `is_cue / source_path / cue_path / start_offset / end_offset` 列并纳入 `TRACK_COLUMNS`；`db.audio_file_path(t)` 统一取真实音频路径。分轨 `path` 用稳定的 `<真实路径>#cue=N` 合成唯一键（跨重扫 ID 不变，歌单/收藏引用不漂移），真实路径在 `source_path`。
- **扫描器集成**：存在有效 CUE 时展开为分轨入库，把被覆盖的原始整轨大文件标 `missing=1`（非删除、列表不显示）；删除 CUE 后重扫大文件自动复活；CUE 解析失败则原大文件照常显示不丢歌。增量扫描按 `.cue` 自身的 mtime/size 跳过未变化项（纯 SQL 恢复清单）。新增 `audio_file_path` 对播放/暂停/继续/拖动/下一首/预挂/流事实/下混真峰的 `track_mismatch` 校验全部使用真实路径（修复分轨 seek/pause 因合成 path 比对失败被忽略的问题）。
- **分轨精确区间播放与无缝接龙**：引擎 `play`/`queue_next` 增加 `start_offset`/`end_offset`（段内 `pos` 从 0 计、时长为分轨时长）；原生解码按剩余段帧数截断读取，FFmpeg 路径同时加 `-t` 与 Python 精确切帧；段 EOF 后接入既有单写者无缝驱动——同一专辑相邻分轨 PCM 严格连续（测试验证拼接波形等于源 FLAC `[2s:6s]` 连续切片）；段内 `seek` 按 `start_offset+pos` 重开并受段尾帧上限保护；跨段交棒同步更新段偏移使后续 seek 仍正确。
- **浏览器档也能播 CUE 并精确拖动**：`/api/stream/<id>` 对分轨输出 16-bit PCM WAV（44 字节 RIFF 头带精确长度）并支持 HTTP `Range`（206/`Content-Range`/416）。优先走 Rust 原生解码按帧产出并加 50 ms 预滚（不越过段首）让重采样 FIR 滤波器收敛，保证任意 Range 返回的字节与完整流对应字节**逐字节相等**（修掉 FFmpeg `-ss` 输入快搜落在 FLAC seek 点差 200 样本的问题）；不支持的容器回退 `ffmpeg -i ... -ss ...` 输出侧精确截断。

### 曲库外文件直接打开、双击关联与单实例拉起

- 新增 `POST /api/open_files`（`paths` 数组或单个 `path`）：支持音频文件、`.cue`（自动展开分轨）、本地 `.m3u/.m3u8`（播放匹配曲目而不静默新建永久歌单）与文件夹（枚举直接子项音频/CUE）。已在曲库的路径复用曲库 `track`；不在曲库的音频登记为**会话级临时曲目**（`db.register_adhoc_track` 负 ID，内存字典，不进 `tracks` 表、不受扫描影响、不污染永久曲库，同路径幂等复用同一 ID）；队列 `meta` JSON 与 `tracks_by_ids` 支持负 ID，重启后自动消失。`/api/track/`、`/api/stream/`、`/api/cover` 均支持负 ID。
- **单实例文件参数转发（`Services/InstanceBridge.cs`）**：此前第二次双击只触发 `Activate` 事件激活窗口，**命令行里的文件路径被直接丢弃**。现在第二次实例先通过 `NamedPipeClientStream`（`CurrentUserOnly` ACL，禁止其他 Windows 用户注入）把文件路径 JSON 发给首实例并关闭管道，再触发激活事件；首实例后台管道服务收到后切到 UI 线程调 `QueueExternalOpen`（首启带参数时在 boot 完成后自动播放）。`MainWindow` 收到后经 `/api/open_files` 解析再 `PlayerService.PlayFromAsync` 直接播放（临时曲目 `PlayerService` 原有 `track_id` 控制路径原生兼容负 ID）。

### 商业安装包、许可审计与文档

- 新增 `packaging/installer.iss`（Inno Setup 6）：按用户安装免管理员（`{localappdata}\Programs\LuHuiMusic`），开始菜单/可选桌面快捷方式，官方 `Capabilities` + `RegisteredApplications` + `OpenWithProgids` 注册（支持音频扩展与 `.cue/.m3u/.m3u8`，**不碰 `UserChoice` 哈希**），打包附 `LICENSE` 与 `THIRD_PARTY_NOTICES.md`，卸载只清程序目录、保留用户曲库配置。
- 新增 `packaging/build_installer.ps1`：自动取版本、构建并 `verify_portable` 校验便携包、定位 `ISCC.exe` 编译安装器、可选 PFX 证书签名（对齐 `sign_package.ps1` 的 `CertificatePath`/`Files` 参数）并输出 SHA256。
- 新增 `tools/audit_commercial_licenses.py`：实测扫描打包 `.dist-info` 许可、ffmpeg `-version` 编译配置与 `Cargo.lock` 依赖，输出 JSON/Markdown 报告并区分「GPLv3 下收费销售可行」与「闭源阻塞项」，`--strict-closed-source` 可作闭源 CI 门禁。
- 新增 `docs/commercial-release.md`：写清 GPL-3.0 收费销售义务（提供对应源码、无 DRM/额外限制）、FFmpeg gyan 构建实测为 GPLv3、Symphonia MPL-2.0 闭源规则；闭源卖授权码的三项明确替换点（`mutagen` GPL-2.0+、FFmpeg GPLv3 换 LGPL 构建或不预装改用户自装、自有代码改授权）以及商业签名/SmartScreen 说明。
- 新增测试：`test_cue_and_open.py`（5 组，用 5 段不同频率正弦拼接的 FLAC 校验每一轨真实频率与字节级 Range 一致）、`test_spectrum_and_space.py`（3 条）、`test_installer_and_commercial.py`（8 条）。

## [1.6.0] - 2027-01-01

### 引擎内样本级无缝接龙（真 gapless）

- 此前 `gapless=True` 只做「预解码下一首头部」：曲尾 `_pull_locked` 结算 `_ended=True`（共享档回调随之返回 `paComplete` 停掉 PortAudio 流），前端再轮询发现 ended 后发 HTTP `play` 重开流、清环形、重挂 250 ms 灌数闸门——每首歌之间仍有数百毫秒死寂。
- 现在由引擎自身完成跨曲交接（`NativeEngine.queue_next` + 单写者读线程接龙）：
  - **同一输出流、同一环形、同一解码驱动**：读线程读到本曲 EOF 时认领预挂的下一首，直接把 B 的 PCM 接着喂进同一个 `_chunks`（原生解码进程内秒开，无 ffmpeg 冷启动；不支持格式回退 ffmpeg 仍同环接续）。
  - **帧流原子边界标记**：标记与 B 的首个非空 PCM 块在 `_feed` 的同一把 `_cond` 锁里落位（`at = _fed_total`），`_pull_locked` 按标记分段取数——每段只过本曲的 ReplayGain / 下混预留 DSP，越过标记时在锁内原子切换曲目身份（`path` / `track_id` / `duration` / `_track_seq` 递增）并继续取下一首，回调不返回 `paComplete`、流不停、不重挂 priming。
  - **滤波器状态连续跨曲**：EQ 二阶节、交叉馈电延时线与限幅器状态不在边界清零；限幅器延迟 D 帧只在整条流起点补偿一次、尾补零也只在最终 EOF 补一次。
  - **短歌/快解码竞态的认领窗口**：进程内解码一首 FLAC 只要几毫秒，小歌可能连同下一首一起装进环里、提前到解码 EOF；读线程在解码到 EOF 后按**环内剩余未播缓冲**待命（解码句柄与 ffmpeg 子进程均已关闭，纯睡眠轮询）——只要未播余量 > 0.25 s 就持续等待下一份预挂（暂停时不按余量退出），余量见底才 `_mark_eof`，保证多跳接龙在 B 播到跟前再预挂 C 也能接上；读线程已退出时 `queue_next` 如实回 `fallback`。
  - **兜底与防护**：`crossfade_sec > 0`、变速 ≠ 1、独占输出格式/位深/抖动不一致、流未活动时 `queue_next` 如实返回 `fallback` 并走原 ended→play 路径；`expect_path` 拒绝乱序迟到的旧 `queue_next` 污染新曲预挂；手动 `play`/`stop`/`seek` 清理旧标记；下一首损坏/打不开时**本曲尾巴照常完整播完**再正常 ended。
  - **两端控制面接入**：`web/app.js` 与 WinUI `PlayerService` 识别 `track_seq` 跳变后只同步曲目索引/歌名/封面/歌词/历史，**不重发 `play`**；支持 `one_loop` 单曲无缝循环与队列/模式变更自愈重挂。
  - 真机实测（本机 WASAPI 共享 96 kHz，`SALTPLAYER_SILENCE=1` 静音验收）：A(2.5 s) 接 B(2.0 s) 全程总耗时 **4.496 s**（理论 4.500 s），交接时 `ended` 全程 False、`playing` 全程 True、underrun 增量 **0**。

### ReplayGain 2.0 响度与真峰扫描（原生 Rust）

- 新增 `native/salt-audio/src/loudness.rs`（FFI `salt_loudness_scan`）：
  - ITU-R BS.1770-4 K 加权（预畸变双线性变换按实际采样率现算系数，与 libebur128 同式），400 ms 块 / 75% 重叠，绝对门 −70 LUFS + 相对门 −10 LU；环绕权重 1.41、LFE 权重 0；
  - 4× 多相 Kaiser-sinc（48 抽头/相、连续滑窗 SIMD 点积）真峰测量，叠加原始样本幅值；
  - 导出 100 ms 块加权功率序列供 Python 侧合并计算**精确整专辑响度**（非曲目增益简单平均）；全流式内存、ctypes 释放 GIL。
- 对表 `ffmpeg ebur128=peak=true`：无损/重采样/多采样率/单声道/5.1 积分响度误差 **0.003–0.02 LU**，无损真峰误差 < 0.05 dB；4 worker 聚合吞吐约 **274× 实时**。
- 新增 `sp/loudness.py` 后台任务管理器（有界提交队列、`RLock` 防自死锁、可取消、边扫边写库）：默认只扫缺增益曲目，`force=True` 全量重算；原生不支持的格式自动回退 ffmpeg `ebur128`（`downmix.measure`）。参考响度 −18 LUFS（ReplayGain 2.0）。
- **只写数据库 `replaygain_track_gain/peak`、`replaygain_album_gain/peak` 列，不修改音频文件标签**；复用 `_replaygain_db` 的 preamp、正增益峰值上限与 ±24 dB 限幅。
- 新接口：`GET /api/replaygain/scan`、`POST /api/replaygain/scan`（`ids`/`force`/`workers`）、`POST /api/replaygain/cancel`。首次分析完成若 ReplayGain 为 `off` 自动切到 `track`（界面提示可改）。WinUI ReplayGain 组新增「响度分析」行（进度 + 取消按钮），网页设置新增 ReplayGain 模式下拉与「分析响度」按钮（此前网页无 ReplayGain 开关）。

### M3U / M3U8 歌单导入

- 新增 `POST /api/playlists/import`：编码自动识别（UTF-8 BOM / UTF-16 BOM / UTF-8 / GB18030），支持 `#EXTINF`、相对路径按 `base_dir` 字符串还原、`file://` 解码、引号包裹路径，忽略 `#EXT-X-` 指令与远程 HLS 地址。
- 匹配优先级：精确路径（Windows 大小写不敏感）→ 文件名（多候选按艺人/时长 ±3.5 s 收敛）→ `EXTINF` 艺人+标题+时长；同名且时长对不上宁可报未匹配；按 `playlist_items` 主键去重并报告重复数；重名自动加 `(2)`。
- **安全边界**：只接收客户端上传的 `content` / `data_b64`（上限 8 MB），不接受服务端路径、**从不打开歌单里列出的文件**；WinUI 客户端读字节上传。
- UI：WinUI 侧栏歌单标题旁新增导入按钮；网页侧栏歌单标题旁新增导入按钮，歌单右键菜单新增「从 m3u 文件导入歌单…」（浏览器端 UTF-8 fatal 失败后回退 GB18030 解码）。

### 工程与杂项

- 网页「音频引擎」下拉原生档文案更新为「Rust 解码/DSP → WASAPI」。
- 修复 HTTP 超限请求体（> 4 MB）返回 413 时被 TCP RST 冲掉导致客户端收到 10053 连接中止的问题：发送 413 前限时排干已声明正文（上限 32 MB）并显式带 `Connection: close`（`test_api_hardening.py` 新增真实 HTTP 回归）。
- 新增回归：`test_gapless_chain.py`（9 条）、`test_m3u_import.py`（5 条）、`test_loudness_scan.py`（Rust 对表 + 扫描入库与 `_replaygain_db` 生效）；`test_review_fixes.py` 静态检查目标更新到重构后的 `_read_one_track`。Rust 单测 18 条全过。

## [1.5.0] - 2026-12-31

### Rust 原生解码与重采样

- 新增进程内解码器（Symphonia 0.5，纯 Rust）：FLAC / WAV / MP3 / AAC(M4A) / ALAC / Ogg Vorbis 在 `salt_audio.dll` 内直接解码，不再为每首歌/每次拖动启动 ffmpeg 子进程。
  - 起播首块：FLAC 约 0.1–0.4 ms（ffmpeg 子进程约 28 ms）；15 s 处定位约 0.6 ms（ffmpeg 约 28 ms）；整轨解码 30 s FLAC 44.1k 约 10 ms（ffmpeg 约 60 ms）。
  - 精确 gapless：`FormatOptions.enable_gapless` 裁剪 MP3 (LAME/Xing) 延迟/尾垫；M4A/AAC 自解析 `moov/trak/edts/elst` 编辑列表（media_time/segment_duration）对齐呈现时长，AAC 不再带 1024 帧前导静音。
  - 样本级定位：`SeekMode::Accurate` + 按实际落点丢帧，与 `ffmpeg -ss` 输出逐样本对齐（WAV/FLAC/MP3/M4A/ALAC 实测偏差 0 帧）；Vorbis 中途定位明确回退 FFmpeg（Symphonia 0.5 缺预滚状态）。
  - 声道：单声道→立体声按 FFmpeg 同口径乘 1/√2；多声道源（>2）仍交 FFmpeg 做下混（保持下混真峰口径）。
  - 仅常速（速度≠1）、DLL 不可用、格式不支持（Opus/APE/DSD/WMA 等）或损坏文件自动回退 FFmpeg 子进程；`_reader_loop` 原生路径完全不调用 `ffmpeg.exe`。
- 新增多相 Kaiser-sinc 重采样（`src/resample.rs`）：按 `dst/src = L/M` 约分后预计算 L 个相位权重并逐相位直流归一到 1，K=128 / β=10 / cutoff 0.96，阻带混叠抑制约 −100 dB；相位表按采样率对全局缓存。44.1↔48/96/192k 实测与 ffmpeg aresample 误差约 −101 dB（仅滤波器滚降差异），输出帧数 `round(输入×比率)`；非标准怪异采样率（约分相位 >2048）明确回退 FFmpeg。
- 新增 `salt_probe_file`：进程内读文件头/首包返回真实采样率/声道/位深/时长；`metadata.probe_stream_facts` 优先使用（m4a 首播省掉一次 ffmpeg 启动），E-AC3 等 Symphonia 不支持的编码回退 ffmpeg 摘要。
- 工程：`sp/audio_rs.py` 增加 `NativeDecoder` 与 `probe_file`；`audioplay._decode`（预览/预解码下一首）与 `_reader_loop` 接入原生快速路径，失败自动回退；`tests/test_native_decoder.py` 10 条对照（格式/重采样/定位/无 ffmpeg 解码/回退/变速仍走 ffmpeg）。
- 依赖与许可：引入 Symphonia 0.5.5（MPL-2.0）及少量 MIT/Apache/BSD 传递依赖；`THIRD_PARTY_NOTICES.md` 已补 Rust 组件清单；DSP/限幅/打包核心仍无外部依赖。

### 封面派生画质

- 封面缩略图（list/thumb/art/full）缩放由 BILINEAR 升级为 LANCZOS（`reducing_gap=3.0` 保持两步降采样速度），并先按 EXIF Orientation 摆正再缩放；带旋转标记的手机封面不再横躺，边缘更锐利。

### 接口健壮性与界面

- 修复接口层畸形输入触发 500 的一类问题：非对象 JSON 根（`null`/`[]`/`123`/`"str"`）按空请求处理；`/api/playback`、`/api/settings` 对非对象字段返回 400；歌单/智能歌单名、歌词路径、曲库路径必须为字符串（否则 400）；越界数值（32 字节大整数/1e308）与 SQLite 64 位溢出统一回 400 而非 500；`playback.report` 拒绝越界 `track_id`。
- 原生壳「关于」音频引擎说明更新为「Rust 原生解码/DSP → WASAPI · ffmpeg 回退」；README 同步新能力与性能数据。
- 新增回归：`tests/test_api_hardening.py`、`tests/test_cover_pipeline.py`，并扩充解码器/探测对照矩阵。

## [1.4.0] - 2026-12-31

### Rust 音频核心

- 新增 `native/salt-audio/`（Rust 1.101，零第三方依赖，~260 KB `salt_audio.dll`），把实时链路三段最吃 CPU 的逻辑迁到原生代码：
  - **DSP 块链**（`salt_dsp_process_block`）：下混余量 → 十段 RBJ 双二阶均衡（DF2T 级联，立体声快路径）→ 等功率声像 → 虚拟扬声器交叉馈电 → ReplayGain → 响度 AGC → 音量 → 跨块淡入 → 限幅/裁切；
  - **真峰值前视限幅器**（`salt_limiter_*`）：Catmull-Rom 4× 真峰、5 ms 前视、linked 声道、0.6 ms/120 ms 平滑、冷段落逐位直通、NaN/Inf 净化；
  - **整型容器打包**（`salt_pack_pcm_f64`）：16 位与 24-in-32、ties-to-even 舍入、非对称边界、TPDF 抖动（xoshiro256** 线程局部 RNG）。
- 实测 96 kHz / 480 帧块：整链（4 段 EQ + 交叉馈电 + RG + 声像 + 限幅）约 38 µs（Python 参考约 160 µs，~4.2×）；限幅器热信号约 19 µs（参考约 485 µs，~25×）；实时热路径线程内复用缓冲，稳态零堆分配。
- 数值与 Python 参考实现对齐：冷限幅路径与打包不开抖动时逐位相同；热信号限幅、整链与参考误差 ≤ 1 ULP（f32）。A/B 对照、分块不变性、抖动统计与回退路径均有回归测试（`tests/test_rust_audio_core.py` 16 条）。
- `sp/audio_rs.py` 负责 DLL 加载（`sp/bin/salt_audio.dll`、`SALTPLAYER_AUDIO_RS_DLL` 覆盖、`SALTPLAYER_AUDIO_RS=0` 关闭）；缺失或异常时自动退回纯 Python 参考实现并记录 `_rust_note`。`TruePeakLimiter.process` 被替换（诊断/变异）时块链自动走 Python 路径，保证插桩生效。
- 便携包清单把 `backend/sp/bin/salt_audio.dll` 列为必需文件；CI 两个作业均先构建 Rust 核心再跑测试。
- 文档：新增 `native/salt-audio/README.md`，更新音频/架构/测试/发布文档与 README。

## [1.3.0] - 2026-12-31

### 音质与音效

- 修复长淡入被切成一串锯齿：淡入斜坡改为按「已走完帧数 / 总帧数」连续推进，不再每个音频块从 0 重爬；多块淡入采样级连续。
- 修复独占跟随源时 EQ 频点错位：播放中调音量/均衡时，`configure` 改用引擎当前真实输出率重算 EQ，而不是共享混音率（44.1k 设备不再按 96k 设计滤波器）。
- ReplayGain 切模式/预增益即时生效；`configure` 对当前曲目重算增益，不再等下一首。
- 交叉淡化时旧曲尾段保留自己的 ReplayGain，不再被新曲增益提前覆盖；独占失败回落与共享重启保留实测下混真峰与 ReplayGain。
- 播放中调整音量/平衡/EQ 不再重置 EQ 双二阶与交叉馈电状态（同曲线同采样率跳过重建，虚拟扬声器仅开关翻面清状态），消除隐性瞬态。
- 播放中调用 `configure` 不再把正在播的歌从当前位置重新淡入一遍。
- 位置参数统一夹取到 `[0, duration]`，拒绝 NaN/负值。
- 原生壳变速范围与后端/网页统一为 0.5–4×（此前原生滑块上限 2×）。

### 界面与操作逻辑

- 原生「所有歌曲」行号改为可见顺序 1..N，不再回落到专辑内 track_no 出现 1,2,1,2；分页追加的后续行连续编号。
- 原生搜索副标题去掉「0 / 0 首」式误导，改为「N 首 · 搜索“关键词”」；智能歌单搜索走服务端分页结果，不再重复客户端过滤或双分母。
- 详情页侧栏高亮归位：专辑详情高亮「专辑」、艺术家高亮「艺术家」、文件夹/流派各归其类；歌单/智能歌单清除上一个分区的错误高亮。
- 从首页或列表进入详情后「返回」回到来源视图；首页无当前曲时按「最近/新入库」起播，不再沿用上一页残留列表。
- 原生歌单支持 Shift+F10/菜单键打开右键菜单；首页专辑卡片加载失败改为 Toast 提示而不是未处理异常。
- 网页端修复首次启动默认跳到未注册的 `#/library/songs`（标题与侧栏高亮错位）；旧书签路由自动归一为 `#/songs`。
- 网页端分页列表点击/回车/双击歌曲时先补齐当前筛选与排序下的完整目录再建队列（此前只把已加载的 200 首放进队列，与原生 1.2.4 修复对齐）。

### 稳定性与性能

- 封面派生缓存命中时按小时节流刷新 mtime，使 500 MiB 配额按真实访问热度淘汰，而不是只按创建时间。
- 歌单重命名校验空名/重名/不存在并返回 400/409，不再触发 500；非法的 GET/POST 参数统一回 400。
- 设置默认 `last_view` 改为 `songs`，旧 `library/<view>` 值自动迁移。
- 新增音频连续性/路由回归、Web 全量队列回归、缓存热度、歌单重命名与接口状态测试。

## [1.2.5] - 2026-12-31

### A–Z 拼音索引

- 修复原生壳点击字母后列表不切换：切换字母块时只更新了 `_azTracks`，可见列表仍从旧的 `_base` 派生，标题与气泡变了而行内容停在第一次进入 A–Z 的字母块。现在 `_base` 随字母块同步，`RefreshTracks` 在 A–Z 模式下直接读 `_azTracks`。
- 修复从歌曲页直接进入歌单/专辑/艺人/智能歌单后，返回歌曲页仍残留旧的单选字母块；所有视图切换统一经过 `SetViewMode`，离开歌曲视图即释放 A–Z 状态与在飞请求代际。
- A–Z 模式下输入搜索词会退出字母过滤并搜索全曲库（与网页版一致），不再只在当前字母块里找。
- 再次点击当前字母回到块首并显示字母气泡；首次字母跳转后主动把滚动位置归零。
- A–Z 首字母忽略开头标点与括号（`《晴天》` 归 Q、`（伴奏）晴天` 归 B），数字与符号仍归 `#`。
- 隐藏桌面 UI 审计新增可见行断言（字母块计数与成员逐一核对）；修复嵌入式 Python 下审计扫描找不到 `sp` 与 `taskkill` 输出编码导致的中文 Windows 线程异常。

### 文本与设置可靠性

- 修复 Big5 / Shift_JIS 歌词被 gb18030 抢先解码成乱码的问题：多种旧编码候选按常用字/假名/控制符可读性打分择优，并补上 BOM 与无 BOM UTF-16 识别。
- 设置读写做类型收敛、枚举白名单、范围钳制与并发写保护；损坏或手改的 `settings.json` 自动回退默认值，不再把非对象/错误类型送进 WinUI 反序列化或音频引擎。
- 新增索引/歌词编码/设置自愈与原生 A–Z 契约回归测试。

## [1.2.4] - 2026-11-28

### 播放队列

- 修复“全部歌曲”中点击单曲时只把当前 200 首分页加入队列；现在按当前搜索和排序补齐完整目录后再起播。
- 上下文菜单播放、全部播放、随机播放共用完整目录逻辑；分页失败会中止并提示，不再静默截断或无限重试。
- 本机 1792 首曲库补齐 9 页实测 0.191–0.290 秒；私有桌面审计记录队列数与目录总数。

## [1.2.3] - 2026-11-28

### 设置可靠性

- 修复窗口初始化时倍速滑杆的默认 `0.5` 事件被排队保存，导致重启后播放速度变成 0.5×。
- XAML 初始化阶段统一抑制设置控件回调；API 尚未就绪时也不再保留设置补丁。
- 新增回归测试锁住初始化抑制与 pre-API 保存边界；隔离实测 `rate=1.0` 启动后保持 1.0。

## [1.2.2] - 2026-11-28

### 首次播放体验

- 原生壳在端口握手后启动后台音频预热，把 NumPy/SciPy/PortAudio 的一次性导入移出首次播放点击；预热不打开声卡、不发声。
- 预热失败不阻断曲库界面，首次真实音频请求仍按原路径报告不可用原因。
- 新增回归测试锁住“按需加载”和“原生服务确实启动后台预热”两条边界。
- 本机打包 Python 下，端口报告后立即请求首次音频 API 三次为 0.078/0.003/0.021 秒；预热 1.5 秒后为 0.026/0.003/0.003 秒。

## [1.2.1] - 2026-11-28

### 冷启动性能

- 原生壳启动 API 时不再预加载 NumPy、SciPy、Pillow、mutagen、PortAudio 和 imageio-ffmpeg；音频、标签解析和封面扫描延迟到首次真实使用。
- 扫描状态与健康检查保持轻量，保留扫描封面的原签名和模块补丁兼容性。
- 新增真实子进程回归测试，分别锁住启动导入和 `/api/bootstrap` 健康检查不加载重模块。
- 本机打包 Python 热路径端口握手由 1.2–1.3 秒降至约 0.14 秒，健康检查约 0.14–0.23 秒；新路径首次端口握手约 0.41 秒。

## [1.2.0] - 2026-11-27

### 曲库与性能

- 新增智能歌单：保存规则而非曲目副本，支持 AND/OR/NOT、文本/数值/收藏条件与实时预览。
- 规则使用固定字段白名单、有界 JSON AST 和参数化 SQL，不接受任意 SQL 或代码。
- SQLite schema v2 升级前自动生成一致快照；迁移失败不推进版本号。
- 新增 10 万首真实查询基准，默认分页 p95 85.43ms，智能歌单分页 p95 43.72ms。
- 智能歌单计数按写代际缓存；20 条规则栏冷加载 224.81ms，宽规则连续 20 页导航 1233.12ms。

### 原生界面

- 新增独立智能歌单栏、规则构建/预览/编辑/删除入口和键盘读屏名称。
- 私有桌面巡检新增智能歌单创建、打开、截图与清理场景。
- 智能歌单搜索在服务端分页前生效；跨视图共享曲目对象身份，播放/收藏状态不再分裂。

## [1.1.0] - 2026-11-27

### 可靠性

- 扫描与失效清理串行，清理前复查文件存在性。
- 音频生命周期串行，`state()` 只读，EOF 由设备消费路径结算。
- 空队列持久化、离线停止播放、快速扫描后刷新曲库。
- SQLite schema 版本、迁移失败上报、在线备份、完整性检查与隔离恢复。
- 备份恢复与扫描串行，暂存副本校验后原子替换；失败保留原库。
- 歌单删除/撤销使用单事务；大歌单播放与撤销遍历全部分页，长队列不再静默截断。
- 恢复前用 SQLite backup API 捕获含 WAL 的原库快照；替换失败不删除 WAL。

### 音频

- 严格 bit-perfect 关闭内部淡入，实际样本处理纳入判定。
- ReplayGain 曲轨/专辑模式、preamp 与峰值保护。
- 原生 gapless 预解码与交叉淡化。
- EQ 按实际输出率重建，设备选择使用稳定 endpoint ID。
- 严格逐位不再生成淡出样本；源声道未知或引擎补静音时禁止宣称 bit-perfect。
- 独占回落共享使用共享端点与混音率，必要时从当前源位置重启解码。
- 交叉淡化支持完整 0–20 秒，旧尾与新头分别经过各自 DSP 后再混合。

### 曲库与界面

- 游标分页、服务端搜索，原生曲库按页加载。
- 游标绑定曲库写入代际、唯一排序键与随机种子；队列/历史写入不打断翻页，失效游标自动重头。
- Web 播放全部/随机在失效游标后清空并重启一次；歌单拖动也立即使旧游标失效。
- 原生 A–Z 按字母块懒加载，离开歌曲视图释放页；队列恢复按曲目 ID 重定位。
- 修复降序排序重复 SQL 关键字。
- 系统焦点视觉、Shift+F10 上下文菜单、高对比主题、DPI 约束与全屏歌词恢复。

### 安全与发布

- 所有本地 API 模式强制令牌，同源浏览器使用 HttpOnly Cookie。
- 原生/Qt/headless 统一单实例锁。
- .NET 10 LTS、Python 3.12+、依赖锁与 SBOM。
- 默认轮转日志与隐私安全诊断包；日志中的令牌和绝对用户路径自动脱敏。
- 外部后端模式强制显式令牌；主要原生控件补充稳定读屏名称。
- 便携包拒绝密钥文件、校验最终 ZIP、固定时间戳复现构建。
- 更新校验清单与发布者指纹；便携 ZIP 支持分离 RSA 签名清单，进程外助手等主程序退出后再原子替换并保留回滚副本。
- 新版本重启失败时自动回滚旧版本，并分别报告 applied / relaunched / rolled_back 状态。
