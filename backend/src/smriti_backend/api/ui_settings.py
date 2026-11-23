"""Settings the web app needs to explain what it shows (signed-in users only)."""

from fastapi import APIRouter
from pydantic import BaseModel

from smriti_backend.api.deps import AppSettings
from smriti_backend.auth.dependencies import CurrentUser
from smriti_backend.cloud import active_cloud_providers

router = APIRouter(tags=["settings"])


class UiSettingsOut(BaseModel):
    # Transcript words below this recognition confidence are highlighted (14.1).
    low_confidence_threshold: float
    # Cloud providers in use (development only, CLAUDE.md rule 1): the app shows a
    # "dev only" badge for each, e.g. "claude_cli". Empty on premises.
    cloud_providers: list[str] = []


@router.get("/settings/ui", response_model=UiSettingsOut)
def ui_settings(user: CurrentUser, settings: AppSettings) -> UiSettingsOut:
    return UiSettingsOut(
        low_confidence_threshold=settings.asr_low_confidence_threshold,
        cloud_providers=active_cloud_providers(settings),
    )
