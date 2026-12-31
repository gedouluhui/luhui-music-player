"""Web paged lists must queue the full filtered catalog, not just loaded pages."""
from __future__ import annotations

import json
import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SOURCE = (ROOT / "web" / "app.js").read_text(encoding="utf-8")


def _function(name: str) -> str:
    start = SOURCE.index(f"async function {name}")
    lines = SOURCE[start:].splitlines(keepends=True)
    for i, line in enumerate(lines[1:], 1):
        if line.rstrip("\r\n") == "}":
            return "".join(lines[:i + 1])
    raise AssertionError("function end not found")


class TestWebQueue(unittest.TestCase):
    def test_paged_tracks_passes_fetch_all_to_initial_and_appended_rows(self):
        block = SOURCE[SOURCE.index("async function pagedTracks"):]
        block = block[:block.index("\n}")]
        self.assertIn("const rowOpts = { ...opts, empty: emptyMsg, fetchAll, total };", block)
        self.assertIn("renderTracks(container, items, rowOpts);", block)
        self.assertIn("setupPaging(container, page, items, total, rowOpts);", block)

    def test_row_interactions_use_play_row_from(self):
        self.assertEqual(SOURCE.count("playRowFrom(list, t, opts)"), 3)

    def test_legacy_library_route_is_normalized(self):
        self.assertIn("replace(/^#\\/library\\//, '#/')", SOURCE)

    @unittest.skipUnless(shutil.which("node"), "Node.js is required")
    def test_play_row_from_fetches_full_catalog_and_finds_clicked_track(self):
        fn = _function("playRowFrom")
        script = (
            "let calls = []; function playFrom(l, i) { calls.push([l.map(x => x.id), i]); }\n"
            "function toast() {}\n" + fn + "\n"
            "const list = [{ id: 1 }, { id: 2 }];\n"
            "const clicked = list[1];\n"
            "playRowFrom(list, clicked, { total: 3, fetchAll: async () => ["
            "{ id: 1 }, { id: 2 }, { id: 3 }] }).then(() => {\n"
            "  let fetched = 0;\n"
            "  return playRowFrom(list, list[0], { total: 2, fetchAll: async () => { fetched++; return []; } })"
            ".then(() => console.log(JSON.stringify({ calls, fetched })));\n"
            "});\n"
        )
        r = subprocess.run(["node", "-e", script], capture_output=True, text=True,
                           encoding="utf-8", timeout=10)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.loads(r.stdout), {"calls": [[[1, 2, 3], 1], [[1, 2], 0]], "fetched": 0})


if __name__ == "__main__":
    unittest.main()
