"""Run the open-source speech-to-text candidates (plan 4.13) on the server HOST's CPU
(Eko's R730: 40 threads, 125 GB RAM; this laptop has 7.5 GB), over the same SSH login
as `make eval-sync`. Audio never leaves Eko's machines: the golden calls are already
on the server (eval-data), the models are downloaded there, nothing is sent anywhere.

    server.py upload   # committed HEAD -> ~/conversational_intelligence/stt-candidates
    server.py setup    # uv env + candidate packages + diarization models
    server.py run -- candidate-drafts --asr-provider tara
    server.py queue jobs.txt   # several jobs, one after another (see `queue`)
    server.py status   # running jobs and the end of their logs
    server.py fetch    # results/candidates -> eval/results/candidates

The checkout's eval/golden is a link to ~/conversational_intelligence/eval-data, so
drafts land in the synced golden set: `make eval-sync` brings them here. Its .env
holds only what the evaluation needs: HF_TOKEN (copied from this .env through ssh
stdin, never printed), placeholder database secrets (the evaluation uses no database)
and CANDIDATE_* settings. `run` starts the job with nohup and a log under logs/, so
it survives the SSH session; one job at a time keeps the shared host usable.
"""

import secrets
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
from eko_deploy import env_values, ssh  # noqa: E402

REMOTE = "conversational_intelligence/stt-candidates"
EVAL_DATA = "conversational_intelligence/eval-data"
# The host is shared (other projects, a load of ~10): use under half of its threads.
THREADS = 16
UV = "$HOME/.local/bin/uv"


def _run(command: str, stdin: bytes | None = None) -> int:
    result = ssh(command, stdin=stdin)
    return result.returncode


def upload() -> int:
    if subprocess.run(["git", "diff", "--quiet", "HEAD"], cwd=ROOT).returncode != 0:
        print("commit first: upload sends the committed HEAD", file=sys.stderr)
        return 1
    archive = subprocess.run(
        ["git", "archive", "--format=tar", "HEAD"], cwd=ROOT, capture_output=True, check=True
    ).stdout
    code = _run(
        f"set -e; mkdir -p ~/{REMOTE}; cd ~/{REMOTE}; tar -x -f -; "
        f"rm -rf eval/golden; ln -s ~/{EVAL_DATA} eval/golden; mkdir -p logs",
        stdin=archive,
    )
    if code:
        return code
    token = env_values().get("HF_TOKEN", "")
    env = "\n".join(
        [
            f"HF_TOKEN={token}",
            "POSTGRES_PASSWORD=unused-evaluation-only",
            f"JWT_SECRET={secrets.token_urlsafe(48)}",
            "ENVIRONMENT=development",
            "CANDIDATE_DEVICE=cpu",
            "CANDIDATE_DTYPE=float32",
            f"CANDIDATE_THREADS={THREADS}",
            "CANDIDATE_LANGUAGE=hi",
            f"DIARIZATION_NUM_THREADS={THREADS // 4}",
            "",
        ]
    )
    # Through stdin: the token is never on a command line or printed.
    return _run(f"umask 077; cat > ~/{REMOTE}/.env", stdin=env.encode())


def setup() -> int:
    return _run(
        f"set -e; cd ~/{REMOTE}; {UV} sync --frozen --python 3.11 && "
        f"{UV} pip install -r scripts/stt_candidates/requirements.txt "
        "--extra-index-url https://download.pytorch.org/whl/cpu "
        "--index-strategy unsafe-best-match && "
        ".venv/bin/python scripts/download_diarization_models.py && "
        # Indic-Transcribe needs transformers 4.x: its own environment.
        f"( [ -x .venv-indic/bin/python ] || {UV} venv --python 3.11 .venv-indic ) && "
        f"{UV} pip install --python .venv-indic -e backend -e worker -e eval "
        "-r scripts/stt_candidates/requirements-indic.txt "
        "--extra-index-url https://download.pytorch.org/whl/cpu "
        "--index-strategy unsafe-best-match"
    )


def run(args: list[str]) -> int:
    if not args:
        print("usage: run -- <smriti_eval arguments>", file=sys.stderr)
        return 2
    quoted = " ".join(f"'{a}'" for a in args)
    name = "-".join(a.strip("-") for a in args if a.replace("_", "").replace("-", "").isalnum())
    return _run(
        f"cd ~/{REMOTE} && "
        f"OMP_NUM_THREADS={THREADS} MKL_NUM_THREADS={THREADS} nohup /usr/bin/time -v "
        f".venv/bin/python -m smriti_eval {quoted} > logs/{name}.log 2>&1 < /dev/null & "
        f"echo started: logs/{name}.log"
    )


def queue(path: str) -> int:
    """Run the jobs in a local file one after another in the background. One job per
    line: `[indic] [KEY=VALUE ...] -- <smriti_eval arguments>`; `indic` uses the
    transformers-4 environment (.venv-indic), KEY=VALUE overrides a setting for that
    job (e.g. CANDIDATE_THREADS=4 CANDIDATE_QUANTIZATION=int8_dynamic)."""
    lines = []
    for n, raw in enumerate(Path(path).read_text(encoding="utf-8").splitlines(), start=1):
        raw = raw.strip()
        if not raw or raw.startswith("#"):
            continue
        head, sep, args = raw.partition("--")
        words = head.split()
        if not sep or not args.split():
            print(f"line {n}: needs '-- <smriti_eval arguments>'", file=sys.stderr)
            return 2
        venv = ".venv-indic" if words[:1] == ["indic"] else ".venv"
        env = [w for w in words if w != "indic"]
        if any("=" not in w or not w.split("=", 1)[0].isidentifier() for w in env):
            print(f"line {n}: settings must be KEY=VALUE", file=sys.stderr)
            return 2
        argv = args.split()
        label = "-".join(w.split("=", 1)[1].lower() for w in env if w.startswith("CANDIDATE_"))
        name = "-".join(
            [a.strip("-") for a in argv if a.replace("_", "").replace("-", "").isalnum()][:3]
            + ([label] if label else [])
        )
        quoted = " ".join(f"'{a}'" for a in argv)
        threads = next(
            (w.split("=", 1)[1] for w in env if w.startswith("CANDIDATE_THREADS=")), str(THREADS)
        )
        lines.append(
            f'echo "== $(date -Is) {name}" >> logs/queue.out; '
            f"env {' '.join(env)} OMP_NUM_THREADS={threads} MKL_NUM_THREADS={threads} "
            f"/usr/bin/time -v {venv}/bin/python -m smriti_eval {quoted} "
            f"> logs/{name}.log 2>&1 < /dev/null"
        )
    script = (
        f"cd ~/{REMOTE}\n" + "\n".join(lines) + '\necho "== $(date -Is) done" >> logs/queue.out\n'
    )
    code = _run(f"cat > ~/{REMOTE}/logs/queue.sh", stdin=script.encode())
    if code:
        return code
    return _run(
        f"cd ~/{REMOTE} && nohup bash logs/queue.sh > /dev/null 2>&1 < /dev/null & "
        f"echo queued {len(lines)} jobs, see logs/queue.out"
    )


def status() -> int:
    return _run(
        f"cd ~/{REMOTE}; pgrep -af 'smriti_eval' | grep -v pgrep; "
        "tail -n 5 logs/queue.out 2>/dev/null; "
        "for f in $(ls -t logs/*.log 2>/dev/null | head -3); do echo == $f; tail -n 4 $f; done"
    )


def fetch() -> int:
    target = ROOT / "eval" / "results" / "candidates"
    target.mkdir(parents=True, exist_ok=True)
    result = ssh(f"cd ~/{REMOTE}/eval/results/candidates && tar -c -f - .", capture=True)
    if result.returncode:
        return result.returncode
    subprocess.run(["tar", "-x", "-f", "-", "-C", str(target)], input=result.stdout, check=True)
    print(f"results in {target}")
    return 0


def main() -> int:
    command, rest = (sys.argv[1], sys.argv[2:]) if len(sys.argv) > 1 else ("", [])
    if rest[:1] == ["--"]:
        rest = rest[1:]
    commands = {"upload": upload, "setup": setup, "status": status, "fetch": fetch}
    if command == "run":
        return run(rest)
    if command == "queue" and len(rest) == 1:
        return queue(rest[0])
    if command in commands:
        return commands[command]()
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main())
