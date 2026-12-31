//! 椒盐音乐（LuHui Music）原生 DSP 核心 · C ABI 导出。
//!
//! 这一层是实时音频链路里最吃 CPU、也最需要确定性的部分：
//!   · 十段均衡 / 声像 / 交叉馈电 / ReplayGain / 响度 / 淡入 / 限幅的单块处理
//!     （`salt_dsp_process_block`）；
//!   · 真峰值前视限幅器的完整状态机（`salt_limiter_*`）；
//!   · 浮点 → 设备整型容器打包与 TPDF 抖动（`salt_pack_pcm_f64`）。
//!
//! 设计原则：
//!   · 全部 C ABI，无外部依赖；所有导出经 `ffi_guard`（catch_unwind）兜底，panic 永不跨 FFI 展开；
//!   · 滤波器状态由调用方（Python 引擎）持有并传入，保持既有状态机语义与测试可观测性；
//!   · 数值口径与 Python 参考实现一致：关键位置保留 f32 量化 / 运算顺序，便于 A/B 对照；
//!   · 所有入口做参数校验，坏指针/坏尺寸返回负错误码而不是崩溃。

mod decode;
mod dsp;
mod loudness;
mod limiter;
mod pack;
mod resample;
mod rng;

pub use decode::DecInfo;
pub use dsp::SaltDspBlock;
pub use loudness::LoudnessStats;
pub use limiter::{Limiter, LimiterStats};

use std::os::raw::c_char;
use std::panic::{catch_unwind, AssertUnwindSafe};
use std::sync::Once;

static VERSION: &[u8] = b"1.7.1\0";
static PANIC_HOOK_ONCE: Once = Once::new();

/// FFI 边界异常隔离：默认 unwind 模式下捕获 Rust panic 并返回安全错误值，
/// 避免损坏/恶意媒体触发库内部 panic 时直接终止宿主播放器进程。
pub(crate) fn ffi_guard<T, F: FnOnce() -> T>(default: T, f: F) -> T {
    PANIC_HOOK_ONCE.call_once(|| {
        std::panic::set_hook(Box::new(|info| {
            let loc = info
                .location()
                .map(|l| format!("{}:{}", l.file(), l.line()))
                .unwrap_or_default();
            eprintln!("salt_audio: panic contained at FFI boundary ({loc})");
        }));
    });
    catch_unwind(AssertUnwindSafe(f)).unwrap_or(default)
}

/// 返回核心版本字符串（静态存储，调用方不得释放）。
#[no_mangle]
pub extern "C" fn salt_audio_version() -> *const c_char {
    VERSION.as_ptr() as *const c_char
}

// ---------------------------------------------------------------- 限幅器

/// 新建限幅器；参数非法返回空指针。
/// `ceiling` 应在 (0, 1] 内，否则回落到 0.98；`look_ms` 应 > 0，否则回落到 5.0。
#[no_mangle]
pub unsafe extern "C" fn salt_limiter_new(
    rate: u32,
    ch: u32,
    ceiling: f64,
    look_ms: f64,
) -> *mut Limiter {
    ffi_guard(std::ptr::null_mut(), || {
        if rate == 0 || ch == 0 || ch > 16 {
            return std::ptr::null_mut();
        }
        let ceiling = if ceiling.is_finite() && ceiling > 0.0 && ceiling <= 1.0 {
            ceiling
        } else {
            limiter::DEFAULT_CEILING
        };
        let look = if look_ms.is_finite() && look_ms > 0.0 {
            look_ms
        } else {
            limiter::LOOK_MS
        };
        Box::into_raw(Box::new(Limiter::new(rate as i64, ch as usize, ceiling, look)))
    })
}

/// 释放限幅器；空指针安全。
#[no_mangle]
pub unsafe extern "C" fn salt_limiter_free(p: *mut Limiter) {
    ffi_guard((), || {
        if !p.is_null() {
            drop(Box::from_raw(p));
        }
    });
}

/// 处理一块交织 float32 音频；`dst` 可与 `src` 同址。返回 0 成功，负值错误。
#[no_mangle]
pub unsafe extern "C" fn salt_limiter_process(
    p: *mut Limiter,
    src: *const f32,
    dst: *mut f32,
    frames: u32,
) -> i32 {
    ffi_guard(-1, || {
        if p.is_null() || (frames > 0 && (src.is_null() || dst.is_null())) {
            return -1;
        }
        let lim = unsafe { &mut *p };
        let n = frames as usize;
        if n == 0 {
            return 0;
        }
        let total = match n.checked_mul(lim.ch) {
            Some(v) => v,
            None => return -2,
        };
        let input = unsafe { std::slice::from_raw_parts(src, total) };
        let output = unsafe { std::slice::from_raw_parts_mut(dst, total) };
        lim.process(input, output, n);
        0
    })
}

/// 读取统计（帧数、需求帧、限幅帧、最小增益、输入/输出峰）。
#[no_mangle]
pub unsafe extern "C" fn salt_limiter_stats(p: *const Limiter, out: *mut LimiterStats) -> i32 {
    ffi_guard(-1, || {
        if p.is_null() || out.is_null() {
            return -1;
        }
        unsafe { *out = (*p).stats() };
        0
    })
}

/// 整链固定延迟 D（帧）。
#[no_mangle]
pub unsafe extern "C" fn salt_limiter_latency(p: *const Limiter) -> u32 {
    ffi_guard(0, || {
        if p.is_null() {
            return 0;
        }
        unsafe { (*p).latency() as u32 }
    })
}

// ---------------------------------------------------------------- DSP 块

/// 处理一块交织 float32 音频（下混余量 → EQ → 平衡 → 交叉馈电 → RG → 响度 → 音量 →
/// 淡入 → 限幅/裁切）。`dst` 可与 `src` 同址。返回 0 成功，负值错误。
#[no_mangle]
pub unsafe extern "C" fn salt_dsp_process_block(
    cfg: *mut SaltDspBlock,
    src: *const f32,
    dst: *mut f32,
    frames: u32,
    ch: u32,
) -> i32 {
    ffi_guard(-1, || {
        if cfg.is_null() || ch == 0 || ch > 16 {
            return -1;
        }
        if frames == 0 {
            return 0;
        }
        if src.is_null() || dst.is_null() {
            return -1;
        }
        let n = frames as usize;
        let total = match n.checked_mul(ch as usize) {
            Some(v) => v,
            None => return -1,
        };
        let input = unsafe { std::slice::from_raw_parts(src, total) };
        let output = unsafe { std::slice::from_raw_parts_mut(dst, total) };
        match dsp::process_block(unsafe { &mut *cfg }, input, output, n, ch as usize) {
            Ok(()) => 0,
            Err(code) => code,
        }
    })
}

// ---------------------------------------------------------------- 响度 / 真峰扫描

/// EBU R128 响度 + 4× 过采样真峰 + 100ms 块功率序列。
/// 返回块数（>=0）；失败返回 -1。out_blocks 非空时最多写入 max_blocks 个块功率。
#[no_mangle]
pub unsafe extern "C" fn salt_loudness_scan(
    path: *const std::os::raw::c_char,
    out: *mut LoudnessStats,
    out_blocks: *mut f64,
    max_blocks: usize,
) -> isize {
    ffi_guard(-1, || {
        unsafe { loudness_scan_impl(path, 0.0, 0.0, out, out_blocks, max_blocks) }
    })
}

// ---------------------------------------------------------------- 流事实探针

/// 读文件头/首包的真实流事实（采样率/声道/位深/时长），进程内完成，替代一次 ffmpeg 启动。
/// 返回 0 成功；负值失败（格式不支持或文件损坏，调用方回退 ffmpeg 摘要）。
#[no_mangle]
pub unsafe extern "C" fn salt_probe_file(path: *const c_char, out: *mut DecInfo) -> i32 {
    ffi_guard(-1, || {
        if path.is_null() || out.is_null() {
            return -1;
        }
        let Ok(p) = (unsafe { std::ffi::CStr::from_ptr(path).to_str() }) else {
            return -1;
        };
        match decode::probe_file(p) {
            Some(info) => {
                unsafe { *out = info };
                0
            }
            None => -1,
        }
    })
}

// ---------------------------------------------------------------- 打包 / 抖动

/// 把 f64 样本打包进设备容器（16 位整型，或 32 位容器里的高 bits 位整型，如 24-in-32）。
/// `dither != 0` 时叠加 TPDF 抖动。返回写入字节数；负值为错误码。
/// 容器 32/有效 32 的 float32 直通由调用方处理，不走这里。
#[no_mangle]
pub unsafe extern "C" fn salt_pack_pcm_f64(
    src: *const f64,
    samples: u64,
    bits: u32,
    container: u32,
    dither: i32,
    dst: *mut u8,
    cap: usize,
) -> i64 {
    ffi_guard(-1, || {
        if (samples > 0 && (src.is_null() || dst.is_null())) || samples > (1u64 << 40) {
            return -1;
        }
        let n = samples as usize;
        let input = unsafe { std::slice::from_raw_parts(src, n) };
        let out = unsafe { std::slice::from_raw_parts_mut(dst, cap) };
        match pack::pack_f64(input, bits, container, dither != 0, out) {
            Ok(written) => written as i64,
            Err(code) => code as i64,
        }
    })
}

unsafe fn loudness_scan_impl(
    path: *const std::os::raw::c_char,
    start_sec: f64,
    end_sec: f64,
    out: *mut LoudnessStats,
    out_blocks: *mut f64,
    max_blocks: usize,
) -> isize {
    if path.is_null() || out.is_null() {
        return -1;
    }
    let Ok(p) = std::ffi::CStr::from_ptr(path).to_str() else {
        return -1;
    };
    match loudness::measure_file_range(p, start_sec, end_sec) {
        Ok((st, blocks)) => {
            *out = st;
            if !out_blocks.is_null() && max_blocks > 0 {
                let n = blocks.len().min(max_blocks);
                std::ptr::copy_nonoverlapping(blocks.as_ptr(), out_blocks, n);
            }
            blocks.len() as isize
        }
        Err(_) => -1,
    }
}

/// 区间响度/真峰扫描（CUE 分轨等精确片段）：start_sec/end_sec 为源文件内秒数，end_sec<=start_sec 表示到文件尾。
#[no_mangle]
pub unsafe extern "C" fn salt_loudness_scan_range(
    path: *const std::os::raw::c_char,
    start_sec: f64,
    end_sec: f64,
    out: *mut LoudnessStats,
    out_blocks: *mut f64,
    max_blocks: usize,
) -> isize {
    ffi_guard(-1, || {
        unsafe { loudness_scan_impl(path, start_sec, end_sec, out, out_blocks, max_blocks) }
    })
}

#[cfg(test)]
mod ffi_tests {
    use super::*;

    #[test]
    fn ffi_guard_contains_panic_and_recovers() {
        let rc: i32 = ffi_guard(-1, || -> i32 { panic!("simulated malformed media panic") });
        assert_eq!(rc, -1);
        let ok: i32 = ffi_guard(-1, || 42);
        assert_eq!(ok, 42);
    }

    #[test]
    fn null_and_bad_args_return_errors_without_crash() {
        unsafe {
            assert_eq!(salt_limiter_latency(std::ptr::null()), 0);
            assert_eq!(salt_probe_file(std::ptr::null(), std::ptr::null_mut()), -1);
            assert_eq!(salt_loudness_scan_range(
                std::ptr::null(), 0.0, 1.0, std::ptr::null_mut(), std::ptr::null_mut(), 0), -1);
        }
    }
}
