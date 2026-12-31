//! EBU R128 / ITU-R BS.1770-4 响度（Integrated Loudness）与 4× 过采样真峰值扫描。
//!
//! 全部流式计算：K 加权平方滑动窗只存 400 ms，真峰只存 48 样本历史，内存与文件时长无关。
//!   · K 加权：二阶高架（1681.97 Hz, +4 dB）+ RLB 二阶高通（38.14 Hz），按 libebur128
//!     同一套预畸变双线性变换在实际采样率 fs 下计算系数；
//!   · 门控：400 ms 块、75% 重叠（每 100 ms 一块）；绝对门 -70 LUFS，相对门 -10 LU；
//!   · 声道权重（功率域 G_i）：前左/前右/中置 = 1.0，环绕/侧环/后环 = 1.41，LFE = 0；
//!   · 真峰：4× 多相 Kaiser-sinc 插值（每相 48 抽头，β=10，逐相直流归一）+ 原始样本幅值最大值；
//!   · 块加权功率序列导出给 Python 侧做整专辑合并门控（RG album gain）。

use std::f64::consts::PI;
use std::fs::File;
use std::path::Path;
use std::sync::OnceLock;

use symphonia::core::audio::{Channels, SampleBuffer};
use symphonia::core::codecs::{
    DecoderOptions, CODEC_TYPE_MP1, CODEC_TYPE_MP2, CODEC_TYPE_MP3, CODEC_TYPE_NULL,
    CODEC_TYPE_VORBIS,
};
use symphonia::core::errors::Error as SymError;
use symphonia::core::formats::{FormatOptions, SeekMode, SeekTo};
use symphonia::core::io::MediaSourceStream;
use symphonia::core::meta::MetadataOptions;
use symphonia::core::probe::Hint;
use symphonia::core::units::{Time, TimeBase};

#[repr(C)]
#[derive(Clone, Copy, Debug, Default)]
pub struct LoudnessStats {
    pub lufs: f64,
    pub true_peak: f64,
    pub block_ms: u32,
    pub n_blocks: u32,
    pub rate: u32,
    pub channels: u32,
}

const REF_OFFSET_DB: f64 = -0.691;
const ABS_GATE_LUFS: f64 = -70.0;
const REL_GATE_LU: f64 = -10.0;

fn bessel_i0(x: f64) -> f64 {
    let mut sum = 1.0f64;
    let mut term = 1.0f64;
    let half = x * 0.5;
    for k in 1..64 {
        let r = half / k as f64;
        term *= r * r;
        sum += term;
        if term < 1e-18 * sum {
            break;
        }
    }
    sum
}

#[derive(Clone, Copy)]
struct Biquad {
    b0: f64,
    b1: f64,
    b2: f64,
    a1: f64,
    a2: f64,
    x1: f64,
    x2: f64,
    y1: f64,
    y2: f64,
}

impl Biquad {
    fn new(b0: f64, b1: f64, b2: f64, a1: f64, a2: f64) -> Self {
        Self { b0, b1, b2, a1, a2, x1: 0.0, x2: 0.0, y1: 0.0, y2: 0.0 }
    }

    #[inline]
    fn run(&mut self, x: f64) -> f64 {
        let y = self.b0 * x + self.b1 * self.x1 + self.b2 * self.x2
            - self.a1 * self.y1 - self.a2 * self.y2;
        self.x2 = self.x1;
        self.x1 = x;
        self.y2 = self.y1;
        self.y1 = y;
        y
    }
}

fn k_filters(fs: f64) -> [Biquad; 2] {
    let f0 = 1681.974450955533;
    let g = 3.999843853973347;
    let q = 0.7071752369554196;
    let k = (PI * f0 / fs).tan();
    let vh = 10f64.powf(g / 20.0);
    let vb = vh.powf(0.4996667741545416);
    let den = 1.0 + k / q + k * k;
    let shelf = Biquad::new(
        (vh + vb * k / q + k * k) / den,
        2.0 * (k * k - vh) / den,
        (vh - vb * k / q + k * k) / den,
        2.0 * (k * k - 1.0) / den,
        (1.0 - k / q + k * k) / den,
    );
    let f0h = 38.13547087602444;
    let qh = 0.5001900373797793;
    let kh = (PI * f0h / fs).tan();
    let den_h = 1.0 + kh / qh + kh * kh;
    let b0h = 1.0 / den_h;
    let hp = Biquad::new(
        b0h,
        -2.0 * b0h,
        b0h,
        2.0 * (kh * kh - 1.0) / den_h,
        (1.0 - kh / qh + kh * kh) / den_h,
    );
    [shelf, hp]
}

fn tp_kernels() -> &'static [Vec<f64>; 3] {
    static K: OnceLock<[Vec<f64>; 3]> = OnceLock::new();
    K.get_or_init(|| {
        let beta = 10.0;
        let i0b = bessel_i0(beta);
        let fc = 0.45f64;
        let m_half = 24.0f64;
        let mut phases: [Vec<f64>; 3] = [Vec::new(), Vec::new(), Vec::new()];
        for (pi, frac) in [0.25f64, 0.5, 0.75].iter().enumerate() {
            let mut w = vec![0.0f64; 48];
            let mut sum = 0.0;
            for (j, slot) in w.iter_mut().enumerate() {
                // u = t - k：插值目标 t = n - 24 + frac，样本 x[n-j] ⇒ u = j - 24 + frac
                let u = (j as f64) - 24.0 + frac;
                let au = u.abs();
                if au >= m_half {
                    continue;
                }
                let r = au / m_half;
                let win = bessel_i0(beta * (1.0 - r * r).sqrt()) / i0b;
                let sinc = if au < 1e-12 {
                    2.0 * fc
                } else {
                    (2.0 * PI * fc * u).sin() / (PI * u)
                };
                *slot = sinc * win;
                sum += *slot;
            }
            if sum.abs() > 1e-12 {
                for v in w.iter_mut() {
                    *v /= sum;
                }
            }
            // tp_hist 窗口按「最老 → 最新」排列（index 47 是最新 x[n]）：
            // w[i] 配 x[n-(47-i)] ⇒ u = (47-i) - 24 + frac = 23 + frac - i，直接逆序存放让内层循环连续。
            w.reverse();
            phases[pi] = w;
        }
        phases
    })
}

struct ChannelMeter {
    k1: Biquad,
    k2: Biquad,
    weight: f64,
    ring: Vec<f64>,
    ring_pos: usize,
    sum_sq: f64,
    tp_hist: [f32; 48],
    tp_peak: f64,
}

impl ChannelMeter {
    fn new(rate: u32, block: usize, weight: f64) -> Self {
        let [k1, k2] = k_filters(rate as f64);
        Self {
            k1,
            k2,
            weight,
            ring: vec![0.0; block],
            ring_pos: 0,
            sum_sq: 0.0,
            tp_hist: [0.0; 48],
            tp_peak: 0.0,
        }
    }

    #[inline]
    fn push(&mut self, x: f32) {
        let xv = if x.is_finite() { x } else { 0.0 };
        let ax = xv.abs() as f64;
        if ax > self.tp_peak {
            self.tp_peak = ax;
        }
        // 连续 48 样本滑窗（192B memmove，无取模分支），内层点积可被 LLVM 自动向量化。
        self.tp_hist.copy_within(1..48, 0);
        self.tp_hist[47] = xv;
        let kernels = tp_kernels();
        for k in kernels.iter() {
            let mut acc = 0.0f64;
            let buf = &self.tp_hist[..];
            for i in 0..48 {
                acc += buf[i] as f64 * k[i];
            }
            let a = acc.abs();
            if a > self.tp_peak {
                self.tp_peak = a;
            }
        }

        let v = self.k2.run(self.k1.run(xv as f64));
        let sq = v * v;
        self.sum_sq -= self.ring[self.ring_pos];
        self.ring[self.ring_pos] = sq;
        self.sum_sq += sq;
        self.ring_pos = (self.ring_pos + 1) % self.ring.len();
    }

    /// 段首预滚预热：只推进 K 加权滤波器状态，不计入积分功率环与真峰。
    #[inline]
    fn push_warmup(&mut self, x: f32) {
        let xv = if x.is_finite() { x as f64 } else { 0.0 };
        let _ = self.k2.run(self.k1.run(xv));
    }

    #[inline]
    fn weighted_power(&self) -> f64 {
        self.weight * (self.sum_sq / self.ring.len() as f64).max(0.0)
    }
}

fn channel_flags_ordered() -> [Channels; 26] {
    use Channels as C;
    [
        C::FRONT_LEFT, C::FRONT_RIGHT, C::FRONT_CENTRE, C::LFE1,
        C::REAR_LEFT, C::REAR_RIGHT, C::FRONT_LEFT_CENTRE, C::FRONT_RIGHT_CENTRE,
        C::REAR_CENTRE, C::SIDE_LEFT, C::SIDE_RIGHT, C::TOP_CENTRE,
        C::TOP_FRONT_LEFT, C::TOP_FRONT_CENTRE, C::TOP_FRONT_RIGHT,
        C::TOP_REAR_LEFT, C::TOP_REAR_CENTRE, C::TOP_REAR_RIGHT,
        C::REAR_LEFT_CENTRE, C::REAR_RIGHT_CENTRE, C::FRONT_LEFT_WIDE,
        C::FRONT_RIGHT_WIDE, C::FRONT_LEFT_HIGH, C::FRONT_CENTRE_HIGH,
        C::FRONT_RIGHT_HIGH, C::LFE2,
    ]
}

fn channel_weight(flag: Channels) -> f64 {
    use Channels as C;
    if flag.contains(C::LFE1) || flag.contains(C::LFE2) {
        return 0.0;
    }
    if flag.intersects(C::SIDE_LEFT | C::SIDE_RIGHT | C::REAR_LEFT | C::REAR_RIGHT) {
        return 1.41;
    }
    1.0
}

pub fn lufs_from_power(power: f64) -> f64 {
    REF_OFFSET_DB + 10.0 * power.max(1e-30).log10()
}

pub fn gated_lufs(blocks: &[f64]) -> Option<f64> {
    if blocks.is_empty() {
        return None;
    }
    let abs_lin = 10f64.powf((ABS_GATE_LUFS - REF_OFFSET_DB) / 10.0);
    let mut sum = 0.0f64;
    let mut cnt = 0usize;
    for &p in blocks {
        if p >= abs_lin {
            sum += p;
            cnt += 1;
        }
    }
    if cnt == 0 || sum <= 0.0 {
        return None;
    }
    let rel_lin = (sum / cnt as f64) * 10f64.powf(REL_GATE_LU / 10.0);
    let mut sum2 = 0.0f64;
    let mut cnt2 = 0usize;
    for &p in blocks {
        if p >= abs_lin && p >= rel_lin {
            sum2 += p;
            cnt2 += 1;
        }
    }
    if cnt2 == 0 || sum2 <= 0.0 {
        return None;
    }
    Some(lufs_from_power(sum2 / cnt2 as f64))
}

fn ts_to_frames(ts: u64, tb: TimeBase, sr: u32) -> i64 {
    if tb.numer == 0 || tb.denom == 0 {
        return ts as i64;
    }
    let secs = ts as f64 * tb.numer as f64 / tb.denom as f64;
    (secs * sr as f64).round() as i64
}

/// `start_sec > 0` 或 `end_sec > start_sec` 时测量源文件的精确时间段（250ms 预滚收敛 K 加权滤波器）。
/// `end_sec <= start_sec` 表示测到文件尾（仍尊重 edit list 的 present_total）。
pub fn measure_file_range(
    path: &str,
    start_sec: f64,
    end_sec: f64,
) -> Result<(LoudnessStats, Vec<f64>), String> {
    let p = Path::new(path);
    if !p.is_file() {
        return Err("file not found".into());
    }
    let file = File::open(p).map_err(|e| format!("open: {e}"))?;
    let mss = MediaSourceStream::new(Box::new(file), Default::default());
    let mut hint = Hint::new();
    if let Some(ext) = p.extension().and_then(|e| e.to_str()) {
        hint.with_extension(&ext.to_ascii_lowercase());
    }
    let probed = symphonia::default::get_probe()
        .format(
            &hint,
            mss,
            &FormatOptions { enable_gapless: true, ..Default::default() },
            &MetadataOptions::default(),
        )
        .map_err(|e| format!("probe: {e}"))?;
    let mut format = probed.format;
    let (track_id, params, mut src_rate, mut src_ch) = {
        let t = format.default_track().ok_or("no track")?;
        if t.codec_params.codec == CODEC_TYPE_NULL {
            return Err("null codec".into());
        }
        (
            t.id,
            t.codec_params.clone(),
            t.codec_params.sample_rate.unwrap_or(0),
            t.codec_params.channels.map(|c| c.count()).unwrap_or(0),
        )
    };
    let self_trim = matches!(
        params.codec,
        CODEC_TYPE_MP1 | CODEC_TYPE_MP2 | CODEC_TYPE_MP3 | CODEC_TYPE_VORBIS
    );
    let ext_l = p
        .extension()
        .and_then(|e| e.to_str())
        .unwrap_or("")
        .to_ascii_lowercase();
    let is_mp4 = matches!(ext_l.as_str(), "m4a" | "mp4" | "m4v" | "mov" | "m4b");
    // 声道数未知（部分 AAC/MP4）时不能在这硬猜，调用方可退回 ffmpeg ebur128
    let mut edit_start = 0u64;
    let mut present_total = params.n_frames;
    if is_mp4 {
        if let Some((skip, pres)) = crate::decode::mp4_edit_pub(path, src_rate.max(1)) {
            edit_start = skip;
            if pres.is_some() {
                present_total = pres;
            }
        }
    }
    let time_base = params.time_base.unwrap_or_else(|| TimeBase::new(1, src_rate.max(1)));
    let mut skip_frames = 0u64;
    let start_s = if start_sec.is_finite() && start_sec > 0.0 { start_sec } else { 0.0 };
    let range_active = start_s > 0.0 || (end_sec.is_finite() && end_sec > start_s && end_sec > 0.0);
    let mut warm_remaining: u64 = 0;
    if range_active {
        if src_rate == 0 {
            return Err("range loudness needs src_rate".into());
        }
        let start_f = (start_s * src_rate as f64).round().max(0.0) as u64;
        let end_f = if end_sec.is_finite() && end_sec > start_s {
            (end_sec * src_rate as f64).round().max(start_f as f64) as u64
        } else {
            u64::MAX
        };
        let out_frames = end_f.saturating_sub(start_f).min(present_total.unwrap_or(u64::MAX));
        present_total = Some(out_frames.max(1));
        let pre_f = (src_rate as u64) / 4; // 250ms K 滤波器预滚
        let pre_start_f = start_f.saturating_sub(pre_f);
        let seek_target_file = edit_start.saturating_add(pre_start_f);
        let mut cur_pres = 0u64;
        if seek_target_file > 0 || edit_start > 0 {
            let time = Time::new(seek_target_file / src_rate as u64,
                                 (seek_target_file % src_rate as u64) as f64 / src_rate as f64);
            let seeked = format
                .seek(SeekMode::Accurate, SeekTo::Time { time, track_id: Some(track_id) })
                .map_err(|e| format!("seek: {e}"))?;
            let actual = ts_to_frames(seeked.actual_ts, time_base, src_rate).max(0) as u64;
            cur_pres = actual.saturating_sub(edit_start);
            // 粗 seek  overshoot 越过段首（超出预滚起点）时回退到 0 精确跳帧，保证区间起点不漂移
            if cur_pres > start_f {
                let t0 = Time::new(0, 0.0);
                let s0 = format
                    .seek(SeekMode::Accurate, SeekTo::Time { time: t0, track_id: Some(track_id) })
                    .map_err(|e| format!("seek0: {e}"))?;
                let a0 = ts_to_frames(s0.actual_ts, time_base, src_rate).max(0) as u64;
                cur_pres = a0.saturating_sub(edit_start);
            }
        }
        let skip_total = start_f.saturating_sub(cur_pres);
        warm_remaining = skip_total.min(pre_f);
        skip_frames = skip_total - warm_remaining;
    } else if edit_start > 0 {
        if src_rate == 0 {
            return Err("mp4 needs src_rate".into());
        }
        let time = Time::new(edit_start / src_rate as u64,
                             (edit_start % src_rate as u64) as f64 / src_rate as f64);
        let seeked = format
            .seek(SeekMode::Accurate, SeekTo::Time { time, track_id: Some(track_id) })
            .map_err(|e| format!("seek: {e}"))?;
        let actual = ts_to_frames(seeked.actual_ts, time_base, src_rate).max(0) as u64;
        skip_frames = edit_start.saturating_sub(actual);
    }
    let mut decoder = symphonia::default::get_codecs()
        .make(&params, &DecoderOptions::default())
        .map_err(|e| format!("decoder: {e}"))?;
    if edit_start > 0 || (range_active && skip_frames > 0) {
        decoder.reset();
    }

    let mut meters: Vec<ChannelMeter> = Vec::new();
    let mut block = 0usize;
    let mut step = 0usize;
    let mut block_powers: Vec<f64> = Vec::new();
    let mut pushed: u64 = 0;
    let mut next_tick: u64 = 0;

    loop {
        let packet = match format.next_packet() {
            Ok(pkt) => pkt,
            Err(SymError::ResetRequired) => {
                decoder.reset();
                continue;
            }
            Err(SymError::IoError(ref e)) if e.kind() == std::io::ErrorKind::UnexpectedEof => break,
            Err(SymError::DecodeError(_)) => continue,
            Err(e) => return Err(format!("packet: {e}")),
        };
        if packet.track_id() != track_id {
            continue;
        }
        let decoded = match decoder.decode(&packet) {
            Ok(d) => d,
            Err(SymError::DecodeError(_)) => continue,
            Err(SymError::ResetRequired) => {
                decoder.reset();
                continue;
            }
            Err(e) => return Err(format!("decode: {e}")),
        };
        let spec = *decoded.spec();
        let frames = decoded.frames();
        if frames == 0 {
            continue;
        }
        if meters.is_empty() {
            if src_rate == 0 {
                src_rate = spec.rate;
            }
            if src_ch == 0 {
                src_ch = spec.channels.count();
            }
            if src_rate == 0 || src_ch == 0 {
                return Err("no stream shape".into());
            }
            block = (src_rate as usize * 4) / 10;
            step = src_rate as usize / 10;
            let flags: Vec<Channels> = channel_flags_ordered()
                .into_iter()
                .filter(|f| spec.channels.contains(*f))
                .collect();
            for c in 0..src_ch {
                let w = if c < flags.len() { channel_weight(flags[c]) } else { 1.0 };
                meters.push(ChannelMeter::new(src_rate, block, w));
            }
            next_tick = block as u64;
        }

        let mut sb = SampleBuffer::<f32>::new(frames as u64, spec);
        sb.copy_interleaved_ref(decoded);
        let data = sb.samples();
        let pkt_ch = spec.channels.count();

        let (trim_start, trim_end) = if self_trim {
            (0usize, 0usize)
        } else {
            let ts = (packet.trim_start() as usize).min(frames);
            let te = (packet.trim_end() as usize).min(frames - ts);
            (ts, te)
        };
        let keep = frames - trim_start - trim_end;
        let mut offset = trim_start;
        let mut count = keep;
        if skip_frames > 0 {
            let skip = skip_frames.min(count as u64) as usize;
            skip_frames -= skip as u64;
            offset += skip;
            count -= skip;
        }
        if count == 0 {
            continue;
        }
        if warm_remaining > 0 {
            let w = (warm_remaining as usize).min(count);
            for f in offset..(offset + w) {
                let row = &data[f * pkt_ch..(f + 1) * pkt_ch];
                for (c, m) in meters.iter_mut().enumerate() {
                    m.push_warmup(row[c]);
                }
            }
            offset += w;
            count -= w;
            warm_remaining -= w as u64;
            if count == 0 {
                continue;
            }
        }
        for f in offset..(offset + count) {
            if let Some(total) = present_total {
                if pushed >= total {
                    break;
                }
            }
            let row = &data[f * pkt_ch..(f + 1) * pkt_ch];
            for (c, m) in meters.iter_mut().enumerate() {
                m.push(row[c]);
            }
            pushed += 1;
            if pushed >= next_tick && next_tick >= block as u64 {
                let mut bp = 0.0f64;
                for m in meters.iter() {
                    bp += m.weighted_power();
                }
                block_powers.push(bp);
                next_tick += step as u64;
            }
        }
        if let Some(total) = present_total {
            if pushed >= total {
                break;
            }
        }
    }

    if block_powers.is_empty() {
        return Err("insufficient audio for one 400 ms block".into());
    }
    let lufs = gated_lufs(&block_powers).unwrap_or(-70.0);
    let tp = meters.iter().map(|m| m.tp_peak).fold(0.0f64, f64::max);
    let stats = LoudnessStats {
        lufs,
        true_peak: tp,
        block_ms: 100,
        n_blocks: block_powers.len() as u32,
        rate: src_rate,
        channels: src_ch as u32,
    };
    Ok((stats, block_powers))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn biquad_and_gate_math_behave() {
        // 恒定功率 p 的块：LUFS = -0.691 + 10*log10(p)
        let p = 0.01f64; // -20 dBFS 能量
        let blocks = vec![p; 100];
        let l = gated_lufs(&blocks).unwrap();
        assert!((l - (-0.691 + 10.0 * p.log10())).abs() < 1e-9, "l={l}");
        // 混入大量极静块（-90 LUFS）与少量中等块，绝对门与相对门都应排除
        let mut mix = vec![0.00001f64; 500];
        mix.extend(vec![p; 100]);
        let l2 = gated_lufs(&mix).unwrap();
        assert!((l2 - l).abs() < 1e-9, "gating failed: l2={l2} vs {l}");
    }

    #[test]
    fn k_weighting_passes_1khz_roughly_unity_and_boosts_3khz() {
        // 在 48 kHz 下 1 kHz 处 K 加权增益约 +0.6 dB 左右（绝对幅度在容差内接近原值），
        // 3 kHz 处比 50 Hz 处明显抬升（高架特性）。
        let fs = 48000u32;
        let measure_amp = |freq: f64| -> f64 {
            let [mut k1, mut k2] = k_filters(fs as f64);
            let mut peak = 0f64;
            for n in 0..48000 {
                let t = n as f64 / fs as f64;
                let x = (2.0 * PI * freq * t).sin() * 0.5;
                let y = k2.run(k1.run(x));
                if n > 4800 {
                    peak = peak.max(y.abs());
                }
            }
            peak
        };
        let a1k = measure_amp(1000.0);
        let a3k = measure_amp(3000.0);
        let a50 = measure_amp(50.0);
        assert!((a1k / 0.5 - 1.0).abs() < 0.15, "1k ratio={}", a1k / 0.5);
        assert!(a3k > a1k * 1.05, "3k should exceed 1k: {} vs {}", a3k, a1k);
        assert!(a50 < a1k * 0.8, "50Hz should be rolled off: {} vs {}", a50, a1k);
    }
}
