import uuid
from datetime import timedelta

import jwt
import pytest

from smriti_backend.access.models import AccessLevel
from smriti_backend.auth.passwords import (
    WeakPasswordError,
    hash_password,
    verify_password,
)
from smriti_backend.auth.tokens import (
    InvalidTokenError,
    create_access_token,
    decode_access_token,
    hash_refresh_token,
    new_refresh_token,
)

SECRET = "s" * 40
PASSWORD = "correct horse battery staple"


def test_password_hash_is_argon2id_and_verifies() -> None:
    hashed = hash_password(PASSWORD)

    assert hashed.startswith("$argon2id$")
    assert verify_password(hashed, PASSWORD)
    assert not verify_password(hashed, "wrong password!!")


def test_missing_hash_never_verifies() -> None:
    assert not verify_password(None, PASSWORD)
    assert not verify_password(None, "not-a-real-password")  # the internal dummy password


def test_garbage_hash_does_not_raise() -> None:
    assert not verify_password("not-a-hash", PASSWORD)


def test_short_password_rejected() -> None:
    with pytest.raises(WeakPasswordError):
        hash_password("short")


def test_access_token_round_trip() -> None:
    user_id = uuid.uuid4()

    claims = decode_access_token(create_access_token(user_id, SECRET, timedelta(minutes=5)), SECRET)

    assert claims.user_id == user_id


def test_expired_access_token_rejected() -> None:
    token = create_access_token(uuid.uuid4(), SECRET, timedelta(seconds=-1))

    with pytest.raises(InvalidTokenError):
        decode_access_token(token, SECRET)


def test_access_token_with_wrong_secret_rejected() -> None:
    token = create_access_token(uuid.uuid4(), "o" * 40, timedelta(minutes=5))

    with pytest.raises(InvalidTokenError):
        decode_access_token(token, SECRET)


def test_unsigned_token_rejected() -> None:
    token = jwt.encode({"sub": str(uuid.uuid4())}, key=None, algorithm="none")  # type: ignore[arg-type]

    with pytest.raises(InvalidTokenError):
        decode_access_token(token, SECRET)


def test_token_of_other_type_rejected() -> None:
    token = jwt.encode(
        {
            "sub": str(uuid.uuid4()),
            "typ": "refresh",
            "iss": "smriti",
            "aud": "smriti-api",
            "iat": 0,
            "exp": 2**40,
        },
        SECRET,
        algorithm="HS256",
    )

    with pytest.raises(InvalidTokenError):
        decode_access_token(token, SECRET)


def test_refresh_tokens_are_random_and_hashed() -> None:
    a, b = new_refresh_token(), new_refresh_token()

    assert a != b
    assert len(hash_refresh_token(a)) == 64
    assert hash_refresh_token(a) != a


def test_access_level_ordering() -> None:
    assert AccessLevel.VIEWER.at_least() == [
        AccessLevel.VIEWER,
        AccessLevel.EDITOR,
        AccessLevel.OWNER,
    ]
    assert AccessLevel.EDITOR.at_least() == [AccessLevel.EDITOR, AccessLevel.OWNER]
    assert AccessLevel.OWNER.at_least() == [AccessLevel.OWNER]
