"""The Indic worker on the R730 host (10.17): install, configure and run it as a user
systemd service (no sudo; like Ollama's `ollama-ci.service`), over the same SSH login
as `eko_deploy.py`.

    python scripts/indic_worker_host.py token     # make INDIC_WORKER_TOKEN in .env (once)
    python scripts/indic_worker_host.py upload    # committed HEAD -> ~/<REMOTE>
    python scripts/indic_worker_host.py setup     # Python env (same versions as the 4.13 run)
    python scripts/indic_worker_host.py xlit      # IndicXlit's own Python 3.9 env (10.29)
    python scripts/indic_worker_host.py configure # the host's .env (secrets through stdin)
    python scripts/indic_worker_host.py install   # the user service, enabled and started
    python scripts/indic_worker_host.py status | logs | restart | stop
    python scripts/indic_worker_host.py voice-commands [model]  # the command recognizer (18.9)
    python scripts/indic_worker_host.py voice-status | voice-logs | voice-stop

The models already on the host are reused: Indic-Transcribe core at the pinned
revision in the 4.13 model cache, and the diarization / embedding ONNX files. Audio
reaches the worker only through the app's API while it holds a job, is kept in a
temporary folder and deleted when the job ends. No token or secret is printed.
"""

import secrets
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from eko_deploy import ENV_FILE, env_values, release_check_gate, ssh  # noqa: E402

REMOTE = "conversational_intelligence/indic-worker"
CANDIDATES = "conversational_intelligence/stt-candidates"
SERVICE = "smriti-indic-worker"
APP_URL = "https://indev.eko.in/smriti"
UV = "$HOME/.local/bin/uv"
XLIT = "conversational_intelligence/xlit"
XLIT_VERSION = "1.1.3"  # ai4bharat-transliteration (IndicXlit, MIT), pinned
# The host is shared: at most this many threads (the 4.13 runs measured 8-16).
THREADS = 16


def _run(command: str, stdin: bytes | None = None) -> int:
    return ssh(command, stdin=stdin).returncode


def token() -> int:
    """Add INDIC_WORKER_TOKEN to the laptop's .env if it is not there (never printed)."""
    if env_values().get("INDIC_WORKER_TOKEN"):
        print("INDIC_WORKER_TOKEN: already in .env (kept)")
        return 0
    value = "swt_" + secrets.token_urlsafe(48)
    with ENV_FILE.open("a") as f:
        f.write(
            f"\n# The Indic worker's service token (10.17); a secret.\nINDIC_WORKER_TOKEN={value}\n"
        )
    print("INDIC_WORKER_TOKEN: added to .env")
    return 0


def upload() -> int:
    if subprocess.run(["git", "diff", "--quiet", "HEAD"], cwd=ROOT).returncode != 0:
        print("commit first: upload sends the committed HEAD", file=sys.stderr)
        return 1
    ok, why = release_check_gate()
    if not ok:
        print(why, file=sys.stderr)
        return 1
    archive = subprocess.run(
        ["git", "archive", "--format=tar", "HEAD"], cwd=ROOT, capture_output=True, check=True
    ).stdout
    return _run(f"set -e; mkdir -p ~/{REMOTE}; cd ~/{REMOTE}; tar -x -f -", stdin=archive)


def setup() -> int:
    """A separate environment with exactly the package versions of the 4.13 Indic runs
    (transformers 4.x; the model code breaks under 5)."""
    return _run(
        f"set -e; cd ~/{REMOTE}; "
        f"{UV} pip freeze --python ~/{CANDIDATES}/.venv-indic "
        "| grep -v -e '^-e ' -e '^smriti' -e ' @ file://' > requirements-frozen.txt; "
        f"( [ -x .venv/bin/python ] || {UV} venv --python 3.11 .venv ); "
        f"{UV} pip install --python .venv -e backend -e worker -r requirements-frozen.txt "
        "--extra-index-url https://download.pytorch.org/whl/cpu --index-strategy unsafe-best-match"
    )


def xlit() -> int:
    """IndicXlit needs Python 3.9 and fairseq: its own environment, used by the worker
    as a child process (`XLIT_PYTHON`). The model downloads on first use."""
    return _run(
        f"set -e; mkdir -p ~/{XLIT}; cd ~/{XLIT}; "
        f"( [ -x .venv/bin/python ] || {UV} venv -q -p 3.9 .venv ); "
        f"HF_HUB_DISABLE_XET=1 {UV} pip install -q -p .venv/bin/python "
        f"ai4bharat-transliteration=={XLIT_VERSION}; "
        ".venv/bin/python -c 'import ai4bharat.transliteration; print(\"IndicXlit ready\")'"
    )


def configure() -> int:
    values = env_values()
    if not values.get("INDIC_WORKER_TOKEN"):
        print("run `token` first", file=sys.stderr)
        return 1
    env = "\n".join(
        [
            f"INDIC_WORKER_TOKEN={values['INDIC_WORKER_TOKEN']}",
            f"INDIC_WORKER_APP_URL={APP_URL}",
            f"HF_TOKEN={values.get('HF_TOKEN', '')}",
            # The worker uses no database: placeholders satisfy the settings.
            "POSTGRES_PASSWORD=unused-worker-only",
            f"JWT_SECRET={secrets.token_urlsafe(48)}",
            "ENVIRONMENT=development",
            "CANDIDATE_DEVICE=cpu",
            "CANDIDATE_DTYPE=float32",
            "CANDIDATE_QUANTIZATION=none",
            f"CANDIDATE_THREADS={THREADS}",
            "CANDIDATE_LANGUAGE=hi",
            f"DIARIZATION_NUM_THREADS={THREADS // 4}",
            "",
        ]
    )
    models = f"$HOME/{CANDIDATES}/data/models"
    diarization = f"{models}/diarization"
    lines = [
        f"CANDIDATE_MODEL_DIR={models}/candidates",
        f"DIARIZATION_SEGMENTATION_MODEL={diarization}/"
        "sherpa-onnx-pyannote-segmentation-3-0/model.onnx",
        f"DIARIZATION_EMBEDDING_MODEL={diarization}/wespeaker_en_voxceleb_resnet34_LM_norm.onnx",
        # Tells people apart in live meetings (10.70); sha256 as pinned in voice_eval.
        "DIARIZATION_METHOD=windowed",
        f"LIVE_CLUSTER_MODEL={diarization}/wespeaker_en_voxceleb_CAM++_LM.onnx",
        f"XLIT_PYTHON=$HOME/{XLIT}/.venv/bin/python",
    ]
    # Model paths need the host's $HOME (expanded there by the shell); the rest comes
    # through stdin, so the token is never on a command line or printed.
    appends = "; ".join(f'echo "{line}" >> .env' for line in lines)
    return _run(f"umask 077; cd ~/{REMOTE}; cat > .env; {appends}", stdin=env.encode())


UNIT = f"""[Unit]
Description=Smriti Indic worker (Indic-Transcribe core, batch transcription for the app)
After=network-online.target

[Service]
WorkingDirectory=%h/{REMOTE}
Environment=OMP_NUM_THREADS={THREADS} MKL_NUM_THREADS={THREADS} PYTHONUNBUFFERED=1
ExecStart=%h/{REMOTE}/.venv/bin/python -m smriti_worker indic-worker
Restart=always
RestartSec=30
# Transcription has priority on the R730 over every other Smriti host service (the
# voice host runs at CPUWeight 20, Nice 19): CPU, I/O and a memory floor.
Nice=0
CPUWeight=1000
IOWeight=1000
CPUQuota=800%
MemoryLow=8G
MemoryMax=16G
MemorySwapMax=4G

[Install]
WantedBy=default.target
"""


VOICE_SERVICE = "smriti-voice-commands"
VOICE_THREADS = 8


def voice_unit(model: str) -> str:
    """The voice-command recognizer (18.9): one model kept loaded, a person is waiting,
    so it comes first on the CPU; small and capped."""
    return f"""[Unit]
Description=Smriti voice-command recognizer (short spoken commands for the app, 18.9)
After=network-online.target

[Service]
WorkingDirectory=%h/{REMOTE}
Environment=OMP_NUM_THREADS={VOICE_THREADS} MKL_NUM_THREADS={VOICE_THREADS} PYTHONUNBUFFERED=1
Environment=VOICE_COMMAND_MODEL={model} VOICE_COMMAND_THREADS={VOICE_THREADS}
ExecStart=%h/{REMOTE}/.venv/bin/python -m smriti_worker voice-commands
Restart=always
RestartSec=15
Nice=0
CPUWeight=1000
IOWeight=1000
CPUQuota={VOICE_THREADS * 100}%
MemoryMax=8G
MemorySwapMax=1G

[Install]
WantedBy=default.target
"""


def voice_commands(model: str = "indic_core") -> int:
    if not model.replace("_", "").replace(":", "").replace("-", "").replace(".", "").isalnum():
        print("model: indic_core or faster_whisper:<size>", file=sys.stderr)
        return 2
    return _run(
        "set -e; mkdir -p ~/.config/systemd/user; "
        f"cat > ~/.config/systemd/user/{VOICE_SERVICE}.service; "
        f"systemctl --user daemon-reload; systemctl --user enable --now {VOICE_SERVICE}; "
        f"systemctl --user restart {VOICE_SERVICE}; "
        f"systemctl --user --no-pager status {VOICE_SERVICE} | head -5",
        stdin=voice_unit(model).encode(),
    )


def install() -> int:
    return _run(
        "set -e; mkdir -p ~/.config/systemd/user; "
        f"cat > ~/.config/systemd/user/{SERVICE}.service; "
        f"systemctl --user daemon-reload; systemctl --user enable --now {SERVICE}; "
        f"systemctl --user restart {SERVICE}; "
        f"systemctl --user --no-pager status {SERVICE} | head -5",
        stdin=UNIT.encode(),
    )


def main(argv: list[str]) -> int:
    command = argv[0] if argv else ""
    simple = {
        "status": f"systemctl --user --no-pager status {SERVICE} | head -12",
        "logs": f"journalctl --user -u {SERVICE} --no-pager -n 80",
        "restart": f"systemctl --user restart {SERVICE}",
        "stop": f"systemctl --user stop {SERVICE}",
        "voice-status": f"systemctl --user --no-pager status {VOICE_SERVICE} | head -12",
        "voice-logs": f"journalctl --user -u {VOICE_SERVICE} --no-pager -n 80",
        "voice-stop": f"systemctl --user stop {VOICE_SERVICE}",
    }
    if command in simple:
        return _run(simple[command])
    if command == "voice-commands":
        return voice_commands(*argv[1:2])
    actions = {"token": token, "upload": upload, "setup": setup, "xlit": xlit,
               "configure": configure, "install": install}  # fmt: skip
    if command not in actions:
        print(__doc__)
        return 2
    return actions[command]()


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
