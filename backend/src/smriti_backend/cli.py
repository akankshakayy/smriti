"""Admin command line.

    python -m smriti_backend.cli create-admin --username alice [--display-name "Alice"]
    python -m smriti_backend.cli token-gap    # token counters vs real counts in llm_snapshots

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


def token_gap_report() -> int:
    """How far the context engine's token counts are from the model's real ones."""
    from smriti_backend.context.tokens import EstimatingCounter, get_token_counter, token_gap

    counters = {get_token_counter().name: get_token_counter(), "estimate": EstimatingCounter()}
    with get_sessionmaker()() as session:
        for name, counter in counters.items():
            gaps = token_gap(session, counter)
            if not gaps:
                print("no snapshots with prompt token counts yet")
                return 0
            errors = [g.error for g in gaps]
            print(
                f"{name:<20} snapshots={len(gaps)}  mean error {sum(errors) / len(errors):+.1%}"
                f"  min {min(errors):+.1%}  max {max(errors):+.1%}"
                f"  (undercounts: {sum(e < 0 for e in errors)})"
            )
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="smriti_backend.cli")
    commands = parser.add_subparsers(dest="command", required=True)
    admin = commands.add_parser("create-admin", help="create an admin user")
    admin.add_argument("--username", required=True)
    admin.add_argument("--display-name")
    admin.add_argument("--password-stdin", action="store_true", help="read password from stdin")
    commands.add_parser("token-gap", help="token counters against real counts in llm_snapshots")
    args = parser.parse_args(argv)
    if args.command == "token-gap":
        return token_gap_report()

    try:
        create_admin(args.username, args.display_name, _read_password(args.password_stdin))
    except (UsernameTakenError, InvalidUsernameError, WeakPasswordError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
