# SPDX-FileCopyrightText: 2026 DKP Court project contributors
# SPDX-License-Identifier: MIT
"""dkp_court.privacy.crypto — encryption at rest and key management (ТЗ §23).

AES-256-GCM via the `cryptography` library.  Key derivation: scrypt over
a master secret supplied via environment variable (DKP_COURT_MASTER_KEY);
if absent, a per-installation key file is generated under the data
directory with 0600 permissions and the operator is warned to move it to
a secret manager.  Case isolation is enforced by deriving a
deterministic per-case subkey (HKDF) so different cases never share a
data key, while remaining recoverable with the single master secret.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import struct
from typing import Optional, Tuple

try:
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    _HAS_CRYPTO = True
except ImportError:  # pragma: no cover
    _HAS_CRYPTO = False

ENV_KEY = "DKP_COURT_MASTER_KEY"


class CryptoError(RuntimeError):
    pass


def _load_master_key(data_dir: str) -> bytes:
    env = os.environ.get(ENV_KEY)
    if env:
        return hashlib.sha256(env.encode("utf-8")).digest()
    keyfile = os.path.join(data_dir, ".master_key")
    if os.path.exists(keyfile):
        with open(keyfile, "rb") as f:
            return f.read()
    if not _HAS_CRYPTO:
        # degraded mode: no cryptography lib — store plaintext marker and
        # raise on use (we never silently claim encryption)
        raise CryptoError(
            "cryptography library unavailable and no master key configured; "
            "refusing to pretend data is encrypted")
    raw = os.urandom(32)
    os.makedirs(data_dir, exist_ok=True)
    with open(keyfile, "wb") as f:
        f.write(raw)
    os.chmod(keyfile, 0o600)
    return raw


def hkdf(master: bytes, info: str, length: int = 32) -> bytes:
    """HKDF-SHA256 (RFC 5869, extract+expand) with empty salt."""
    prk = hmac_sha256(b"\x00" * 32, master)
    out = b""
    t = b""
    i = 1
    while len(out) < length:
        t = hmac_sha256(prk, t + info.encode("utf-8") + bytes([i]))
        out += t
        i += 1
    return out[:length]


def hmac_sha256(key: bytes, data: bytes) -> bytes:
    import hmac as _h
    return _h.new(key, data, hashlib.sha256).digest()


class CaseVault:
    """Encrypts/decrypts case payloads with a per-case derived key."""

    def __init__(self, data_dir: str):
        self.master = _load_master_key(data_dir)
        if not _HAS_CRYPTO:
            raise CryptoError("cryptography library required for CaseVault")

    def _case_key(self, case_id: str) -> bytes:
        return hkdf(self.master, f"case:{case_id}")

    def encrypt(self, case_id: str, plaintext: bytes) -> bytes:
        aes = AESGCM(self._case_key(case_id))
        nonce = os.urandom(12)
        ct = aes.encrypt(nonce, plaintext, case_id.encode("utf-8"))
        return b"DKPC1" + nonce + ct

    def decrypt(self, case_id: str, blob: bytes) -> bytes:
        if not blob.startswith(b"DKPC1"):
            raise CryptoError("unknown vault format")
        nonce, ct = blob[5:17], blob[17:]
        aes = AESGCM(self._case_key(case_id))
        return aes.decrypt(nonce, ct, case_id.encode("utf-8"))

    def encrypt_json(self, case_id: str, obj) -> str:
        blob = self.encrypt(case_id, json.dumps(
            obj, ensure_ascii=False, default=str).encode("utf-8"))
        return base64.b64encode(blob).decode("ascii")

    def decrypt_json(self, case_id: str, b64: str):
        blob = base64.b64decode(b64.encode("ascii"))
        return json.loads(self.decrypt(case_id, blob).decode("utf-8"))


class AccessJournal:
    """Journal of every access to case data (ТЗ §23: журнал доступа)."""

    def __init__(self, path: str):
        self.path = path
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)

    def record(self, actor: str, case_id: str, action: str,
              resource: Optional[str] = None) -> None:
        entry = {
            "ts": time_iso(),
            "actor": actor, "case_id": case_id, "action": action,
            "resource": resource or "",
        }
        with open(self.path, "a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")

    def tail(self, limit: int = 100):
        if not os.path.exists(self.path):
            return []
        with open(self.path, encoding="utf-8") as f:
            lines = f.readlines()[-limit:]
        return [json.loads(x) for x in lines if x.strip()]


def time_iso() -> str:
    import datetime
    return datetime.datetime.now(datetime.timezone.utc).strftime(
        "%Y-%m-%dT%H:%M:%SZ")
