#!/usr/bin/env python3
"""Create a detached RSA-SHA256 release manifest using OpenSSL."""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from sp.release import canonical_manifest, key_id, load_public_key  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("package", type=Path)
    parser.add_argument("--version", required=True)
    parser.add_argument("--publisher", required=True)
    parser.add_argument("--private-key", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    public_pem = subprocess.run(
        ["openssl", "pkey", "-in", str(args.private_key), "-pubout"],
        check=True, capture_output=True, text=True).stdout
    modulus, exponent = load_public_key(public_pem)
    manifest = {
        "schema": "luhui-release-1", "version": args.version,
        "package": args.package.name,
        "sha256": hashlib.sha256(args.package.read_bytes()).hexdigest(),
        "publisher": args.publisher, "key_id": key_id(modulus, exponent),
    }
    with tempfile.TemporaryDirectory(prefix="luhui-release-sign-") as folder:
        payload = Path(folder) / "manifest.json"
        signature = Path(folder) / "manifest.sig"
        payload.write_bytes(canonical_manifest(manifest))
        subprocess.run(["openssl", "dgst", "-sha256", "-sign", str(args.private_key),
                        "-out", str(signature), str(payload)], check=True)
        manifest["signature"] = base64.b64encode(signature.read_bytes()).decode("ascii")
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
                           encoding="utf-8", newline="\n")
    print(args.output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
