"""Admin command line.

    python -m smriti_backend.cli create-admin --username alice [--display-name "Alice"]

The password is read from an interactive prompt, or from stdin with --password-stdin.
"""

import argparse
import getpass
import sys

from smriti_backend.audit.logger import record
from smriti_backend.audit.models import AuditAction
from smriti_backend.auth.models import Role
from smriti_backend.auth.passwords import WeakPasswordError
from smriti_backend.auth.service import InvalidUsernameError, UsernameTakenError, create_local_user
from smriti_backend.db import get_sessionmaker


def _read_password(from_stdin: bool) -> str:
    if from_stdin:
        return sys.stdin.readline().rstrip("\n")
    password = getpass.getpass("Password: ")
    if getpass.getpass("Repeat password: ") != password:
        raise SystemExit("error: passwords do not match")
    return password


def create_admin(username: str, display_name: str | None, password: str) -> None:
    with get_sessionmaker().begin() as session:
        user = create_local_user(
            session,
            username=username,
            password=password,
            display_name=display_name,
            role=Role.ADMIN,
        )
        record(
            session,
            actor_id=None,
            action=AuditAction.CREATE,
            resource_type="user",
            resource_id=user.id,
            details={"username": user.username, "role": Role.ADMIN.value, "via": "cli"},
        )
        print(f"created admin {user.username!r} ({user.id})")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="smriti_backend.cli")
    commands = parser.add_subparsers(dest="command", required=True)
    admin = commands.add_parser("create-admin", help="create an admin user")
    admin.add_argument("--username", required=True)
    admin.add_argument("--display-name")
    admin.add_argument("--password-stdin", action="store_true", help="read password from stdin")
    args = parser.parse_args(argv)

    try:
        create_admin(args.username, args.display_name, _read_password(args.password_stdin))
    except (UsernameTakenError, InvalidUsernameError, WeakPasswordError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
