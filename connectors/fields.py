"""Encrypted-at-rest text field for API keys (BYOK).

Uses Fernet (AES-128-CBC + HMAC) with a key derived from
settings.CREDENTIAL_ENCRYPTION_KEY (falling back to SECRET_KEY). Values are
stored as Fernet tokens prefixed with "enc::" so plaintext can never be
mistaken for ciphertext.
"""
import base64
import hashlib
from functools import lru_cache

from cryptography.fernet import Fernet, InvalidToken
from django.conf import settings
from django.db import models

_PREFIX = "enc::"


@lru_cache(maxsize=1)
def _fernet():
    source = settings.CREDENTIAL_ENCRYPTION_KEY or settings.SECRET_KEY
    digest = hashlib.sha256(source.encode("utf-8")).digest()
    return Fernet(base64.urlsafe_b64encode(digest))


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
