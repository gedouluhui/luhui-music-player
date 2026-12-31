# -*- coding: utf-8 -*-
"""封面派生管线：EXIF 方向、Lanczos 缩放、透明度与回退契约。"""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


class TestCoverPipeline(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="salt-cover-")
        self.env = mock.patch.dict(os.environ, {"SALTPLAYER_DATA": self.tmp.name})
        self.env.start()
        from sp import metadata
        self.metadata = metadata

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def test_exif_orientation_is_applied_when_downscaling(self):
        from PIL import Image
        # 800x400 横图 + EXIF orientation=6（需顺时针旋转 90° 才是正立 400x800）
        raw = Image.fromarray(np.full((400, 800, 3), 180, dtype=np.uint8))
        exif = raw.getexif()
        exif[274] = 6
        src = os.path.join(self.tmp.name, "rot.jpg")
        raw.save(src, "JPEG", exif=exif)
        out, mime = self.metadata.cover_variant(src, "thumb")  # 240 箱
        self.assertNotEqual(out, src, "should have produced a downscaled variant")
        with Image.open(out) as im:
            self.assertEqual(im.size, (120, 240), "EXIF rotation not applied before fit")
        self.assertEqual(mime, "image/jpeg")

    def test_alpha_png_keeps_png_and_small_images_are_untouched(self):
        from PIL import Image
        rgba = np.zeros((600, 500, 4), dtype=np.uint8)
        rgba[..., 1] = 120
        rgba[..., 3] = 128
        src = os.path.join(self.tmp.name, "alpha.png")
        Image.fromarray(rgba, "RGBA").save(src)
        out, mime = self.metadata.cover_variant(src, "thumb")
        self.assertEqual(mime, "image/png")
        with open(out, "rb") as fh:
            self.assertEqual(fh.read(4), b"\x89PNG")
        with Image.open(out) as im:
            self.assertLessEqual(max(im.size), 240)
            self.assertEqual(im.mode, "RGBA")
        # 小于目标箱：直接发原图（不放大、不重编码）
        small = os.path.join(self.tmp.name, "small.jpg")
        Image.fromarray(np.full((100, 80, 3), 90, dtype=np.uint8)).save(small)
        out2, _ = self.metadata.cover_variant(small, "thumb")
        self.assertEqual(out2, small)

    def test_corrupt_cover_falls_back_to_original(self):
        bad = os.path.join(self.tmp.name, "broken.jpg")
        Path(bad).write_bytes(b"not an image at all")
        out, mime = self.metadata.cover_variant(bad, "art")
        self.assertEqual(out, bad)
        self.assertTrue(mime.startswith("image/"))

    def test_probe_stream_facts_falls_back_to_ffmpeg_when_native_says_no(self):
        from sp import audio_rs, metadata
        path = os.path.join(self.tmp.name, "fake.m4a")
        Path(path).write_bytes(b"")
        fake = mock.Mock()
        fake.stderr = (b"  Stream #0:0: Audio: aac (LC), 48000 Hz, 5.1(side), fltp\n")
        fake.returncode = 0
        with mock.patch.object(audio_rs, "probe_file", return_value=None), \
             mock.patch.object(metadata.subprocess, "run", return_value=fake):
            facts = metadata.probe_stream_facts(path)
        self.assertEqual(facts.get("channels"), 6, facts)
        self.assertEqual(facts.get("sample_rate"), 48000, facts)


if __name__ == "__main__":
    unittest.main()
