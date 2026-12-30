from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from smriti_backend.access.break_glass_router import router as break_glass_router
from smriti_backend.account.admin_view import router as account_admin_router
from smriti_backend.account.router import router as account_router
from smriti_backend.actions.accountability_router import router as accountability_router
from smriti_backend.actions.router import router as action_points_router
from smriti_backend.admin.console import router as console_router
from smriti_backend.admin.router import router as admin_router
from smriti_backend.agent.router import router as approvals_router
from smriti_backend.answer_key.router import router as answer_key_router
from smriti_backend.api import health
from smriti_backend.api.ui_settings import router as ui_settings_router
from smriti_backend.assistant.router import router as assistant_router
from smriti_backend.auth.router import router as auth_router
from smriti_backend.context.admin_router import router as context_admin_router
from smriti_backend.context.router import router as workspaces_router
from smriti_backend.conversations.corrections_api import router as corrections_router
from smriti_backend.conversations.deletion_api import router as deletion_router
from smriti_backend.conversations.retranscribe_api import router as retranscribe_router
from smriti_backend.conversations.router import router as conversations_router
from smriti_backend.conversations.sources import router as sources_router
from smriti_backend.conversations.speakers import router as speakers_router
from smriti_backend.conversations.transcription_api import router as transcription_router
from smriti_backend.exports.router import router as exports_router
from smriti_backend.governance.router import router as approval_requests_router
from smriti_backend.home.router import router as home_router
from smriti_backend.killswitch.router import router as ai_switch_router
from smriti_backend.llm.relay_api import router as llm_relay_router
from smriti_backend.meeting_email.router import router as meeting_email_router
from smriti_backend.metrics.router import router as metrics_router
from smriti_backend.notifications.router import router as notifications_router
from smriti_backend.ops.status_api import router as status_router
from smriti_backend.orgs.router import router as organization_router
from smriti_backend.pipeline.router import router as pipeline_router
from smriti_backend.qa.router import router as questions_router
from smriti_backend.recordings.chunks import router as chunks_router
from smriti_backend.recordings.gaps import router as gaps_router
from smriti_backend.recordings.router import router as recordings_router
from smriti_backend.remote_asr.admin_api import router as service_tokens_router
from smriti_backend.remote_asr.api import router as remote_worker_router
from smriti_backend.runs.router import router as runs_router
from smriti_backend.scripts_view.router import router as scripts_router
from smriti_backend.search.router import router as search_router
from smriti_backend.security_headers import SecurityHeaders
from smriti_backend.settings import get_settings
from smriti_backend.speaker_id.enrollment_admin_api import router as voice_admin_router
from smriti_backend.speaker_id.router import router as speaker_id_router
from smriti_backend.speaker_id.voice_api import router as voice_router
from smriti_backend.speaker_versions.router import router as speaker_versions_router
from smriti_backend.summaries.router import router as summaries_router
from smriti_backend.telemetry.router import router as telemetry_router
from smriti_backend.telemetry.writer import get_telemetry
from smriti_backend.test_excerpts.api import router as test_excerpts_router
from smriti_backend.users.router import router as users_router
from smriti_backend.voice.router import router as voice_command_router
from smriti_backend.voice.router import worker_router as voice_command_worker_router
from smriti_backend.voice_host.api import router as voice_host_router


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    yield
    # Write what telemetry is still buffered before the process exits.
    if get_telemetry.cache_info().currsize:
        get_telemetry().stop()


def create_app() -> FastAPI:
    app = FastAPI(title="Smriti API", version="0.1.0", lifespan=lifespan)
    app.include_router(health.router)
    app.include_router(voice_command_router)
    app.include_router(voice_command_worker_router)
    app.include_router(ui_settings_router)
    app.include_router(auth_router)
    app.include_router(admin_router)
    app.include_router(console_router)
    app.include_router(status_router)
    app.include_router(metrics_router)
    app.include_router(break_glass_router)
    app.include_router(approval_requests_router)
    app.include_router(ai_switch_router)
    app.include_router(notifications_router)
    app.include_router(home_router)
    app.include_router(account_router)
    app.include_router(account_admin_router)
    app.include_router(conversations_router)
    app.include_router(deletion_router)
    app.include_router(retranscribe_router)
    app.include_router(runs_router)
    app.include_router(transcription_router)
    app.include_router(speakers_router)
    app.include_router(speaker_id_router)
    app.include_router(voice_router)
    app.include_router(voice_admin_router)
    app.include_router(remote_worker_router)
    app.include_router(llm_relay_router)
    app.include_router(voice_host_router)
    app.include_router(service_tokens_router)
    app.include_router(sources_router)
    app.include_router(corrections_router)
    app.include_router(search_router)
    app.include_router(questions_router)
    app.include_router(action_points_router)
    app.include_router(accountability_router)
    app.include_router(recordings_router)
    app.include_router(chunks_router)
    app.include_router(gaps_router)
    app.include_router(test_excerpts_router)
    app.include_router(pipeline_router)
    app.include_router(summaries_router)
    app.include_router(users_router)
    app.include_router(organization_router)
    app.include_router(telemetry_router)
    app.include_router(approvals_router)
    app.include_router(context_admin_router)
    app.include_router(workspaces_router)
    app.include_router(scripts_router)
    app.include_router(answer_key_router)
    app.include_router(speaker_versions_router)
    app.include_router(assistant_router)
    app.include_router(meeting_email_router)
    app.include_router(exports_router)
    app.add_middleware(SecurityHeaders, hsts_seconds=get_settings().security_hsts_seconds)
    return app


app = create_app()
