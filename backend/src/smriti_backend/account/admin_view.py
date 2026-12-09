"""Settings > Admin (plan 14.13): the providers, models and thresholds in force, read
only. They come from the deployment's configuration (rule 7: no hard-coded config),
so the page names each one's environment variable; changing one is a deployment
change, reviewed like code. No endpoints, secrets or meeting data are shown.

    GET /admin/settings/providers   admins; audited
    GET /about                      anyone signed in: version and release
"""

import json
from pathlib import Path

from fastapi import APIRouter, Request
from pydantic import BaseModel

from smriti_backend.api.deps import AppSettings, DbSession
from smriti_backend.audit.logger import record
from smriti_backend.audit.models import AuditAction
from smriti_backend.auth.dependencies import AdminUser, CurrentUser
from smriti_backend.version import app_version, release

router = APIRouter(tags=["settings"])


class ConfigValue(BaseModel):
    group: str
    label: str
    value: str
    env: str


@router.get("/admin/settings/providers", response_model=list[ConfigValue])
def providers(
    admin: AdminUser, db: DbSession, settings: AppSettings, request: Request
) -> list[ConfigValue]:
    s = settings

    def v(group: str, label: str, value: object, env: str) -> ConfigValue:
        if isinstance(value, (list, tuple, frozenset, set)):
            text = ", ".join(str(x) for x in value) or "none"
        elif isinstance(value, bool):
            text = "on" if value else "off"
        elif value in (None, ""):
            text = "not set"
        else:
            text = str(value)
        return ConfigValue(group=group, label=label, value=text, env=env)

    out = [
        v("Transcription", "Recognizers, in order", s.asr_providers, "ASR_PROVIDERS"),
        v(
            "Transcription",
            "Also selectable on retry",
            s.asr_extra_providers,
            "ASR_EXTRA_PROVIDERS",
        ),
        v("Transcription", "Live transcription", s.live_transcription, "LIVE_TRANSCRIPTION"),
        v(
            "Transcription",
            "Low-confidence threshold",
            s.asr_low_confidence_threshold,
            "ASR_LOW_CONFIDENCE_THRESHOLD",
        ),
        v("Transcription", "Low audio below (dBFS)", s.low_audio_dbfs, "LOW_AUDIO_DBFS"),
        v(
            "Speakers",
            "Voice match threshold (attendees)",
            s.speaker_match_threshold,
            "SPEAKER_MATCH_THRESHOLD",
        ),
        v(
            "Speakers",
            "Voice match threshold (no attendees)",
            s.speaker_match_threshold_no_attendees,
            "SPEAKER_MATCH_THRESHOLD_NO_ATTENDEES",
        ),
        v(
            "Speakers",
            "Diarization cluster threshold",
            s.diarization_cluster_threshold,
            "DIARIZATION_CLUSTER_THRESHOLD",
        ),
        v("AI stages", "Language model provider", s.llm_provider, "LLM_PROVIDER"),
        v("AI stages", "Language model", s.llm_model, "LLM_MODEL"),
        v("AI stages", "Per-step routes", s.llm_routes, "LLM_ROUTES"),
        v("AI stages", "On-premises fallback", s.llm_onprem_provider, "LLM_ONPREM_PROVIDER"),
        v("AI stages", "Embeddings", s.embedding_provider, "EMBEDDING_PROVIDER"),
        v("AI stages", "Embedding model", s.embedding_model, "EMBEDDING_MODEL"),
        v("AI stages", "Summary language (default)", s.summary_language, "SUMMARY_LANGUAGE"),
        v(
            "Action points",
            "Default deadline (days)",
            s.default_deadline_days,
            "DEFAULT_DEADLINE_DAYS",
        ),
        v("Processing", "Jobs at once", s.worker_slots, "WORKER_SLOTS"),
        v("Processing", "Summary parts at once", s.summary_parallel, "SUMMARY_PARALLEL"),
        v("Processing", "Time zone", s.local_timezone, "LOCAL_TIMEZONE"),
    ]
    record(
        db,
        actor_id=admin.id,
        action=AuditAction.READ,
        resource_type="settings",
        details={"values": len(out)},
        request=request,
    )
    db.commit()
    return out


class AboutOut(BaseModel):
    version: str
    release: str | None
    environment: str
    # The web build this server serves (version.json, written by the web build; None in
    # development, where Vite serves the app). An open app whose own build differs offers
    # "A new version is available – Reload" (14.17).
    web_build: str | None = None
    # Who to contact for help (SUPPORT_EMAIL), shown under About and on the sign-in page.
    support_email: str | None = None


def web_build(web_dir: Path | None) -> str | None:
    if web_dir is None:
        return None
    try:
        build = json.loads((web_dir / "version.json").read_text()).get("build")
    except (OSError, ValueError, AttributeError):
        return None
    return build if isinstance(build, str) and build else None


@router.get("/about", response_model=AboutOut)
def about(user: CurrentUser, settings: AppSettings) -> AboutOut:
    return AboutOut(
        version=app_version(),
        release=release(),
        environment=settings.environment,
        support_email=settings.support_email,
        web_build=web_build(settings.web_dist_dir),
    )
