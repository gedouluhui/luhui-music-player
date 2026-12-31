"""Regression tests for continuous fades, active-rate EQ and ReplayGain routing."""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from sp import api, audioplay  # noqa: E402


class TestFadeInContinuity(unittest.TestCase):
    def test_multi_block_fade_advances_instead_of_restarting_each_block(self):
        e = audioplay.NativeEngine()
        e._rate = 1000
        e._ch = 1
        e._gain = 1.0
        e._lim_on = False
        e.configure(rate=1000, fade_in_sec=0.01)  # 10 frames
        self.assertEqual(e._fade_in_total, 10)
        out = np.concatenate([
            e._process_block(np.ones((4, 1), np.float32)) for _ in range(4)
        ])
        expected = np.concatenate([np.arange(1, 11, dtype=np.float32) / 10.0,
                                   np.ones(6, np.float32)])
        np.testing.assert_allclose(out[:, 0], expected, atol=1e-6)
        self.assertTrue(bool(np.all(np.diff(out[:, 0]) >= -1e-7)))

    def test_configure_during_playback_does_not_restart_fade_in(self):
        e = audioplay.NativeEngine()
        e._path = "C:/music/playing.flac"
        e._ended = False
        e._rate = 1000
        e._fade_in_frames = 0
        e._fade_in_total = 0
        e.configure(rate=1000, fade_in_sec=2.0, volume=0.6)
        self.assertEqual(e._fade_in_frames, 0)
        self.assertEqual(e._fade_in_total, 0)
        self.assertEqual(e._fade_in_sec, 2.0)

    def test_configure_keeps_eq_and_crossfeed_state_when_dsp_is_unchanged(self):
        e = audioplay.NativeEngine()
        e._rate = 44100
        e._ch = 2
        e._gain = 1.0
        e._lim_on = False
        gains = [6.0, 0, 0, 0, 0, 0, 0, 0, 0, 0]
        e.configure(rate=44100, gains_db=gains, speakers=True, speakers_amount=0.4)
        x = np.ones((64, 2), np.float32) * 0.1
        e._process_block(x.copy())
        state_before = e._sos_state.copy()
        cf_before = e._cf_zi.copy()
        hist_before = e._cf_hist.copy()
        sos_before = e._sos
        e.configure(rate=44100, gains_db=gains, speakers=True, speakers_amount=0.4, volume=0.5)
        np.testing.assert_array_equal(e._sos_state, state_before)
        np.testing.assert_array_equal(e._cf_zi, cf_before)
        np.testing.assert_array_equal(e._cf_hist, hist_before)
        self.assertIs(e._sos, sos_before)
        self.assertAlmostEqual(e._gain, 0.5)

    def test_fade_frame_count_uses_actual_output_rate(self):
        e = audioplay.NativeEngine()
        e._fade_in_sec = 0.5
        self.assertEqual(e._fade_frames_for(44100, True), 22050)
        self.assertEqual(e._fade_frames_for(96000, True), 48000)
        self.assertEqual(e._fade_frames_for(48000, False), 24000)


class _FakeEngine:
    def __init__(self, state):
        self._state = state
        self.configure_kwargs = None
        self.play_kwargs = None

    def available(self):
        return True

    def devices(self):
        return [{"index": 3, "name": "Test DAC", "rate": 48000,
                 "wasapi_id": "endpoint-3", "is_default": True}]

    def state(self):
        return dict(self._state)

    def configure(self, **kw):
        self.configure_kwargs = kw
        return {}

    def play(self, path, **kw):
        self.play_kwargs = {"path": path, **kw}
        return {"ok": True, "mode": "shared", "rate": self._state.get("rate", 44100),
                "channels": 2}

    def stop(self):
        pass


class TestConfigureRoutesActiveRateAndReplayGain(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.env = mock.patch.dict(os.environ, {"SALTPLAYER_DATA": self.tmp.name})
        self.env.start()
        api.save_settings({"replaygain_mode": "track", "replaygain_preamp": 0.0})
        self.state = {"ok": True, "engine": "native", "rate": 44100, "path": "C:/music/a.flac"}
        self.engine = _FakeEngine(self.state)
        self.get_patch = mock.patch.object(api.audioplay, "get", return_value=self.engine)
        self.get_patch.start()

    def tearDown(self):
        self.get_patch.stop()
        self.env.stop()
        self.tmp.cleanup()

    def test_configure_uses_running_rate_and_current_track_replaygain(self):
        handler = api.Handler.__new__(api.Handler)
        row = {"replaygain_track_gain": -6.0, "replaygain_track_peak": 0.5}
        with mock.patch.object(api.db, "query_one", return_value=row):
            result = api.Handler._native_post(handler, {"action": "configure"})
        self.assertTrue(result["ok"])
        self.assertEqual(self.engine.configure_kwargs["rate"], 44100,
                         "EQ rebuilt for shared mix rate instead of active exclusive rate")
        self.assertAlmostEqual(self.engine.configure_kwargs["replaygain_db"], -6.0)

    def test_play_passes_replaygain_to_play_not_configure(self):
        handler = api.Handler.__new__(api.Handler)
        with tempfile.NamedTemporaryFile(suffix=".flac", delete=False) as f:
            media = f.name
        try:
            track = {"id": 7, "path": media, "duration": 120.0, "bit_depth": 16,
                     "sample_rate": 44100, "channels": 2, "bitrate": 900,
                     "replaygain_track_gain": -4.5, "replaygain_track_peak": 0.6}
            with mock.patch.object(api.db, "get_track", return_value=track):
                result = api.Handler._native_post(handler, {"action": "play", "track_id": 7})
            self.assertTrue(result["ok"])
            self.assertNotIn("replaygain_db", self.engine.configure_kwargs)
            self.assertAlmostEqual(self.engine.play_kwargs["replaygain_db"], -4.5)
        finally:
            try:
                os.unlink(media)
            except OSError:
                pass


class TestApiSearchEscaping(unittest.TestCase):
    def test_like_escapes_backslash_wildcards_and_underscore(self):
        self.assertEqual(api._like("a\\b%c_d"), "%a\\\\b\\%c\\_d%")


if __name__ == "__main__":
    unittest.main()
