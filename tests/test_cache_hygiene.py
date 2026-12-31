"""Derived cover cache hits must refresh mtime so quota eviction follows usage."""
from __future__ import annotations

import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


class TestCoverCacheTouch(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.env = mock.patch.dict(os.environ, {"SALTPLAYER_DATA": self.tmp.name})
        self.env.start()
        from sp import metadata
        self.metadata = metadata

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def test_touch_refreshes_only_stale_mtime(self):
        p = self.metadata.cover_cache_dir() / "gen_probe.png"
        p.write_bytes(b"x")
        old = time.time() - 7200
        os.utime(p, (old, old))
        self.metadata._touch_cache_hit(p)
        fresh = os.path.getmtime(p)
        self.assertGreater(fresh, old + 3600)
        # 一小时内已经新鲜的命中不重复写元数据
        recent = time.time() - 60
        os.utime(p, (recent, recent))
        before = os.path.getmtime(p)
        self.metadata._touch_cache_hit(p)
        self.assertEqual(os.path.getmtime(p), before)

    def test_text_art_cache_hit_refreshes_mtime(self):
        first = self.metadata.text_art_png("晴天", "专辑", "歌手", px=64)
        self.assertTrue(first and os.path.isfile(first))
        old = time.time() - 7200
        os.utime(first, (old, old))
        second = self.metadata.text_art_png("晴天", "专辑", "歌手", px=64)
        self.assertEqual(first, second)
        self.assertGreater(os.path.getmtime(first), old + 3600)


if __name__ == "__main__":
    unittest.main()
