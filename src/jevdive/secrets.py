"""API keys live in the OS keychain, never in config.json.

Windows Credential Manager, macOS Keychain, or the Secret Service on Linux,
through the `keyring` package.
"""

from __future__ import annotations

SERVICE = "jevdive"


def _keyring():
    try:
        import keyring

        return keyring
    except Exception:
        return None


def get_key(provider: str) -> str | None:
    kr = _keyring()
    if kr is None:
        return None
    try:
        return kr.get_password(SERVICE, provider) or None
    except Exception:
        return None


def set_key(provider: str, key: str) -> bool:
    kr = _keyring()
    if kr is None:
        return False
    try:
        if key:
            kr.set_password(SERVICE, provider, key)
        else:
            try:
                kr.delete_password(SERVICE, provider)
            except Exception:
                pass
        return True
    except Exception:
        return False
