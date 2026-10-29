from sqlalchemy import select
from sqlalchemy.orm import Session

from smriti_backend.auth.models import User
from smriti_backend.auth.passwords import hash_password, needs_rehash, verify_password
from smriti_backend.auth.service import normalize_username

LOCAL_PROVIDER = "local"


class LocalPasswordProvider:
    """Username + argon2 password stored in the users table."""

    name = LOCAL_PROVIDER

    def authenticate(self, session: Session, username: str, password: str) -> User | None:
        user = session.scalars(
            select(User).where(
                User.username == normalize_username(username),
                User.auth_provider == LOCAL_PROVIDER,
            )
        ).first()
        # Always verify (against a dummy hash if needed) to keep timing uniform.
        valid = verify_password(user.password_hash if user else None, password)
        if user is None or not valid or not user.is_active:
            return None
        if user.password_hash and needs_rehash(user.password_hash):
            user.password_hash = hash_password(password)
        return user
