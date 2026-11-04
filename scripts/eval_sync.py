"""Sync the golden data (eval/golden/) with Eko's server (`make eval-sync`).

Golden samples hold meeting audio and transcripts, so they are never in git
(.gitignore); they are stored and backed up on the LLM server, in
~/conversational_intelligence/eval-data (private: mode 700), over the same SSH
login as `make llm-tunnel` (LLM_SERVER_* in .env).

    python scripts/eval_sync.py          # push, then pull (make eval-sync)
    python scripts/eval_sync.py push     # this machine -> server
    python scripts/eval_sync.py pull     # server -> this machine

Both directions copy only files that are newer on the sending side (rsync
--update) and never delete anything, so a hand correction made on either side
is not lost; if both sides changed the same file, the newer one wins. The
schema and README files stay in git and are not synced.
"""

import shlex
import subprocess
import sys

from llm_tunnel import ENV_FILE, ROOT, Server, TunnelError, load_server, ssh_env

LOCAL = ROOT / "eval" / "golden"
REMOTE = "conversational_intelligence/eval-data"
# In git: not synced (so the server copy never shadows the tracked one).
EXCLUDE = ["README.md", "*.schema.json"]


def _ssh(server: Server) -> list[str]:
    options = ["-p", str(server.port), "-o", "ConnectTimeout=15", "-o", "ServerAliveInterval=30"]
    if not server.has_password:
        options += ["-o", "BatchMode=yes"]
    return ["ssh", *options]


def _run(cmd: list[str], server: Server) -> None:
    result = subprocess.run(cmd, env=ssh_env(server), stdin=subprocess.DEVNULL)
    if result.returncode != 0:
        raise TunnelError(f"{cmd[0]} failed (exit {result.returncode})")


def rsync_command(server: Server, direction: str) -> list[str]:
    remote = f"{server.user}@{server.host}:{REMOTE}/"
    source, target = (f"{LOCAL}/", remote) if direction == "push" else (remote, f"{LOCAL}/")
    return [
        "rsync", "-a", "--update", "--itemize-changes", "--chmod=Du=rwx,Dgo=,Fu=rw,Fgo=",
        *[f"--exclude={pattern}" for pattern in EXCLUDE],
        "-e", shlex.join(_ssh(server)),
        source, target,
    ]  # fmt: skip


def sync(server: Server, directions: list[str]) -> None:
    LOCAL.mkdir(parents=True, exist_ok=True)
    # The folder holds meeting content: private on the server.
    _run(
        [*_ssh(server), f"{server.user}@{server.host}", f"mkdir -p {REMOTE} && chmod 700 {REMOTE}"],
        server,
    )
    for direction in directions:
        way = "this machine -> server" if direction == "push" else "server -> this machine"
        print(f"== {direction}: {way}", flush=True)
        _run(rsync_command(server, direction), server)


def main(argv: list[str]) -> int:
    which = argv[1] if len(argv) > 1 else "both"
    directions = {"both": ["push", "pull"], "push": ["push"], "pull": ["pull"]}.get(which)
    if directions is None:
        print("usage: eval_sync.py [push|pull]", file=sys.stderr)
        return 2
    try:
        server = load_server(ENV_FILE.read_text(encoding="utf-8") if ENV_FILE.exists() else "")
        sync(server, directions)
    except TunnelError as exc:
        print(f"eval-sync: {exc}", file=sys.stderr)
        return 1
    print(f"golden data in sync with {server.host}:~/{REMOTE}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
