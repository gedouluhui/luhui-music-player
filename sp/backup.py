"""Online SQLite backups, integrity checks and isolated restore."""
from __future__ import annotations

import os
import shutil
import sqlite3
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List

from . import db
from .config import data_root
from .lazy_module import LazyModule

# Restore is the only operation that needs the scanner lock. Keep backup status
# and creation cheap enough for the API startup path.
scanner = LazyModule("sp.scanner")


def backup_dir() -> Path:
    path = data_root() / "backups"
    path.mkdir(parents=True, exist_ok=True)
    return path


def create_backup() -> Path:
    folder = backup_dir()
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    target = folder / f"library-{stamp}.sqlite3"
    temporary = folder / f".{target.name}.tmp"
    source = db.conn()
    destination = sqlite3.connect(str(temporary))
    try:
        source.backup(destination)
        destination.commit()
    finally:
        destination.close()
    os.replace(temporary, target)
    return target


def integrity_check(path: Path | str) -> Dict[str, Any]:
    target = Path(path)
    try:
        connection = sqlite3.connect(f"file:{target.as_posix()}?mode=ro", uri=True, timeout=5)
        try:
            row = connection.execute("PRAGMA integrity_check").fetchone()
        finally:
            connection.close()
        ok = bool(row and str(row[0]).lower() == "ok")
        return {"ok": ok, "detail": str(row[0]) if row else "no result"}
    except Exception as exc:
        return {"ok": False, "detail": f"{type(exc).__name__}: {exc}"}


def list_backups() -> List[Dict[str, Any]]:
    rows = []
    for path in sorted(backup_dir().glob("library-*.sqlite3"), reverse=True):
        try:
            stat = path.stat()
            rows.append({"path": str(path), "bytes": stat.st_size, "mtime": stat.st_mtime})
        except OSError:
            continue
    return rows


def restore_backup(path: Path | str) -> Path:
    source = Path(path).resolve()
    folder = backup_dir().resolve()
    try:
        source.relative_to(folder)
    except ValueError as exc:
        raise ValueError("只能恢复应用备份目录中的文件") from exc
    checked = integrity_check(source)
    if not checked["ok"]:
        raise ValueError("备份完整性检查失败：" + checked["detail"])
    target = db.db_path()
    with scanner._SCAN_DATA_LOCK, db._LOCK:
        corrupt = target.with_name(target.name + f".corrupt-{time.time_ns()}")
        staged = target.with_name(target.name + f".restore-{time.time_ns()}.tmp")
        if target.exists():
            # Main 文件不包含仍留在 WAL 的已提交事务；用 SQLite backup API 抓一致快照。
            destination = sqlite3.connect(str(corrupt))
            try:
                db.conn().backup(destination)
                destination.commit()
            finally:
                destination.close()
        if db._CONN is not None:
            db._CONN.close()
            db._CONN = None
        try:
            # Validate the staged copy, not merely the source: this is the exact
            # byte sequence that will become the live database.
            shutil.copy2(source, staged)
            checked = integrity_check(staged)
            if not checked["ok"]:
                raise ValueError("恢复副本完整性检查失败：" + checked["detail"])
            with staged.open("r+b") as handle:
                os.fsync(handle.fileno())
            os.replace(staged, target)
            # 只在主库替换成功后清理旧 WAL；替换失败时原 main+WAL 必须保持可恢复。
            for suffix in ("-wal", "-shm"):
                Path(str(target) + suffix).unlink(missing_ok=True)
        except BaseException:
            staged.unlink(missing_ok=True)
            raise
        db._COUNT_CACHE.clear()
        db._WRITE_GEN += 1
        db.mark_catalog_changed()
        db.conn().execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchall()
    return corrupt
