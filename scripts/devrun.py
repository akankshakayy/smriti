"""Run several long-lived commands in one terminal with labelled output (used by `make dev`).

    python scripts/devrun.py "backend=uvicorn ..." "worker=python -m smriti_worker run"

Ctrl+C sends one SIGINT to each process and waits for them to shut down cleanly
(the worker finishes its current job). A second Ctrl+C kills them. If any process
exits on its own, the others are stopped too.
"""

import contextlib
import os
import shlex
import signal
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from types import FrameType
from typing import TextIO

COLORS = ["36", "33", "35", "32", "34", "31"]  # cyan, yellow, magenta, green, blue, red
LAUNCHER_NAME = "devrun"
POLL_SECONDS = 0.1


@dataclass(frozen=True)
class Spec:
    name: str
    argv: list[str]


def parse_spec(arg: str) -> Spec:
    """Parse "name=command args..." into a Spec."""
    name, sep, command = arg.partition("=")
    name = name.strip()
    argv = shlex.split(command)
    if not sep or not name or not argv:
        raise ValueError(f"expected NAME=COMMAND, got {arg!r}")
    return Spec(name, argv)


class Launcher:
    def __init__(self, specs: list[Spec], out: TextIO, *, color: bool = False) -> None:
        names = [spec.name for spec in specs]
        if len(set(names)) != len(names):
            raise ValueError(f"duplicate process names: {names}")
        self._specs = specs
        self._out = out
        self._lock = threading.Lock()
        self._procs: dict[str, subprocess.Popen[bytes]] = {}
        self._pumps: list[threading.Thread] = []
        self._stop_requests = 0
        width = max(len(n) for n in [*names, LAUNCHER_NAME])
        self._prefixes = {
            name: self._prefix(name, width, COLORS[i % len(COLORS)] if color else None)
            for i, name in enumerate([*names, LAUNCHER_NAME])
        }

    @staticmethod
    def _prefix(name: str, width: int, color: str | None) -> str:
        label = f"{name:<{width}} | "
        return f"\033[{color}m{label}\033[0m" if color else label

    def _emit(self, name: str, line: str) -> None:
        with self._lock:
            self._out.write(f"{self._prefixes[name]}{line}\n")
            self._out.flush()

    def log(self, message: str) -> None:
        self._emit(LAUNCHER_NAME, message)

    def _pump(self, name: str, proc: subprocess.Popen[bytes]) -> None:
        assert proc.stdout is not None
        for raw in proc.stdout:
            self._emit(name, raw.decode("utf-8", errors="replace").rstrip("\r\n"))

    def start(self) -> None:
        env = {**os.environ, "PYTHONUNBUFFERED": "1"}
        for spec in self._specs:
            # Own session: a terminal Ctrl+C reaches only this launcher, which then
            # sends exactly one signal per process (a second one means "force quit").
            proc = subprocess.Popen(
                spec.argv,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                env=env,
                start_new_session=True,
            )
            self._procs[spec.name] = proc
            self.log(f"started {spec.name} (pid {proc.pid}): {shlex.join(spec.argv)}")
            pump = threading.Thread(target=self._pump, args=(spec.name, proc), daemon=True)
            pump.start()
            self._pumps.append(pump)

    def stop(self) -> None:
        """First call: ask every process to shut down. Later calls: kill them."""
        self._stop_requests += 1
        running = {n: p for n, p in self._procs.items() if p.poll() is None}
        if self._stop_requests == 1:
            self.log("stopping (Ctrl+C again to force)...")
            for proc in running.values():
                proc.send_signal(signal.SIGINT)
        else:
            self.log(f"killing {', '.join(running) or 'nothing'}")
            for proc in running.values():
                with contextlib.suppress(ProcessLookupError):
                    os.killpg(proc.pid, signal.SIGKILL)

    def wait(self) -> int:
        """Block until every process has exited. Returns 0 only for a requested stop."""
        reported: set[str] = set()
        unexpected = False
        while len(reported) < len(self._procs):
            for name, proc in self._procs.items():
                code = proc.poll()
                if code is None or name in reported:
                    continue
                reported.add(name)
                self.log(f"{name} exited with code {code}")
                if not self._stop_requests:
                    unexpected = True
                    self.stop()
            time.sleep(POLL_SECONDS)
        for pump in self._pumps:
            pump.join()
        return 1 if unexpected else 0


def main(argv: list[str]) -> int:
    if not argv:
        print(__doc__, file=sys.stderr)
        return 2
    launcher = Launcher([parse_spec(arg) for arg in argv], sys.stdout, color=sys.stdout.isatty())

    def on_signal(_signum: int, _frame: FrameType | None) -> None:
        launcher.stop()

    for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        signal.signal(sig, on_signal)

    launcher.start()
    code = launcher.wait()
    launcher.log("all processes stopped")
    return code


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
