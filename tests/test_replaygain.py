"""ReplayGain tag ingestion and native gain application."""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def _isolated_env(root: Path):
    return {
        "SALTPLAYER_DATA": str(root / "data"),
        "LOCALAPPDATA": str(root),
        "XDG_DATA_HOME": str(root),
    }


with tempfile.TemporaryDirectory(prefix="salt-rg-import-") as folder:
    with mock.patch.dict(os.environ, _isolated_env(Path(folder))):
        from sp import api, audioplay, metadata


class TestReplayGain(unittest.TestCase):
    def test_replaygain_tags_are_read_from_a_real_flac(self):
        with tempfile.TemporaryDirectory(prefix="salt-rg-test-") as folder:
            path = Path(folder) / "tone.flac"
            ff = audioplay.NativeEngine.ffmpeg_exe()
            subprocess.run([ff, "-v", "error", "-f", "lavfi", "-i",
                            "sine=frequency=440:duration=0.2", "-ac", "2", "-ar", "44100",
                            str(path)], check=True, capture_output=True)
            from mutagen.flac import FLAC
            tags = FLAC(path)
            tags["REPLAYGAIN_TRACK_GAIN"] = "-3.00 dB"
            tags["REPLAYGAIN_TRACK_PEAK"] = "0.500000"
            tags["REPLAYGAIN_ALBUM_GAIN"] = "-1.50 dB"
            tags["REPLAYGAIN_ALBUM_PEAK"] = "0.800000"
            tags.save()
            meta = metadata.read_track_metadata(str(path))
            self.assertEqual(meta["replaygain_track_gain"], -3.0)
            self.assertEqual(meta["replaygain_track_peak"], 0.5)
            self.assertEqual(meta["replaygain_album_gain"], -1.5)
            self.assertEqual(meta["replaygain_album_peak"], 0.8)

    def test_positive_replaygain_is_limited_by_peak_headroom(self):
        settings = {"replaygain_mode": "track", "replaygain_preamp": 6.0}
        track = {"replaygain_track_gain": 0.0, "replaygain_track_peak": 0.5}
        gain = api.Handler._replaygain_db(settings, track)
        self.assertAlmostEqual(gain, 20.0 * __import__("math").log10(0.98 / 0.5), places=5)

    def test_native_engine_applies_replaygain_without_changing_length(self):
        eng = audioplay.NativeEngine()
        eng.configure(rate=44100, volume=1.0, gains_db=[0.0] * 10, replaygain_db=-6.0)
        x = np.full((128, 2), 0.5, dtype=np.float32)
        y = eng._process_block(x)
        self.assertEqual(y.shape, x.shape)
        self.assertAlmostEqual(float(y[0, 0]), 0.5 * 10 ** (-6.0 / 20.0), places=5)


if __name__ == "__main__":
    unittest.main()
