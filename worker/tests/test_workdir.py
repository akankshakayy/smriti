"""10.80: a meeting's audio never stays behind when a worker dies."""

import os
import subprocess
import sys
import time
from pathlib import Path

from smriti_worker import workdir


def test_folders_of_dead_workers_go_and_others_stay(tmp_path: Path) -> None:
    child = subprocess.Popen([sys.executable, "-c", ""])
    child.wait()
    names = {
        "dead": f"smriti-indic-{child.pid}-abcd1234",
        "mine": f"smriti-indic-{os.getpid()}-abcd1234",
        "old": "smriti-indic-abcd_234",
        "recent": "smriti-separation-abcd1234",
        "other": "smriti-something-else",
    }
    for name in names.values():
        (tmp_path / name).mkdir()
        (tmp_path / name / "x.audio").write_bytes(b"x")
    long_ago = time.time() - 2 * 24 * 3600
    os.utime(tmp_path / names["old"], (long_ago, long_ago))
    os.utime(tmp_path / names["other"], (long_ago, long_ago))

    assert workdir.sweep(tmp_path) == 2
    assert {p.name for p in tmp_path.iterdir()} == {names["mine"], names["recent"], names["other"]}


def test_a_new_folder_names_its_process() -> None:
    folder = workdir.make("indic")
    try:
        assert workdir.NAME.match(folder.name)[1] == str(os.getpid())  # type: ignore[index]
    finally:
        folder.rmdir()
