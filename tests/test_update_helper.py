"""Out-of-process updater must distinguish apply and relaunch failures."""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from sp import update, update_helper  # noqa: E402


class TestUpdateHelper(unittest.TestCase):
    def test_relaunch_failure_rolls_back_and_reports_applied_state(self):
        job = {"package": "package.zip", "install_dir": "install", "sha256": "abc",
               "parent_pid": 1, "allow_unsigned": True}
        with mock.patch.object(update_helper, "_wait_for_parent", return_value=True), \
                mock.patch.object(update, "apply_portable_update", return_value={
                    "ok": True, "path": "install", "rollback": "install.rollback-1"}), \
                mock.patch.object(update_helper.subprocess, "Popen", side_effect=OSError("no launcher")), \
                mock.patch.object(update, "rollback_portable_update") as rollback:
            code, result = update_helper.execute_job(job)
        self.assertEqual(code, 1)
        self.assertTrue(result["applied"])
        self.assertTrue(result["rolled_back"])
        rollback.assert_called_once_with("install", "install.rollback-1")


if __name__ == "__main__":
    unittest.main()
