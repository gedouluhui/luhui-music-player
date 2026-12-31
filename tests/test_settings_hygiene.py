"""Settings files must self-heal instead of breaking startup or the audio chain."""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from sp import api  # noqa: E402


class TestSettingsHygiene(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old = os.environ.get("SALTPLAYER_DATA")
        os.environ["SALTPLAYER_DATA"] = self.tmp.name
        Path(self.tmp.name).mkdir(parents=True, exist_ok=True)

    def tearDown(self):
        if self.old is None:
            os.environ.pop("SALTPLAYER_DATA", None)
        else:
            os.environ["SALTPLAYER_DATA"] = self.old
        self.tmp.cleanup()

    def test_non_object_and_wrong_types_fall_back_to_defaults(self):
        path = Path(self.tmp.name) / "settings.json"
        path.write_text('["not", "settings"]', encoding="utf-8")
        self.assertEqual(api.load_settings()["theme"], "dark")
        path.write_text('{"volume": "loud", "theme": "neon", "rate": 99, '
                        '"eq_gains": [1, "x"], "window": {"w": "wide", "x": 10.5}, '
                        '"unknown": 1}', encoding="utf-8")
        s = api.load_settings()
        self.assertEqual(s["volume"], 0.8)
        self.assertEqual(s["theme"], "dark")
        self.assertEqual(s["rate"], 4.0)
        self.assertEqual(len(s["eq_gains"]), 10)
        self.assertEqual(s["eq_gains"][0], 1.0)
        self.assertEqual(s["eq_gains"][1], 0.0)
        self.assertEqual(s["window"]["w"], 1320)
        self.assertEqual(s["window"]["x"], 10)
        self.assertNotIn("unknown", s)

    def test_legacy_last_view_is_normalized(self):
        self.assertEqual(api.DEFAULT_SETTINGS["last_view"], "songs")
        path = Path(self.tmp.name) / "settings.json"
        path.write_text('{"last_view": "library/albums"}', encoding="utf-8")
        self.assertEqual(api.load_settings()["last_view"], "albums")
        self.assertEqual(api.save_settings({"last_view": "library/songs"})["last_view"], "songs")

    def test_save_validates_patch_and_roundtrips(self):
        s = api.save_settings({"volume": 2.5, "eq_gains": [3.0] * 10,
                               "window": {"w": 1200, "x": 5}, "rate": "fast"})
        self.assertEqual(s["volume"], 1.0)
        self.assertEqual(s["rate"], 1.0)
        self.assertEqual(s["window"]["w"], 1200)
        self.assertEqual(s["window"]["x"], 5)
        again = api.load_settings()
        self.assertEqual(again["window"]["w"], 1200)
        self.assertEqual(again["window"]["x"], 5)
        self.assertEqual(s["theme"], "dark")


if __name__ == "__main__":
    unittest.main()
