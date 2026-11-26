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
    with db._LOCK:
        if db._CONN is not None:
            db._CONN.close()
            db._CONN = None
        corrupt = target.with_name(target.name + f".corrupt-{int(time.time() * 1000)}")
        if target.exists():
            shutil.copy2(target, corrupt)
        shutil.copy2(source, target)
        db._COUNT_CACHE.clear()
        db._WRITE_GEN += 1
        db.conn().execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchall()
    return corrupt
