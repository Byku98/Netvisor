"""Fernet-based encryption for stored secrets — the server KEK.

Uses NETVISOR_ENCRYPTION_KEY (a Fernet key, base64 urlsafe 32 bytes);
when the env var is empty, data/encryption.key is read instead. If no
key can be resolved, personal-key mode is unavailable — surfaced via
`encryption_issue()` so the config endpoint can report the reason.

This is THE server encryption key (KEK): besides stored user LLM API
keys it also encrypts the auto-generated capture PKI private keys at
rest (src/services/capture_ca.py) — one secret to manage, one reviewed
implementation.

Panel env-var UIs sometimes strip whitespace or the trailing '=' padding —
the key is normalized (stripped, re-padded) before use, and an invalid
value is reported as its own issue instead of failing later at encrypt time.
"""

import base64
import binascii

from cryptography.fernet import Fernet, InvalidToken

from src.config import settings
from src.logging import get_logger

log = get_logger("crypto")


def _normalized_key() -> str:
    """Env value stripped of whitespace, with missing '=' padding restored.

    Fallback: when the env var is empty (panel env quirks), a key file at
    data/encryption.key is read instead — create it via the hosting File
    Manager with the Fernet key as its only content.
    """
    raw = (settings.encryption_key or "").strip()
    if not raw:
        key_file = settings.data_dir / "encryption.key"
        try:
            raw = key_file.read_text(encoding="utf-8").strip()
        except OSError:
            return ""
    if not raw:
        return ""
    return raw + "=" * (-len(raw) % 4)


def _try_fernet() -> Fernet | None:
    """Fernet instance when the configured key is valid, else None."""
    raw = _normalized_key()
    if not raw:
        return None
    try:
        # 32 urlsafe-base64 chars decode to 32 bytes; validate before use.
        if len(base64.urlsafe_b64decode(raw)) != 32:
            return None
        return Fernet(raw.encode())
    except (binascii.Error, ValueError):
        return None


def encryption_issue() -> str | None:
    """None when personal-key encryption is usable, else a human reason."""
    if not _normalized_key():
        return "server encryption key not configured"
    if _try_fernet() is None:
        return "server encryption key is set but invalid (expected a Fernet key)"
    return None


def encryption_available() -> bool:
    """True when a Fernet key is resolvable (env or key file) and valid."""
    return encryption_issue() is None


def encrypt_key(plain: str) -> str:
    """Encrypt a user API key for storage. Raises ValueError if unavailable."""
    f = _try_fernet()
    if f is None:
        raise ValueError(f"NETVISOR_ENCRYPTION_KEY {encryption_issue()}")
    return f.encrypt(plain.encode()).decode()


def decrypt_key(encrypted: str) -> str | None:
    """Decrypt a stored API key; None on failure (bad key / tampered data)."""
    f = _try_fernet()
    if f is None:
        return None
    try:
        return f.decrypt(encrypted.encode()).decode()
    except (InvalidToken, ValueError):
        log.warning("Failed to decrypt stored LLM key (wrong or rotated key?)")
        return None


def encrypt_bytes(data: bytes) -> bytes:
    """Encrypt raw bytes with the server KEK (same key as encrypt_key).

    Raises ValueError when no usable KEK is resolvable.
    """
    f = _try_fernet()
    if f is None:
        raise ValueError(f"NETVISOR_ENCRYPTION_KEY {encryption_issue()}")
    return f.encrypt(data)


def decrypt_bytes(token: bytes) -> bytes:
    """Decrypt KEK-protected raw bytes (same key as decrypt_key).

    Raises InvalidToken on a wrong/rotated KEK (callers decide whether a
    plaintext fallback applies) and ValueError when no KEK is resolvable.
    """
    f = _try_fernet()
    if f is None:
        raise ValueError(f"NETVISOR_ENCRYPTION_KEY {encryption_issue()}")
    return f.decrypt(token)


def mask_key(plain: str) -> str:
    """Mask a key for display: first 3 + last 4 chars, e.g. sk-...abcd."""
    if len(plain) <= 8:
        return "*" * len(plain)
    return f"{plain[:3]}...{plain[-4:]}"
