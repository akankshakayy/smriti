"""The voice-model runner on the R730 host (10.60): a user systemd service next to the
Indic worker (same code checkout and environment, uploaded by
`indic_worker_host.py upload`), over the same SSH login as `eko_deploy.py`.

    python scripts/voice_host_host.py token      # VOICE_HOST_TOKEN + VOICE_EMBED_KEY in .env (once)
    python scripts/voice_host_host.py configure  # the host's .env.voice (through stdin)
    python scripts/voice_host_host.py install    # the user service, enabled and started
    python scripts/voice_host_host.py status | logs | progress | restart | stop

Both secrets also go to the app (`eko_deploy.py secrets`). The token is registered as
a service token with scope `voice`; the embedding key stays in the app only (the host
never decrypts anything). The host reuses the diarization ONNX files already there and
downloads the candidate models and the public LibriSpeech cohort (sha256-pinned) into
its own VOICE_EVAL_DIR. Each model runs in its own process under the service's
MemoryMax, so a model can never take the host down either. No secret is printed.
"""

import base64
import secrets
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from eko_deploy import ENV_FILE, env_values, ssh  # noqa: E402
from indic_worker_host import APP_URL, CANDIDATES, REMOTE  # noqa: E402

SERVICE = "smriti-voice-host"
THREADS = 8  # at most 8 of the R730's 40 cores (CPUQuota below)
MEMORY_MAX = "24G"
PROGRESS = "voice-host-progress.log"


def _run(command: str, stdin: bytes | None = None) -> int:
    return ssh(command, stdin=stdin).returncode


def token() -> int:
    """Add VOICE_HOST_TOKEN and VOICE_EMBED_KEY to the laptop's .env (never printed)."""
    values = env_values()
    lines = []
    if not values.get("VOICE_HOST_TOKEN"):
        lines.append(f"VOICE_HOST_TOKEN=swt_{secrets.token_urlsafe(48)}")
    if not values.get("VOICE_EMBED_KEY"):
        lines.append(f"VOICE_EMBED_KEY={base64.b64encode(secrets.token_bytes(32)).decode()}")
    if not lines:
        print("VOICE_HOST_TOKEN, VOICE_EMBED_KEY: already in .env (kept)")
        return 0
    with ENV_FILE.open("a") as f:
        f.write("\n# The R730 voice runner's token and the temporary embeddings' key (10.60).\n")
        f.write("\n".join(lines) + "\n")
    print("added to .env:", ", ".join(x.split("=")[0] for x in lines))
    return 0


def configure() -> int:
    values = env_values()
    if not values.get("VOICE_HOST_TOKEN"):
        print("run `token` first", file=sys.stderr)
        return 1
    plain = "\n".join(
        [
            f"VOICE_HOST_TOKEN={values['VOICE_HOST_TOKEN']}",
            f"VOICE_HOST_APP_URL={APP_URL}",
            f"VOICE_HOST_THREADS={THREADS}",
            "ENVIRONMENT=development",
            "HF_HUB_DISABLE_XET=1",
            "",
        ]
    )
    diarization = f"$HOME/{CANDIDATES}/data/models/diarization"
    paths = [
        f"DIARIZATION_SEGMENTATION_MODEL={diarization}/"
        "sherpa-onnx-pyannote-segmentation-3-0/model.onnx",
        f"DIARIZATION_EMBEDDING_MODEL={diarization}/wespeaker_en_voxceleb_resnet34_LM_norm.onnx",
        f"VOICE_EVAL_DIR=$HOME/{REMOTE}/data/voice-eval",
    ]
    # Paths need the host's $HOME (expanded there); the token comes through stdin.
    script = f"umask 077; cd ~/{REMOTE}; cat > .env.voice; " + "; ".join(
        f'echo "{p}" >> .env.voice' for p in paths
    )
    return _run(script, stdin=plain.encode())


UNIT = f"""[Unit]
Description=Smriti voice-model runner (voice evals' embeddings, plan 10.60)
After=network-online.target

[Service]
WorkingDirectory=%h/{REMOTE}
EnvironmentFile=%h/{REMOTE}/.env.voice
Environment=PYTHONUNBUFFERED=1
ExecStart=%h/{REMOTE}/.venv/bin/python -m smriti_worker voice-host --progress %h/{REMOTE}/{PROGRESS}
Restart=always
RestartSec=30
# The voice evals never slow transcription: lowest CPU and I/O share, at most 8
# cores, a hard memory cap (each model also runs in its own process).
MemoryMax={MEMORY_MAX}
MemorySwapMax=0
CPUQuota=800%
CPUWeight=20
IOWeight=20
Nice=19

[Install]
WantedBy=default.target
"""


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
        "progress": f"tail -n 60 ~/{REMOTE}/{PROGRESS}",
        "restart": f"systemctl --user restart {SERVICE}",
        "stop": f"systemctl --user stop {SERVICE}",
    }
    if command in simple:
        return _run(simple[command])
    actions = {"token": token, "configure": configure, "install": install}
    if command not in actions:
        print(__doc__)
        return 2
    return actions[command]()


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
