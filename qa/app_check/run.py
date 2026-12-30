"""The app check (14.18 / 14.21): the real API and the built web app on made-up data,
crawled in a real browser. `make qa-app-check`.

1. Recreates the scratch database `smriti_qa_scratch` as the scratch role (it cannot
   even connect to the development database; `make db-scratch-setup` once) and migrates
   it. Storage goes to a temporary folder.
2. Seeds made-up people and meetings (`seed.py`).
3. Serves the API under /api and `web/dist` at / (`smriti_backend.serve`) on a free
   local port, as the deployment does.
4. Runs `crawl.py` (Playwright): every route as member and admin, every link found,
   console errors, failed API calls, tab titles, buttons with no action, sideways
   scrolling, screenshots at 360/390/768/1024/1440 px in light and dark.

Exit code 0 only when the crawl found nothing wrong. Report: `qa/out/app/report.json`
and `report.md`, screenshots in `qa/out/app/shots/`.
"""

import argparse
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
NAME = "smriti_qa_scratch"


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def git(*argv: str) -> str:
    done = subprocess.run(["git", *argv], cwd=ROOT, capture_output=True, text=True)
    return done.stdout.strip() if done.returncode == 0 else ""


def record_pass(out: Path, code: int, screenshots: bool) -> None:
    """`passed.json` names the commit that passed (14.21), so a deploy of that same commit
    need not run the checks twice. Written only for a clean checkout: with uncommitted
    changes the checked code is not what `upload` sends."""
    marker = out / "passed.json"
    marker.unlink(missing_ok=True)
    clean = git("status", "--porcelain") == ""
    if code == 0 and clean and screenshots:
        marker.write_text(json.dumps({"commit": git("rev-parse", "HEAD"), "at": time.time()}))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", type=Path, default=ROOT / "qa" / "out" / "app")
    parser.add_argument("--no-shots", action="store_true", help="crawl only, no screenshots")
    parser.add_argument("--keep", action="store_true", help="leave the server running")
    parser.add_argument(
        "--recorder", action="store_true", help="only the recorder when a device sleeps (12.10)"
    )
    args = parser.parse_args()

    from smriti_backend.ops.db_guard import check_scratch, recreate_database
    from smriti_backend.ops.scratch_db import TEMPLATE, scratch_admin_url
    from smriti_backend.settings import Settings

    base = Settings()  # type: ignore[call-arg]
    name = check_scratch(NAME)
    if not base.scratch_postgres_password:
        print("run `make db-scratch-setup` once first", file=sys.stderr)
        return 2
    # A scratch target: no dev-database dump needed (the scratch role cannot reach it).
    recreate_database(scratch_admin_url(base), name, template=TEMPLATE, backup=False)
    storage = Path(tempfile.mkdtemp(prefix="smriti-qa-"))
    env = {
        **os.environ,  # copied for the children only; this process's env is unchanged
        "POSTGRES_DB": name,
        "POSTGRES_USER": base.scratch_postgres_user,
        "POSTGRES_PASSWORD": base.scratch_postgres_password.get_secret_value(),
        "STORAGE_DIR": str(storage),
        "WEB_DIST_DIR": str(ROOT / "web" / "dist"),
        "ENVIRONMENT": "development",
        "LLM_PROVIDER": "ollama",
        "EMBEDDING_PROVIDER": "none",
        "PASSWORD_LOGIN_ENABLED": "true",
        "GOOGLE_CLIENT_ID": "",
        "GOOGLE_CLIENT_SECRET": "",
        "SECURITY_HSTS_SECONDS": "0",
        "LIVE_TRANSCRIPTION": "false",
        # On-prem only, so no "cloud – dev only" badges in the screenshots.
        "ASR_PROVIDER": "faster_whisper",
        "ASR_PROVIDERS": "faster_whisper",
        "ASR_EXTRA_PROVIDERS": "",
        "CLOUD_ALLOWED_RECORDINGS": "",
        "SUPPORT_EMAIL": "help@example.com",
    }
    py = sys.executable

    def step(argv: list[str]) -> str:
        done = subprocess.run(argv, env=env, cwd=ROOT, capture_output=True, text=True)
        if done.returncode:
            sys.stderr.write(done.stdout[-3000:] + done.stderr[-6000:])
            raise SystemExit(f"app check: {argv[1:3]} failed")
        return done.stdout

    step([py, "-m", "alembic", "-c", str(ROOT / "backend" / "alembic.ini"), "upgrade", "head"])
    seeded = step([py, str(ROOT / "qa" / "app_check" / "seed.py")])
    data = json.loads(seeded.strip().splitlines()[-1])
    port = free_port()
    server = subprocess.Popen(
        [py, "-m", "uvicorn", "smriti_backend.serve:app", "--host", "127.0.0.1",
         "--port", str(port), "--log-level", "warning"],
        env=env, cwd=ROOT,
    )  # fmt: skip
    url = f"http://127.0.0.1:{port}"
    try:
        for _ in range(60):
            try:
                with urllib.request.urlopen(f"{url}/api/health", timeout=2):  # noqa: S310
                    break
            except OSError:
                time.sleep(1)
        args.out.mkdir(parents=True, exist_ok=True)
        (args.out / "seed.json").write_text(json.dumps(data))
        crawl = [
            "uv", "run", "--no-project", "--with", "playwright", "python", "-I",
            str(ROOT / "qa" / "app_check" / "crawl.py"), "--base-url", url,
            "--seed", str(args.out / "seed.json"), "--out", str(args.out),
        ]  # fmt: skip
        if args.recorder:
            crawl[crawl.index(str(ROOT / "qa" / "app_check" / "crawl.py"))] = str(
                ROOT / "qa" / "app_check" / "recorder.py"
            )
            return subprocess.run(crawl, cwd=ROOT, check=False).returncode
        if args.no_shots:
            crawl.append("--no-shots")
        code = subprocess.run(crawl, cwd=ROOT, check=False).returncode
        record_pass(args.out, code, screenshots=not args.no_shots)
        if args.keep:
            print(f"server still running at {url} (Ctrl-C to stop)")
            server.wait()
        return code
    finally:
        server.terminate()
        server.wait(timeout=20)


if __name__ == "__main__":
    sys.exit(main())
