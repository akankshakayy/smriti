"""Real recordings first (plan 10.79): run a change to transcription or speaker separation
on real recordings on the R730, end to end, before it goes live.

    python scripts/release_check.py start    # committed HEAD -> its own folder; runs there
    python scripts/release_check.py status   # the results so far (numbers only)

`eko_deploy.py deploy` and `indic_worker_host.py upload` refuse code this has not passed
for. The recordings (at least 2, and every audio window that once ended the separation
library) live only on Eko's server in ~/<RECORDINGS>/<name>/audio.* or window.wav.
It runs beside the live worker at low priority and never touches it."""

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from eko_deploy import RECORDINGS, release_check_gate, ssh  # noqa: E402

CODE = "conversational_intelligence/release-check"
WORKER = "conversational_intelligence/indic-worker"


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
        f"-p EnvironmentFile=$HOME/{WORKER}/.env -p WorkingDirectory=$d/code "
        "-E PYTHONPATH=$d/code/backend/src:$d/code/worker/src -E OMP_NUM_THREADS=8 "
        "-E PYTHONUNBUFFERED=1 "
        f"$HOME/{WORKER}/.venv/bin/python -m smriti_worker release-check $HOME/{RECORDINGS}",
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
    if command not in ("start", "status"):
        print(__doc__)
        sys.exit(2)
    sys.exit(start() if command == "start" else status())
