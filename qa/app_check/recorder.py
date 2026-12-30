"""The recorder when a device sleeps (12.10), in a real browser with a made-up microphone:
`python qa/app_check/run.py --recorder`.

A sleep is made by stopping every process of the browser for some seconds, as a sleeping
device does. Chromium runs once as an Android phone and once as Edge on Windows (the same
engine; it is not those devices, so real phones are still tried by hand).
"""

import argparse
import json
import os
import re
import signal
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

from playwright.sync_api import Page, expect, sync_playwright

sys.path.insert(0, str(Path(__file__).parent))
from crawl import sign_in  # noqa: E402

SLEEP_S = 25
CHROME = os.path.expanduser("~/.cache/ms-playwright/chromium-1248/chrome-linux64/chrome")
PROFILES = {
    "android-chrome": {
        "user_agent": "Mozilla/5.0 (Linux; Android 10; K) AppleWebKit/537.36 (KHTML, like "
        "Gecko) Chrome/143.0.0.0 Mobile Safari/537.36",
        "viewport": {"width": 390, "height": 844}, "is_mobile": True, "has_touch": True,
    },
    "windows-edge": {
        "user_agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, "
        "like Gecko) Chrome/143.0.0.0 Safari/537.36 Edg/143.0.0.0",
        "viewport": {"width": 1280, "height": 800},
    },
}  # fmt: skip
KEEP_TRACK = """
const real = navigator.mediaDevices.getUserMedia.bind(navigator.mediaDevices);
// `__silence` makes the next microphone a connected but silent one (12.11): `__volume`.
navigator.mediaDevices.getUserMedia = async (c) => {
  const mic = await real(c);
  if (!window.__silence) return (window.__mic = mic);
  const context = new AudioContext();
  const out = context.createMediaStreamDestination();
  window.__volume = context.createGain();
  window.__volume.gain.value = 0;
  context.createMediaStreamSource(mic).connect(window.__volume).connect(out);
  return (window.__mic = out.stream);
};
const ask = navigator.wakeLock.request.bind(navigator.wakeLock);
window.__awake = [];
navigator.wakeLock.request = async (t) => {
  const lock = await ask(t);
  window.__awake.push(lock);
  return lock;
};
"""


def call(base: str, path: str, body: dict | None = None, token: str = "") -> dict:
    request = urllib.request.Request(  # noqa: S310
        f"{base}/api{path}",
        data=None if body is None else json.dumps(body).encode(),
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {token}"},
    )
    with urllib.request.urlopen(request, timeout=20) as r:  # noqa: S310
        return json.load(r)


def descendants(pid: int) -> list[int]:
    out = subprocess.run(["ps", "-eo", "pid=,ppid="], capture_output=True, text=True).stdout
    pairs = [tuple(map(int, line.split())) for line in out.splitlines()]
    found = [pid]
    for p in found:
        found += [c for c, parent in pairs if parent == p]
    return found


def browser_pids() -> list[int]:
    """The browser this script started, and no other: below this process, named chrome."""
    out = []
    for p in descendants(os.getpid()):
        try:
            name = Path(f"/proc/{p}/comm").read_text()
        except OSError:
            continue
        if "chrome" in name or "headless" in name:
            out.append(p)
    return out


def device_sleeps(seconds: float) -> None:
    pids = browser_pids()
    assert pids, "no browser found"
    for p in pids:
        os.kill(p, signal.SIGSTOP)
    time.sleep(seconds)
    for p in reversed(pids):
        os.kill(p, signal.SIGCONT)


def check(page: Page, base: str, seed: dict, phone: bool, shots: Path, name: str) -> list[str]:
    done = []
    token = call(base, "/auth/login", {"username": "qa-member", "password": seed["password"]})[
        "access_token"
    ]
    meeting = call(base, "/conversations", {"title": f"Recorder check {name}",
                   "meeting_type": "in_room"}, token)["id"]  # fmt: skip
    page.add_init_script(KEEP_TRACK)
    sign_in(page, base, "qa-member", seed["password"], seed["member_id"])
    page.goto(f"{base}/conversations")
    page.locator(f"a[href$='/conversations/{meeting}']").first.click()  # inside the app
    note = page.get_by_role("note").filter(has_text="while recording")
    expect(note).to_contain_text("locking the phone" if phone else "closing the lid")
    page.get_by_role("button", name="Record meeting").click()
    dialog = page.get_by_role("dialog")
    if phone:
        expect(dialog).to_contain_text("switching apps, locking the screen")
    page.screenshot(path=shots / f"{name}-1-before.png")
    done.append("warned before recording")
    page.get_by_label(re.compile("told everyone in the room")).check()
    page.get_by_role("button", name="Start recording").click()
    expect(page.get_by_text("screen stays on")).to_be_visible(timeout=15_000)
    assert page.evaluate("window.__awake.length === 1 && !window.__awake[0].released")
    done.append("screen kept on")
    expect(page.get_by_text("microphone works")).to_be_visible(timeout=15_000)
    here = page.url
    page.evaluate("document.querySelector('a[href]:not([href^=\"#\"])').click()")
    page.wait_for_timeout(500)
    assert page.url == here, "a link left the page while recording"
    page.evaluate("history.back()")
    page.wait_for_timeout(1000)
    assert page.url == here, "back left the page while recording"
    expect(page.get_by_text("Recording ·")).to_be_visible()
    done.append("a link and the back button do not end the recording")
    page.wait_for_timeout(12_000)
    expect(page.get_by_role("alert")).to_have_count(0)
    done.append("no false warning in 12 s")

    device_sleeps(SLEEP_S)
    warning = page.get_by_role("alert").filter(has_text="Not recorded")
    expect(warning).to_be_visible(timeout=10_000)
    said = int(re.search(r"about (\d+) second", warning.inner_text())[1])  # type: ignore[index]
    assert abs(said - SLEEP_S) <= 4, f"{said} s said for {SLEEP_S} s"
    page.screenshot(path=shots / f"{name}-2-after-sleep.png")
    done.append(f"slept {SLEEP_S} s, page said {said} s")
    warning.get_by_role("button", name="Continue recording").click()
    expect(warning).to_have_count(0)

    page.wait_for_timeout(3000)
    page.evaluate("window.__mic.getTracks().forEach((t) => t.stop())")
    stopped = page.get_by_role("alert").filter(has_text="Recording stopped since")
    expect(stopped).to_be_visible(timeout=10_000)
    page.wait_for_timeout(6000)
    page.screenshot(path=shots / f"{name}-3-stopped.png")
    assert "NOT RECORDING" in page.title()
    page.evaluate("window.__silence = true")
    stopped.get_by_role("button", name="Continue recording").click()
    silent = page.get_by_role("alert").filter(has_text="The microphone is silent")
    expect(silent).to_be_visible(timeout=12_000)
    page.screenshot(path=shots / f"{name}-3b-silent.png")
    page.evaluate("window.__volume.gain.value = 1")
    expect(silent).to_have_count(0, timeout=5_000)
    assert "NOT RECORDING" not in page.title()
    done.append("continued with a silent microphone: warned; the warning left with the sound")
    expect(page.get_by_text("screen stays on")).to_be_visible(timeout=20_000)
    page.wait_for_timeout(4000)
    page.get_by_role("button", name="Stop and save").click()
    page_note = page.get_by_role("status").filter(has_text="Not recorded: about")
    expect(page_note).to_be_visible(timeout=30_000)
    page.screenshot(path=shots / f"{name}-4-meeting-page.png")
    state = call(base, f"/conversations/{meeting}", token=token)
    assert state["recording_completed_at"], "not finished"
    reasons = [g["reason"] for g in state["recording_gaps"]]
    assert reasons == ["slept", "stopped"] and all(g["ended_at"] for g in state["recording_gaps"])
    done.append("microphone lost, continued as part 2, both gaps on the meeting page")
    width = page.evaluate("document.documentElement.scrollWidth - innerWidth")
    assert width <= 0, "sideways scroll"
    return done


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--base-url", required=True)
    parser.add_argument("--seed", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--profile", choices=PROFILES)
    args = parser.parse_args()
    if not args.profile:  # side by side, each in its own process with its own browser
        runs = [
            subprocess.Popen([sys.executable, "-I", __file__, *sys.argv[1:], "--profile", name])
            for name in PROFILES
        ]
        return max([run.wait() for run in runs])
    seed = json.loads(args.seed.read_text())
    shots = args.out / "recorder"
    shots.mkdir(parents=True, exist_ok=True)
    failed = 0
    with sync_playwright() as p:
        for name, profile in [(args.profile, PROFILES[args.profile])]:
            fake = ["--use-fake-device-for-media-stream", "--use-fake-ui-for-media-stream"]
            browser = p.chromium.launch(
                args=fake, executable_path=CHROME if os.path.exists(CHROME) else None
            )
            page = browser.new_context(
                **profile, permissions=["microphone", "screen-wake-lock"]
            ).new_page()
            try:
                for line in check(page, args.base_url, seed, "android" in name, shots, name):
                    print(f"{name}: OK {line}")
            except Exception as exc:  # noqa: BLE001
                failed += 1
                page.screenshot(path=shots / f"{name}-failed.png")
                print(f"{name}: FAILED {type(exc).__name__} {str(exc)[:600]}")
            browser.close()
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
