//! 真峰值前视限幅器（Rust 实现，与 `sp/limiter.py` 的参考算法逐条对应）。
//!
//! 设计约束（对齐 Python 参考实现，见 `sp/limiter.py` 头注）：
//!   · Catmull-Rom 4× 重建估计采样间峰（每帧估 0 / 0.25 / 0.5 / 0.75 四个点）；
//!   · 立体声 linked：每帧取两声道最大值；
//!   · 前视窗 `L = round(rate × 5ms)` 取偶，滑动最大得到需求增益 `d[i]`；
//!   · 攻击 0.6 ms / 释放 120 ms 一阶平滑；整链延迟 `D = L + 2`；
//!   · 整块不需要压缩且增益已回到 1 时**逐位直通**（只延迟 D 帧，一个样本都不乘）；
//!   · 入口净化 NaN/Inf（NaN→0，±Inf→±1），坏块不污染递推状态。
//!
//! 数值语义：`_tp_new` 的立方插值在原实现里以 float32 计算后扩成 float64 存储，
//! 这里保持同样的 f32 运算顺序（Rust 默认不生成 FMA），确保与参考实现可对照。

use std::collections::VecDeque;

pub const DEFAULT_CEILING: f64 = 0.98;
pub const LOOK_MS: f64 = 5.0;
pub const ATTACK_MS: f64 = 0.6;
pub const RELEASE_MS: f64 = 120.0;

/// 前视窗 L（偶数，至少 2）：与 Python `limiter.lookahead_samples` 同一公式。
pub fn lookahead_samples(rate: i64, look_ms: f64) -> usize {
    let mut l = (rate as f64 * look_ms / 1000.0).round() as i64;
    l -= l % 2;
    l.max(2) as usize
}

/// 整条链延迟 D = L + 2（Catmull-Rom 需要两个未来样本）。
#[allow(dead_code)]
pub fn latency_frames(rate: i64, look_ms: f64) -> usize {
    lookahead_samples(rate, look_ms) + 2
}

#[repr(C)]
#[derive(Default, Clone, Copy)]
pub struct LimiterStats {
    pub frames: u64,
    pub demand_frames: u64,
    pub limited_frames: u64,
    pub min_g: f64,
    pub input_peak: f64,
    pub output_peak: f64,
}

pub struct Limiter {
    pub rate: i64,
    pub ch: usize,
    pub ceiling: f64,
    pub look_ms: f64,
    l: usize,
    d: usize,
    a_att: f64,
    a_rel: f64,
    prev3: Vec<f32>,      // 3 * ch，上一块最后 3 帧
    delay: Vec<f32>,      // d * ch，延迟线
    tp: VecDeque<f64>,    // 真峰包络；tp 下标 i 对应全局帧 tp_start + i
    tp_start: i64,
    skip: i64,
    g: f64,
    n_in: i64,
    // 统计（只读回显）
    frames: u64,
    demand_frames: u64,
    limited_frames: u64,
    min_g: f64,
    input_peak: f64,
    output_peak: f64,
    // 复用缓冲，避免每块分配（实时线程上不应反复走堆分配器）
    stage: Vec<f32>,
    buf: Vec<f32>,
    tp_new: Vec<f64>,
    sl: Vec<f64>,
    peaks: Vec<f64>,
    dvals: Vec<f64>,
    gg: Vec<f64>,
}

impl Limiter {
    pub fn new(rate: i64, ch: usize, ceiling: f64, look_ms: f64) -> Self {
        let rate = rate.max(1);
        let l = lookahead_samples(rate, look_ms);
        let d = l + 2;
        let pad = 2 * l + 4;
        let a_att = 1.0 - (-1.0 / (ATTACK_MS / 1000.0 * rate as f64)).exp();
        let a_rel = 1.0 - (-1.0 / (RELEASE_MS / 1000.0 * rate as f64)).exp();
        Self {
            rate,
            ch,
            ceiling,
            look_ms,
            l,
            d,
            a_att,
            a_rel,
            prev3: vec![0.0; 3 * ch],
            delay: vec![0.0; d * ch],
            tp: VecDeque::from(vec![0.0; pad]),
            tp_start: -(pad as i64),
            skip: 2,
            g: 1.0,
            n_in: 0,
            frames: 0,
            demand_frames: 0,
            limited_frames: 0,
            min_g: 1.0,
            input_peak: 0.0,
            output_peak: 0.0,
            stage: Vec::new(),
            buf: Vec::new(),
            tp_new: Vec::new(),
            sl: Vec::new(),
            peaks: Vec::new(),
            dvals: Vec::new(),
            gg: Vec::new(),
        }
    }

    #[inline]
    pub fn latency(&self) -> usize {
        self.d
    }

    pub fn stats(&self) -> LimiterStats {
        LimiterStats {
            frames: self.frames,
            demand_frames: self.demand_frames,
            limited_frames: self.limited_frames,
            min_g: self.min_g,
            input_peak: self.input_peak,
            output_peak: self.output_peak,
        }
    }

    /// 对 `frames` 帧交织立体声/多声道输入做限幅，写入 `dst`（与 `src` 等长且可同址）。
    pub fn process(&mut self, src: &[f32], dst: &mut [f32], frames: usize) {
        let ch = self.ch;
        let n = frames;
        debug_assert!(src.len() >= n * ch && dst.len() >= n * ch);
        if n == 0 {
            return;
        }
        // ---- 入口净化：坏块不能让递推状态变成 NaN
        self.stage.clear();
        self.stage.extend_from_slice(&src[..n * ch]);
        if self.stage.iter().any(|v| !v.is_finite()) {
            for v in self.stage.iter_mut() {
                if v.is_nan() {
                    *v = 0.0;
                } else if *v == f32::INFINITY {
                    *v = 1.0;
                } else if *v == f32::NEG_INFINITY {
                    *v = -1.0;
                }
            }
        }

        let t_prev = self.n_in;
        let l = self.l;
        let d = self.d;
        let ceiling = self.ceiling;

        // ---- 真峰包络（Catmull-Rom 4×，f32 运算顺序与参考实现一致）
        let mut tp_new = std::mem::take(&mut self.tp_new);
        tp_new.clear();
        if tp_new.capacity() < n {
            tp_new.reserve(n - tp_new.capacity());
        }
        for i in 0..n {
            let mut peak = 0.0f32;
            for c in 0..ch {
                let p0 = self.frame_at(i as isize - 3, c);
                let p1 = self.frame_at(i as isize - 2, c);
                let p2 = self.frame_at(i as isize - 1, c);
                let p3 = self.frame_at(i as isize, c);
                let mut out = p1.abs();
                for &t in &[0.25f32, 0.5f32, 0.75f32] {
                    let tt = t * t;
                    let y = 0.5f32
                        * (2.0 * p1
                            + (-p0 + p2) * t
                            + (2.0 * p0 - 5.0 * p1 + 4.0 * p2 - p3) * tt
                            + (-p0 + 3.0 * p1 - 3.0 * p2 + p3) * (tt * t));
                    let ay = y.abs();
                    if ay > out {
                        out = ay;
                    }
                }
                if out > peak {
                    peak = out;
                }
            }
            tp_new.push(peak as f64);
        }

        // ---- 前两次吐的是全局 −2 / −1，跳过（与 Python `_skip = 2` 相同）
        let mut start = 0usize;
        if self.skip > 0 {
            let k = self.skip.min(n as i64) as usize;
            self.skip -= k as i64;
            start = k;
        }
        for &v in &tp_new[start..] {
            self.tp.push_back(v);
        }
        self.tp_new = tp_new;

        // ---- 更新 prev3 为 seg 的最后 3 帧
        let seg_len = n + 3; // seg = [prev3, x]
        let mut new_prev = [0f32; 48];
        for j in 0..3 {
            let seg_idx = (seg_len - 3 + j) as isize; // 0-based 帧号
            let local = seg_idx - 3; // <0 表示来自旧 prev3
            for c in 0..ch {
                new_prev[j * ch + c] = if local < 0 {
                    self.prev3[(3 + local as usize) * ch + c]
                } else {
                    self.stage[local as usize * ch + c]
                };
            }
        }
        self.prev3[..3 * ch].copy_from_slice(&new_prev[..3 * ch]);

        // ---- 需求增益：滑窗最大（窗口 L+1，右端不足用最后一个值补）
        let j0 = t_prev - d as i64;
        let r0 = (j0 - self.tp_start).max(0) as usize;
        let need = n + l;
        let mut sl = std::mem::take(&mut self.sl);
        sl.clear();
        sl.reserve(need.saturating_sub(sl.capacity()));
        {
            let avail = self.tp.len().saturating_sub(r0).min(need);
            for k in 0..avail {
                sl.push(self.tp[r0 + k]);
            }
        }
        if sl.len() < need {
            let fill = sl.last().copied().unwrap_or(0.0);
            sl.resize(need, fill);
        }
        let mut peaks = std::mem::take(&mut self.peaks);
        peaks.clear();
        peaks.resize(n, 0.0);
        {
            let mut dq: VecDeque<usize> = VecDeque::with_capacity(l + 2);
            let mut next = 0usize;
            for i in 0..n {
                let hi = (i + l).min(need - 1);
                while next <= hi {
                    let v = sl[next];
                    while let Some(&b) = dq.back() {
                        if sl[b] <= v {
                            dq.pop_back();
                        } else {
                            break;
                        }
                    }
                    dq.push_back(next);
                    next += 1;
                }
                while let Some(&f) = dq.front() {
                    if f < i {
                        dq.pop_front();
                    } else {
                        break;
                    }
                }
                peaks[i] = sl[*dq.front().unwrap_or(&i)];
            }
        }
        let max_peak = peaks.iter().cloned().fold(0.0f64, f64::max);
        if max_peak > self.input_peak {
            self.input_peak = max_peak;
        }

        // ---- 延迟线缓冲：buf = delay ++ stage；前 n 帧是输出素材，后 d 帧留下
        let mut buf = std::mem::take(&mut self.buf);
        buf.clear();
        if buf.capacity() < (d + n) * ch {
            buf.reserve((d + n) * ch - buf.capacity());
        }
        buf.extend_from_slice(&self.delay);
        buf.extend_from_slice(&self.stage[..n * ch]);

        if max_peak <= ceiling && self.g >= 1.0 - 1e-9 {
            // 冷路径：逐位直通（只延迟 D 帧），一个样本都不乘
            dst[..n * ch].copy_from_slice(&buf[..n * ch]);
            self.delay.copy_from_slice(&buf[n * ch..(n + d) * ch]);
            self.g = 1.0;
            self.frames += n as u64;
        } else {
            let mut gg = std::mem::take(&mut self.gg);
            let mut dvals = std::mem::take(&mut self.dvals);
            gg.clear();
            dvals.clear();
            gg.reserve(n.saturating_sub(gg.capacity()));
            dvals.reserve(n.saturating_sub(dvals.capacity()));
            let mut demand = 0u64;
            for &pk in peaks.iter() {
                let dv = (ceiling / pk.max(1e-12)).min(1.0);
                if dv < 1.0 - 1e-9 {
                    demand += 1;
                }
                dvals.push(dv);
            }
            let att = self.a_att;
            let rel = self.a_rel;
            let mut g = if self.g.is_finite() { self.g } else { 1.0 };
            let mut limited = 0u64;
            let mut gg_min = f64::INFINITY;
            for &dv in dvals.iter() {
                if dv < g {
                    g += (dv - g) * att;
                } else {
                    g += (dv - g) * rel;
                }
                if !g.is_finite() {
                    g = 1.0;
                }
                gg.push(g);
                if g < 1.0 - 1e-6 {
                    limited += 1;
                }
                if g < gg_min {
                    gg_min = g;
                }
            }
            self.g = g;
            if gg_min < self.min_g {
                self.min_g = gg_min;
            }
            self.demand_frames += demand;
            self.limited_frames += limited;
            self.frames += n as u64;
            // 输出 = 延迟样本 × f32(增益)（与参考实现 `(buf * gg.astype(f32))` 一致）
            for i in 0..n {
                let gf = gg[i] as f32;
                let base = i * ch;
                for c in 0..ch {
                    dst[base + c] = buf[base + c] * gf;
                }
            }
            self.delay.copy_from_slice(&buf[n * ch..(n + d) * ch]);
            self.gg = gg;
            self.dvals = dvals;
        }
        self.buf = buf;
        self.sl = sl;
        self.peaks = peaks;

        // output_peak：与参考实现一样在 f32 输出上取绝对值最大
        let mut out_peak = 0f32;
        for &v in &dst[..n * ch] {
            let a = v.abs();
            if a > out_peak {
                out_peak = a;
            }
        }
        if out_peak as f64 > self.output_peak {
            self.output_peak = out_peak as f64;
        }

        // ---- 丢弃不再需要的真峰历史
        let cut = (j0 + n as i64) - self.tp_start;
        if cut > 0 {
            let k = (cut as usize).min(self.tp.len());
            for _ in 0..k {
                self.tp.pop_front();
            }
            self.tp_start += cut;
        }
        self.n_in = t_prev + n as i64;
    }

    #[inline]
    fn frame_at(&self, i: isize, c: usize) -> f32 {
        if i < 0 {
            // seg 的前 3 帧来自 prev3；i ∈ {-3,-2,-1} ⇒ 下标 0,1,2
            self.prev3[((3 + i) as usize) * self.ch + c]
        } else {
            self.stage[i as usize * self.ch + c]
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn lookahead_matches_reference() {
        assert_eq!(lookahead_samples(96000, 5.0), 480);
        assert_eq!(latency_frames(96000, 5.0), 482);
        assert_eq!(lookahead_samples(44100, 5.0), 220);
        assert_eq!(lookahead_samples(8000, 5.0), 40);
    }

    #[test]
    fn cold_signal_is_delayed_bit_exact() {
        let rate = 48000;
        let mut lim = Limiter::new(rate, 2, DEFAULT_CEILING, LOOK_MS);
        let d = lim.latency();
        let n = 4800;
        let mut x = vec![0f32; n * 2];
        for i in 0..n {
            // 低电平正弦，远低于 ceiling
            let s = (i as f32 * 0.05).sin() * 0.2;
            x[i * 2] = s;
            x[i * 2 + 1] = -s;
        }
        let mut y = vec![0f32; n * 2];
        lim.process(&x, &mut y, n);
        assert!(y[..d * 2].iter().all(|&v| v == 0.0));
        assert_eq!(&y[d * 2..], &x[..(n - d) * 2]);
        let st = lim.stats();
        assert_eq!(st.frames, n as u64);
        assert_eq!(st.demand_frames, 0);
        assert_eq!(st.min_g, 1.0);
    }

    #[test]
    fn chunking_is_bit_invariant() {
        let rate = 48000;
        let n = 20000;
        let mut x = vec![0f32; n * 2];
        let mut state = 123456789u32;
        for v in x.iter_mut() {
            // xorshift 噪声 + 偶发大峰
            state ^= state << 13;
            state ^= state >> 17;
            state ^= state << 5;
            let base = (state as f32 / u32::MAX as f32 - 0.5) * 0.6;
            *v = base;
            if state % 997 == 0 {
                *v = 1.4;
            }
        }
        let mut whole = vec![0f32; n * 2];
        let mut l1 = Limiter::new(rate, 2, DEFAULT_CEILING, LOOK_MS);
        l1.process(&x, &mut whole, n);

        let sizes = [1usize, 7, 13, 64, 257, 1024, 33];
        let mut l2 = Limiter::new(rate, 2, DEFAULT_CEILING, LOOK_MS);
        let mut pos = 0usize;
        let mut idx = 0usize;
        let mut pieces: Vec<f32> = Vec::with_capacity(n * 2);
        while pos < n {
            let take = sizes[idx % sizes.len()].min(n - pos);
            idx += 1;
            let mut out = vec![0f32; take * 2];
            l2.process(&x[pos * 2..(pos + take) * 2], &mut out, take);
            pieces.extend_from_slice(&out);
            pos += take;
        }
        assert_eq!(whole, pieces, "limiter output must not depend on block size");
        let a = l1.stats();
        let b = l2.stats();
        assert_eq!(a.frames, b.frames);
        assert_eq!(a.demand_frames, b.demand_frames);
        assert_eq!(a.limited_frames, b.limited_frames);
    }

    #[test]
    fn hot_signal_respects_ceiling_and_has_no_flat_top() {
        let rate = 96000;
        let n = rate as usize; // 1s
        let mut x = vec![0f32; n * 2];
        for i in 0..n {
            let t = i as f64 / rate as f64;
            let s = (1.17 * (2.0 * std::f64::consts::PI * 997.0 * t).sin()) as f32;
            x[i * 2] = s;
            x[i * 2 + 1] = s * 0.8;
        }
        let mut lim = Limiter::new(rate, 2, DEFAULT_CEILING, LOOK_MS);
        let mut y = vec![0f32; n * 2];
        lim.process(&x, &mut y, n);
        let peak = y.iter().fold(0f32, |m, &v| m.max(v.abs()));
        assert!(peak <= 0.9801, "peak={peak}");
        let flat = y.iter().filter(|v| v.abs() >= 0.9999).count();
        assert_eq!(flat, 0);
        let st = lim.stats();
        assert!(st.min_g < 0.9, "min_g={}", st.min_g);
        assert!(st.demand_frames * 100 >= n as u64 * 99, "demand={}", st.demand_frames);
        assert!((st.input_peak - 1.17).abs() < 0.01);
    }

    #[test]
    fn nan_and_inf_are_sanitized() {
        let rate = 48000;
        let mut lim = Limiter::new(rate, 2, DEFAULT_CEILING, LOOK_MS);
        let x = vec![f32::NAN, f32::INFINITY, f32::NEG_INFINITY, 0.1, 0.2, 0.0, 0.0, 0.0];
        let mut y = vec![0f32; 8];
        lim.process(&x, &mut y, 4);
        assert!(y.iter().all(|v| v.is_finite()));
        let st = lim.stats();
        assert!(st.min_g.is_finite() && st.output_peak.is_finite());
    }
}
