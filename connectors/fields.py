"""Encrypted-at-rest text field for API keys (BYOK).

Uses Fernet (AES-128-CBC + HMAC) with keys derived from
settings.CREDENTIAL_ENCRYPTION_KEY (falling back to SECRET_KEY). Values are
stored as Fernet tokens prefixed with "enc::" so plaintext can never be
mistaken for ciphertext.

Key rotation: CREDENTIAL_ENCRYPTION_KEY may be a comma-separated list
"new,old,...". New values are encrypted with the first key, existing values
decrypt with any listed key; ``manage.py rotate_credentials`` re-encrypts every
stored secret with the first key, after which old keys can be removed.
"""
import base64
import hashlib
from functools import lru_cache

from cryptography.fernet import Fernet, InvalidToken, MultiFernet
from django.conf import settings
from django.core.signals import setting_changed
from django.db import models
from django.dispatch import receiver

_PREFIX = "enc::"


def _derive(source):
    digest = hashlib.sha256(source.encode("utf-8")).digest()
    return Fernet(base64.urlsafe_b64encode(digest))


@lru_cache(maxsize=1)
def _fernet():
    configured = [k.strip() for k in (settings.CREDENTIAL_ENCRYPTION_KEY or "").split(",") if k.strip()]
    keys = configured or [settings.SECRET_KEY]
    return MultiFernet([_derive(k) for k in keys])


@receiver(setting_changed)
def _reset_key_cache(setting, **kwargs):
    if setting in ("CREDENTIAL_ENCRYPTION_KEY", "SECRET_KEY"):
        _fernet.cache_clear()


def encrypt(value: str) -> str:
    return _PREFIX + _fernet().encrypt(value.encode("utf-8")).decode("ascii")


def decrypt(value: str) -> str:
    if not value:
        return value
    if not value.startswith(_PREFIX):
        return value  # legacy/plaintext tolerance
    try:
        return _fernet().decrypt(value[len(_PREFIX):].encode("ascii")).decode("utf-8")
    except InvalidToken as exc:
        raise ValueError(
            "Could not decrypt a stored credential. Has CREDENTIAL_ENCRYPTION_KEY "
            "or SECRET_KEY changed since it was saved?"
        ) from exc


class EncryptedTextField(models.TextField):
    description = "TextField encrypted at rest with Fernet"

    def get_prep_value(self, value):
        if value is None or value == "":
            return value
        if isinstance(value, str) and value.startswith(_PREFIX):
            return value
        return encrypt(str(value))

    def from_db_value(self, value, expression, connection):
        if value is None or value == "":
            return value
        return decrypt(value)

    def to_python(self, value):
        if value is None:
            return value
        if isinstance(value, str) and value.startswith(_PREFIX):
            return decrypt(value)
        return value
