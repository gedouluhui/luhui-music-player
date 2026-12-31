# -*- coding: utf-8 -*-
"""dB 频谱与峰值保持 + WASAPI 独占缓冲剩余空间查询。"""
from __future__ import annotations

import sys
import unittest
from unittest import mock
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from sp import audioplay, wasapi  # noqa: E402


class TestSpectrumDb(unittest.TestCase):
    def _engine_with_sine(self, freq: float, rate: int = 48000) -> audioplay.NativeEngine:
        e = audioplay.NativeEngine()
        e._rate = 48000
        e._stream = object()   # 标记流在场
        e._paused = False
        e._ended = False
        t = np.arange(e._spec.size, dtype=np.float32) / rate
        sig = (0.5 * np.sin(2 * np.pi * freq * t)).astype(np.float32)
        e._push_spec(sig)
        return e

    def test_tone_band_rises_and_peaks_above_level_and_zero_when_idle(self):
        e = self._engine_with_sine(1000.0)
        r = e.spectrum_full(32)
        self.assertEqual(len(r["bands"]), 32)
        self.assertEqual(len(r["peaks"]), 32)
        self.assertTrue(all(0.0 <= b <= 1.0 for b in r["bands"]))
        self.assertTrue(all(pk >= b - 1e-4 for pk, b in zip(r["peaks"], r["bands"])))
        # 1kHz 所在频段应明显高于 60 Hz 附近低频段
        freqs = np.geomspace(35.0, 18000.0, 33)
        mid_i = int(np.argmin(np.abs(0.5 * (freqs[:-1] + freqs[1:]) - 1000)))
        low_i = int(np.argmin(np.abs(0.5 * (freqs[:-1] + freqs[1:]) - 60)))
        self.assertGreater(r["bands"][mid_i], r["bands"][low_i] + 0.2,
                           f"1k band={r['bands'][mid_i]} vs 60Hz band={r['bands'][low_i]}")
        # 流消失立即全零（不残留慢衰减）
        e._stream = None
        z = e.spectrum_full(32)
        self.assertTrue(all(v == 0.0 for v in z["bands"]))
        self.assertTrue(all(v == 0.0 for v in z["peaks"]))

    def test_bands_clamped(self):
        e = self._engine_with_sine(440.0)
        self.assertEqual(len(e.spectrum_full(999999)["bands"]), 128)
        self.assertEqual(len(e.spectrum_full(0)["bands"]), 1)


class TestWasapiFreeFrames(unittest.TestCase):
    def test_free_frames_formula(self):
        st = wasapi.ExclusiveStream.__new__(wasapi.ExclusiveStream)
        st.buffer_frames = 1024
        st.period_frames = 256
        with mock.patch.object(st, "padding", return_value=300):
            self.assertEqual(st.free_frames(), 724)
        with mock.patch.object(st, "padding", return_value=1024):
            self.assertEqual(st.free_frames(), 0)


if __name__ == "__main__":
    unittest.main()
