"""Out-of-process portable updater: wait for the shell to exit, swap, relaunch."""
from __future__ import annotations

import ctypes
import json
import os
import subprocess
import sys
import time
from pathlib import Path

from . import update


def _wait_for_parent(pid: int, timeout: float = 30.0) -> bool:
    if pid <= 0:
        return True
    if os.name != "nt":
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                os.kill(pid, 0)
            except OSError:
                return True
            time.sleep(0.1)
        return False
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.argtypes = [ctypes.c_ulong, ctypes.c_int, ctypes.c_ulong]
    kernel32.OpenProcess.restype = ctypes.c_void_p
    kernel32.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
    kernel32.WaitForSingleObject.restype = ctypes.c_ulong
    kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
    handle = kernel32.OpenProcess(0x00100000, False, pid)
    if not handle:
        return True  # process already gone
    try:
        return kernel32.WaitForSingleObject(handle, int(timeout * 1000)) == 0
    finally:
        kernel32.CloseHandle(handle)


def main() -> int:
    if len(sys.argv) != 2:
        return 2
    job_path = Path(sys.argv[1]).resolve()
    result_path = job_path.with_suffix(".result.json")
    try:
        job = json.loads(job_path.read_text(encoding="utf-8"))
        if job.get("release_public_key"):
            os.environ["SALTPLAYER_RELEASE_PUBLIC_KEY"] = str(job["release_public_key"])
        if not _wait_for_parent(int(job.get("parent_pid") or 0)):
            raise TimeoutError("native shell did not exit within 30 seconds")
        result = update.apply_portable_update(
            job["package"], job["install_dir"], job["sha256"],
            allow_unsigned=bool(job.get("allow_unsigned")),
            publisher_thumbprint=job.get("publisher_thumbprint"),
            manifest=job.get("manifest"),
        )
        if result.get("ok"):
            executable = Path(job["install_dir"]) / "LuHuiMusic.exe"
            subprocess.Popen([str(executable)], cwd=str(Path(job["install_dir"])))
    except Exception as exc:
        result = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
    result_path.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n",
                           encoding="utf-8", newline="\n")
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
