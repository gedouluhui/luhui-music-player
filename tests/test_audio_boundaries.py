"""Audio-boundary regressions; no device is opened and all paths are disposable."""
from __future__ import annotations

import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

with tempfile.TemporaryDirectory(prefix="salt-audio-boundary-import-") as folder:
    with mock.patch.dict(os.environ, {"SALTPLAYER_DATA": str(Path(folder) / "data"),
                                      "LOCALAPPDATA": folder, "XDG_DATA_HOME": folder}):
        from sp import audioplay


class TestAudioBoundaries(unittest.TestCase):
    def setUp(self):
        self.engine = audioplay.NativeEngine()
        self.engine.stop()
        self.engine._rate = 44100
        self.engine._ch = 2
        self.engine._source_rate = 44100
        self.engine._source_bits = 16
        self.engine._source_ch = 2
        self.engine._gain = 1.0
        self.engine._rg_gain_db = 0.0
        self.engine._balance = 0.0
        self.engine._sos = None
        self.engine._loudness = False
        self.engine._speakers = False
        self.engine._fade_in_sec = 0.0
        self.engine._fade_in_frames = 0
        self.engine._internal_fade_used = False
        self.engine._atempo = 1.0

    def test_strict_tail_never_emits_generated_fade_as_bit_perfect(self):
        self.engine._strict_bit_perfect = True
        writes = []
        silences = []
        stream = SimpleNamespace(
            wf=SimpleNamespace(wValidBitsPerSample=16,
                               Format=SimpleNamespace(wBitsPerSample=16)),
            write=lambda block: writes.append(block),
            write_silence=lambda: silences.append(True),
        )
        with mock.patch.object(audioplay._ws, "frames_to_device", return_value=b"pcm"):
            self.engine._write_fade_tail(
                stream, np.full(2, 0.5, dtype=np.float32), 8,
                np.full((8, 2), 0.5, dtype=np.float32))
        self.assertEqual(writes, [], "strict mode generated a fade-out block")
        self.assertEqual(len(silences), 1)
        self.assertTrue(self.engine._internal_fade_used,
                        "generated strict-mode silence did not invalidate bit-perfect")

    def test_generated_priming_or_pause_silence_invalidates_strict_claim(self):
        self.engine._strict_bit_perfect = True
        self.engine._paused = True
        self.engine._ended = False
        out, filled, kind = self.engine._pull_locked(8)
        self.assertEqual((filled, kind), (0, "idle"))
        self.assertTrue(self.engine._internal_fade_used)
        self.assertFalse(np.any(out))

    def test_unknown_source_channel_count_blocks_bit_perfect(self):
        self.engine._mode = "exclusive"
        self.engine._source_ch = 0
        ok, reasons = self.engine._bit_perfect_locked({
            "device_bit_perfect": True, "rate": 44100, "ch": 2,
            "source_bits": 16, "source_rate": 44100, "source_ch": 0,
        })
        self.assertFalse(ok)
        self.assertTrue(any("声道" in reason for reason in reasons), reasons)

    def test_shared_fallback_uses_shared_endpoint_and_enables_limiter(self):
        self.engine._mode = "exclusive"
        self.engine._ended = False
        self.engine._shared_rate = 44100
        self.engine._device_index = 7
        self.engine._shared_device_index = 3
        self.engine._lim_on = False
        with mock.patch.object(self.engine, "_close_exclusive"), \
                mock.patch.object(self.engine, "_open_stream") as opened:
            self.engine._fallback_to_shared("injected")
        opened.assert_called_once_with(44100, 2, 3)
        self.assertEqual(self.engine._mode, "shared")
        self.assertTrue(self.engine._lim_on)

    def test_shared_fallback_restarts_decode_at_shared_rate(self):
        self.engine._mode = "exclusive"
        self.engine._ended = False
        self.engine._path = "track.flac"
        self.engine._rate = 44100
        self.engine._shared_rate = 96000
        self.engine._device_index = 7
        self.engine._shared_device_index = 3
        with mock.patch.object(self.engine, "_close_exclusive"), \
                mock.patch.object(self.engine, "stop"), \
                mock.patch.object(self.engine, "_open_stream") as opened, \
                mock.patch.object(self.engine, "play", return_value={"ok": True}) as played:
            self.engine._fallback_to_shared("injected")
        opened.assert_not_called()
        self.assertEqual(played.call_args.kwargs["rate"], 96000)
        self.assertFalse(played.call_args.kwargs["exclusive"])
        self.assertEqual(played.call_args.kwargs["shared_device_index"], 3)

    def test_prefetch_honors_twenty_second_crossfade_request(self):
        raw = np.zeros((8, 2), dtype="<f4").tobytes()
        with mock.patch.object(self.engine, "_decode", return_value=raw) as decoded:
            result = self.engine.prepare_next("next.flac", seconds=20.25,
                                               rate=44100, ch=2, speed=1.0)
        self.assertEqual(decoded.call_args.kwargs["seconds"], 20.0)
        self.assertTrue(result["ok"])

    def test_preprocessed_crossfade_prefix_bypasses_new_dsp_twice(self):
        self.engine._paused = False
        self.engine._ended = False
        self.engine._eof = True
        self.engine._priming = False
        self.engine._preprocessed_avail = 4
        pcm = np.arange(16, dtype=np.float32).reshape(8, 2)
        self.engine._chunks.append(pcm.copy())
        self.engine._frames_avail = 8
        seen = []

        def process(block):
            seen.append(block.shape[0])
            return block * np.float32(2.0)

        with mock.patch.object(self.engine, "_process_block", side_effect=process):
            out, filled, _kind = self.engine._pull_locked(8)
        self.assertEqual(filled, 8)
        self.assertEqual(seen, [4], "already-processed crossfade samples were processed again")
        np.testing.assert_array_equal(out[:4], pcm[:4])
        np.testing.assert_array_equal(out[4:], pcm[4:] * np.float32(2.0))
        self.assertEqual(self.engine._preprocessed_avail, 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
