"""Admin command line.

    python -m smriti_backend.cli create-admin --username alice [--display-name "Alice"]
    python -m smriti_backend.cli token-gap    # token counters vs real counts in llm_snapshots
    python -m smriti_backend.cli bootstrap-admin   # deployment start: ADMIN_BOOTSTRAP_* (once)
    python -m smriti_backend.cli eval-import eval/results/*/*.json   # eval results, numbers only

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


def bootstrap_admin() -> int:
    """Create the deployment's first admin from ADMIN_BOOTSTRAP_USERNAME / _PASSWORD
    (a write-only secret). Does nothing when unset or when the user exists: an
    existing account is never changed, so leaving the secret set cannot reset it."""
    from sqlalchemy import select

    from smriti_backend.auth.models import User
    from smriti_backend.settings import get_settings

    s = get_settings()
    if not s.admin_bootstrap_username or s.admin_bootstrap_password is None:
        return 0
    with get_sessionmaker()() as session:
        exists = session.scalar(select(User.id).where(User.username == s.admin_bootstrap_username))
    if exists is not None:
        print(
            f"admin bootstrap: {s.admin_bootstrap_username!r} exists, nothing changed "
            "(remove ADMIN_BOOTSTRAP_PASSWORD)"
        )
        return 0
    try:
        create_admin(
            s.admin_bootstrap_username, None, s.admin_bootstrap_password.get_secret_value()
        )
    except (UsernameTakenError, InvalidUsernameError, WeakPasswordError) as exc:
        print(f"admin bootstrap failed: {exc}", file=sys.stderr)
        return 1
    return 0


def bootstrap_admin_email() -> int:
    """Give the bootstrap admin ADMIN_BOOTSTRAP_EMAIL so a Google sign-in with that
    e-mail links to it. Only when the admin has no e-mail yet and no other account
    (any case) has this one; audited as an admin change with no actor (start-up).
    Otherwise nothing changes and the log says why, naming any account that already
    has the e-mail with what it holds (never the address). Safe to leave set."""
    from sqlalchemy import func, select

    from smriti_backend.actions.models import ActionPointAssignee
    from smriti_backend.auth.models import User, UserIdentity
    from smriti_backend.conversations.models import Conversation
    from smriti_backend.home.models import UserPreferences
    from smriti_backend.settings import get_settings
    from smriti_backend.speaker_id.models import VoiceProfile

    s = get_settings()
    if not s.admin_bootstrap_username or not s.admin_bootstrap_email:
        return 0
    email = s.admin_bootstrap_email.strip().lower()
    tag = "admin bootstrap e-mail"
    with get_sessionmaker()() as db:
        admin = db.scalar(select(User).where(User.username == s.admin_bootstrap_username))
        if admin is None:
            print(f"{tag}: no user {s.admin_bootstrap_username!r}, nothing changed")
            return 0
        if (admin.email or "").lower() == email:
            print(f"{tag}: {admin.username!r} already has it, nothing changed")
            return 0
        others = db.scalars(
            select(User).where(func.lower(User.email) == email, User.id != admin.id)
        ).all()
        holdings = {
            "meetings_owned": Conversation.owner_id,
            "action_point_assignments": ActionPointAssignee.user_id,
            "voiceprint": VoiceProfile.user_id,
            "preferences": UserPreferences.user_id,
            "google_identities": UserIdentity.user_id,
        }
        for other in others:
            held = {
                name: db.scalar(select(func.count()).where(column == other.id)) or 0
                for name, column in holdings.items()
            }
            print(
                f"{tag}: DUPLICATE: account {other.username!r} (id {other.id}, "
                f"role {other.role.value}, active {other.is_active}, created "
                f"{other.created_at:%Y-%m-%d %H:%M} UTC) already has this e-mail; "
                f"holds {held}. Nothing changed on {admin.username!r}."
            )
        if others:
            return 1
        if admin.email:
            print(f"{tag}: {admin.username!r} has another e-mail, never overwritten")
            return 1
        admin.email = email
        record(
            db,
            actor_id=None,
            action=AuditAction.EDIT,
            resource_type="user",
            resource_id=admin.id,
            details={
                "username": admin.username,
                "email": {"from": None, "to": "set"},
                "by": "start-up (ADMIN_BOOTSTRAP_EMAIL)",
            },
        )
        db.commit()
        print(f"{tag}: set on {admin.username!r} (audited)")
    return 0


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


def eval_import(paths: list[str]) -> int:
    """Store eval result files in eval_runs (numbers only; plan 16.3)."""
    import json
    from pathlib import Path

    from smriti_backend.metrics.evals import import_result

    failed = 0
    with get_sessionmaker().begin() as db:
        for name in paths:
            path = Path(name)
            try:
                run = import_result(db, json.loads(path.read_text(encoding="utf-8")), path.name)
            except (OSError, ValueError) as exc:
                print(f"skipped {path}: {exc}", file=sys.stderr)
                failed += 1
                continue
            print(f"imported {path.name}: {run.suite}, {run.sample_count} sample(s)")
    return 1 if failed and failed == len(paths) else 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="smriti_backend.cli")
    commands = parser.add_subparsers(dest="command", required=True)
    admin = commands.add_parser("create-admin", help="create an admin user")
    admin.add_argument("--username", required=True)
    admin.add_argument("--display-name")
    admin.add_argument("--password-stdin", action="store_true", help="read password from stdin")
    commands.add_parser("token-gap", help="token counters against real counts in llm_snapshots")
    commands.add_parser("bootstrap-admin", help="create the first admin from ADMIN_BOOTSTRAP_*")
    imports = commands.add_parser("eval-import", help="store eval result files (numbers only)")
    imports.add_argument("paths", nargs="+")
    args = parser.parse_args(argv)
    if args.command == "eval-import":
        return eval_import(args.paths)
    if args.command == "token-gap":
        return token_gap_report()
    if args.command == "bootstrap-admin":
        return bootstrap_admin()

    try:
        create_admin(args.username, args.display_name, _read_password(args.password_stdin))
    except (UsernameTakenError, InvalidUsernameError, WeakPasswordError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
