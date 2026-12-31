//! 浮点 → 设备整型容器的打包（含 TPDF 抖动）。
//!
//! 对应 Python `sp/wasapi.py::frames_to_device` 的整型分支：
//!   · 输入先裁到 [−1, 1]（NaN 保持并最终落 0，不让坏样本变成满幅脉冲）；
//!   · `bits` 位有效、`container` 位容器（16 或 32；24-in-32 是左对齐到高位）；
//!   · `rint` 采用 ties-to-even（银行家舍入）——与 numpy 的 `np.rint` 同口径；
//!   · 整型范围非对称：`[−2^(bits−1), 2^(bits−1)−1]`，`+1.0` 不许绕回负满幅；
//!   · `dither=true` 时在取整前加一份 TPDF（两个独立均匀 [0,1) 之差，峰峰 2 LSB）。
//!
//! 不做抖动时与 Python/numpy 逐字节一致（有对照测试）；抖动开启时分布一致。

use crate::rng::Rng;
use std::cell::RefCell;

thread_local! {
    static DITHER_RNG: RefCell<Rng> = RefCell::new(Rng::new());
}

/// 支持的有效位/容器组合：16-in-16、任意 bits≤32 的 bits-in-32（含 24-in-32）。
pub fn check_format(bits: u32, container: u32) -> bool {
    if container == 16 {
        bits >= 1 && bits <= 16
    } else if container == 32 {
        bits >= 1 && bits <= 32
    } else {
        false
    }
}

/// 把 `src` 个样本打包写入 `dst`，返回写入字节数；参数非法返回负错误码。
pub fn pack_f64(
    src: &[f64],
    bits: u32,
    container: u32,
    dither: bool,
    dst: &mut [u8],
) -> Result<usize, i32> {
    if !check_format(bits, container) {
        return Err(-3);
    }
    let bytes_per = (container / 8) as usize;
    let need = src.len() * bytes_per;
    if dst.len() < need {
        return Err(-4);
    }
    let scale = (1u64 << (bits - 1)) as f64;
    let shift = container - bits;
    let hi = scale - 1.0;

    let emit = |i: usize, q: f64, out: &mut [u8]| {
        let qi = if q.is_nan() {
            0i64
        } else if q <= -scale {
            -(scale as i64)
        } else if q >= hi {
            hi as i64
        } else {
            q as i64
        };
        if container == 16 {
            let v = qi as i16;
            out[i * 2..i * 2 + 2].copy_from_slice(&v.to_le_bytes());
        } else {
            let v = (qi as i32) << shift;
            out[i * 4..i * 4 + 4].copy_from_slice(&v.to_le_bytes());
        }
    };

    if dither {
        DITHER_RNG.with(|cell| {
            let mut rng = cell.borrow_mut();
            for (i, &s) in src.iter().enumerate() {
                let x = if s.is_nan() {
                    f64::NAN
                } else if s > 1.0 {
                    1.0
                } else if s < -1.0 {
                    -1.0
                } else {
                    s
                };
                let v = x * scale + (rng.next_f64() - rng.next_f64());
                emit(i, v.round_ties_even(), dst);
            }
        });
    } else {
        for (i, &s) in src.iter().enumerate() {
            let x = if s.is_nan() {
                f64::NAN
            } else if s > 1.0 {
                1.0
            } else if s < -1.0 {
                -1.0
            } else {
                s
            };
            emit(i, (x * scale).round_ties_even(), dst);
        }
    }
    Ok(need)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn pack(src: &[f64], bits: u32, container: u32, dither: bool) -> Vec<u8> {
        let mut out = vec![0u8; src.len() * (container as usize / 8)];
        let n = pack_f64(src, bits, container, dither, &mut out).unwrap();
        assert_eq!(n, out.len());
        out
    }

    #[test]
    fn sixteen_bit_edges_and_ties_to_even() {
        let src = [0.0, 1.0, -1.0, 1.5, -1.5, 0.5 / 32768.0, 1.5 / 32768.0, 2.5 / 32768.0];
        let b = pack(&src, 16, 16, false);
        let vals: Vec<i16> = b
            .chunks_exact(2)
            .map(|c| i16::from_le_bytes([c[0], c[1]]))
            .collect();
        // ±1.0 必须落在非对称边界，不能把 +1.0 绕回 −32768
        assert_eq!(vals[0], 0);
        assert_eq!(vals[1], 32767);
        assert_eq!(vals[2], -32768);
        assert_eq!(vals[3], 32767);
        assert_eq!(vals[4], -32768);
        // ties-to-even: 0.5→0, 1.5→2, 2.5→2
        assert_eq!(vals[5], 0);
        assert_eq!(vals[6], 2);
        assert_eq!(vals[7], 2);
    }

    #[test]
    fn twentyfour_in_thirtytwo_is_left_aligned() {
        let src = [1.0, -1.0, 0.5];
        let b = pack(&src, 24, 32, false);
        let vals: Vec<i32> = b
            .chunks_exact(4)
            .map(|c| i32::from_le_bytes([c[0], c[1], c[2], c[3]]))
            .collect();
        assert_eq!(vals[0], 0x7F_FFFF << 8);
        assert_eq!(vals[1], (-0x80_0000i32) << 8);
        assert_eq!(vals[2], 0x40_0000 << 8);
    }

    #[test]
    fn dither_stays_in_range_and_has_about_one_lsb_noise() {
        // 常数 0.25 量化后：TPDF 抖动应给出 0 或 ±1 LSB 的抖动值，均值贴近真值
        let lsb = 1.0 / 32768.0;
        let target = 0.25;
        let n = 40000usize;
        let src = vec![target; n];
        let b = pack(&src, 16, 16, true);
        let vals: Vec<i32> = b
            .chunks_exact(2)
            .map(|c| i16::from_le_bytes([c[0], c[1]]) as i32)
            .collect();
        let ideal = target * 32768.0; // 8192.0，正好在格点上
        let err_mean: f64 =
            vals.iter().map(|&v| v as f64 - ideal).sum::<f64>() / n as f64;
        assert!(err_mean.abs() < 0.05, "err_mean={err_mean}");
        let max_dev = vals.iter().map(|&v| (v - 8192).abs()).max().unwrap();
        assert!(max_dev <= 1, "max_dev={max_dev} (TPDF must stay within 1 LSB at a grid point)");
        let changed = vals.iter().filter(|&&v| v != 8192).count();
        assert!(changed > n / 8, "changed={changed}");
        assert!(lsb > 0.0);
    }

    #[test]
    fn f64_rounding_without_dither_matches_round_ties_even() {
        // 0.0001 附近的连续输入不应出现系统性偏置
        let n = 10000usize;
        let src: Vec<f64> = (0..n).map(|i| (i as f64 + 0.5) / n as f64 * 2.0 - 1.0).collect();
        let b = pack(&src, 16, 16, false);
        let vals: Vec<i16> = b
            .chunks_exact(2)
            .map(|c| i16::from_le_bytes([c[0], c[1]]))
            .collect();
        for (i, &v) in vals.iter().enumerate() {
            let expect = (src[i] * 32768.0).round_ties_even().clamp(-32768.0, 32767.0) as i16;
            assert_eq!(v, expect, "i={i}");
        }
    }
}
