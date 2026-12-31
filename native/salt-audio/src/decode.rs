//! 进程内原生解码器（Symphonia）+ 流式重采样，作为 FFmpeg 子进程的快速路径。
//!
//! 为什么需要它：
//!   · 子进程解码每次起播/拖动都要 `spawn ffmpeg → 管道 → 读`，实测冷启动 40–150 ms、
//!     拖动重建进程同量级；原生解码在进程内打开文件只花几毫秒；
//!   · 不再依赖 `ffmpeg.exe` 是否可被执行（杀软拦截/路径丢失都退化成「没声」）；
//!   · 解码与输出采样率之间用 `resample.rs` 的 Kaiser-sinc 重采样（逐相位直流归一，
//!     下采样在目标 Nyquist 前留过渡带、上采样在源 Nyquist 前留过渡带），
//!     不依赖 FFmpeg 的滤镜串。
//!
//! 边界（不满足就返回 None，由 Python 侧回退 FFmpeg 子进程，功能不受影响）：
//!   · 仅 1/2 声道源（多声道下混矩阵仍交给 FFmpeg，保证与既有下混真峰口径一致）；
//!   · 仅常速（变速 atempo 滤镜仍在 FFmpeg 路径）；
//!   · 仅 Symphonia 能探测/解码的格式（FLAC/WAV/MP3/AAC/ALAC/Vorbis…；Opus/APE/DSD 回退）。
//!
//! 精确性：
//!   · `FormatOptions { enable_gapless: true }` 让 MP3 (LAME/Xing) 与 MP4 (iTunSMPB/edts)
//!     的编码延迟与尾部填充按包 `trim_start/trim_end` 裁掉——与 FFmpeg 的 gapless 行为对齐；
//!   · 拖动定位用 `SeekMode::Accurate`（落到目标之前），再按实际落点丢弃多解的帧，
//!     实现样本级对齐；
//!   · 输出总帧数 `round(输入帧数 × 目标率 / 源率)`，片尾由重采样器补零收尾。

use crate::resample::SincResampler;
use std::fs::File;
use std::os::raw::c_char;
use std::path::Path;
use symphonia::core::audio::{SampleBuffer, SignalSpec};
use symphonia::core::codecs::{
    Decoder as SymDecoder, DecoderOptions, CODEC_TYPE_MP1, CODEC_TYPE_MP2, CODEC_TYPE_MP3,
    CODEC_TYPE_NULL, CODEC_TYPE_VORBIS,
};
use symphonia::core::errors::Error as SymError;
use symphonia::core::formats::{FormatOptions, FormatReader, SeekMode, SeekTo};
use symphonia::core::io::MediaSourceStream;
use symphonia::core::meta::MetadataOptions;
use symphonia::core::probe::Hint;
use symphonia::core::units::{Time, TimeBase};

#[repr(C)]
#[derive(Default, Clone, Copy)]
pub struct DecInfo {
    pub sample_rate: u32,
    pub channels: u32,
    pub bits: u32,
    pub frames: u64,
    pub duration: f64,
}

impl DecInfo {
    /// 兼容早期测试：允许按元组构造（sample_rate, channels, bits, frames）
    pub fn new(sample_rate: u32, channels: u32, bits: u32, frames: u64) -> Self {
        let duration = if sample_rate > 0 {
            frames as f64 / sample_rate as f64
        } else {
            0.0
        };
        Self { sample_rate, channels, bits, frames, duration }
    }
}

pub struct NativeDecoder {
    format: Box<dyn FormatReader>,
    decoder: Box<dyn SymDecoder>,
    track_id: u32,
    src_rate: u32,
    src_ch: usize,
    dst_rate: u32,
    dst_ch: usize,
    skip_frames: u64,
    /// MP3 / Vorbis 的解码器自己按 packet.trim_* 裁过输出缓冲；其他解码器需要在这里裁。
    self_trim: bool,
    expected_total: Option<u64>,
    appended: u64,
    pending: Vec<f32>,
    pending_pos: usize,
    resampler: Option<SincResampler>,
    eof: bool,
    info: DecInfo,
    last_err: Vec<u8>,
}

fn set_err(last: &mut Vec<u8>, msg: &str) {
    last.clear();
    last.extend_from_slice(msg.as_bytes());
    last.push(0);
}

impl NativeDecoder {
    pub fn open(
        path: &str,
        start_sec: f64,
        target_rate: u32,
        target_ch: u32,
    ) -> Result<Self, String> {
        let p = Path::new(path);
        let file = File::open(p).map_err(|e| format!("open: {e}"))?;
        let mss = MediaSourceStream::new(Box::new(file), Default::default());
        let mut hint = Hint::new();
        if let Some(ext) = p.extension().and_then(|e| e.to_str()) {
            hint.with_extension(&ext.to_ascii_lowercase());
        }
        let start_sec = if start_sec.is_finite() && start_sec > 0.0 {
            start_sec
        } else {
            0.0
        };
        let fmt_opts = FormatOptions {
            enable_gapless: true,
            prebuild_seek_index: start_sec > 0.0,
            ..Default::default()
        };
        let probed = symphonia::default::get_probe()
            .format(&hint, mss, &fmt_opts, &MetadataOptions::default())
            .map_err(|e| format!("probe: {e}"))?;
        let mut format = probed.format;
        let (track_id, params) = {
            let track = format
                .default_track()
                .ok_or_else(|| "no track".to_string())?;
            if track.codec_params.codec == CODEC_TYPE_NULL {
                return Err("unsupported codec".into());
            }
            (track.id, track.codec_params.clone())
        };
        let mut src_rate = params.sample_rate.unwrap_or(0);
        let mut src_ch = params.channels.map(|c| c.count()).unwrap_or(0);
        if src_rate == 0 || src_ch == 0 {
            // MP4/M4A 等容器在未解码前可能拿不到声道数（AAC/ALAC 的 AudioSpecificConfig
            // 由解码器实例化后才展开）：开一个临时解码器解出首包取 SignalSpec。
            let (r2, c2) = probe_codec_shape(path)
                .ok_or_else(|| "cannot determine channel layout".to_string())?;
            if src_rate == 0 {
                src_rate = r2;
            }
            if src_ch == 0 {
                src_ch = c2;
            }
        }
        if src_rate == 0 {
            return Err("zero sample rate".into());
        }
        if src_ch == 0 || src_ch > 2 {
            return Err(format!("unsupported channel count {src_ch}"));
        }
        let self_trim = matches!(
            params.codec,
            CODEC_TYPE_MP1 | CODEC_TYPE_MP2 | CODEC_TYPE_MP3 | CODEC_TYPE_VORBIS
        );
        // Vorbis 在 Symphonia 里的定位：解码器没有上一块重叠状态时首包会少一个 overlap 窗
        // （实测 48 kHz 短块 1024 帧），从 0 播不受影响，但中途 seek 会对不齐（服务需要
        // 预滚包，Symphonia 0.5 未提供）。中途定位回退 FFmpeg，避免错位播放。
        if self_trim && params.codec == CODEC_TYPE_VORBIS && start_sec > 0.0 {
            return Err("vorbis seek falls back to ffmpeg".into());
        }
        let dst_ch = match target_ch {
            0 => src_ch,
            1 | 2 => target_ch as usize,
            n => return Err(format!("unsupported target channels {n}")),
        };
        let dst_rate = if target_rate == 0 { src_rate } else { target_rate };
        let mut decoder = symphonia::default::get_codecs()
            .make(&params, &DecoderOptions::default())
            .map_err(|e| format!("decoder init: {e}"))?;

        // MP4 的 gapless 在 edit list（edts/elst）里：media_time 是编码器前置填充要跳过的
        // 媒体帧数，segment_duration 是呈现时长。Symphonia 0.5.5 不读它，这里自己解最小子集。
        let ext_lower = p
            .extension()
            .and_then(|e| e.to_str())
            .map(|e| e.to_ascii_lowercase())
            .unwrap_or_default();
        let is_mp4 = matches!(ext_lower.as_str(), "m4a" | "mp4" | "m4v" | "mov" | "m4b");
        let edit = if is_mp4 { parse_mp4_edit(path, src_rate) } else { None };
        let edit_start = edit.as_ref().map(|e| e.start_skip).unwrap_or(0);
        let present_total = edit
            .as_ref()
            .and_then(|e| e.present_frames)
            .or(params.n_frames);
        // start_sec 按「呈现时间线」解释（与用户进度条 / FFmpeg -ss 一致）
        let desired = (start_sec * src_rate as f64).round() as u64;
        let media_target = edit_start.saturating_add(desired);
        let time_base = params
            .time_base
            .unwrap_or_else(|| TimeBase::new(1, src_rate));
        let mut skip_frames = 0u64;
        if media_target > 0 {
            let time = Time::new(media_target / src_rate as u64,
                                 (media_target % src_rate as u64) as f64 / src_rate as f64);
            let seeked = format
                .seek(SeekMode::Accurate, SeekTo::Time { time, track_id: Some(track_id) })
                .map_err(|e| format!("seek: {e}"))?;
            let actual = ts_to_frames(seeked.actual_ts, time_base, src_rate).max(0) as u64;
            skip_frames = media_target.saturating_sub(actual);
            decoder.reset();
        }
        let expected_total = present_total.map(|n| n.saturating_sub(desired));
        let frames_total = present_total.unwrap_or(0);
        let bits = params
            .bits_per_sample
            .or(params.bits_per_coded_sample)
            .unwrap_or(0);
        let info = DecInfo {
            sample_rate: src_rate,
            channels: src_ch as u32,
            bits,
            frames: frames_total,
            duration: if src_rate > 0 {
                frames_total as f64 / src_rate as f64
            } else {
                0.0
            },
        };
        let resampler = if dst_rate != src_rate {
            Some(
                SincResampler::new(src_rate, dst_rate, dst_ch)
                    .ok_or_else(|| "unsupported resample ratio".to_string())?,
            )
        } else {
            None
        };
        Ok(Self {
            format,
            decoder,
            track_id,
            src_rate,
            src_ch,
            dst_rate,
            dst_ch,
            skip_frames,
            self_trim,
            expected_total,
            appended: 0,
            pending: Vec::new(),
            pending_pos: 0,
            resampler,
            eof: false,
            info,
            last_err: Vec::new(),
        })
    }

    pub fn info(&self) -> DecInfo {
        self.info
    }

    fn append_frames(&mut self, data: &[f32], pkt_ch: usize, frames_in: usize) -> usize {
        // 上限：已知总帧数时不让解码器尾部的多余帧越过时长
        let frames = if let Some(total) = self.expected_total {
            let left = total.saturating_sub(self.appended);
            frames_in.min(left as usize)
        } else {
            frames_in
        };
        if frames == 0 {
            return 0;
        }
        let dc = self.dst_ch;
        // 声道转换到目标声道数（源最多 2 声道，目标 1/2）
        let mut tmp: Vec<f32> = Vec::with_capacity(frames * dc);
        match (pkt_ch, dc) {
            (1, 1) => tmp.extend_from_slice(&data[..frames]),
            (1, 2) => {
                // 与 FFmpeg `-ac 2` 的 mono→stereo 矩阵一致：每声道乘 1/√2（能量守恒上混），
                // 否则同一首单声道歌在原生解码路径会比 FFmpeg 路径响 3 dB。
                const M2S: f32 = std::f32::consts::FRAC_1_SQRT_2;
                for &s in &data[..frames] {
                    let v = s * M2S;
                    tmp.push(v);
                    tmp.push(v);
                }
            }
            (2, 2) => tmp.extend_from_slice(&data[..frames * 2]),
            (2, 1) => {
                for f in 0..frames {
                    tmp.push((data[f * 2] + data[f * 2 + 1]) * 0.5);
                }
            }
            _ => return 0,
        }
        if let Some(rs) = self.resampler.as_mut() {
            rs.push(&tmp, frames);
        } else {
            self.pending.extend_from_slice(&tmp);
        }
        self.appended += frames as u64;
        frames
    }

    /// 解一包并送入重采样/透传缓冲；返回 Ok(true) 继续、Ok(false) 到达 EOF、Err(负码) 失败。
    fn step(&mut self) -> Result<bool, i32> {
        if self.eof {
            return Ok(false);
        }
        let packet = match self.format.next_packet() {
            Ok(p) => p,
            Err(SymError::IoError(e)) if e.kind() == std::io::ErrorKind::UnexpectedEof => {
                self.finish();
                return Ok(false);
            }
            Err(SymError::ResetRequired) => {
                set_err(&mut self.last_err, "decoder reset required");
                return Err(-6);
            }
            Err(e) => {
                set_err(&mut self.last_err, &format!("read: {e}"));
                return Err(-5);
            }
        };
        if packet.track_id() != self.track_id {
            return Ok(true);
        }
        let decoded = match self.decoder.decode(&packet) {
            Ok(d) => d,
            Err(SymError::DecodeError(_)) => {
                // 单个坏帧跳过，与 FFmpeg 的容错口径一致（其余帧照常播放）
                return Ok(true);
            }
            Err(SymError::IoError(e)) if e.kind() == std::io::ErrorKind::UnexpectedEof => {
                self.finish();
                return Ok(false);
            }
            Err(SymError::ResetRequired) => {
                set_err(&mut self.last_err, "decoder reset required");
                return Err(-6);
            }
            Err(e) => {
                set_err(&mut self.last_err, &format!("decode: {e}"));
                return Err(-5);
            }
        };
        let frames = decoded.frames();
        if frames == 0 {
            return Ok(true);
        }
        let spec: SignalSpec = *decoded.spec();
        let pkt_ch = spec.channels.count();
        if pkt_ch == 0 || pkt_ch > 2 {
            set_err(&mut self.last_err, "decoded channel count not supported");
            return Err(-7);
        }
        let mut sb = SampleBuffer::<f32>::new(frames as u64, spec);
        sb.copy_interleaved_ref(decoded);
        let samples = sb.samples();
        // gapless：裁掉编码器延迟（trim_start）与尾部填充（trim_end）。
        // MP3 / Vorbis 解码器已自行按 trim 裁过缓冲，这里不能再裁一次（否则双重裁剪）。
        let (trim_start, trim_end) = if self.self_trim {
            (0usize, 0usize)
        } else {
            let ts = (packet.trim_start() as usize).min(frames);
            let te = (packet.trim_end() as usize).min(frames - ts);
            (ts, te)
        };
        let keep = frames - trim_start - trim_end;
        if keep == 0 {
            return Ok(true);
        }
        let mut offset = trim_start;
        let mut count = keep;
        if self.skip_frames > 0 {
            let skip = (self.skip_frames.min(count as u64)) as usize;
            self.skip_frames -= skip as u64;
            offset += skip;
            count -= skip;
        }
        if count > 0 {
            let slice = &samples[offset * pkt_ch..(offset + count) * pkt_ch];
            self.append_frames(slice, pkt_ch, count);
        }
        Ok(true)
    }

    fn finish(&mut self) {
        if self.eof {
            return;
        }
        self.eof = true;
        if let Some(rs) = self.resampler.as_mut() {
            rs.finish();
        }
    }

    fn pull_into(&mut self, dst: &mut [f32], max_frames: usize) -> usize {
        if let Some(rs) = self.resampler.as_mut() {
            return rs.produce(dst, max_frames);
        }
        let ch = self.dst_ch;
        let avail_frames = (self.pending.len().saturating_sub(self.pending_pos)) / ch;
        let n = avail_frames.min(max_frames);
        if n == 0 {
            return 0;
        }
        let len = n * ch;
        dst[..len].copy_from_slice(&self.pending[self.pending_pos..self.pending_pos + len]);
        self.pending_pos += len;
        if self.pending_pos >= self.pending.len() {
            self.pending.clear();
            self.pending_pos = 0;
        } else if self.pending_pos >= 65536 {
            self.pending.drain(..self.pending_pos);
            self.pending_pos = 0;
        }
        n
    }

    fn done(&self) -> bool {
        if !self.eof {
            return false;
        }
        match self.resampler.as_ref() {
            Some(rs) => rs.is_done(),
            None => self.pending_pos >= self.pending.len(),
        }
    }

    pub fn read(&mut self, dst: &mut [f32], max_frames: usize) -> Result<usize, i32> {
        let ch = self.dst_ch;
        if ch == 0 || dst.len() < max_frames * ch {
            return Err(-1);
        }
        let mut written = 0usize;
        loop {
            let produced = self.pull_into(&mut dst[written * ch..], max_frames - written);
            written += produced;
            if written >= max_frames {
                return Ok(written);
            }
            if self.eof {
                if produced == 0 {
                    return Ok(written);
                }
                if self.done() && written > 0 {
                    // 尾声已排空但没填满请求：下一次调用返回 0 表示 EOF
                    return Ok(written);
                }
                continue;
            }
            match self.step() {
                Ok(true) => continue,
                Ok(false) => continue, // 已 finish()，下一轮 pull 收尾
                Err(code) => {
                    if written > 0 {
                        // 已经产出的帧先交付；错误留给下一次调用（与流式接口一致）
                        return Ok(written);
                    }
                    return Err(code);
                }
            }
        }
    }

    pub fn last_error(&self) -> *const c_char {
        if self.last_err.is_empty() {
            b"\0".as_ptr() as *const c_char
        } else {
            self.last_err.as_ptr() as *const c_char
        }
    }
}

#[derive(Default)]
struct Mp4Edit {
    start_skip: u64,
    present_frames: Option<u64>,
}

fn be32(b: &[u8], off: usize) -> Option<u32> {
    b.get(off..off + 4).map(|x| u32::from_be_bytes([x[0], x[1], x[2], x[3]]))
}

fn be64(b: &[u8], off: usize) -> Option<u64> {
    b.get(off..off + 8).map(|x| {
        u64::from_be_bytes([x[0], x[1], x[2], x[3], x[4], x[5], x[6], x[7]])
    })
}

/// 在缓冲区内枚举 MP4 box：返回 (type, 整 box 的起止)
fn mp4_boxes(buf: &[u8], start: usize, end: usize) -> Vec<(String, usize, usize)> {
    let mut out = Vec::new();
    let mut pos = start;
    while pos + 8 <= end {
        let mut size = be32(buf, pos).unwrap_or(0) as usize;
        let typ = String::from_utf8_lossy(&buf[pos + 4..pos + 8]).to_string();
        let mut hdr = 8usize;
        if size == 1 {
            size = be64(buf, pos + 8).unwrap_or(0) as usize;
            hdr = 16;
        } else if size == 0 {
            size = end - pos;
        }
        if size < hdr || pos + size > end {
            break;
        }
        out.push((typ, pos, pos + size));
        pos += size;
    }
    out
}

pub(crate) fn mp4_edit_pub(path: &str, src_rate: u32) -> Option<(u64, Option<u64>)> {
    parse_mp4_edit(path, src_rate).map(|e| (e.start_skip, e.present_frames))
}

fn parse_mp4_edit(path: &str, src_rate: u32) -> Option<Mp4Edit> {
    use std::io::{Read, Seek, SeekFrom};
    let mut f = File::open(path).ok()?;
    let file_len = f.metadata().ok()?.len() as usize;
    // 顶层：找 moov（可能在 mdat 前或后）
    let mut pos = 0usize;
    let mut moov: Option<Vec<u8>> = None;
    while pos + 8 <= file_len && pos < 1usize << 31 {
        f.seek(SeekFrom::Start(pos as u64)).ok()?;
        let mut hdr = [0u8; 16];
        f.read_exact(&mut hdr[..8]).ok()?;
        let mut size = u32::from_be_bytes([hdr[0], hdr[1], hdr[2], hdr[3]]) as usize;
        let typ = [hdr[4], hdr[5], hdr[6], hdr[7]];
        if size == 1 {
            f.read_exact(&mut hdr[8..16]).ok()?;
            size = u64::from_be_bytes(hdr[8..16].try_into().ok()?) as usize;
        } else if size == 0 {
            size = file_len - pos;
        }
        if size < 8 {
            break;
        }
        if &typ == b"moov" && size <= 64 * 1024 * 1024 {
            let mut buf = vec![0u8; size];
            f.seek(SeekFrom::Start(pos as u64)).ok()?;
            f.read_exact(&mut buf).ok()?;
            moov = Some(buf);
            break;
        }
        pos += size;
    }
    let moov = moov?;
    // moov 缓冲从它自己的 box 头（size+type，8 字节）开始：子 box 从 8 起。
    let top = mp4_boxes(&moov, 8, moov.len());
    let mvhd = top.iter().find(|(t, _, _)| t == "mvhd")?;
    let mv = &moov[mvhd.1..mvhd.2];
    let mvhd_ver = *mv.get(8)?;
    let movie_ts = if mvhd_ver == 1 {
        be32(mv, 28)?
    } else {
        be32(mv, 20)?
    };
    if movie_ts == 0 {
        return None;
    }
    for (typ, ts, te) in top.iter() {
        if typ != "trak" {
            continue;
        }
        // trak 内找 mdia
        let trak_boxes = mp4_boxes(&moov, *ts + 8, *te);
        let mdia = trak_boxes.iter().find(|(t, _, _)| t == "mdia");
        let Some(mdia) = mdia else { continue };
        let mdia_boxes = mp4_boxes(&moov, mdia.1 + 8, mdia.2);
        // 只支持音频轨：hdlr handler_type == 'soun'
        let is_sound = mdia_boxes
            .iter()
            .find(|(t, _, _)| t == "hdlr")
            .map(|(_, s, _e)| moov.get(s + 16..s + 20) == Some(b"soun"))
            .unwrap_or(false);
        if !is_sound {
            continue;
        }
        let mdhd = mdia_boxes.iter().find(|(t, _, _)| t == "mdhd");
        let media_ts = mdhd
            .map(|(_, s, _e)| {
                let ver = moov.get(*s + 8).copied().unwrap_or(0);
                if ver == 1 {
                    be32(&moov, *s + 28).unwrap_or(0)
                } else {
                    be32(&moov, *s + 20).unwrap_or(0)
                }
            })
            .unwrap_or(0);
        let media_scale = if media_ts > 0 { media_ts } else { src_rate };
        let mut edit = Mp4Edit::default();
        if let Some((_, es, ee)) = trak_boxes.iter().find(|(t, _, _)| t == "edts") {
            let edts_boxes = mp4_boxes(&moov, *es + 8, *ee);
            if let Some((_, s, _e)) = edts_boxes.iter().find(|(t, _, _)| t == "elst") {
                let ver = moov.get(*s + 8).copied().unwrap_or(0);
                let count = be32(&moov, *s + 12).unwrap_or(0) as usize;
                let mut p = *s + 16;
                let mut movie_units = 0u64;
                let mut first_media: Option<u64> = None;
                for _ in 0..count.min(64) {
                    let (dur, mt) = if ver == 1 {
                        let d = be64(&moov, p);
                        let m = moov.get(p + 8..p + 16).map(|x| {
                            i64::from_be_bytes(x.try_into().unwrap_or([0; 8]))
                        });
                        p += 20;
                        (d, m)
                    } else {
                        let d = be32(&moov, p).map(|v| v as u64);
                        let m = moov.get(p + 4..p + 8).map(|x| {
                            i32::from_be_bytes([x[0], x[1], x[2], x[3]]) as i64
                        });
                        p += 12;
                        (d, m)
                    };
                    let (Some(dur), Some(mt)) = (dur, mt) else { break };
                    if mt >= 0 {
                        if first_media.is_none() {
                            first_media = Some(mt as u64);
                        }
                        movie_units += dur;
                    }
                }
                if let Some(mt) = first_media {
                    edit.start_skip = (mt as u128 * src_rate as u128 / media_scale as u128) as u64;
                    if movie_units > 0 {
                        let frames = (movie_units as u128 * src_rate as u128
                            / movie_ts as u128) as u64;
                        edit.present_frames = Some(frames);
                    }
                }
            }
        }
        return Some(edit);
    }
    None
}

/// 用一只临时解码器解出首包，拿容器的真实声道数/采样率（MP4/AAC 常见）。
fn probe_codec_shape(path: &str) -> Option<(u32, usize)> {
    let file = File::open(path).ok()?;
    let mss = MediaSourceStream::new(Box::new(file), Default::default());
    let mut hint = Hint::new();
    if let Some(ext) = Path::new(path).extension().and_then(|e| e.to_str()) {
        hint.with_extension(&ext.to_ascii_lowercase());
    }
    let probed = symphonia::default::get_probe()
        .format(&hint, mss, &FormatOptions::default(), &MetadataOptions::default())
        .ok()?;
    let mut format = probed.format;
    let (track_id, params) = {
        let t = format.default_track()?;
        if t.codec_params.codec == CODEC_TYPE_NULL {
            return None;
        }
        (t.id, t.codec_params.clone())
    };
    let mut dec = symphonia::default::get_codecs()
        .make(&params, &DecoderOptions::default())
        .ok()?;
    for _ in 0..64 {
        let pkt = format.next_packet().ok()?;
        if pkt.track_id() != track_id {
            continue;
        }
        if let Ok(d) = dec.decode(&pkt) {
            if d.frames() > 0 {
                let spec = d.spec();
                let sr = if spec.rate > 0 { spec.rate } else { params.sample_rate? };
                return Some((sr, spec.channels.count()));
            }
        }
    }
    None
}

/// 只读文件头 / 首包：拿真实声道数、采样率、位深与时长（不解码整曲）。
pub fn probe_file(path: &str) -> Option<DecInfo> {
    let file = File::open(path).ok()?;
    let mss = MediaSourceStream::new(Box::new(file), Default::default());
    let mut hint = Hint::new();
    if let Some(ext) = Path::new(path).extension().and_then(|e| e.to_str()) {
        hint.with_extension(&ext.to_ascii_lowercase());
    }
    let probed = symphonia::default::get_probe()
        .format(&hint, mss, &FormatOptions::default(), &MetadataOptions::default())
        .ok()?;
    let format = probed.format;
    let (track_id, params) = {
        let t = format.default_track()?;
        if t.codec_params.codec == CODEC_TYPE_NULL {
            return None;
        }
        (t.id, t.codec_params.clone())
    };
    let mut rate = params.sample_rate.unwrap_or(0);
    let mut ch = params.channels.map(|c| c.count()).unwrap_or(0);
    let bits = params
        .bits_per_sample
        .or(params.bits_per_coded_sample)
        .unwrap_or(0);
    if rate == 0 || ch == 0 {
        // MP4/AAC 等：声道要等首包解码出来的 SignalSpec；probe_codec_shape 已含该路径。
        if let Some((r2, c2)) = probe_codec_shape(path) {
            if rate == 0 {
                rate = r2;
            }
            if ch == 0 {
                ch = c2;
            }
        }
        let _ = track_id;
    }
    if rate == 0 {
        return None;
    }
    Some(DecInfo {
        sample_rate: rate,
        channels: ch as u32,
        bits,
        frames: params.n_frames.unwrap_or(0),
        duration: params
            .n_frames
            .map(|n| n as f64 / rate as f64)
            .unwrap_or(0.0),
    })
}

fn ts_to_frames(ts: u64, tb: TimeBase, sr: u32) -> i64 {
    if tb.numer == 0 || tb.denom == 0 {
        return ts as i64;
    }
    let secs = ts as f64 * tb.numer as f64 / tb.denom as f64;
    (secs * sr as f64).round() as i64
}

// ------------------------------------------------------------------ C ABI

#[no_mangle]
pub unsafe extern "C" fn salt_dec_open(
    path: *const c_char,
    start_sec: f64,
    target_rate: u32,
    target_ch: u32,
) -> *mut NativeDecoder {
    crate::ffi_guard(std::ptr::null_mut(), || {
        if path.is_null() {
            return std::ptr::null_mut();
        }
        let Ok(path_str) = std::ffi::CStr::from_ptr(path).to_str() else {
            return std::ptr::null_mut();
        };
        match NativeDecoder::open(path_str, start_sec, target_rate, target_ch) {
            Ok(dec) => Box::into_raw(Box::new(dec)),
            Err(_) => std::ptr::null_mut(),
        }
    })
}

#[no_mangle]
pub unsafe extern "C" fn salt_dec_read(
    dec: *mut NativeDecoder,
    dst: *mut f32,
    max_frames: u32,
) -> i32 {
    crate::ffi_guard(-1, || {
        if dec.is_null() || (max_frames > 0 && dst.is_null()) {
            return -1;
        }
        let d = unsafe { &mut *dec };
        let n = max_frames as usize;
        let total = match n.checked_mul(d.dst_ch) {
            Some(v) => v,
            None => return -1,
        };
        let out = unsafe { std::slice::from_raw_parts_mut(dst, total) };
        match d.read(out, n) {
            Ok(f) => f as i32,
            Err(code) => code,
        }
    })
}

#[no_mangle]
pub unsafe extern "C" fn salt_dec_info(dec: *const NativeDecoder, out: *mut DecInfo) -> i32 {
    crate::ffi_guard(-1, || {
        if dec.is_null() || out.is_null() {
            return -1;
        }
        unsafe { *out = (*dec).info() };
        0
    })
}

#[no_mangle]
pub unsafe extern "C" fn salt_dec_last_error(dec: *const NativeDecoder) -> *const c_char {
    crate::ffi_guard(b"\0".as_ptr() as *const c_char, || {
        if dec.is_null() {
            return b"\0".as_ptr() as *const c_char;
        }
        unsafe { (*dec).last_error() }
    })
}

#[no_mangle]
pub unsafe extern "C" fn salt_dec_free(dec: *mut NativeDecoder) {
    crate::ffi_guard((), || {
        if !dec.is_null() {
            unsafe { drop(Box::from_raw(dec)); }
        }
    });
}

// 只读查询（单测/诊断用）
#[allow(dead_code)]
impl NativeDecoder {
    pub fn output_rate(&self) -> (u32, usize) {
        (self.dst_rate, self.dst_ch)
    }
    pub fn source_rate(&self) -> (u32, usize) {
        (self.src_rate, self.src_ch)
    }
}
