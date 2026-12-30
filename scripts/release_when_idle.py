"""Release Smriti once a meeting is finished and nobody is recording, waiting on the
server (12.11): the wait and the release go on when the laptop is closed.

    python scripts/release_when_idle.py start <conversation id>   # after `upload`
    python scripts/release_when_idle.py status
    python scripts/release_when_idle.py cancel

`start` runs every deploy gate here first (real recordings, page checks), then starts the
user service `smriti-release-when-idle` on the server, which runs this same file with
`wait`. It reads only the app's log (ids, stages and times) and releases when, together:

- the meeting's summary was written and then checked (`evaluate_summary` succeeded);
- no job is running and none ended in the last QUIET_JOBS;
- no recording traffic for QUIET_RECORDING, and no transcription held by a worker.

It releases once, only the commit it was started for, and gives up after MAX_WAIT.
Only the standard library: the server runs it with its own Python.
"""

import re
import subprocess
import sys
import time
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path

UNIT = "smriti-release-when-idle"
FOLDER = "conversational_intelligence/release-when-idle"
SLUG = "smriti"
QUIET_JOBS = timedelta(minutes=3)
# The recorder sends a piece every 10 s; a short network loss must not look like the end.
QUIET_RECORDING = timedelta(minutes=10)
MAX_WAIT = timedelta(hours=10)
POLL_SECONDS = 60

STAMP = re.compile(r"^(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)\S*\s")
JOB = re.compile(r"smriti_worker\.runner: job (\S+) stage=(\w+) attempt=\S+ (.*)")
RECORDING = re.compile(r'"(?:POST|PUT) \S*/(?:chunks|recording)[/ ]')
REMOTE = re.compile(r'"(?:GET|POST) \S*/worker/transcription/jobs/')


@dataclass
class Watch:
    """What the log has shown so far. Reading the same lines again changes nothing, so
    overlapping reads are safe (the log keeps only its last ~2,000 lines)."""

    meeting: str
    started: dict[str, datetime] = field(default_factory=dict)
    ended: dict[str, datetime] = field(default_factory=dict)
    summary_at: datetime | None = None
    checked: list[datetime] = field(default_factory=list)
    recording_at: datetime | None = None
    remote_at: datetime | None = None

    def read(self, log: str) -> None:
        for line in log.splitlines():
            stamp = STAMP.match(line)
            if stamp is None:
                continue
            at = datetime.fromisoformat(stamp[1]).replace(tzinfo=UTC)
            if job := JOB.search(line):
                job_id, stage, what = job.groups()
                where = self.started if what == "started" else self.ended
                where[job_id] = max(at, where.get(job_id, at))
                if stage == "evaluate_summary" and what == "succeeded" and at not in self.checked:
                    self.checked.append(at)
            elif f"summarizing {self.meeting} " in line:
                self.summary_at = max(at, self.summary_at or at)
            elif RECORDING.search(line):
                self.recording_at = max(at, self.recording_at or at)
            elif REMOTE.search(line):
                self.remote_at = max(at, self.remote_at or at)

    def waiting_for(self, now: datetime) -> str | None:
        """Why not to release now; None when everything is quiet and finished."""
        if self.summary_at is None:
            return "the meeting's summary has not been started"
        if not any(at >= self.summary_at for at in self.checked):
            return "the meeting's summary is not checked yet"
        running = [j for j, at in self.started.items() if at > self.ended.get(j, at - QUIET_JOBS)]
        if running:
            return f"{len(running)} job(s) running"
        if self.ended and now - max(self.ended.values()) < QUIET_JOBS:
            return "a job has just ended"
        if self.recording_at and now - self.recording_at < QUIET_RECORDING:
            return "somebody is or was just recording"
        if self.remote_at and now - self.remote_at < QUIET_JOBS:
            return "a meeting is being transcribed"
        return None


def wait(meeting: str, commit: str) -> int:
    """On the server."""
    watch, began, said = Watch(meeting), datetime.now(UTC), ""
    while datetime.now(UTC) - began < MAX_WAIT:
        log = subprocess.run(
            ["eko-deploy", "logs", "--tail", "2000", SLUG], capture_output=True, text=True
        )
        if log.returncode == 0:
            watch.read(log.stdout + "\n" + log.stderr)
            why = watch.waiting_for(datetime.now(UTC))
        else:
            why = "the app's log could not be read"
        if why is None:
            code = Path.home() / "conversational_intelligence" / SLUG
            uploaded = (code / "DEPLOYED_COMMIT").read_text().strip()
            if uploaded != commit:
                print(f"NOT RELEASED: {uploaded} was uploaded since, not {commit}", flush=True)
                return 1
            print(f"RELEASING {commit}", flush=True)
            done = subprocess.run(["eko-deploy", "deploy", "--no-prompt", SLUG], cwd=code)
            print("RELEASED" if done.returncode == 0 else "RELEASE FAILED", commit, flush=True)
            return done.returncode
        if why != said:
            print(f"waiting: {why}", flush=True)
            said = why
        time.sleep(POLL_SECONDS)
    print("NOT RELEASED: gave up waiting", flush=True)
    return 1


def start(meeting: str) -> int:
    from eko_deploy import git, page_checks_gate, release_check_gate, ssh

    meeting = str(uuid.UUID(meeting))
    for gate in (release_check_gate, page_checks_gate):
        ok, why = gate()
        print(f"deploy gate: {why}")
        if not ok:
            return 1
    commit = git("rev-parse", "--short", "HEAD")
    return ssh(
        f"set -e; if systemctl --user is-active -q {UNIT}; then "
        'echo "already waiting: cancel it first"; exit 1; fi; '
        f"mkdir -p ~/{FOLDER}; cat > ~/{FOLDER}/release_when_idle.py; "
        f"systemctl --user reset-failed {UNIT} 2>/dev/null || true; "
        f"systemd-run --user --unit {UNIT} -E PYTHONUNBUFFERED=1 "
        f"/usr/bin/python3 $HOME/{FOLDER}/release_when_idle.py wait {meeting} {commit}",
        stdin=Path(__file__).read_bytes(),
    ).returncode


def status() -> int:
    from eko_deploy import ssh

    return ssh(
        f"systemctl --user is-active {UNIT}; journalctl --user -u {UNIT} --no-pager -n 25"
    ).returncode


def cancel() -> int:
    from eko_deploy import ssh

    return ssh(f"systemctl --user stop {UNIT}").returncode


def main(argv: list[str]) -> int:
    match argv:
        case ["start", meeting]:
            return start(meeting)
        case ["wait", meeting, commit]:
            return wait(meeting, commit)
        case ["status"]:
            return status()
        case ["cancel"]:
            return cancel()
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
