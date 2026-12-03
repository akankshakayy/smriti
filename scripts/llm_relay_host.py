"""The on-prem LLM relay on the R730 host (10.24): a user systemd service next to the
Indic worker (same code checkout and environment, uploaded by
`indic_worker_host.py upload`), over the same SSH login as `eko_deploy.py`.

    python scripts/llm_relay_host.py token      # make LLM_RELAY_TOKEN in .env (once)
    python scripts/llm_relay_host.py configure  # the host's .env.relay (through stdin)
    python scripts/llm_relay_host.py install    # the user service, enabled and started
    python scripts/llm_relay_host.py status | logs | restart | stop

The token also goes to the app (`eko_deploy.py secrets`: LLM_RELAY_TOKEN), which
registers it as a service token with scope `llm`. The relay calls the host's Ollama
on loopback (ollama-ci.service) and keeps nothing on disk. No secret is printed.
"""

import secrets
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from eko_deploy import ENV_FILE, env_values, ssh  # noqa: E402
from indic_worker_host import APP_URL, REMOTE  # noqa: E402

SERVICE = "smriti-llm-relay"
OLLAMA = "http://127.0.0.1:11434/v1"
MODEL = "qwen2.5:7b"


def _run(command: str, stdin: bytes | None = None) -> int:
    return ssh(command, stdin=stdin).returncode


def token() -> int:
    """Add LLM_RELAY_TOKEN to the laptop's .env if it is not there (never printed)."""
    if env_values().get("LLM_RELAY_TOKEN"):
        print("LLM_RELAY_TOKEN: already in .env (kept)")
        return 0
    value = "swt_" + secrets.token_urlsafe(48)
    with ENV_FILE.open("a") as f:
        f.write("\n# The on-prem LLM relay's service token (10.24); a secret.\n")
        f.write(f"LLM_RELAY_TOKEN={value}\n")
    print("LLM_RELAY_TOKEN: added to .env")
    return 0


def relay_env(values: dict[str, str]) -> str:
    return "\n".join(
        [
            f"LLM_RELAY_TOKEN={values['LLM_RELAY_TOKEN']}",
            f"LLM_RELAY_APP_URL={APP_URL}",
            f"LLM_BASE_URL={OLLAMA}",
            f"LLM_MODEL={MODEL}",
            "LLM_PROVIDER=ollama",
            # Long meetings on CPU: one call may take minutes.
            "LLM_TIMEOUT_SECONDS=1800",
            "",
        ]
    )


def configure() -> int:
    values = env_values()
    if not values.get("LLM_RELAY_TOKEN"):
        print("run `token` first", file=sys.stderr)
        return 1
    return _run(f"umask 077; cd ~/{REMOTE}; cat > .env.relay", stdin=relay_env(values).encode())


UNIT = f"""[Unit]
Description=Smriti on-prem LLM relay (the app's LLM calls on the host's Ollama)
After=network-online.target ollama-ci.service

[Service]
WorkingDirectory=%h/{REMOTE}
EnvironmentFile=%h/{REMOTE}/.env.relay
Environment=PYTHONUNBUFFERED=1
ExecStart=%h/{REMOTE}/.venv/bin/python -m smriti_worker llm-relay
Restart=always
RestartSec=30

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
