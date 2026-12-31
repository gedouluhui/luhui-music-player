//! 流式高质量重采样器（Kaiser 窗 sinc，多相结构）。
//!
//! 设计：
//!   · 任意整数采样率比 `dst/src = L/M`（约分后），按时域多相分解：
//!     输出第 n 帧对应输入位置 `n·M/L`，其分数相位只取 L 个离散值，于是每个相位
//!     的抽头权重在打开文件时一次算好（并用该相位的离散和把直流增益归一到 1）。
//!     热路径上只剩「连续内存 × 权重」点积，无查表插值、无分支。
//!   · 半长 K = 128 输入样本（256 抽头/相位），β = 10 的 Kaiser 窗，
//!     截止 `fc = 0.5 · min(1, dst/src) · 0.96`：下采样在目标 Nyquist 前留过渡带，
//!     上采样在源 Nyquist 前留过渡带，阻带混叠抑制约 −100 dB 量级。
//!   · 相位表按 (src, dst) 全局缓存（Arc）：同一台机器上切歌不再重复算表。
//!   · 输出帧数 = round(输入帧数 × dst / src)，片尾按零样本补足卷积尾。
//!
//! 限制：约分后相位数的上限 `MAX_PHASES = 2048`；超出（非标准怪异采样率）时
//! 构造函数返回 None，解码器随即回退 FFmpeg（不拿低质量近似硬凑）。
//! 所有标准音乐采样率（8k–384k 的各种组合，常见 44.1/48/88.2/96/176.4/192k）相位
//! 数都远小于上限（最坏 640）。

use std::collections::HashMap;
use std::f64::consts::PI;
use std::sync::{Arc, Mutex, OnceLock};

const K: usize = 128;
const TAPS: usize = 2 * K; // 输入抽头数：m ∈ [-(K-1), K]
const BETA: f64 = 10.0;
const CUTOFF_SCALE: f64 = 0.96;
const MAX_PHASES: u64 = 2048;

fn bessel_i0(x: f64) -> f64 {
    let mut sum = 1.0f64;
    let mut term = 1.0f64;
    let half = x * 0.5;
    for k in 1..64 {
        term *= (half / k as f64) * (half / k as f64);
        sum += term;
        if term < 1e-18 * sum {
            break;
        }
    }
    sum
}

fn gcd(mut a: u64, mut b: u64) -> u64 {
    while b != 0 {
        let t = a % b;
        a = b;
        b = t;
    }
    a.max(1)
}

struct Bank {
    l: u64, // 相位个数 = dst/g
    m: u64, // 每输出帧前进的输入帧数分子 = src/g
    weights: Vec<f32>, // [phase * TAPS + tap]
}

fn kernel_value(x: f64, fc: f64, i0_beta: f64) -> f64 {
    let ax = x.abs();
    if ax >= K as f64 {
        return 0.0;
    }
    let r = ax / K as f64;
    let w = bessel_i0(BETA * (1.0 - r * r).sqrt()) / i0_beta;
    let s = if ax < 1e-12 {
        2.0 * fc
    } else {
        (2.0 * PI * fc * x).sin() / (PI * x)
    };
    s * w
}

fn build_bank(src: u32, dst: u32) -> Arc<Bank> {
    let g = gcd(src as u64, dst as u64);
    let l = dst as u64 / g;
    let m = src as u64 / g;
    let ratio = dst as f64 / src as f64;
    let fc = 0.5 * ratio.min(1.0) * CUTOFF_SCALE;
    let i0_beta = bessel_i0(BETA);
    let mut weights = vec![0f32; (l as usize) * TAPS];
    for p in 0..l {
        let frac = p as f64 / l as f64;
        let mut raw = [0f64; TAPS];
        let mut sum = 0f64;
        for (j, slot) in raw.iter_mut().enumerate() {
            let m_i = j as i64 - (K as i64 - 1);
            let x = frac - m_i as f64;
            let v = kernel_value(x, fc, i0_beta);
            *slot = v;
            sum += v;
        }
        let scale = if sum.abs() > 1e-12 { 1.0 / sum } else { 1.0 };
        let base = (p as usize) * TAPS;
        for j in 0..TAPS {
            weights[base + j] = (raw[j] * scale) as f32;
        }
    }
    Arc::new(Bank { l, m, weights })
}

fn cache() -> &'static Mutex<HashMap<(u32, u32), Arc<Bank>>> {
    static CACHE: OnceLock<Mutex<HashMap<(u32, u32), Arc<Bank>>>> = OnceLock::new();
    CACHE.get_or_init(|| Mutex::new(HashMap::new()))
}

fn bank_for(src: u32, dst: u32) -> Option<Arc<Bank>> {
    if src == dst {
        return None;
    }
    let g = gcd(src as u64, dst as u64);
    let l = dst as u64 / g;
    if l > MAX_PHASES {
        return None;
    }
    if let Ok(map) = cache().lock() {
        if let Some(b) = map.get(&(src, dst)) {
            return Some(Arc::clone(b));
        }
    }
    let bank = build_bank(src, dst);
    if let Ok(mut map) = cache().lock() {
        if map.len() >= 16 {
            map.clear();
        }
        map.insert((src, dst), Arc::clone(&bank));
    }
    Some(bank)
}

pub struct SincResampler {
    ch: usize,
    ratio: f64,
    bank: Arc<Bank>,
    hist: Vec<f32>, // 含开头 K-1 帧零（负时间样本），帧交织
    hist_base: i64,
    total_in: u64,
    next_out: u64,
    total_out: Option<u64>,
    eof: bool,
    base: i64, // 下一输出帧对应的输入整数位置 floor(t)
    rem: u64,  // 分数余量（分子，除以 l）
}

impl SincResampler {
    pub fn new(src_rate: u32, dst_rate: u32, ch: usize) -> Option<Self> {
        if src_rate == 0 || dst_rate == 0 || ch == 0 || src_rate == dst_rate {
            return None;
        }
        let bank = bank_for(src_rate, dst_rate)?;
        Some(Self {
            ch,
            ratio: dst_rate as f64 / src_rate as f64,
            bank,
            hist: vec![0f32; (K - 1) * ch],
            hist_base: -(K as i64 - 1),
            total_in: 0,
            next_out: 0,
            total_out: None,
            eof: false,
            base: 0,
            rem: 0,
        })
    }

    /// 追加交织输入帧（目标声道数）。
    pub fn push(&mut self, interleaved: &[f32], frames: usize) {
        debug_assert_eq!(interleaved.len(), frames * self.ch);
        self.hist.extend_from_slice(interleaved);
        self.total_in += frames as u64;
    }

    pub fn finish(&mut self) {
        self.eof = true;
        if self.total_out.is_none() {
            let out = (self.total_in as f64 * self.ratio).round() as u64;
            self.total_out = Some(out);
        }
    }

    pub fn is_done(&self) -> bool {
        self.eof && self.total_out.map_or(false, |t| self.next_out >= t)
    }

    /// 产出至多 `max_frames` 帧输出；返回实际写入的交织帧数。
    pub fn produce(&mut self, dst: &mut [f32], max_frames: usize) -> usize {
        let ch = self.ch;
        if ch == 0 {
            return 0;
        }
        let max_frames = max_frames.min(dst.len() / ch);
        if max_frames == 0 {
            return 0;
        }
        let l = self.bank.l;
        let m = self.bank.m;
        let taps = TAPS;
        let mut produced = 0usize;
        while produced < max_frames {
            if let Some(total) = self.total_out {
                if self.next_out >= total {
                    break;
                }
            }
            let base = self.base;
            let start_frame = base - (K as i64 - 1);
            let need_hi = base + K as i64;
            if need_hi >= self.total_in as i64 && !self.eof {
                break;
            }
            if start_frame < self.hist_base {
                debug_assert!(start_frame >= self.hist_base);
                break;
            }
            let hist_frames = self.hist.len() / ch;
            let start_idx = (start_frame - self.hist_base) as usize;
            let phase = self.rem as usize;
            let w = &self.bank.weights[phase * taps..phase * taps + taps];
            let out_base = produced * ch;
            if ch == 2 {
                let mut al = 0f64;
                let mut ar = 0f64;
                if start_idx < hist_frames {
                    let avail = taps.min(hist_frames - start_idx);
                    let h = &self.hist[start_idx * 2..(start_idx + avail) * 2];
                    for j in 0..avail {
                        let wj = w[j] as f64;
                        al += h[j * 2] as f64 * wj;
                        ar += h[j * 2 + 1] as f64 * wj;
                    }
                }
                dst[out_base] = al as f32;
                dst[out_base + 1] = ar as f32;
            } else {
                for c in 0..ch {
                    let mut acc = 0f64;
                    if start_idx < hist_frames {
                        let avail = taps.min(hist_frames - start_idx);
                        for j in 0..avail {
                            acc += self.hist[(start_idx + j) * ch + c] as f64 * w[j] as f64;
                        }
                    }
                    dst[out_base + c] = acc as f32;
                }
            }
            self.next_out += 1;
            produced += 1;
            self.rem += m;
            if self.rem >= l {
                let adv = self.rem / l;
                self.base += adv as i64;
                self.rem %= l;
            }
        }
        self.prune();
        produced
    }

    fn prune(&mut self) {
        if self.hist.is_empty() {
            return;
        }
        let min_keep = self.base - (K as i64 - 1);
        if min_keep > self.hist_base {
            let drop_frames = ((min_keep - self.hist_base) as usize)
                .min(self.hist.len() / self.ch);
            if drop_frames > 0 {
                let drop_samples = drop_frames * self.ch;
                self.hist.drain(..drop_samples);
                self.hist_base += drop_frames as i64;
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn resample(signal: &[f32], src: u32, dst: u32) -> Vec<f32> {
        let mut r = SincResampler::new(src, dst, 1).expect("resampler");
        r.push(signal, signal.len());
        r.finish();
        let expected = (signal.len() as f64 * dst as f64 / src as f64).round() as usize;
        let mut out = vec![0f32; expected + 1024];
        let mut got = 0usize;
        while got < expected {
            let n = r.produce(&mut out[got..], expected - got);
            if n == 0 {
                break;
            }
            got += n;
        }
        assert_eq!(got, expected, "resampler did not produce all frames");
        out.truncate(expected);
        out
    }

    fn tone(freq: f64, rate: u32, n: usize, amp: f64) -> Vec<f32> {
        (0..n)
            .map(|i| (amp * (2.0 * PI * freq * i as f64 / rate as f64).sin()) as f32)
            .collect()
    }

    #[test]
    fn upsampling_preserves_tone_amplitude_and_frequency() {
        let src = 44100u32;
        let dst = 96000u32;
        let f = 1000.0f64;
        let x = tone(f, src, 44100, 0.5);
        let y = resample(&x, src, dst);
        let start = 2000usize;
        let end = y.len() - 2000;
        let mut peak = 0f64;
        let mut sumsq = 0f64;
        for &v in &y[start..end] {
            peak = peak.max(v.abs() as f64);
            sumsq += (v as f64) * (v as f64);
        }
        let rms = (sumsq / (end - start) as f64).sqrt();
        assert!((peak - 0.5).abs() < 2e-3, "peak={peak}");
        assert!((rms - 0.5 / 2f64.sqrt()).abs() < 1e-3, "rms={rms}");
    }

    #[test]
    fn downsampling_rejects_above_nyquist_alias() {
        let src = 96000u32;
        let dst = 44100u32;
        let x = tone(30000.0, src, 96000, 0.5);
        let y = resample(&x, src, dst);
        let mid = &y[2000..y.len() - 2000];
        let peak = mid.iter().fold(0f32, |m, &v| m.max(v.abs()));
        assert!(peak < 0.5 * 1e-4, "alias peak={peak}");
    }

    #[test]
    fn downsampling_keeps_passband_tone() {
        let src = 96000u32;
        let dst = 44100u32;
        let x = tone(10000.0, src, 96000, 0.5);
        let y = resample(&x, src, dst);
        let mid = &y[2000..y.len() - 2000];
        let peak = mid.iter().fold(0f32, |m, &v| m.max(v.abs()));
        assert!((peak - 0.5).abs() < 5e-3, "peak={peak}");
    }

    #[test]
    fn output_length_tracks_duration_and_chunking_is_invariant() {
        let src = 48000u32;
        let dst = 44100u32;
        let x = tone(440.0, src, 10000, 0.3);
        let a = resample(&x, src, dst);
        let mut r = SincResampler::new(src, dst, 1).unwrap();
        let mut out = Vec::new();
        let mut tmp = vec![0f32; 2048];
        let mut pos = 0usize;
        while pos < x.len() {
            let take = 313.min(x.len() - pos);
            r.push(&x[pos..pos + take], take);
            pos += take;
            loop {
                let n = r.produce(&mut tmp, 2048);
                if n == 0 {
                    break;
                }
                out.extend_from_slice(&tmp[..n]);
            }
        }
        r.finish();
        loop {
            let n = r.produce(&mut tmp, 2048);
            if n == 0 {
                break;
            }
            out.extend_from_slice(&tmp[..n]);
        }
        assert_eq!(out.len(), a.len());
        let maxdiff = out.iter().zip(a.iter()).map(|(p, q)| (p - q).abs()).fold(0f32, f32::max);
        assert!(maxdiff < 1e-5, "chunking changed output: {maxdiff}");
    }

    #[test]
    fn unusual_ratios_are_rejected_instead_of_approximated() {
        assert!(SincResampler::new(44100, 44101, 2).is_none());
        for (a, b) in [(44100, 48000), (96000, 44100), (8000, 44100), (192000, 44100)] {
            assert!(SincResampler::new(a, b, 2).is_some(), "{a}->{b}");
        }
    }
}
