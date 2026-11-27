#!/usr/bin/env python3
"""Create a privacy-safe diagnostic zip without library or settings contents."""
from __future__ import annotations

import argparse
import json
import os
import platform
import re
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from sp import __version__  # noqa: E402
from sp.config import data_root  # noqa: E402


def redact(data: bytes) -> bytes:
    text = data.decode("utf-8", errors="replace")
    secrets = [value for value in (os.environ.get("SALTPLAYER_API_TOKEN"),
                                   os.environ.get("SALTPLAYER_NATIVE_TOKEN")) if value]
    for secret in secrets:
        text = text.replace(secret, "[REDACTED]")
    text = re.sub(r"(?i)([?&](?:token|api_token)=)[^&\s\"']+", r"\1[REDACTED]", text)
    text = re.sub(r"(?i)(X-Salt-Token[\"']?\s*[:=]\s*)[^,\s\"']+", r"\1[REDACTED]", text)
    text = re.sub(r"(?i)(Salt-Token=)[^;,\s\"']+", r"\1[REDACTED]", text)
    text = re.sub(r'(?i)"[A-Z]:[\\/][^"\r\n]*"', '"[PATH]"', text)
    text = re.sub(r'(?i)"\\\\[^"\r\n]+"', '"[PATH]"', text)
    # Unquoted log paths may contain spaces; redact through the line terminator.
    text = re.sub(r"(?i)(?<![A-Za-z0-9])[A-Z]:[\\/][^\r\n]+", "[PATH]", text)
    text = re.sub(r"(?i)(?<![A-Za-z0-9])\\\\[^\r\n]+", "[PATH]", text)
    text = re.sub(r"(?i)\b[A-Z]:[\\/](?:[^\\/\s:\"<>|]+[\\/])*[^\\/\s:\"<>|]*", "[PATH]", text)
    text = re.sub(r"(?<![A-Za-z0-9])/(?:home|Users)/[^\r\n\"']+", "[PATH]", text)
    return text.encode("utf-8")


def create(output: Path) -> Path:
    output.parent.mkdir(parents=True, exist_ok=True)
    environment = {
        "app_version": __version__,
        "python": platform.python_version(),
        "os": platform.platform(),
        "machine": platform.machine(),
    }
    with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("environment.json", json.dumps(environment, indent=2) + "\n")
        logs = data_root() / "logs"
        if logs.is_dir():
            for path in sorted(logs.glob("*.log")):
                try:
                    data = path.read_bytes()[-1_000_000:]
                except OSError:
                    continue
                archive.writestr("logs/" + path.name, redact(data))
    return output


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    path = create(args.output)
    print(path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
