"""Application-level encryption for secrets stored in the database (bot token, webhook URLs).

Uses Fernet (AES-128-CBC + HMAC-SHA256) with FIELD_ENCRYPTION_KEY from the environment.
The key never touches the database; losing it means re-entering the secrets.
Generate one with:
    python3 -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
"""

from cryptography.fernet import Fernet, InvalidToken
from django.conf import settings
from django.core.exceptions import ImproperlyConfigured


class SecretUnavailable(Exception):
    """A stored secret can't be decrypted (no key configured, or it was encrypted with
    a different key)."""


def _fernet():
    key = settings.FIELD_ENCRYPTION_KEY
    if not key:
        raise ImproperlyConfigured(
            "FIELD_ENCRYPTION_KEY is not set; it is required to store or read secrets."
        )
    return Fernet(key.encode() if isinstance(key, str) else key)


def encrypt(plaintext: str) -> str:
    if not plaintext:
        return ""
    return _fernet().encrypt(plaintext.encode()).decode()


def decrypt(ciphertext: str) -> str:
    if not ciphertext:
        return ""
    try:
        return _fernet().decrypt(ciphertext.encode()).decode()
    except (InvalidToken, ImproperlyConfigured) as exc:
        raise SecretUnavailable(str(exc) or "stored secret can't be decrypted") from exc
