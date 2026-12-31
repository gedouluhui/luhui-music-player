# -*- coding: utf-8 -*-
"""Rust 音频核心（salt_audio.dll）的 A/B 对照与回退路径回归。

这些用例保证三件事：
  1. Rust 块链 / 限幅器 / 打包与 Python 参考实现数值一致（冷路径逐位相同，
     热路径误差在 float32 1–2 ULP 量级），不会因为换实现悄悄换了声音；
  2. Rust 不可用或被禁时引擎无感退回参考实现，功能不丢；
  3. 抖动、容器边界、分块不变性等边界行为在原生实现里同样成立。

dll 未构建时整类跳过（CI 里由「Build Rust audio core」步骤保证构建）。
"""
from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from sp import audio_rs, audioplay, wasapi  # noqa: E402
from sp.limiter import TruePeakLimiter  # noqa: E402

DLL_OK = audio_rs.available() is not None


def _make_engine(rust: bool, rate: int = 96000, ch: int = 2):
    e = audioplay.NativeEngine()
    e._rust = audio_rs if rust else None
    e._rate = rate
    e._ch = ch
    e._gain = 0.8
    e._rg_gain_db = -3.0
    e._balance = 0.3
    e._speakers = True
    e._speakers_amount = 0.35
    e._loudness = False
    e._target_peak = 0.95
    e._downmix_trim = 1.0
    e._sos = audioplay._sos_eq([3.0, 0.0, -2.0, 0.0, 1.5, 0.0, 0.0, 0.0, 2.0, 0.0], rate)
    e._sos_state = None
    e._cf_zi = None
    e._cf_hist = None
    e._fade_in_frames = 0
    e._fade_in_total = 0
    e._lim_on = False
    e._lim = None
    e._internal_fade_used = False
    return e


def _run_pair(er, ep, blocks):
    out_r, out_p = [], []
    for b in blocks:
        out_r.append(er._process_block(b))
        out_p.append(ep._process_block(b))
    return np.concatenate(out_r, axis=0), np.concatenate(out_p, axis=0)


@unittest.skipUnless(DLL_OK, "salt_audio.dll not built")
class TestRustDspParity(unittest.TestCase):
    def test_dll_reports_version(self):
        self.assertTrue(audio_rs.version().startswith("1.6"), audio_rs.version())

    def _scenario(self, setup, rate=96000, ch=2, seed=11, blocks=24, block=480,
                  amp=0.18, tol=2e-5):
        rng = np.random.default_rng(seed)
        data = [(rng.standard_normal((block, ch)) * amp).astype(np.float32)
                for _ in range(blocks)]
        er = _make_engine(True, rate, ch)
        ep = _make_engine(False, rate, ch)
        for e in (er, ep):
            setup(e)
        yr, yp = _run_pair(er, ep, data)
        self.assertEqual(yr.shape, yp.shape)
        self.assertEqual(yr.dtype, np.float32)
        diff = float(np.max(np.abs(yr.astype(np.float64) - yp.astype(np.float64))))
        self.assertLessEqual(diff, tol, "rust vs python maxdiff=%g" % diff)
        # 两条路径的引擎状态读数也应当一致（淡入进度 / AGC / 限幅统计）
        self.assertEqual(er._fade_in_frames, ep._fade_in_frames)
        self.assertAlmostEqual(er._agc_peak, ep._agc_peak, places=5)
        return er, ep

    def test_eq_only_matches_reference(self):
        def setup(e):
            e._gain = 1.0
            e._rg_gain_db = 0.0
            e._balance = 0.0
            e._speakers = False
            e._downmix_trim = 1.0
        self._scenario(setup)

    def test_full_chain_with_crossfeed_replaygain_balance(self):
        def setup(e):
            e._downmix_trim = 0.85
        self._scenario(setup)

    def test_loudness_agc_matches_reference(self):
        def setup(e):
            e._loudness = True
            e._gain = 1.0
        er, ep = self._scenario(setup, amp=0.3)
        self.assertGreater(er._agc_peak, 0.0)

    def test_fade_in_advances_continuously(self):
        def setup(e):
            e._sos = None
            e._speakers = False
            e._balance = 0.0
            e._rg_gain_db = 0.0
            e._gain = 1.0
            e._fade_in_frames = 1500
            e._fade_in_total = 1500

        er = _make_engine(True)
        ep = _make_engine(False)
        for e in (er, ep):
            setup(e)
        x = np.ones((480, 2), np.float32)
        yr = np.concatenate([er._process_block(x.copy()) for _ in range(5)])
        yp = np.concatenate([ep._process_block(x.copy()) for _ in range(5)])
        np.testing.assert_allclose(yr, yp, atol=2e-6)
        # 跨块单调爬升，不允许每块从 0 重来
        self.assertTrue(bool(np.all(np.diff(yr[:, 0]) >= -1e-7)))
        self.assertAlmostEqual(float(yr[0, 0]), 1.0 / 1500.0, places=6)
        self.assertEqual(er._fade_in_frames, 0)
        self.assertEqual(ep._fade_in_frames, 0)
        self.assertTrue(er._internal_fade_used)

    def test_limiter_on_chain_matches_reference(self):
        def setup(e):
            e._lim_on = True
            e._gain = 1.0
            e._rg_gain_db = 0.0
            e._sos = None
            e._speakers = False
            e._balance = 0.0
            if e._rust is None:
                # 参考引擎的限幅器也要强制走纯 Python 状态机，才是真的 A/B
                e._lim = TruePeakLimiter(e._rate, e._ch)
                e._lim._rs = None
        er, ep = self._scenario(setup, amp=0.7, tol=2e-5)
        r_stats = er._lim.stats() if er._lim is not None else None
        p_stats = ep._lim.stats() if ep._lim is not None else None
        self.assertIsNotNone(r_stats)
        self.assertIsNotNone(er._lim.rust_handle(), "rust chain must use native limiter")
        self.assertIsNone(ep._lim.rust_handle(), "reference chain must use python limiter")
        self.assertEqual(r_stats["frames"], p_stats["frames"])
        self.assertAlmostEqual(r_stats["max_gr_db"], p_stats["max_gr_db"], places=3)
        self.assertAlmostEqual(r_stats["output_peak"], p_stats["output_peak"], places=5)
        self.assertLessEqual(r_stats["output_peak"], 0.99)

    def test_rust_failure_falls_back_to_python_once(self):
        rng = np.random.default_rng(3)
        x = (rng.standard_normal((480, 2)) * 0.2).astype(np.float32)
        e = _make_engine(True)
        ref = _make_engine(False)
        with mock.patch.object(audio_rs, "process_block",
                               side_effect=RuntimeError("simulated dll failure")):
            got = e._process_block(x.copy())
        want = ref._process_block(x.copy())
        np.testing.assert_allclose(got, want, atol=1e-6)
        self.assertIsNone(e._rust)
        self.assertIn("simulated dll failure", e._rust_note)

    def test_new_engine_uses_rust_when_available(self):
        e = audioplay.NativeEngine()
        self.assertIs(e._rust, audio_rs)


@unittest.skipUnless(DLL_OK, "salt_audio.dll not built")
class TestRustLimiterParity(unittest.TestCase):
    def _pair(self, rate=48000, ch=2):
        r = TruePeakLimiter(rate, ch)
        p = TruePeakLimiter(rate, ch)
        p._rs = None  # force Python reference
        self.assertIsNotNone(r.rust_handle())
        self.assertIsNone(p.rust_handle())
        return r, p

    def test_cold_signal_is_bit_exact_and_chunk_invariant(self):
        rate = 48000
        rng = np.random.default_rng(20261231)
        n = 48000
        x = (rng.standard_normal((n, 2)) * 0.15).astype(np.float32)
        r, p = self._pair(rate)
        sizes = [1, 2, 3, 5, 8, 13, 257, 1024, 33]
        pos = i = 0
        while pos < n:
            take = sizes[i % len(sizes)]
            i += 1
            blk = x[pos:pos + take]
            yr = r.process(blk)
            yp = p.process(blk)
            self.assertTrue(np.array_equal(yr, yp), "block %d chunk mismatch" % pos)
            pos += take
        self.assertEqual(r.D, 242)
        self.assertEqual(r.stats(), p.stats())
        self.assertEqual(r.stats()["demand_pct"], 0.0)

    def test_hot_sine_matches_reference(self):
        rate = 96000
        n = rate
        t = np.arange(n, dtype=np.float64) / rate
        base = (1.17 * np.sin(2.0 * np.pi * 997.0 * t)).astype(np.float32)
        x = np.stack([base, (base * np.float32(0.8)).astype(np.float32)], axis=1)
        r, p = self._pair(rate)
        yr, yp = [], []
        for i in range(0, n, 480):
            yr.append(r.process(x[i:i + 480]))
            yp.append(p.process(x[i:i + 480]))
        yr = np.concatenate(yr)
        yp = np.concatenate(yp)
        self.assertLessEqual(float(np.max(np.abs(yr - yp))), 1e-6)
        self.assertLessEqual(float(np.max(np.abs(yr))), 0.9801)
        self.assertEqual(int(np.count_nonzero(np.abs(yr) >= 0.9999)), 0)
        self.assertEqual(r.stats(), p.stats())
        st = r.stats()
        self.assertGreater(st["max_gr_db"], 1.0)
        self.assertGreater(st["demand_pct"], 99.0)
        self.assertAlmostEqual(st["input_peak"], 1.17, places=2)

    def test_nan_inf_do_not_poison_state(self):
        r, p = self._pair(48000)
        bad = np.array([[np.nan, np.inf], [-np.inf, 0.2]], np.float32)
        yrs = [r.process(bad), r.process(np.full((256, 2), 0.1, np.float32))]
        yps = [p.process(bad), p.process(np.full((256, 2), 0.1, np.float32))]
        self.assertTrue(np.all(np.isfinite(yrs[1])))
        for a, b in zip(yrs, yps):
            np.testing.assert_allclose(a, b, atol=1e-6)
        self.assertEqual(r.stats()["max_gr_db"], p.stats()["max_gr_db"])


@unittest.skipUnless(DLL_OK, "salt_audio.dll not built")
class TestRustPackParity(unittest.TestCase):
    def _rust_and_ref(self, out, bits, container, dither=False):
        got = wasapi.frames_to_device(out, bits, container, dither=dither)
        with mock.patch.object(audio_rs, "pack_pcm", return_value=None):
            ref = wasapi.frames_to_device(out, bits, container, dither=dither)
        return got, ref

    def test_sixteen_bit_golden_values_match_numpy_byte_for_byte(self):
        vals = np.array([0.0, 1.0, -1.0, 1.5, -1.5, 0.5 / 32768.0,
                         1.5 / 32768.0, 2.5 / 32768.0, 0.25, -0.25], dtype=np.float32)
        for arr in (vals, vals.reshape(-1, 2)):
            got, ref = self._rust_and_ref(arr, 16, 16)
            self.assertEqual(got, ref)

    def test_twentyfour_in_thirtytwo_matches_numpy_byte_for_byte(self):
        rng = np.random.default_rng(5)
        arr = (rng.uniform(-1.2, 1.2, size=(4096, 2))).astype(np.float32)
        arr[0] = [-1.0, 1.0]
        arr[1] = [0.0, 1.0]
        got, ref = self._rust_and_ref(arr, 24, 32)
        self.assertEqual(got, ref)
        self.assertEqual(len(got), arr.size * 4)

    def test_f32_passthrough_and_unsupported_combos(self):
        arr = np.array([[0.25, -0.5]], dtype=np.float32)
        got = wasapi.frames_to_device(arr, 32, 32)
        self.assertEqual(got, arr.astype("<f4").tobytes())
        with self.assertRaises(ValueError):
            wasapi.frames_to_device(arr, 24, 24)

    def test_dither_stays_in_range_and_unbiases_grid_point(self):
        arr = np.full((20000, 2), 0.25, dtype=np.float32)
        raw = wasapi.frames_to_device(arr, 16, 16, dither=True)
        vals = np.frombuffer(raw, dtype="<i2").astype(np.int32)
        self.assertLessEqual(int(np.max(np.abs(vals - 8192))), 1)
        self.assertLess(abs(float(np.mean(vals)) - 8192.0), 0.05)
        self.assertGreater(int(np.count_nonzero(vals != 8192)), 1000)

    def test_pack_rng_argument_keeps_python_reproducible_path(self):
        arr = np.full((64, 2), 0.25, dtype=np.float32)

        class _ZeroRng:
            def random(self, shape):
                return np.zeros(shape)

        got = wasapi.frames_to_device(arr, 16, 16, dither=True, rng=_ZeroRng())
        rows = np.frombuffer(got, dtype="<i2").reshape(-1)
        self.assertTrue(np.all(rows == 8192))


if __name__ == "__main__":
    unittest.main()
