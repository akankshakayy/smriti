import io
import sys
import threading
import time

import pytest

from devrun import Launcher, Spec, parse_spec

# Child that reports readiness, then waits; on SIGINT it cleans up and exits 0.
GRACEFUL = """
import signal, sys, time
def bye(*_):
    print("cleaned up", flush=True)
    sys.exit(0)
signal.signal(signal.SIGINT, bye)
print("ready", flush=True)
while True:
    time.sleep(0.05)
"""

# Child that ignores SIGINT: only a kill stops it.
STUBBORN = """
import signal, time
signal.signal(signal.SIGINT, signal.SIG_IGN)
print("ready", flush=True)
while True:
    time.sleep(0.05)
"""


def py(name: str, code: str) -> Spec:
    return Spec(name, [sys.executable, "-c", code])


def wait_for(out: io.StringIO, text: str, count: int = 1, timeout: float = 10) -> None:
    deadline = time.monotonic() + timeout
    while out.getvalue().count(text) < count:
        if time.monotonic() > deadline:
            raise AssertionError(f"timed out waiting for {text!r}; output:\n{out.getvalue()}")
        time.sleep(0.02)


def run_in_thread(launcher: Launcher) -> tuple[threading.Thread, list[int]]:
    result: list[int] = []
    thread = threading.Thread(target=lambda: result.append(launcher.wait()))
    thread.start()
    return thread, result


def test_parse_spec() -> None:
    assert parse_spec("web=uvicorn app:app --port 8000") == Spec(
        "web", ["uvicorn", "app:app", "--port", "8000"]
    )


@pytest.mark.parametrize("arg", ["", "no-equals", "=cmd", "name=", "name=   "])
def test_parse_spec_rejects_bad_input(arg: str) -> None:
    with pytest.raises(ValueError):
        parse_spec(arg)


def test_rejects_duplicate_names() -> None:
    with pytest.raises(ValueError):
        Launcher([py("a", "pass"), py("a", "pass")], io.StringIO())


def test_output_is_labelled_per_process() -> None:
    out = io.StringIO()
    launcher = Launcher([py("api", GRACEFUL), py("worker", GRACEFUL)], out)
    launcher.start()
    wait_for(out, "| ready\n", count=2)
    launcher.stop()
    launcher.wait()

    lines = out.getvalue().splitlines()
    assert "api    | ready" in lines
    assert "worker | ready" in lines


def test_stop_shuts_down_gracefully() -> None:
    out = io.StringIO()
    launcher = Launcher([py("api", GRACEFUL), py("worker", GRACEFUL)], out)
    launcher.start()
    wait_for(out, "| ready\n", count=2)
    thread, result = run_in_thread(launcher)

    launcher.stop()
    thread.join(timeout=10)

    assert result == [0]
    assert "api    | cleaned up" in out.getvalue()
    assert "worker | cleaned up" in out.getvalue()


def test_second_stop_kills() -> None:
    out = io.StringIO()
    launcher = Launcher([py("stubborn", STUBBORN)], out)
    launcher.start()
    wait_for(out, "| ready\n")
    thread, result = run_in_thread(launcher)

    launcher.stop()
    time.sleep(0.3)
    assert thread.is_alive()  # SIGINT ignored
    launcher.stop()
    thread.join(timeout=10)

    assert result == [0]
    assert "stubborn exited with code -9" in out.getvalue()


def test_crash_stops_the_others_and_fails() -> None:
    out = io.StringIO()
    launcher = Launcher([py("api", GRACEFUL), py("crasher", "raise SystemExit(3)")], out)
    launcher.start()

    code = launcher.wait()

    assert code == 1
    assert "crasher exited with code 3" in out.getvalue()
    assert "api exited with code" in out.getvalue()
