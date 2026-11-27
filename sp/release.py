"""Detached RSA-SHA256 release manifests for portable ZIP updates."""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
from pathlib import Path

SCHEMA = "luhui-release-1"
_SHA256_DIGEST_INFO = bytes.fromhex("3031300d060960864801650304020105000420")


def canonical_manifest(manifest: dict) -> bytes:
    payload = {key: value for key, value in manifest.items() if key != "signature"}
    return json.dumps(payload, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False).encode("utf-8")


def key_id(modulus: int, exponent: int) -> str:
    raw = f"{modulus:x}:{exponent:x}".encode("ascii")
    return hashlib.sha256(raw).hexdigest()[:24]


def _tlv(data: bytes, offset: int = 0):
    if offset + 2 > len(data):
        raise ValueError("truncated DER")
    tag = data[offset]
    length = data[offset + 1]
    offset += 2
    if length & 0x80:
        count = length & 0x7f
        if count == 0 or offset + count > len(data):
            raise ValueError("invalid DER length")
        length = int.from_bytes(data[offset:offset + count], "big")
        offset += count
    end = offset + length
    if end > len(data):
        raise ValueError("truncated DER value")
    return tag, data[offset:end], end


def _pem_der(value: str) -> bytes:
    body = re.sub(r"-----[^-]+-----", "", value).strip()
    return base64.b64decode(body)


def load_public_key(value: str) -> tuple[int, int]:
    if re.fullmatch(r"[0-9a-fA-F]+:[0-9a-fA-F]+", value.strip()):
        modulus, exponent = value.strip().split(":")
        return int(modulus, 16), int(exponent, 16)
    der = _pem_der(value)
    tag, sequence, end = _tlv(der)
    if tag != 0x30 or end != len(der):
        raise ValueError("invalid SubjectPublicKeyInfo")
    _algorithm, _algorithm_value, cursor = _tlv(sequence, 0)
    tag, bits, _ = _tlv(sequence, cursor)
    if tag != 0x03 or not bits or bits[0] != 0:
        raise ValueError("invalid RSA public key bit string")
    tag, rsa_sequence, end = _tlv(bits, 1)
    if tag != 0x30 or end != len(bits):
        raise ValueError("invalid RSAPublicKey")
    tag, modulus_bytes, cursor = _tlv(rsa_sequence, 0)
    if tag != 0x02:
        raise ValueError("invalid RSA modulus")
    tag, exponent_bytes, _ = _tlv(rsa_sequence, cursor)
    if tag != 0x02:
        raise ValueError("invalid RSA exponent")
    return int.from_bytes(modulus_bytes, "big"), int.from_bytes(exponent_bytes, "big")


def _verify_signature(public_key: str, payload: bytes, signature: bytes) -> bool:
    modulus, exponent = load_public_key(public_key)
    size = (modulus.bit_length() + 7) // 8
    if size < 256 or len(signature) != size:
        return False
    encoded = pow(int.from_bytes(signature, "big"), exponent, modulus).to_bytes(size, "big")
    digest_info = _SHA256_DIGEST_INFO + hashlib.sha256(payload).digest()
    padding = size - len(digest_info) - 3
    if padding < 8:
        return False
    expected = b"\x00\x01" + b"\xff" * padding + b"\x00" + digest_info
    return hmac.compare_digest(encoded, expected)


def verify_release_manifest(package: Path, manifest: dict) -> bool:
    if not isinstance(manifest, dict) or manifest.get("schema") != SCHEMA:
        return False
    public_key = os.environ.get("SALTPLAYER_RELEASE_PUBLIC_KEY") or ""
    if not public_key or not package.is_file():
        return False
    try:
        modulus, exponent = load_public_key(public_key)
        digest = hashlib.sha256(package.read_bytes()).hexdigest()
        if modulus.bit_length() < 2048:
            return False
        if manifest.get("package") != package.name or manifest.get("sha256") != digest:
            return False
        if manifest.get("key_id") != key_id(modulus, exponent):
            return False
        if not str(manifest.get("publisher") or "").strip():
            return False
        signature = base64.b64decode(str(manifest.get("signature") or ""), validate=True)
        return _verify_signature(public_key, canonical_manifest(manifest), signature)
    except Exception:
        return False
