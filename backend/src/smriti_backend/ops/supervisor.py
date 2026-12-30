"""The deployment's one process tree (eko-deploy runs one container for the app).

    python -m smriti_backend.ops.supervisor

1. waits for Postgres, applies migrations (`alembic upgrade head`), creates the
   first admin from ADMIN_BOOTSTRAP_* if it does not exist yet, and fills missing
   transcription numbers (plan 16.7, `metrics.collect.backfill_runs`, in the
   background; versions already filled are skipped);
2. starts the API + web app (uvicorn `smriti_backend.serve:app` on $PORT) and the
   worker (`python -m smriti_worker run`);
3. checks /api/health every HEALTH_CHECK_INTERVAL_SECONDS and logs failures
   clearly ("HEALTH FAILED ...", "HEALTH RECOVERED");
4. runs the nightly backup at BACKUP_HOUR (LOCAL_TIMEZONE) when BACKUP_DIR is set,
   once per day even when two releases overlap (a Postgres advisory lock).

If the API or the worker exits, the supervisor stops the other and exits non-zero,
so Docker's restart policy (unless-stopped) starts the container again.
Everything logs to stdout (eko-deploy keeps and rotates the container log).
"""

import contextlib
import json
import logging
import os
import signal
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from sqlalchemy import create_engine, text

from smriti_backend.settings import Settings, get_settings

logger = logging.getLogger("smriti.supervisor")

ROOT = Path(os.environ.get("SMRITI_ROOT", Path(__file__).resolve().parents[4]))
BACKUP_LOCK = 4_170_217  # pg_advisory_lock key: one backup at a time across containers


def wait_for_database(settings: Settings, timeout: float = 180) -> None:
    engine = create_engine(settings.database_url, pool_pre_ping=True)
    deadline = time.monotonic() + timeout
    while True:
        try:
            with engine.connect() as conn:
                conn.execute(text("SELECT 1"))
            engine.dispose()
            return
        except Exception as exc:
            if time.monotonic() > deadline:
                raise SystemExit(f"database not reachable after {timeout:.0f} s: {exc}") from exc
            logger.info("waiting for the database (%s)", type(exc).__name__)
            time.sleep(3)


def migrate() -> None:
    subprocess.run(
        [sys.executable, "-m", "alembic", "-c", str(ROOT / "backend" / "alembic.ini"),
         "upgrade", "head"],
        check=True,
    )  # fmt: skip


def bootstrap_admin() -> None:
    from smriti_backend.cli import bootstrap_admin as create
    from smriti_backend.cli import bootstrap_admin_email

    create()
    bootstrap_admin_email()


def bootstrap_service_token() -> None:
    """INDIC_WORKER_TOKEN becomes the operator organization's service token (once)."""
    try:
        from smriti_backend.db import get_sessionmaker
        from smriti_backend.remote_asr.service import bootstrap_token

        settings = get_settings()
        token = (
            settings.indic_worker_token.get_secret_value() if settings.indic_worker_token else None
        )
        with get_sessionmaker().begin() as db:
            logger.info("indic worker token: %s", bootstrap_token(db, token))
    except Exception:
        logger.exception("indic worker token: bootstrap failed")
    try:
        from smriti_backend.db import get_sessionmaker
        from smriti_backend.remote_asr.models import SCOPE_LLM
        from smriti_backend.remote_asr.service import bootstrap_token

        relay = get_settings().llm_relay_token
        with get_sessionmaker().begin() as db:
            outcome = bootstrap_token(
                db, relay.get_secret_value() if relay else None, "llm-relay", SCOPE_LLM
            )
            logger.info("llm relay token: %s", outcome)
    except Exception:
        logger.exception("llm relay token: bootstrap failed")
    try:
        from smriti_backend.db import get_sessionmaker
        from smriti_backend.remote_asr.models import SCOPE_VOICE
        from smriti_backend.remote_asr.service import bootstrap_token

        voice = get_settings().voice_host_token
        with get_sessionmaker().begin() as db:
            outcome = bootstrap_token(
                db, voice.get_secret_value() if voice else None, "voice-host", SCOPE_VOICE
            )
            logger.info("voice host token: %s", outcome)
    except Exception:
        logger.exception("voice host token: bootstrap failed")
    try:
        from smriti_backend.db import get_sessionmaker
        from smriti_backend.remote_asr.models import SCOPE_RELEASE_CHECK
        from smriti_backend.remote_asr.service import bootstrap_token

        check = get_settings().release_check_token
        with get_sessionmaker().begin() as db:
            outcome = bootstrap_token(
                db,
                check.get_secret_value() if check else None,
                "release-check",
                SCOPE_RELEASE_CHECK,
            )
            logger.info("release check token: %s", outcome)
    except Exception:
        logger.exception("release check token: bootstrap failed")


def run_one_shot(delay: float) -> None:
    """OPS_RETRANSCRIBE, after `delay` seconds: by then the previous release (whose
    worker does not know the new stages) has been switched off."""
    time.sleep(delay)
    try:
        from smriti_backend.db import get_sessionmaker
        from smriti_backend.jobs import get_job_queue
        from smriti_backend.ops.one_shot import ops_retranscribe, ops_run_stages

        if get_settings().ops_retranscribe:
            outcome = ops_retranscribe(get_sessionmaker(), get_job_queue(), get_settings())
            logger.info("ops retranscribe: %s", outcome)
        if get_settings().ops_run_stages:
            outcome = ops_run_stages(get_sessionmaker(), get_job_queue(), get_settings())
            logger.info("ops run stages: %s", outcome)
    except Exception:
        logger.exception("ops retranscribe failed")
    try:  # 10.80: the excerpts the release check needs
        from smriti_backend.db import get_sessionmaker
        from smriti_backend.jobs import get_job_queue
        from smriti_backend.test_excerpts.service import ensure

        with get_sessionmaker().begin() as db:
            queued = ensure(db, get_job_queue(), get_settings())
        logger.info("TEST EXCERPTS: queued %d", queued)
    except Exception:
        logger.exception("test excerpts failed")
    try:
        from smriti_backend.db import get_sessionmaker
        from smriti_backend.ops import recordings_check
        from smriti_backend.storage import get_storage

        if spec := get_settings().ops_verify_recordings:
            with get_sessionmaker()() as db:
                recordings_check.run(db, get_storage(), spec)
    except Exception:
        logger.exception("the recordings check failed")
    try:  # after the delay too: the previous release's worker has no romanize stage
        from smriti_backend.db import get_sessionmaker
        from smriti_backend.jobs import get_job_queue
        from smriti_backend.scripts_view.queue import backfill_romanize

        with get_sessionmaker().begin() as db:
            queued = backfill_romanize(db, get_job_queue())
        logger.info("ROMAN VIEW backfill: queued for %d meeting(s)", queued)
    except Exception:
        logger.exception("roman view backfill failed")


def run_test_email() -> None:
    """OPS_TEST_EMAIL: one test e-mail to one address, once (ops/mail_test.py);
    OPS_SEND_MEETING_EMAIL: one approved meeting now (ops/one_meeting.py)."""
    if not (get_settings().ops_test_email or get_settings().ops_send_meeting_email):
        return
    try:
        from smriti_backend.db import get_sessionmaker
        from smriti_backend.meeting_email.mailer import get_mailer
        from smriti_backend.ops import one_meeting
        from smriti_backend.ops.mail_test import send_test_email

        settings = get_settings()
        if settings.ops_test_email:
            outcome = send_test_email(get_sessionmaker(), get_mailer(settings), settings)
            logger.info("TEST EMAIL %s", outcome)
        one_meeting.run_send(get_sessionmaker(), get_mailer(settings), settings)
    except Exception:
        logger.exception("test e-mail failed")


def run_voice_check(delay: float) -> None:
    """Voice enrollment and matching checks (10.40-10.42), after `delay` seconds (the
    previous release's worker is gone by then). Numbers only in the log; may wait
    hours for the re-run to finish, so it has its own thread."""
    time.sleep(delay)
    try:
        from smriti_backend.db import get_sessionmaker
        from smriti_backend.jobs import get_job_queue
        from smriti_backend.ops.voice_check import run_voice_check as check

        check(get_sessionmaker(), get_job_queue(), get_settings())
    except Exception:
        logger.exception("voice check failed")


def backfill_metrics() -> None:
    """Transcription numbers for raw versions made before they were collected (the
    deployment has no shell to run `smriti_worker backfill-metrics`). Never stops
    the app: failures are logged."""
    try:
        from smriti_backend.db import get_sessionmaker
        from smriti_backend.metrics.collect import backfill_runs
        from smriti_backend.storage import get_storage

        filled = backfill_runs(get_sessionmaker(), get_storage())
        logger.info("backfill-metrics: transcription numbers stored for %d version(s)", filled)
    except Exception:
        logger.exception("backfill-metrics failed; the dashboard lacks older numbers")
    log_summary_times()


def log_summary_times() -> None:
    """Where summary time goes for the newest meetings (10.25), numbers only and no
    meeting ids, so it can be read with `eko_deploy.py logs`. Never stops the app."""
    try:
        import json

        from smriti_backend.db import get_sessionmaker
        from smriti_backend.metrics.meeting import Rates
        from smriti_backend.metrics.summary_times import log_line, summary_times
        from smriti_backend.settings import get_settings

        with get_sessionmaker()() as db:
            report = summary_times(db, Rates.of(get_settings()))
        logger.info("SUMMARY TIMES %s", json.dumps(log_line(report), separators=(",", ":")))
    except Exception:
        logger.exception("summary times failed")


def log_asr_mix() -> None:
    """Which recognizer transcribed the last 14 days' meetings (10.28), numbers only."""
    try:
        import json

        from smriti_backend.db import get_sessionmaker
        from smriti_backend.ops.asr_mix import asr_mix

        with get_sessionmaker()() as db:
            logger.info("ASR MIX %s", json.dumps(asr_mix(db), sort_keys=True))
    except Exception:
        logger.exception("asr mix failed")


def log_asr_fallbacks() -> None:
    """Meetings of the last 14 days transcribed by another model because the Indic
    worker could not take them (10.61): ids, times, model, reason, edit counts."""
    try:
        import json

        from smriti_backend.db import get_sessionmaker
        from smriti_backend.ops.asr_fallbacks import fallback_meetings

        with get_sessionmaker()() as db:
            rows = fallback_meetings(db)
        logger.info("ASR FALLBACKS %s", json.dumps({"meetings": len(rows), "rows": rows}))
    except Exception:
        logger.exception("asr fallbacks failed")


def record_cloud_llm_default() -> None:
    """10.35: audit the install's CLOUD_LLM_ALL_MEETINGS for the operator when it changes,
    and say in the log whether Claude may run every meeting's LLM steps."""
    try:
        from smriti_backend.db import get_sessionmaker
        from smriti_backend.orgs.config import audit_install_default, llm_all_meetings_orgs
        from smriti_backend.settings import get_settings

        settings = get_settings()
        with get_sessionmaker()() as db:
            changed = audit_install_default(db, settings)
            db.commit()
            dev = settings.environment == "development"
            on = len(llm_all_meetings_orgs(db, settings)) if dev else 0
        note = " (audited)" if changed else ""
        logger.info("CLOUD LLM ALL MEETINGS on for %d organization(s)%s", on, note)
    except Exception:
        logger.exception("cloud LLM default audit failed")


def log_voice_profiles() -> None:
    """How many people are enrolled (10.30): one number per organization, no ids."""
    try:
        from sqlalchemy import func, select

        from smriti_backend.auth.models import User
        from smriti_backend.db import get_sessionmaker
        from smriti_backend.speaker_id.models import VoiceProfile

        with get_sessionmaker()() as db:
            counts = (
                db.execute(
                    select(func.count(VoiceProfile.user_id))
                    .join(User, User.id == VoiceProfile.user_id)
                    .where(User.is_active.is_(True))
                    .group_by(User.organization_id)
                )
                .scalars()
                .all()
            )
        logger.info("VOICE PROFILES enrolled per organization: %s", sorted(counts, reverse=True))
    except Exception:
        logger.exception("voice profile count failed")


class HealthMonitor(threading.Thread):
    """Calls /api/health on the running API and logs failures and recoveries."""

    def __init__(self, url: str, interval: float) -> None:
        super().__init__(daemon=True, name="health-monitor")
        self.url, self.interval = url, interval
        self.healthy: bool | None = None
        self.last: dict[str, object] = {}

    def check(self) -> None:
        started = time.monotonic()
        try:
            with urllib.request.urlopen(self.url, timeout=20) as response:  # noqa: S310 (local)
                body = json.loads(response.read() or b"{}")
                ok = response.status == 200 and body.get("status") == "ok"
        except urllib.error.HTTPError as exc:
            body, ok = {"http_status": exc.code}, False
            with contextlib.suppress(ValueError):
                body.update(json.loads(exc.read() or b"{}"))
        except Exception as exc:
            body, ok = {"error": type(exc).__name__}, False
        self.last = {
            "ok": ok,
            "at": time.time(),
            "ms": round((time.monotonic() - started) * 1000),
            "body": body,
        }
        if not ok:
            logger.error("HEALTH FAILED %s: %s", self.url, json.dumps(body)[:500])
        elif self.healthy is False:
            logger.warning("HEALTH RECOVERED %s", self.url)
        elif self.healthy is None:
            logger.info("health ok %s", self.url)
        self.healthy = ok

    def run(self) -> None:
        time.sleep(30)  # let the API start
        while True:
            self.check()
            time.sleep(self.interval)


class BackupScheduler(threading.Thread):
    """Runs the backup once a day at BACKUP_HOUR, local time."""

    def __init__(self, settings: Settings) -> None:
        super().__init__(daemon=True, name="backup-scheduler")
        self.settings = settings
        self.zone = ZoneInfo(settings.local_timezone)

    def due(self, now: datetime) -> bool:
        from smriti_backend.ops.backup import last_backup

        if now.hour < self.settings.backup_hour:
            return False
        last = last_backup(self.settings)
        if not last or not last.get("ok"):
            # Never ran, or failed: try again (at most once an hour, see run()).
            return True
        done = datetime.fromisoformat(str(last["started_at"])).astimezone(self.zone)
        return done.date() < now.date()

    def run_once(self) -> None:
        from smriti_backend.ops.backup import run_backup

        engine = create_engine(self.settings.database_url)
        try:
            with engine.connect() as conn:
                if not conn.execute(
                    text("SELECT pg_try_advisory_lock(:k)"), {"k": BACKUP_LOCK}
                ).scalar():
                    logger.info("backup: another container is running it")
                    return
                try:
                    run_backup(self.settings)
                finally:
                    conn.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": BACKUP_LOCK})
        finally:
            engine.dispose()

    def run(self) -> None:
        time.sleep(60)
        while True:
            try:
                if self.due(datetime.now(self.zone)):
                    self.run_once()
            except Exception:
                logger.exception("BACKUP FAILED (scheduler)")
            time.sleep(3600)


def main() -> int:
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )
    settings = get_settings()
    port = int(os.environ.get("PORT", "8080"))
    wait_for_database(settings)
    migrate()
    bootstrap_admin()
    bootstrap_service_token()
    threading.Thread(target=backfill_metrics, name="backfill-metrics", daemon=True).start()
    threading.Thread(target=log_asr_mix, name="asr-mix", daemon=True).start()
    threading.Thread(target=log_asr_fallbacks, name="asr-fallbacks", daemon=True).start()
    threading.Thread(target=log_voice_profiles, name="voice-profiles", daemon=True).start()
    threading.Thread(target=run_test_email, name="test-email", daemon=True).start()
    record_cloud_llm_default()
    threading.Thread(
        target=run_one_shot, args=(settings.ops_delay_seconds,), name="ops", daemon=True
    ).start()
    threading.Thread(
        target=run_voice_check, args=(settings.ops_delay_seconds,), name="voice-check", daemon=True
    ).start()

    children = {
        "api": subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "smriti_backend.serve:app", "--host", "0.0.0.0",
             "--port", str(port), "--proxy-headers", "--forwarded-allow-ips", "*",
             "--no-server-header"]
        ),
        "worker": subprocess.Popen([sys.executable, "-m", "smriti_worker", "run"]),
    }  # fmt: skip
    HealthMonitor(
        f"http://127.0.0.1:{port}/api/health", settings.health_check_interval_seconds
    ).start()
    if settings.backup_dir is not None:
        BackupScheduler(settings).start()

    stopping = threading.Event()

    def stop(signum: int, _frame: object) -> None:
        stopping.set()
        for child in children.values():
            if child.poll() is None:
                child.send_signal(signal.SIGTERM)

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    while True:
        for name, child in children.items():
            code = child.poll()
            if code is not None:
                if not stopping.is_set():
                    logger.error(
                        "%s exited with %s; stopping the container so it restarts", name, code
                    )
                stop(signal.SIGTERM, None)
                for other in children.values():
                    try:
                        other.wait(timeout=25)
                    except subprocess.TimeoutExpired:
                        other.kill()
                return 0 if stopping.is_set() and code in (0, -signal.SIGTERM) else 1
        time.sleep(1)


if __name__ == "__main__":
    sys.exit(main())
