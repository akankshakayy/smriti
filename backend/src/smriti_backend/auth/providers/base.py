"""Identity providers verify *who* someone is; Smriti then issues its own tokens.

Every provider resolves to a local `User` row and hands it to
`auth.service.issue_tokens`, so endpoints, token handling and authorization stay
the same whichever provider authenticated the user.

To add OIDC/SSO later: implement a provider that validates the IdP's ID token,
finds or provisions the `User` with auth_provider="oidc" and
external_subject=<sub>, and expose its redirect/callback endpoints next to
/auth/login. Nothing else needs to change.
"""

from typing import Protocol

from sqlalchemy.orm import Session

from smriti_backend.auth.models import User


class IdentityProvider(Protocol):
    name: str


class PasswordProvider(IdentityProvider, Protocol):
    def authenticate(self, session: Session, username: str, password: str) -> User | None:
        """Return the active user if the credentials are valid, else None."""
        ...
