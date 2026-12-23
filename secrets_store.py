"""Secure credential storage using Windows Credential Manager (keyring)."""
from __future__ import annotations

import os
from typing import Any

SERVICE_NAME = "SwarnaGowriAutoWorld"
WHATSAPP_SECRET_KEYS = (
    "WHATSAPP_ACCESS_TOKEN",
    "WHATSAPP_PHONE_NUMBER_ID",
    "WHATSAPP_BUSINESS_ACCOUNT_ID",
    "WHATSAPP_API_VERSION",
    "WHATSAPP_WEBHOOK_VERIFY_TOKEN",
    "WHATSAPP_APP_SECRET",
)

# Optional in-memory backend strictly for automated unit tests on headless CI
_TEST_MEMORY_VAULT: dict[str, str] | None = None


def enable_test_memory_vault(enabled: bool = True) -> None:
    global _TEST_MEMORY_VAULT
    _TEST_MEMORY_VAULT = {} if enabled else None


def get_keyring_status() -> dict[str, Any]:
    """Inspect whether the OS-native secure credential backend is active."""
    if _TEST_MEMORY_VAULT is not None:
        return {"available": True, "backend": "TestMemoryVault", "is_windows_vault": False, "error": ""}
    try:
        import keyring
        kr = keyring.get_keyring()
        backend_name = type(kr).__name__
        module_name = type(kr).__module__
        # Fail-secure: reject plaintext/null/fail keyrings
        if "fail" in backend_name.lower() or "null" in backend_name.lower() or "plaintext" in module_name.lower():
            return {
                "available": False,
                "backend": backend_name,
                "is_windows_vault": False,
                "error": f"Insecure or unavailable keyring backend ({backend_name}). Windows Credential Manager is required.",
            }
        is_win = "WinVaultKeyring" in backend_name or "windows" in module_name.lower()
        if os.name == "nt" and not is_win:
            return {
                "available": False,
                "backend": backend_name,
                "is_windows_vault": False,
                "error": f"Expected Windows Credential Manager (WinVaultKeyring), got {backend_name}.",
            }
        return {
            "available": True,
            "backend": backend_name,
            "is_windows_vault": is_win,
            "error": "",
        }
    except Exception as exc:
        return {"available": False, "backend": "Unavailable", "is_windows_vault": False, "error": str(exc)}


def get_secret(key: str, default: str = "") -> str:
    """Read secret from Windows Credential Manager (or env var fallback)."""
    if key not in WHATSAPP_SECRET_KEYS:
        return default
    if _TEST_MEMORY_VAULT is not None:
        val = _TEST_MEMORY_VAULT.get(key, "")
        if val:
            return val
    else:
        status = get_keyring_status()
        if status["available"]:
            try:
                import keyring
                val = keyring.get_password(SERVICE_NAME, key)
                if val:
                    return str(val).strip()
            except Exception:
                pass
    env_val = os.environ.get(key, "").strip()
    return env_val or default


def set_secret(key: str, value: str) -> None:
    """Store secret in Windows Credential Manager; fail securely if unavailable."""
    if key not in WHATSAPP_SECRET_KEYS:
        raise ValueError("Unsupported credential key.")
    cleaned = str(value or "").strip()
    if _TEST_MEMORY_VAULT is not None:
        if cleaned:
            _TEST_MEMORY_VAULT[key] = cleaned
        else:
            _TEST_MEMORY_VAULT.pop(key, None)
        return
    status = get_keyring_status()
    if not status["available"]:
        raise RuntimeError(status["error"] or "Secure credential storage is unavailable.")
    import keyring
    if cleaned:
        keyring.set_password(SERVICE_NAME, key, cleaned)
    else:
        delete_secret(key)


def delete_secret(key: str) -> None:
    """Remove secret from Windows Credential Manager."""
    if key not in WHATSAPP_SECRET_KEYS:
        return
    if _TEST_MEMORY_VAULT is not None:
        _TEST_MEMORY_VAULT.pop(key, None)
        return
    status = get_keyring_status()
    if not status["available"]:
        return
    import keyring
    try:
        keyring.delete_password(SERVICE_NAME, key)
    except Exception:
        pass


def clear_all_whatsapp_secrets() -> None:
    for k in WHATSAPP_SECRET_KEYS:
        delete_secret(k)
