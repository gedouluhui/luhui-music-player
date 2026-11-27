"""Web full-list pagination must restart once when its cursor goes stale."""
from __future__ import annotations

import json
import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def extract_function(source: str, header: str) -> str:
    start = source.index(header)
    lines = source[start:].splitlines(keepends=True)
    for index, line in enumerate(lines[1:], 1):
        if line.rstrip("\r\n") == "}":
            return "".join(lines[:index + 1])
    raise AssertionError("function end not found")


class TestWebCursor(unittest.TestCase):
    @unittest.skipUnless(shutil.which("node"), "Node.js is required for the web contract")
    def test_fetch_all_restarts_once_on_cursor_stale(self):
        source = (ROOT / "web" / "app.js").read_text(encoding="utf-8")
        function = extract_function(source, "async function fetchAllTracks(url) {")
        page_url = extract_function(source, "function trackPageUrl(url, cursor) {")
        script = "const FETCH_PAGE = 1000;\n" + page_url + "\n" + function + r"""
let calls = 0;
async function api(path) {
  calls++;
  if (calls === 2) return { error: 'cursor_stale' };
  if (calls === 1 || calls === 3) return { items: [1, 2], next_cursor: 'c2' };
  return { items: [3, 4], next_cursor: null };
}
fetchAllTracks('tracks').then(rows => console.log(JSON.stringify({ rows, calls })));
"""
        result = subprocess.run(["node", "-e", script], capture_output=True, text=True,
                                encoding="utf-8", timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), {"rows": [1, 2, 3, 4], "calls": 4})


if __name__ == "__main__":
    unittest.main()
