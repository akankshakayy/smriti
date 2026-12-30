"""Deploy Smriti to the R730 with eko-deploy, from this laptop (docs/deployment.md).

    python scripts/eko_deploy.py upload    # committed HEAD -> ~/conversational_intelligence/smriti
    python scripts/eko_deploy.py init      # register the project (first time only)
    python scripts/eko_deploy.py secrets   # generate POSTGRES_PASSWORD / JWT_SECRET if missing;
                                           # SARVAM_API_KEY, CLAUDE_CODE_OAUTH_TOKEN and
                                           # CLOUD_ALLOWED_RECORDINGS from .env
    python scripts/eko_deploy.py admin-password   # you type the first admin's password
    python scripts/eko_deploy.py mail-password    # you type the mail account's app password
                                           # (hidden; stored as the secret SMTP_PASSWORD)
    python scripts/eko_deploy.py deploy    # page checks, then build, verify, publish
                                           # (eko-deploy deploy smriti)
    python scripts/eko_deploy.py status | logs [--service postgres] | restart | history
    python scripts/eko_deploy.py run <eko-deploy args...>   # anything else

The server login comes from .env (LLM_SERVER_* or hostname/port/Username/Password),
as for `make llm-tunnel`; the password reaches ssh only through SSH_ASKPASS. Secret
values go from .env (or the generator) straight into `eko-deploy secret set --stdin`
over ssh: they are never printed, never on a command line, never in a file on the
server outside eko-deploy's own store. Changed secrets take effect on the next
`deploy` (eko-deploy injects them when it creates a container; `restart` does not).
"""

import base64
import getpass
import json
import secrets
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from llm_tunnel import ENV_FILE, load_server, parse_env, ssh_env  # noqa: E402

SLUG = "smriti"
REMOTE_DIR = "conversational_intelligence/smriti"  # below the home directory
GENERATED = {  # created once on the server, never copied from the laptop
    "POSTGRES_PASSWORD": lambda: secrets.token_urlsafe(32),
    "JWT_SECRET": lambda: secrets.token_urlsafe(48),
    # AES-256-GCM key for voiceprints at rest (plan 10.12): 32 random bytes, base64.
    # Lost key = voiceprints unreadable (people re-enroll); it is never rotated silently.
    "VOICEPRINT_KEY": lambda: base64.b64encode(secrets.token_bytes(32)).decode(),
    # Seals the release check's excerpts of real recordings (10.80); a key of its own.
    "TEST_EXCERPT_KEY": lambda: base64.b64encode(secrets.token_bytes(32)).decode(),
}
FROM_ENV = (
    "SARVAM_API_KEY",
    "CLAUDE_CODE_OAUTH_TOKEN",
    "CLOUD_ALLOWED_RECORDINGS",
    # Google sign-in (plan 3.10): the OAuth client from IT, and who starts as admin.
    "GOOGLE_CLIENT_ID",
    "GOOGLE_CLIENT_SECRET",
    "INITIAL_ADMIN_EMAILS",
    "ADMIN_BOOTSTRAP_EMAIL",
    "BREAK_GLASS_ADMIN_EMAIL",
    # The Indic worker's service token (10.17): made once in the laptop's .env by
    # scripts/indic_worker_host.py token (it also goes to the host's .env).
    "INDIC_WORKER_TOKEN",
    # The on-prem LLM relay's service token (10.24): scripts/llm_relay_host.py token.
    "LLM_RELAY_TOKEN",
    # The R730 voice runner's token and the temporary voice embeddings' key (10.60):
    # scripts/voice_host_host.py token.
    "VOICE_HOST_TOKEN",
    "VOICE_EMBED_KEY",
    # The release check's token (10.80): scripts/release_check.py token.
    "RELEASE_CHECK_TOKEN",
    # A one-time start-up action (docs/deployment.md), e.g. re-transcribe one meeting.
    "OPS_RETRANSCRIBE",
    "OPS_RUN_STAGES",
)


def env_values() -> dict[str, str]:
    """.env as KEY -> value (keys upper-case as written)."""
    return {k.upper(): v for k, v in parse_env(ENV_FILE.read_text()).items()}


def ssh(
    command: str, *, stdin: bytes | None = None, tty: bool = False, capture: bool = False
) -> subprocess.CompletedProcess[bytes]:
    server = load_server(ENV_FILE.read_text())
    env = ssh_env(server)
    env.setdefault("DISPLAY", ":0")
    argv = ["ssh", "-p", str(server.port), "-o", "ConnectTimeout=20"]
    if tty:
        argv.append("-t")
    argv += [f"{server.user}@{server.host}", command]
    return subprocess.run(argv, input=stdin, env=env, check=False, capture_output=capture)


def upload() -> int:
    """The committed HEAD (git archive: tracked files only, no .env, no data)."""
    if subprocess.run(["git", "diff", "--quiet", "HEAD"], cwd=ROOT).returncode != 0:
        print("note: uncommitted changes are NOT uploaded (git archive HEAD)")
    archive = subprocess.run(
        ["git", "archive", "--format=tar", "HEAD"], cwd=ROOT, capture_output=True, check=True
    ).stdout
    commit = subprocess.run(
        ["git", "rev-parse", "--short", "HEAD"], cwd=ROOT, capture_output=True, text=True
    ).stdout.strip()
    return ssh(
        f'set -e; d=~/{REMOTE_DIR}; rm -rf "$d.new"; mkdir -p "$d.new"; '
        f'tar -x -C "$d.new"; echo {commit} > "$d.new/DEPLOYED_COMMIT"; '
        f'rm -rf "$d.old"; if [ -d "$d" ]; then mv "$d" "$d.old"; fi; mv "$d.new" "$d"; '
        f'rm -rf "$d.old"; echo uploaded {commit} to "$d"',
        stdin=archive,
    ).returncode


PASSED = ROOT / "qa" / "out" / "app" / "passed.json"


def git(*argv: str) -> str:
    return subprocess.run(
        ["git", *argv], cwd=ROOT, capture_output=True, text=True, check=True
    ).stdout.strip()


def run_page_checks() -> int:
    """`make qa-app-check` (qa/README.md): every page as member and admin on made-up data."""
    return subprocess.run(["make", "qa-app-check"], cwd=ROOT, check=False).returncode


def page_checks_gate() -> tuple[bool, str]:
    """Before every deploy (14.21): the page checks must pass on exactly the code that
    was uploaded. The uploaded commit (DEPLOYED_COMMIT on the server) must be this clean
    checkout's HEAD; a passing run for that commit is reused, otherwise the checks run
    now. Any failure stops the deploy; nothing reaches eko-deploy."""
    if git("status", "--porcelain"):
        return False, "uncommitted changes here: commit them, upload, then deploy"
    head = git("rev-parse", "HEAD")
    done = ssh(f"cat ~/{REMOTE_DIR}/DEPLOYED_COMMIT", capture=True)
    uploaded = done.stdout.decode().strip() if done.returncode == 0 else ""
    if not uploaded or not head.startswith(uploaded):
        return False, (
            f"the server has {uploaded or 'nothing'} uploaded, this checkout is {head[:7]}: "
            "run `python scripts/eko_deploy.py upload` first"
        )
    try:
        passed = json.loads(PASSED.read_text()).get("commit")
    except (OSError, ValueError):
        passed = None
    if passed == head:
        return True, f"page checks already passed for {head[:7]}"
    print(f"running the page checks on {head[:7]} before deploying (make qa-app-check)")
    if run_page_checks() != 0:
        return False, "page checks failed: see qa/out/app/report.md; nothing was deployed"
    return True, f"page checks passed for {head[:7]}"


# What code last passed on real recordings (10.79).
PASSED_CHECK = "conversational_intelligence/release-check/passed.json"


def release_check_gate() -> tuple[bool, str]:
    """No change to transcription or speaker separation goes live before it has run on
    real recordings end to end (10.79, scripts/release_check.py)."""
    from smriti_worker.release_check import fingerprint

    done = ssh(f"cat ~/{PASSED_CHECK}", capture=True)
    try:
        passed = json.loads(done.stdout).get("fingerprint") if done.returncode == 0 else None
    except ValueError:
        passed = None
    if passed == fingerprint(ROOT):
        return True, "the real-recordings check passed for this transcription code"
    return False, (
        "this transcription / speaker separation code has not passed on real recordings: "
        "run `python scripts/release_check.py start`, then `status`"
    )


def deploy() -> int:
    for gate in (release_check_gate, page_checks_gate):
        ok, why = gate()
        print(f"deploy gate: {why}")
        if not ok:
            return 1
    return ssh(f"cd ~/{REMOTE_DIR} && eko-deploy deploy --no-prompt {SLUG}").returncode


def set_secret(name: str, value: str) -> int:
    return ssh(f"eko-deploy secret set --stdin {SLUG} {name}", stdin=value.encode()).returncode


def mail_password() -> int:
    """SMTP_PASSWORD (plan 18.6), typed by you on your own terminal: never shown, never
    in a file, a command line or .env. Google shows app passwords as 4 groups of 4
    letters; the spaces are dropped. The value is checked for shape only."""
    if not sys.stdin.isatty():
        print("run this in a terminal of your own: the password is typed there, unseen")
        return 2
    value = "".join(getpass.getpass("Google app password (hidden): ").split())
    if len(value) != 16 or not (value.isascii() and value.isalpha()):
        print("that is not a Google app password (16 letters); nothing was stored")
        return 1
    code = set_secret("SMTP_PASSWORD", value)
    print("SMTP_PASSWORD: stored" if code == 0 else "SMTP_PASSWORD: NOT stored")
    return code


def push_secrets() -> int:
    env = env_values()
    listed = ssh(f"eko-deploy secret list {SLUG}", capture=True).stdout.decode()
    failures = 0
    for name, make in GENERATED.items():
        if name in listed:
            print(f"{name}: already set on the server (kept)")
            continue
        failures += ssh(
            f"eko-deploy secret set --stdin {SLUG} {name}", stdin=make().encode()
        ).returncode
        print(f"{name}: generated and set")
    for name in FROM_ENV:
        value = env.get(name)
        if not value:
            print(f"{name}: not in .env, skipped")
            continue
        failures += ssh(
            f"eko-deploy secret set --stdin {SLUG} {name}", stdin=value.encode()
        ).returncode
        print(f"{name}: set from .env")
    print(
        "ADMIN_BOOTSTRAP_PASSWORD is never taken from a file: type it yourself with\n"
        "  python scripts/eko_deploy.py admin-password"
    )
    return 1 if failures else 0


def main(argv: list[str]) -> int:
    if not argv:
        print(__doc__)
        return 2
    cmd, rest = argv[0], argv[1:]
    if cmd == "upload":
        return upload()
    if cmd == "init":
        return ssh(f"eko-deploy init {SLUG} --dir ~/{REMOTE_DIR}").returncode
    if cmd == "secrets":
        return push_secrets()
    if cmd == "admin-password":
        # eko-deploy's own hidden prompt, on your terminal.
        return ssh(f"eko-deploy secret set {SLUG} ADMIN_BOOTSTRAP_PASSWORD", tty=True).returncode
    if cmd == "mail-password":
        return mail_password()
    if cmd == "deploy":
        return deploy()
    if cmd in ("status", "restart", "history"):
        return ssh(f"eko-deploy {cmd} {SLUG}").returncode
    if cmd == "logs":
        return ssh("eko-deploy logs " + " ".join([*rest, SLUG])).returncode
    if cmd == "run":
        return ssh("eko-deploy " + " ".join(rest)).returncode
    print(f"unknown command {cmd!r}\n{__doc__}")
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
