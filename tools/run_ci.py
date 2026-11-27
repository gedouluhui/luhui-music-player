#!/usr/bin/env python3
"""Run reproducible CI gates with explicit per-kind logs."""
from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REQUIRED_DOCS = ("README.md", "CHANGELOG.md", "docs/architecture.md", "docs/audio.md",
                 "docs/testing.md", "docs/accessibility.md", "docs/release.md")


def run(name: str, command: list[str], env: dict[str, str], cwd: Path = ROOT) -> bool:
    print(f"[{name}] $ {' '.join(command)}", flush=True)
    result = subprocess.run(command, cwd=cwd, env=env, text=True, encoding="utf-8",
                            errors="replace")
    print(f"[{name}] rc={result.returncode}", flush=True)
    return result.returncode == 0


def docs_gate() -> bool:
    missing = [name for name in REQUIRED_DOCS if not (ROOT / name).is_file()]
    if missing:
        print("missing docs: " + ", ".join(missing), flush=True)
        return False
    texts = {name: (ROOT / name).read_text(encoding="utf-8") for name in REQUIRED_DOCS}
    empty = [name for name, text in texts.items() if len(text.strip()) < 40]
    stale = [name for name, text in texts.items()
             if re.search(r"\.NET 8|net8\.0|\bTODO\b|\bTBD\b", text)]
    if empty or stale:
        print(f"empty docs: {empty}; stale/placeholder docs: {stale}", flush=True)
        return False
    try:
        version = re.search(r"__version__\s*=\s*[\"']([^\"']+)",
                            (ROOT / "sp" / "__init__.py").read_text(encoding="utf-8")).group(1)
    except (OSError, AttributeError):
        print("Python version anchor missing", flush=True)
        return False
    for name in ("README.md", "CHANGELOG.md", "docs/release.md"):
        if version not in texts[name]:
            print(f"version {version} missing from {name}", flush=True)
            return False
    keywords = {"docs/architecture.md": "SQLite", "docs/audio.md": "crossfade",
                "docs/testing.md": "unittest", "docs/accessibility.md": "焦点",
                "docs/release.md": "回滚"}
    for name, keyword in keywords.items():
        if keyword not in texts[name]:
            print(f"required topic {keyword!r} missing from {name}", flush=True)
            return False
    print(f"docs content and version {version} verified", flush=True)
    return True


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--kinds", default="static,unit,contracts,audio,lyrics,sbom,docs,update,performance,a11y")
    parser.add_argument("--dotnet", default="dotnet")
    args = parser.parse_args()
    env = dict(os.environ, PYTHONUTF8="1", PYTHONIOENCODING="utf-8",
               DOTNET_CLI_TELEMETRY_OPTOUT="1", DOTNET_SKIP_FIRST_TIME_EXPERIENCE="1")
    with tempfile.TemporaryDirectory(prefix="salt-ci-") as folder:
        env["SALTPLAYER_DATA"] = str(Path(folder) / "data")
        kinds = [kind.strip() for kind in args.kinds.split(",") if kind.strip()]
        for kind in kinds:
            if kind == "static":
                ok = run(kind, [sys.executable, "-m", "compileall", "-q", "sp", "salt_player.py",
                                "tools", "tests"], env)
            elif kind == "unit":
                ok = run(kind, [sys.executable, "-m", "unittest", "discover", "-s", "tests",
                                "-p", "test_*.py"], env)
            elif kind == "contracts":
                ok = run(kind, [sys.executable, "tests/run_native_contracts.py", "--dotnet",
                                args.dotnet, "--output", str(Path(folder) / "contracts")], env)
            elif kind == "audio":
                ok = run(kind, [sys.executable, "tools/test_audioplay.py"], env)
            elif kind == "lyrics":
                ok = run(kind, [sys.executable, "tools/test_lyrics.py"], env)
            elif kind == "sbom":
                ok = run(kind, [sys.executable, "tools/generate_sbom.py", "--check"], env)
            elif kind == "docs":
                ok = docs_gate()
            elif kind == "update":
                ok = run(kind, [sys.executable, "-m", "unittest",
                                "tests.test_update", "tests.test_portable", "-v"], env)
            elif kind == "performance":
                report = Path(folder) / "benchmark.json"
                ok = run(kind, [sys.executable, "tools/benchmark_scale.py",
                                "--tracks", "100000", "--repetitions", "10",
                                "--json", str(report), "--max-p95-ms", "500",
                                "--max-rail-ms", "2000", "--max-navigation-ms", "3000"], env)
            elif kind == "a11y":
                ok = run(kind, [sys.executable, "-m", "unittest",
                                "tests.test_accessibility_contract", "tests.test_theme_contrast", "-v"], env)
            elif kind == "ui":
                project = "native/SaltPlayer.Native/SaltPlayer.Native.csproj"
                ok = run(kind, [args.dotnet, "build", project, "-c", "Release", "-p:Platform=x64",
                                "-v", "minimal"], env)
                if ok:
                    ok = run(kind, [sys.executable, "tools/gen_demo.py"], env)
                if ok:
                    exe = ROOT / "native/SaltPlayer.Native/bin/x64/Release/net10.0-windows10.0.19041.0/win-x64/LuHuiMusic.exe"
                    env["SALTPLAYER_NATIVE_AUDIT"] = "1"
                    env["SALTPLAYER_AUDIT_DATA"] = str(ROOT / "示例曲库")
                    ok = run(kind, [sys.executable, "native/run_native_hidden.py", str(exe)], env)
            else:
                print(f"unknown kind: {kind}", flush=True)
                return 2
            if not ok:
                return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
