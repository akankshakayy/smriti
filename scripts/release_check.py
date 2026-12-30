"""Real recordings first (plan 10.79): run a change to transcription or speaker separation
on real recordings on the R730, end to end, before it goes live.

    python scripts/release_check.py token    # RELEASE_CHECK_TOKEN in .env, then on the host
    python scripts/release_check.py start    # committed HEAD -> its own folder; runs there
    python scripts/release_check.py status   # the results so far (numbers only)

`eko_deploy.py deploy` and `indic_worker_host.py upload` refuse code this has not passed
for. What it runs on are short excerpts Smriti keeps sealed with their meetings (10.80,
OPS_TEST_EXCERPTS); they reach only this service, in memory, and are gone when it ends.
It runs beside the live worker at low priority and never touches it.
"""

import secrets
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from eko_deploy import ENV_FILE, PASSED_CHECK, env_values, release_check_gate, ssh  # noqa: E402

CODE = "conversational_intelligence/release-check"
WORKER = "conversational_intelligence/indic-worker"


def token() -> int:
    """The runner's own token: into .env (never printed) and, alone in a file only this
    service reads, onto the host. `eko_deploy.py secrets` gives it to the app."""
    value = env_values().get("RELEASE_CHECK_TOKEN")
    if not value:
        value = f"swt_{secrets.token_urlsafe(48)}"
        with ENV_FILE.open("a") as f:
            f.write(
                f"\n# The release check's service token (10.80).\nRELEASE_CHECK_TOKEN={value}\n"
            )
    code = ssh(
        f"umask 077; mkdir -p ~/{CODE}; cat > ~/{CODE}/token.env",
        stdin=f"RELEASE_CHECK_TOKEN={value}\n".encode(),
    ).returncode
    print("RELEASE_CHECK_TOKEN: in .env and on the host" if code == 0 else "not stored")
    return code


def start() -> int:
    if subprocess.run(["git", "diff", "--quiet", "HEAD"], cwd=ROOT).returncode != 0:
        print("commit first: the committed HEAD is checked", file=sys.stderr)
        return 1
    archive = subprocess.run(
        ["git", "archive", "--format=tar", "HEAD"], cwd=ROOT, capture_output=True, check=True
    ).stdout
    return ssh(
        f"set -e; d=$HOME/{CODE}; if systemctl --user is-active -q smriti-release-check; then "
        'echo "a check is already running"; exit 1; fi; '
        'rm -rf "$d/code"; mkdir -p "$d/code"; tar -x -C "$d/code"; '
        "systemctl --user reset-failed smriti-release-check 2>/dev/null || true; "
        "systemd-run --user --unit smriti-release-check -p Nice=15 -p CPUWeight=50 "
        "-p CPUQuota=1200% -p MemoryMax=20G "
        f"-p EnvironmentFile=$HOME/{WORKER}/.env -p EnvironmentFile=-$d/token.env "
        "-p RuntimeDirectory=smriti-release-check -p RuntimeDirectoryMode=0700 "
        "-p WorkingDirectory=$d/code "
        "-E PYTHONPATH=$d/code/backend/src:$d/code/worker/src -E OMP_NUM_THREADS=8 "
        "-E PYTHONUNBUFFERED=1 "
        f"$HOME/{WORKER}/.venv/bin/python -m smriti_worker release-check $HOME/{PASSED_CHECK}",
        stdin=archive,
    ).returncode


def status() -> int:
    ssh(
        "systemctl --user is-active smriti-release-check; "
        "journalctl --user -u smriti-release-check --no-pager -o cat -n 400 "
        "| grep 'RELEASE CHECK\\|Error' | tail -12"
    )
    ok, why = release_check_gate()
    print(why)
    return 0 if ok else 1


if __name__ == "__main__":
    command = sys.argv[1] if len(sys.argv) > 1 else ""
    if command not in ("token", "start", "status"):
        print(__doc__)
        sys.exit(2)
    sys.exit({"token": token, "start": start, "status": status}[command]())
