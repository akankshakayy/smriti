"""SSH tunnel from this machine to the Ollama server (`make llm-tunnel`).

Forwards 127.0.0.1:11434 here to 127.0.0.1:11434 on the LLM server, so
LLM_BASE_URL stays http://127.0.0.1:11434/v1 and the app does not care that the
model is remote. Ollama on the server listens on loopback only; this tunnel is
the only way in.

    python scripts/llm_tunnel.py up       # open it (in the background)
    python scripts/llm_tunnel.py status   # is it up, and does Ollama answer?
    python scripts/llm_tunnel.py down     # close it
    python scripts/llm_tunnel.py check    # one-line warning for `make dev`

The server is read from .env: LLM_SERVER_HOST, LLM_SERVER_PORT, LLM_SERVER_USER
and, only if the server has no key of yours, LLM_SERVER_PASSWORD (the short
names hostname / port / Username / Password are accepted too). The password is
handed to ssh through SSH_ASKPASS by this script's `askpass` command, which
reads .env when ssh asks: it is never printed, put on a command line, kept in
an environment variable, or written to another file.
"""

import json
import os
import socket
import subprocess
import sys
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ENV_FILE = ROOT / ".env"
# Control socket of the background ssh process (data/ is git-ignored).
CONTROL_SOCKET = ROOT / "data" / "run" / "llm-tunnel.sock"
# Override only to test next to a local Ollama; LLM_BASE_URL must then use the same port.
LOCAL_PORT = int(os.environ.get("LLM_TUNNEL_LOCAL_PORT", "11434"))
REMOTE_PORT = 11434

# .env key -> the names it may be written as (first match wins).
KEYS = {
    "host": ("LLM_SERVER_HOST", "hostname"),
    "port": ("LLM_SERVER_PORT", "port"),
    "user": ("LLM_SERVER_USER", "username"),
    "password": ("LLM_SERVER_PASSWORD", "password"),
}


class TunnelError(Exception):
    pass


@dataclass(frozen=True)
class Server:
    host: str
    port: int
    user: str
    has_password: bool

    def __repr__(self) -> str:  # never show the password, even by accident
        return f"Server({self.user}@{self.host}:{self.port})"


def parse_env(text: str) -> dict[str, str]:
    """KEY=value and KEY = value lines (keys case-insensitive); comments skipped."""
    values: dict[str, str] = {}
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip().removeprefix("export ").strip().casefold()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        values.setdefault(key, value)
    return values


def _lookup(values: dict[str, str], field: str) -> str | None:
    for name in KEYS[field]:
        value = values.get(name.casefold())
        if value:
            return value
    return None


def load_server(text: str) -> Server:
    values = parse_env(text)
    host, user = _lookup(values, "host"), _lookup(values, "user")
    if not host or not user:
        raise TunnelError("set LLM_SERVER_HOST and LLM_SERVER_USER (and LLM_SERVER_PORT) in .env")
    port_text = _lookup(values, "port") or "22"
    if not port_text.isdigit():
        raise TunnelError("LLM_SERVER_PORT in .env is not a number")
    return Server(host, int(port_text), user, _lookup(values, "password") is not None)


def read_password(text: str) -> str:
    password = _lookup(parse_env(text), "password")
    if password is None:
        raise TunnelError("no LLM_SERVER_PASSWORD in .env")
    return password


def port_in_use(port: int) -> bool:
    with socket.socket() as sock:
        sock.settimeout(1)
        return sock.connect_ex(("127.0.0.1", port)) == 0


def ollama_version(port: int = LOCAL_PORT) -> str | None:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/version", timeout=5) as r:
            return str(json.load(r).get("version"))
    except (urllib.error.URLError, OSError, ValueError):
        return None


def ssh_base(server: Server) -> list[str]:
    return [
        "ssh",
        "-p", str(server.port),
        "-S", str(CONTROL_SOCKET),
        "-o", "ConnectTimeout=15",
        "-o", "ServerAliveInterval=30",
        "-o", "ServerAliveCountMax=3",
        f"{server.user}@{server.host}",
    ]  # fmt: skip


def ssh_env(server: Server) -> dict[str, str]:
    """ssh's environment: with a password, ssh asks `llm_tunnel.py askpass` for it."""
    env = dict(os.environ)
    if server.has_password:
        askpass = ROOT / "scripts" / "llm_askpass.sh"
        env.update(SSH_ASKPASS=str(askpass), SSH_ASKPASS_REQUIRE="force")
    return env


def tunnel_up(server: Server) -> bool:
    if not CONTROL_SOCKET.exists():
        return False
    check = subprocess.run(
        [*ssh_base(server), "-O", "check"], capture_output=True, env=ssh_env(server)
    )
    return check.returncode == 0


def up(server: Server) -> None:
    if tunnel_up(server):
        print(f"tunnel already up: 127.0.0.1:{LOCAL_PORT} -> {server.host}")
        return
    if port_in_use(LOCAL_PORT):
        raise TunnelError(
            f"127.0.0.1:{LOCAL_PORT} is already taken on this machine, probably by a local "
            "Ollama. Stop it first, e.g.  sudo systemctl disable --now ollama"
        )
    CONTROL_SOCKET.parent.mkdir(parents=True, exist_ok=True)
    CONTROL_SOCKET.unlink(missing_ok=True)
    cmd = [
        *ssh_base(server),
        "-f", "-N", "-M",  # background, no remote command, control master
        "-o", "ExitOnForwardFailure=yes",
        "-o", "NumberOfPasswordPrompts=1",
        "-L", f"127.0.0.1:{LOCAL_PORT}:127.0.0.1:{REMOTE_PORT}",
    ]  # fmt: skip
    if not server.has_password:
        cmd[1:1] = ["-o", "BatchMode=yes"]
    result = subprocess.run(cmd, env=ssh_env(server), stdin=subprocess.DEVNULL)
    if result.returncode != 0:
        raise TunnelError(f"ssh to {server.user}@{server.host}:{server.port} failed")
    version = ollama_version()
    print(f"tunnel up: 127.0.0.1:{LOCAL_PORT} -> {server.host}:127.0.0.1:{REMOTE_PORT}")
    print(f"Ollama {version}" if version else "but Ollama does not answer on the server")


def down(server: Server) -> None:
    if not tunnel_up(server):
        print("tunnel is not up")
        return
    subprocess.run([*ssh_base(server), "-O", "exit"], env=ssh_env(server), capture_output=True)
    print("tunnel closed")


def status(server: Server) -> int:
    if tunnel_up(server):
        version = ollama_version()
        print(f"tunnel up: 127.0.0.1:{LOCAL_PORT} -> {server.host}")
        print(f"Ollama {version}" if version else "Ollama does not answer through the tunnel")
        return 0 if version else 1
    print("tunnel is not up (make llm-tunnel)")
    if port_in_use(LOCAL_PORT):
        print(f"something else (a local Ollama?) answers on 127.0.0.1:{LOCAL_PORT}")
    return 1


def check_message(server: Server | None, up_now: bool, local_answers: bool) -> str | None:
    """The warning `make dev` prints, or None when the server LLM is reachable."""
    if server is None or up_now:
        return None
    if local_answers:
        return (
            f"LLM tunnel is NOT up: 127.0.0.1:{LOCAL_PORT} is a local LLM on this machine, "
            "not the server. Summaries will run here. Run `make llm-tunnel` to use the server."
        )
    return (
        f"LLM tunnel is NOT up and nothing answers on 127.0.0.1:{LOCAL_PORT}: summaries will "
        "fail until you run `make llm-tunnel`."
    )


def main(argv: list[str]) -> int:
    command = argv[1] if len(argv) > 1 else "status"
    try:
        text = ENV_FILE.read_text(encoding="utf-8") if ENV_FILE.exists() else ""
        if command == "askpass":  # called by ssh itself; stdout goes to ssh, not a terminal
            sys.stdout.write(read_password(text))
            return 0
        if command == "check":
            try:
                server: Server | None = load_server(text)
            except TunnelError:
                server = None  # no server configured: a local LLM is the intended setup
            up_now = server is not None and tunnel_up(server)
            message = check_message(server, up_now, port_in_use(LOCAL_PORT))
            if message:
                bar = "!" * 78
                print(f"\n{bar}\n  WARNING: {message}\n{bar}\n", file=sys.stderr)
            return 0
        server = load_server(text)
        if command == "up":
            up(server)
            return 0
        if command == "down":
            down(server)
            return 0
        if command == "status":
            return status(server)
        raise TunnelError(f"unknown command {command!r} (up, down, status, check)")
    except TunnelError as exc:
        print(f"llm-tunnel: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
