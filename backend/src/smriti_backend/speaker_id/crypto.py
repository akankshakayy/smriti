"""Encryption at rest for voiceprints and enrollment audio (plan 10.12).

AES-256-GCM (pyca `cryptography`) with VOICEPRINT_KEY (32 random bytes, base64; a
secret in eko-deploy / the git-ignored .env). Every value gets a fresh random 96-bit
nonce, stored in front of the ciphertext, and is bound to its owner's user id as
associated data: a voiceprint copied to another user's row fails to decrypt. No key:
enrollment is off (VoiceprintsDisabled), and nothing is stored.
"""

import base64
import binascii
import os
import sys
import uuid
from array import array
from collections.abc import Sequence

from smriti_backend.settings import Settings

NONCE_BYTES = 12


class VoiceprintsDisabled(Exception):
    """VOICEPRINT_KEY is not configured: voice enrollment is switched off."""


class VoiceprintKeyError(VoiceprintsDisabled):
    """VOICEPRINT_KEY is not 32 bytes of base64."""


def _key(settings: Settings) -> bytes:
    if settings.voiceprint_key is None or not settings.voiceprint_key.get_secret_value():
        raise VoiceprintsDisabled("voice enrollment is not configured (VOICEPRINT_KEY)")
    try:
        key = base64.b64decode(settings.voiceprint_key.get_secret_value(), validate=True)
    except (binascii.Error, ValueError) as exc:
        raise VoiceprintKeyError("VOICEPRINT_KEY must be base64") from exc
    if len(key) != 32:
        raise VoiceprintKeyError("VOICEPRINT_KEY must be 32 bytes (AES-256)")
    return key


def enabled(settings: Settings) -> bool:
    try:
        _key(settings)
    except VoiceprintsDisabled:
        return False
    return True


def encrypt(data: bytes, owner: uuid.UUID, settings: Settings) -> bytes:
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    nonce = os.urandom(NONCE_BYTES)
    return nonce + AESGCM(_key(settings)).encrypt(nonce, data, owner.bytes)


def decrypt(blob: bytes, owner: uuid.UUID, settings: Settings) -> bytes:
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    return AESGCM(_key(settings)).decrypt(blob[:NONCE_BYTES], blob[NONCE_BYTES:], owner.bytes)


def _little_endian(values: array) -> array:
    if sys.byteorder != "little":
        values.byteswap()
    return values


def encrypt_vector(vector: Sequence[float], owner: uuid.UUID, settings: Settings) -> bytes:
    """A float32 embedding (little-endian), encrypted for `owner`."""
    return encrypt(_little_endian(array("f", vector)).tobytes(), owner, settings)


def decrypt_vector(blob: bytes, owner: uuid.UUID, settings: Settings) -> list[float]:
    values = array("f")
    values.frombytes(decrypt(blob, owner, settings))
    return list(_little_endian(values))
