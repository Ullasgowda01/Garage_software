"""Owner PIN hashing and offline recovery key verification."""
from __future__ import annotations

import hashlib
import hmac
import secrets


def hash_pin(pin: str) -> str:
    """Hash a 4-8 digit owner PIN using PBKDF2-HMAC-SHA256 with random salt."""
    cleaned = str(pin or "").strip()
    if not cleaned.isdigit() or not (4 <= len(cleaned) <= 8):
        raise ValueError("Owner PIN must be 4 to 8 digits.")
    salt = secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac("sha256", cleaned.encode("utf-8"), salt.encode("utf-8"), 200_000).hex()
    return f"pbkdf2_sha256$200000${salt}${digest}"


def verify_pin(pin: str, stored_hash: str) -> bool:
    if not stored_hash or not pin:
        return False
    try:
        algo, iters_s, salt, expected = stored_hash.split("$", 3)
        if algo != "pbkdf2_sha256":
            return False
        digest = hashlib.pbkdf2_hmac(
            "sha256", str(pin).strip().encode("utf-8"), salt.encode("utf-8"), int(iters_s)
        ).hex()
        return hmac.compare_digest(digest, expected)
    except Exception:
        return False


def generate_recovery_code() -> tuple[str, str]:
    """Generate an offline owner recovery code (plain_once, hashed_for_db)."""
    raw = "-".join(secrets.token_hex(2).upper() for _ in range(4))
    salt = secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac("sha256", raw.encode("utf-8"), salt.encode("utf-8"), 200_000).hex()
    return raw, f"pbkdf2_sha256$200000${salt}${digest}"


def verify_recovery_code(code: str, stored_hash: str) -> bool:
    if not stored_hash or not code:
        return False
    normalized = str(code or "").strip().upper()
    try:
        algo, iters_s, salt, expected = stored_hash.split("$", 3)
        if algo != "pbkdf2_sha256":
            return False
        digest = hashlib.pbkdf2_hmac(
            "sha256", normalized.encode("utf-8"), salt.encode("utf-8"), int(iters_s)
        ).hex()
        return hmac.compare_digest(digest, expected)
    except Exception:
        return False
