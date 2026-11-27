"""Stable WASAPI endpoint selection across device index changes."""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def _isolated_env(root: Path):
    return {"SALTPLAYER_DATA": str(root / "data"), "LOCALAPPDATA": str(root),
            "XDG_DATA_HOME": str(root)}


with tempfile.TemporaryDirectory(prefix="salt-device-import-") as folder:
    with mock.patch.dict(os.environ, _isolated_env(Path(folder))):
        from sp import api


class TestAudioDeviceSelection(unittest.TestCase):
    def test_endpoint_id_wins_when_indices_change(self):
        devices = [
            {"index": 0, "wasapi_id": "builtin", "name": "Built-in"},
            {"index": 1, "wasapi_id": "usb-a", "name": "USB A"},
        ]
        chosen = api.resolve_audio_device(devices, "usb-a", 0)
        self.assertEqual(chosen["index"], 1)
        reindexed = [dict(devices[1], index=0), dict(devices[0], index=1)]
        chosen = api.resolve_audio_device(reindexed, "usb-a", 0)
        self.assertEqual(chosen["index"], 0)

    def test_missing_endpoint_falls_back_to_legacy_index(self):
        devices = [{"index": 3, "wasapi_id": "usb-a", "name": "USB A"}]
        self.assertEqual(api.resolve_audio_device(devices, "gone", 3), devices[0])

    def test_missing_endpoint_and_index_use_default(self):
        devices = [{"index": 3, "wasapi_id": "usb-a", "name": "USB A", "is_default": True}]
        self.assertEqual(api.resolve_audio_device(devices, "gone", None), devices[0])


if __name__ == "__main__":
    unittest.main()
