"""Private-desktop UI audit must not pass on partial screenshots."""
from __future__ import annotations

import importlib.util
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("run_native_hidden", ROOT / "native" / "run_native_hidden.py")
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)


class TestNativeAuditGate(unittest.TestCase):
    def test_prescan_requires_ok_result_and_populated_tracks(self):
        self.assertFalse(MODULE.audit_scan_succeeded('{"ok": false, "tracks": 8}'))
        self.assertFalse(MODULE.audit_scan_succeeded('{"ok": true, "tracks": 0}'))
        self.assertFalse(MODULE.audit_scan_succeeded('not json'))
        self.assertTrue(MODULE.audit_scan_succeeded('{"ok": true, "tracks": 8}'))

    def test_done_marker_and_all_core_screenshots_are_required(self):
        names = set(MODULE.REQUIRED_AUDIT_SHOTS)
        self.assertFalse(MODULE.ui_audit_passed("ready\naudit-done\n", {"01-home.png"}))
        self.assertTrue(MODULE.ui_audit_passed("ready\naudit-done\n", names))
        self.assertFalse(MODULE.ui_audit_passed("ready\naudit-error boom\naudit-done\n", names))


if __name__ == "__main__":
    unittest.main()
