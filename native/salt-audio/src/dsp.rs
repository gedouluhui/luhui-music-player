//! 单块 DSP 链（Rust 版 `NativeEngine._process_block`）。
//!
//! 处理顺序必须与 Python 参考实现逐条一致，否则「自检里验过的处理」就不再等于
//! 「播放时真正跑的处理」：
//!
//!   1. 下混静态余量 `downmix_trim`（=1.0 时整段跳过）
//!   2. 十段均衡：RBJ 双二阶级联，按帧—节—声道递推（与 scipy.signal.sosfilt 同型）
//!   3. 平衡：等功率声像 `cos/sin((balance+1)·π/4)`
//!   4. 虚拟扬声器（耳机交叉馈电）：对侧声道 → 0.3 ms 延时 → 700 Hz 一阶低通 → 混入，
//!      再整体乘 1/(1+g) 防止单声道内容变响；关闭/强度 0 时一个样本都不动
//!   5. ReplayGain 线性增益
//!   6. 响度均衡：块内峰值软 AGC（衰减系数 0.999，追 target_peak，增益上限 8×）
//!   7. 音量增益
//!   8. 起播淡入：按「已走帧 / 总帧」线性爬升（跨块连续）
//!   9. 共享档真峰值限幅（状态在外部 `Limiter` 里），独占/自检档满刻度裁切
//!
//! 滤波器系数 / 跨声道状态由调用方（Python 引擎）持有并通过指针传入：状态机的
//! 所有权留在引擎一侧，configure 的「同曲线同率不重置状态」语义与参考实现同源。

use crate::limiter::Limiter;
use std::cell::RefCell;
use std::os::raw::c_void;

/// 每线程复用的工作缓冲：实时回调每 ~5 ms 调一次，不能每次都走堆分配器。
#[derive(Default)]
struct DspScratch {
    work: Vec<f64>,
    lp: Vec<f64>,
    fin: Vec<f32>,
    hist: Vec<f32>,
}

thread_local! {
    static DSP_SCRATCH: RefCell<DspScratch> = RefCell::new(DspScratch::default());
}

/// 与 Python `sp/audioplay.py::_process_block` 对应的参数/状态打包。
///
/// 字段类型全部是 C ABI 兼容的；`fade_in` / `fade_total` / `agc_peak` / `fade_used`
/// 为回写字段（输入旧值，输出新值）。
#[repr(C)]
pub struct SaltDspBlock {
    pub rate: f64,
    pub gain: f64,
    pub rg_gain_db: f64,
    pub balance: f64,
    pub speakers: i32,
    pub speakers_amount: f64,
    pub loudness: i32,
    pub target_peak: f64,
    pub downmix_trim: f64,
    pub lim_on: i32,
    pub fade_in: i64,
    pub fade_total: i64,
    pub agc_peak: f64,
    pub fade_used: i32,
    pub n_sections: i32,
    pub lim: *mut c_void,
    /// SOS 系数 (n_sections, 6)：b0,b1,b2,1,a1,a2，行主序，f64
    pub sos: *const f64,
    /// SOS 状态 (n_sections, 2, ch)：f64，行主序
    pub sos_state: *mut f64,
    /// 交叉馈电一阶低通状态 (ch,)：f32
    pub cf_zi: *mut f32,
    /// 交叉馈电延时线历史 (delay, ch)：f32
    pub cf_hist: *mut f32,
    pub cf_delay: i32,
}

impl SaltDspBlock {
    pub fn empty() -> Self {
        Self {
            rate: 48000.0,
            gain: 1.0,
            rg_gain_db: 0.0,
            balance: 0.0,
            speakers: 0,
            speakers_amount: 0.0,
            loudness: 0,
            target_peak: 0.95,
            downmix_trim: 1.0,
            lim_on: 0,
            fade_in: 0,
            fade_total: 0,
            agc_peak: 0.0,
            fade_used: 0,
            n_sections: 0,
            lim: std::ptr::null_mut(),
            sos: std::ptr::null(),
            sos_state: std::ptr::null_mut(),
            cf_zi: std::ptr::null_mut(),
            cf_hist: std::ptr::null_mut(),
            cf_delay: 0,
        }
    }
}

/// 处理一块 `n` 帧、`ch` 声道、交织 float32 音频；`output` 可与 `input` 同址。
pub fn process_block(
    cfg: &mut SaltDspBlock,
    input: &[f32],
    output: &mut [f32],
    n: usize,
    ch: usize,
) -> Result<(), i32> {
    if n == 0 {
        return Ok(());
    }
    debug_assert!(input.len() >= n * ch && output.len() >= n * ch);
    DSP_SCRATCH.with(|cell| match cell.try_borrow_mut() {
        Ok(mut sc) => process_inner(cfg, input, output, n, ch, &mut sc),
        // 理论上不可重入（同一线程的块链不嵌套）；真遇到就直接现分一份，不 panic
        Err(_) => process_inner(cfg, input, output, n, ch, &mut DspScratch::default()),
    })
}

fn process_inner(
    cfg: &mut SaltDspBlock,
    input: &[f32],
    output: &mut [f32],
    n: usize,
    ch: usize,
    sc: &mut DspScratch,
) -> Result<(), i32> {
    let ns = if cfg.n_sections > 0 {
        cfg.n_sections as usize
    } else {
        0
    };
    if ns > 0 && (cfg.sos.is_null() || cfg.sos_state.is_null()) {
        return Err(-3);
    }

    // 工作缓冲：f64 精度。下混余量按参考实现在 f32 里乘（np.float32(trim)）。
    let mut work = std::mem::take(&mut sc.work);
    work.clear();
    let total = n * ch;
    if work.capacity() < total {
        work.reserve(total - work.capacity());
    }
    let trim = cfg.downmix_trim as f32;
    if trim != 1.0 {
        for &s in &input[..total] {
            work.push((s * trim) as f64);
        }
    } else {
        for &s in &input[..total] {
            work.push(s as f64);
        }
    }

    // ---- 十段均衡（DF2T 二阶节级联，与 scipy.signal.sosfilt 同型）
    // 按「节在外、帧在内」逐节过滤；立体声走标量寄存器快路径（状态留在局部变量里，
    // 不逐样本读写内存），与参考实现的运算顺序逐项一致。
    if ns > 0 {
        let sos = unsafe { std::slice::from_raw_parts(cfg.sos, ns * 6) };
        let state = unsafe { std::slice::from_raw_parts_mut(cfg.sos_state, ns * 2 * ch) };
        if ch == 2 {
            for k in 0..ns {
                let sb = &sos[k * 6..k * 6 + 6];
                let (b0, b1, b2, a1, a2) = (sb[0], sb[1], sb[2], sb[4], sb[5]);
                let z0_base = (k * 2) * 2;
                let z1_base = (k * 2 + 1) * 2;
                let mut z0l = state[z0_base];
                let mut z0r = state[z0_base + 1];
                let mut z1l = state[z1_base];
                let mut z1r = state[z1_base + 1];
                for i in 0..n {
                    let i0 = i * 2;
                    let xl = work[i0];
                    let xr = work[i0 + 1];
                    let yl = b0 * xl + z0l;
                    let z0l_n = b1 * xl - a1 * yl + z1l;
                    let z1l_n = b2 * xl - a2 * yl;
                    let yr = b0 * xr + z0r;
                    let z0r_n = b1 * xr - a1 * yr + z1r;
                    let z1r_n = b2 * xr - a2 * yr;
                    work[i0] = yl;
                    work[i0 + 1] = yr;
                    z0l = z0l_n;
                    z1l = z1l_n;
                    z0r = z0r_n;
                    z1r = z1r_n;
                }
                state[z0_base] = z0l;
                state[z0_base + 1] = z0r;
                state[z1_base] = z1l;
                state[z1_base + 1] = z1r;
            }
        } else {
            for k in 0..ns {
                let sb = &sos[k * 6..k * 6 + 6];
                let (b0, b1, b2, a1, a2) = (sb[0], sb[1], sb[2], sb[4], sb[5]);
                let z0_base = (k * 2) * ch;
                let z1_base = (k * 2 + 1) * ch;
                for i in 0..n {
                    for c in 0..ch {
                        let idx = i * ch + c;
                        let x = work[idx];
                        let z0 = state[z0_base + c];
                        let z1 = state[z1_base + c];
                        let y = b0 * x + z0;
                        state[z0_base + c] = b1 * x - a1 * y + z1;
                        state[z1_base + c] = b2 * x - a2 * y;
                        work[idx] = y;
                    }
                }
            }
        }
    }

    // ---- 平衡：等功率声像
    if cfg.balance.abs() > 1e-3 && ch >= 2 {
        let theta = (cfg.balance + 1.0) * std::f64::consts::PI / 4.0;
        let gl = theta.cos();
        let gr = theta.sin();
        for i in 0..n {
            work[i * ch] *= gl;
            work[i * ch + 1] *= gr;
        }
    }

    // ---- 虚拟扬声器（耳机交叉馈电）
    if cfg.speakers != 0 && ch >= 2 && cfg.speakers_amount > 1e-4 {
        let d = cfg.cf_delay.max(1) as usize;
        if cfg.cf_zi.is_null() || cfg.cf_hist.is_null() || cfg.cf_delay < 1 {
            return Err(-4);
        }
        let amount = cfg.speakers_amount.clamp(0.0, 1.0);
        let g = 0.6 * amount;
        let rate = if cfg.rate > 1.0 { cfg.rate } else { 1.0 };
        // 参考实现用 float32 系数与 float32 状态跑 lfilter；这里保持同样的 f32 量化
        // （a1 存 f32、b0=1−a1 在 f64 里算完再量化），状态也按块边界存回 f32。
        let a1 = (-2.0 * std::f64::consts::PI * 700.0 / rate).exp();
        let b0 = (1.0 - a1) as f32 as f64;
        let a1c = a1 as f32 as f64;
        let gf = g as f32 as f64;
        let norm = (1.0 / (1.0 + g)) as f32 as f64;

        let zi = unsafe { std::slice::from_raw_parts_mut(cfg.cf_zi, ch) };
        let hist = unsafe { std::slice::from_raw_parts_mut(cfg.cf_hist, d * ch) };
        let mut lp = std::mem::take(&mut sc.lp);
        lp.clear();
        lp.resize(n * ch, 0.0);
        for i in 0..n {
            for c in 0..ch {
                let x = work[i * ch + c];
                let z = zi[c] as f64;
                let y = b0 * x + z;
                zi[c] = (a1c * y) as f32;
                lp[i * ch + c] = y;
            }
        }
        // 延时流 = [旧历史(d 帧), lp]；第 i 帧混入的是流里的第 i 帧；
        // 新历史 = 流的第 n .. n+d 帧。
        for i in 0..n {
            let (dl, dr) = if i < d {
                (
                    hist[i * ch + 1] as f64,
                    hist[i * ch] as f64,
                )
            } else {
                (
                    lp[(i - d) * ch + 1],
                    lp[(i - d) * ch],
                )
            };
            let l = work[i * ch] + gf * dl;
            let r = work[i * ch + 1] + gf * dr;
            work[i * ch] = l * norm;
            work[i * ch + 1] = r * norm;
            // 历史按 f32 保存：与参考实现开头几块的 f32 状态精度一致
        }
        let mut new_hist = std::mem::take(&mut sc.hist);
        new_hist.clear();
        new_hist.resize(d * ch, 0.0);
        for j in 0..d {
            let stream_idx = n + j; // 0..d+n
            for c in 0..ch {
                let v = if stream_idx < d {
                    hist[stream_idx * ch + c] as f64
                } else {
                    lp[(stream_idx - d) * ch + c]
                };
                new_hist[j * ch + c] = v as f32;
            }
        }
        hist.copy_from_slice(&new_hist);
        sc.lp = lp;
        sc.hist = new_hist;
    }

    // ---- ReplayGain（参考实现把 10^(db/20) 先量化到 f32 再乘）
    if cfg.rg_gain_db.abs() > 1e-9 {
        let rgf = (10f64.powf(cfg.rg_gain_db / 20.0)) as f32 as f64;
        for v in work.iter_mut() {
            *v *= rgf;
        }
    }

    // ---- 响度均衡（软 AGC）
    if cfg.loudness != 0 {
        let mut pk = 0.0f64;
        for &v in work.iter() {
            let a = v.abs();
            if a > pk {
                pk = a;
            }
        }
        let decayed = cfg.agc_peak * 0.999;
        cfg.agc_peak = if pk > decayed { pk } else { decayed };
        if cfg.agc_peak > 1e-4 {
            let ag = (cfg.target_peak / cfg.agc_peak).min(8.0);
            for v in work.iter_mut() {
                *v *= ag;
            }
        }
    }

    // ---- 音量
    let gain = cfg.gain;
    for v in work.iter_mut() {
        *v *= gain;
    }

    // ---- 起播淡入
    cfg.fade_used = 0;
    if cfg.fade_in > 0 {
        cfg.fade_used = 1;
        let total = cfg.fade_total.max(cfg.fade_in).max(1);
        let nf = (cfg.fade_in as usize).min(n);
        let done = total - cfg.fade_in;
        for i in 0..nf {
            // 参考实现以 float32 计算斜坡：done + arange(1..n) 再除 f32(total)
            let ramp = (((done as f32) + (i as f32 + 1.0)) / (total as f32)) as f64;
            let base = i * ch;
            for c in 0..ch {
                work[base + c] *= ramp;
            }
        }
        cfg.fade_in -= nf as i64;
    }

    // ---- 限幅（共享档）或满刻度裁切（独占/自检档）
    if cfg.lim_on != 0 {
        if cfg.lim.is_null() {
            return Err(-2);
        }
        let lim = unsafe { &mut *(cfg.lim as *mut Limiter) };
        if lim.ch != ch {
            return Err(-5);
        }
        let mut fin = std::mem::take(&mut sc.fin);
        fin.clear();
        if fin.capacity() < total {
            fin.reserve(total - fin.capacity());
        }
        for &v in work.iter() {
            fin.push(v as f32);
        }
        lim.process(&fin, output, n);
        sc.fin = fin;
    } else {
        for i in 0..n * ch {
            let v = work[i];
            let c = if v > 1.0 {
                1.0
            } else if v < -1.0 {
                -1.0
            } else {
                v
            };
            output[i] = c as f32;
        }
    }
    sc.work = work;
    Ok(())
}
