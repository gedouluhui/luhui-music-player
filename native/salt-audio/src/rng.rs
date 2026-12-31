//! xoshiro256** 伪随机数发生器，供 TPDF 抖动使用。
//!
//! 抖动只需要「统计上独立、均匀的 1 LSB 噪声」，不需要密码学强度；这里不引入
//! `rand` 之类的依赖，用时间 / 进程号 / 栈地址 / 原子计数混合种子，零外部依赖，
//! 离线也能构建。

use std::sync::atomic::{AtomicU64, Ordering};

static COUNTER: AtomicU64 = AtomicU64::new(0);

pub struct Rng {
    s: [u64; 4],
}

impl Rng {
    pub fn new() -> Self {
        let now = std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .map(|d| d.as_nanos() as u64)
            .unwrap_or(0x9E37_79B9_7F4A_7C15);
        let counter = COUNTER.fetch_add(1, Ordering::Relaxed);
        let stack = &now as *const u64 as usize as u64;
        let pid = std::process::id() as u64;
        let mut x = now ^ counter.wrapping_mul(0x9E37_79B9_7F4A_7C15)
            ^ stack.rotate_left(17) ^ pid.rotate_left(41);
        let mut seed = [0u64; 4];
        for slot in seed.iter_mut() {
            // SplitMix64：把单一种子扩散成 4 个非零状态字
            x = x.wrapping_add(0x9E37_79B9_7F4A_7C15);
            let mut z = x;
            z = (z ^ (z >> 30)).wrapping_mul(0xBF58_476D_1CE4_E5B9);
            z = (z ^ (z >> 27)).wrapping_mul(0x94D0_49BB_1331_11EB);
            *slot = z ^ (z >> 31);
        }
        if seed.iter().all(|&v| v == 0) {
            seed[0] = 0x9E37_79B9_7F4A_7C15;
        }
        Self { s: seed }
    }

    #[inline]
    pub fn next_u64(&mut self) -> u64 {
        let result = self.s[1].wrapping_mul(5).rotate_left(7).wrapping_mul(9);
        let t = self.s[1] << 17;
        self.s[2] ^= self.s[0];
        self.s[3] ^= self.s[1];
        self.s[1] ^= self.s[2];
        self.s[0] ^= self.s[3];
        self.s[2] ^= t;
        self.s[3] = self.s[3].rotate_left(45);
        result
    }

    /// [0, 1) 上的均匀分布双精度（与 numpy `Generator.random()` 同一构造：
    /// 取高 53 位乘 2^-53）。
    #[inline]
    pub fn next_f64(&mut self) -> f64 {
        (self.next_u64() >> 11) as f64 * (1.0 / 9_007_199_254_740_992.0)
    }
}

#[cfg(test)]
mod tests {
    use super::Rng;

    #[test]
    fn uniform_range_and_mean() {
        let mut r = Rng::new();
        let n = 200_000;
        let mut sum = 0.0f64;
        for _ in 0..n {
            let v = r.next_f64();
            assert!((0.0..1.0).contains(&v));
            sum += v;
        }
        let mean = sum / n as f64;
        assert!((mean - 0.5).abs() < 0.01, "mean={mean}");
    }

    #[test]
    fn distinct_seeds_differ() {
        let mut a = Rng::new();
        let mut b = Rng::new();
        let va: Vec<u64> = (0..8).map(|_| a.next_u64()).collect();
        let vb: Vec<u64> = (0..8).map(|_| b.next_u64()).collect();
        assert_ne!(va, vb);
    }
}
