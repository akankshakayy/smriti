"""The deploy gate (14.21): page checks must pass on exactly the uploaded, committed code
before eko-deploy is asked to deploy; any failure stops the deploy."""

import json
import subprocess
from pathlib import Path

import pytest

import eko_deploy

HEAD = "0123456789abcdef0123456789abcdef01234567"


class Fake:
    def __init__(self, tmp_path: Path, *, dirty: str = "", uploaded: str = HEAD[:7]) -> None:
        self.dirty = dirty
        self.uploaded = uploaded
        self.ssh_calls: list[str] = []
        self.checks_run = 0
        self.checks_exit = 0
        self.passed = tmp_path / "passed.json"
        self.real = (True, "passed on real recordings")

    def git(self, *argv: str) -> str:
        if argv[0] == "status":
            return self.dirty
        assert argv == ("rev-parse", "HEAD")
        return HEAD

    def ssh(self, command: str, **_: object) -> subprocess.CompletedProcess[bytes]:
        self.ssh_calls.append(command)
        if command.startswith("cat "):
            return subprocess.CompletedProcess(command, 0, (self.uploaded + "\n").encode(), b"")
        return subprocess.CompletedProcess(command, 0, b"", b"")

    def run_page_checks(self) -> int:
        self.checks_run += 1
        return self.checks_exit

    def deployed(self) -> bool:
        return any("eko-deploy deploy" in c for c in self.ssh_calls)


@pytest.fixture
def fake(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Fake:
    f = Fake(tmp_path)
    monkeypatch.setattr(eko_deploy, "git", f.git)
    monkeypatch.setattr(eko_deploy, "ssh", f.ssh)
    monkeypatch.setattr(eko_deploy, "run_page_checks", f.run_page_checks)
    monkeypatch.setattr(eko_deploy, "PASSED", f.passed)
    monkeypatch.setattr(eko_deploy, "release_check_gate", lambda: f.real)
    return f


def test_runs_the_page_checks_then_deploys(fake: Fake) -> None:
    assert eko_deploy.main(["deploy"]) == 0
    assert fake.checks_run == 1
    assert fake.deployed()


def test_failing_page_checks_stop_the_deploy(
    fake: Fake, capsys: pytest.CaptureFixture[str]
) -> None:
    fake.checks_exit = 1

    assert eko_deploy.main(["deploy"]) == 1
    assert not fake.deployed()
    assert "page checks failed" in capsys.readouterr().out


def test_uncommitted_changes_stop_the_deploy(fake: Fake) -> None:
    fake.dirty = " M web/src/App.tsx"

    assert eko_deploy.main(["deploy"]) == 1
    assert fake.checks_run == 0
    assert not fake.deployed()


@pytest.mark.parametrize("uploaded", ["fedcba9", ""])
def test_code_not_uploaded_stops_the_deploy(
    fake: Fake, uploaded: str, capsys: pytest.CaptureFixture[str]
) -> None:
    fake.uploaded = uploaded

    assert eko_deploy.main(["deploy"]) == 1
    assert not fake.deployed()
    assert "upload` first" in capsys.readouterr().out


def test_a_pass_for_the_same_commit_is_reused(fake: Fake) -> None:
    fake.passed.write_text(json.dumps({"commit": HEAD, "at": 0}))

    assert eko_deploy.main(["deploy"]) == 0
    assert fake.checks_run == 0
    assert fake.deployed()


def test_a_pass_for_another_commit_is_not_reused(fake: Fake) -> None:
    fake.passed.write_text(json.dumps({"commit": "f" * 40, "at": 0}))
    fake.checks_exit = 1

    assert eko_deploy.main(["deploy"]) == 1
    assert fake.checks_run == 1
    assert not fake.deployed()


def test_nothing_goes_live_before_the_real_recordings_passed(fake: Fake) -> None:
    """10.79: page checks are not even started."""
    fake.real = (False, "not run on real recordings")

    assert eko_deploy.main(["deploy"]) == 1
    assert fake.checks_run == 0
    assert not fake.deployed()
