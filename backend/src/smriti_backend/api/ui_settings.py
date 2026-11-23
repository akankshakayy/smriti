"""Settings the web app needs to explain what it shows (signed-in users only)."""

from fastapi import APIRouter
from pydantic import BaseModel

from smriti_backend.api.deps import AppSettings
from smriti_backend.auth.dependencies import CurrentUser

router = APIRouter(tags=["settings"])


class UiSettingsOut(BaseModel):
    # Transcript words below this recognition confidence are highlighted (14.1).
    low_confidence_threshold: float


@router.get("/settings/ui", response_model=UiSettingsOut)
def ui_settings(user: CurrentUser, settings: AppSettings) -> UiSettingsOut:
    return UiSettingsOut(low_confidence_threshold=settings.asr_low_confidence_threshold)
