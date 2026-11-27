#!/usr/bin/env python3
"""Build a deterministic SQLite music fixture and measure paged query latency."""
from __future__ import annotations

import argparse
import json
import os
import platform
import statistics
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def percentile(values, q):
    values = sorted(float(v) for v in values)
    if not values:
        return 0.0
    pos = (len(values) - 1) * max(0.0, min(1.0, float(q)))
    lo = int(pos)
    hi = min(lo + 1, len(values) - 1)
    return values[lo] + (values[hi] - values[lo]) * (pos - lo)


def _reset_db(root: Path):
    os.environ["SALTPLAYER_DATA"] = str(root / "data")
    os.environ["LOCALAPPDATA"] = str(root)
    os.environ["XDG_DATA_HOME"] = str(root)
    os.environ.pop("SALTPLAYER_ENGINE_TRACE", None)
    from sp import db
    if db._CONN is not None:
        db._CONN.close()
    db._CONN = None
    db._LOCK = threading.RLock()
    db._COUNT_CACHE = {}
    db._SMART_COUNT_CACHE = {}
    db._WRITE_GEN = 0
    db._CATALOG_GEN = 0
    return db


def build_fixture(root: Path, count: int) -> dict:
    root = Path(root).resolve()
    root.mkdir(parents=True, exist_ok=True)
    db = _reset_db(root)
    started = time.perf_counter()
    library = root / "music"
    lid = db.add_library(str(library), "benchmark")
    for start in range(0, int(count), 2000):
        statements = []
        for i in range(start, min(start + 2000, int(count))):
            statements.extend(db.upsert_statements({
                "path": str(library / f"song-{i:06d}.flac"),
                "title": f"Song {i:06d}",
                "artist": f"Artist {i % 300:03d}",
                "album": f"Album {i // 3:05d}",
                "album_artist": f"Artist {i % 300:03d}",
                "genre": f"Genre {i % 20:02d}",
                "year": 1980 + i % 46,
                "track_no": i % 20 + 1,
                "disc_no": i // 20 + 1,
                "duration": 30.0 + (i % 391),
                "bitrate": (320, 1411, 2200)[i % 3],
                "sample_rate": (44100, 48000, 96000)[i % 3],
                "bit_depth": (16, 24)[i % 2],
                "channels": 2,
                "fmt": "flac",
                "size": 10_000_000 + i,
                "folder": str(library),
                "filename": f"song-{i:06d}.flac",
                "library_id": lid,
                "playable": 1,
                "missing": 0,
            }, now=1.0 + i))
        db.batch(statements)
    elapsed = time.perf_counter() - started
    return {"tracks": int(count), "db_path": str(db.db_path()),
            "build_seconds": round(elapsed, 6)}


def _timed_queries(db, repetitions: int):
    default_ms = []
    filtered_ms = []
    order = "artist, album, disc_no, track_no, id"
    for index in range(repetitions):
        offset = (index * 137) % 90000
        started = time.perf_counter()
        db.filter_tracks([], [], 200, offset, order, db.list_cols())
        default_ms.append((time.perf_counter() - started) * 1000.0)
        started = time.perf_counter()
        db.filter_tracks(["artist LIKE ?", "year >= ?"], [f"%Artist {index % 300:03d}%", 2000],
                         200, offset, order, db.list_cols())
        filtered_ms.append((time.perf_counter() - started) * 1000.0)
    return default_ms, filtered_ms


def _timed_rule_queries(db, sid: int, repetitions: int):
    count_ms = []
    page_ms = []
    for index in range(repetitions):
        offset = (index * 211) % 50000
        started = time.perf_counter()
        db.smart_playlist_count(sid)
        count_ms.append((time.perf_counter() - started) * 1000.0)
        started = time.perf_counter()
        db.smart_playlist_tracks(sid, 200, offset, db.list_cols("t."))
        page_ms.append((time.perf_counter() - started) * 1000.0)
    return count_ms, page_ms


def run_benchmark(count: int, repetitions: int) -> dict:
    with tempfile.TemporaryDirectory(prefix="salt-benchmark-run-") as folder:
        fixture = build_fixture(Path(folder), count)
        from sp import db
        default_ms, filtered_ms = _timed_queries(db, repetitions)
        sid = db.create_smart_playlist("benchmark", {"op": "and", "rules": [
            {"field": "artist", "op": "eq", "value": "Artist 001"},
            {"field": "year", "op": "gte", "value": 2000},
        ]})
        rule_count = db.smart_playlist_count(sid)
        rule_count_ms, rule_page_ms = _timed_rule_queries(db, sid, repetitions)
        for index in range(20):
            db.create_smart_playlist(f"rail-{index:02d}", {
                "field": "artist", "op": "eq", "value": f"Artist {index:03d}"})
        started = time.perf_counter()
        db.list_smart_playlists()
        rail_cold_ms = (time.perf_counter() - started) * 1000.0
        rail_warm_ms = []
        for _ in range(5):
            started = time.perf_counter()
            db.list_smart_playlists()
            rail_warm_ms.append((time.perf_counter() - started) * 1000.0)
        broad_id = db.create_smart_playlist("broad", {"field": "year", "op": "gte", "value": 0})
        started = time.perf_counter()
        db.smart_playlist_count(broad_id)
        for offset in range(0, 4000, 200):
            db.smart_playlist_tracks(broad_id, 200, offset, db.list_cols("t."))
        broad_navigation_ms = (time.perf_counter() - started) * 1000.0
        result = {
            "tracks": fixture["tracks"],
            "build_seconds": fixture["build_seconds"],
            "repetitions": int(repetitions),
            "query_ms": round(statistics.median(default_ms), 6),
            "query_p50_ms": round(percentile(default_ms, 0.50), 6),
            "query_p95_ms": round(percentile(default_ms, 0.95), 6),
            "filtered_p50_ms": round(percentile(filtered_ms, 0.50), 6),
            "filtered_p95_ms": round(percentile(filtered_ms, 0.95), 6),
            "rule_count": rule_count,
            "rule_query_p50_ms": round(percentile(rule_page_ms, 0.50), 6),
            "rule_query_p95_ms": round(percentile(rule_page_ms, 0.95), 6),
            "rule_count_p95_ms": round(percentile(rule_count_ms, 0.95), 6),
            "rail_cold_ms": round(rail_cold_ms, 6),
            "rail_warm_p95_ms": round(percentile(rail_warm_ms, 0.95), 6),
            "broad_navigation_ms": round(broad_navigation_ms, 6),
            "environment": {
                "python": platform.python_version(),
                "platform": platform.platform(),
                "machine": platform.machine(),
                "cpu_count": os.cpu_count(),
            },
        }
        db._CONN.close()
        db._CONN = None
        return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tracks", type=int, default=100000)
    parser.add_argument("--repetitions", type=int, default=30)
    parser.add_argument("--json", type=Path)
    parser.add_argument("--max-p95-ms", type=float, default=500.0)
    parser.add_argument("--max-rail-ms", type=float, default=2000.0)
    parser.add_argument("--max-navigation-ms", type=float, default=3000.0)
    args = parser.parse_args()
    if args.tracks < 1000 or args.repetitions < 1:
        parser.error("--tracks must be >= 1000 and --repetitions >= 1")
    result = run_benchmark(args.tracks, args.repetitions)
    text = json.dumps(result, ensure_ascii=False, indent=2) + "\n"
    if args.json:
        args.json.parent.mkdir(parents=True, exist_ok=True)
        args.json.write_text(text, encoding="utf-8", newline="\n")
    print(text, end="")
    worst = max(result["query_p95_ms"], result["filtered_p95_ms"],
                result["rule_query_p95_ms"], result["rule_count_p95_ms"])
    return 0 if (worst <= args.max_p95_ms
                 and result["rail_cold_ms"] <= args.max_rail_ms
                 and result["broad_navigation_ms"] <= args.max_navigation_ms) else 1


if __name__ == "__main__":
    raise SystemExit(main())
