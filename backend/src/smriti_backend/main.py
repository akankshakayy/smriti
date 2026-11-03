from fastapi import FastAPI

from smriti_backend.admin.router import router as admin_router
from smriti_backend.api import health
from smriti_backend.auth.router import router as auth_router
from smriti_backend.conversations.router import router as conversations_router
from smriti_backend.pipeline.router import router as pipeline_router
from smriti_backend.recordings.router import router as recordings_router
from smriti_backend.summaries.router import router as summaries_router
from smriti_backend.users.router import router as users_router


def create_app() -> FastAPI:
    app = FastAPI(title="Smriti API", version="0.1.0")
    app.include_router(health.router)
    app.include_router(auth_router)
    app.include_router(admin_router)
    app.include_router(conversations_router)
    app.include_router(recordings_router)
    app.include_router(pipeline_router)
    app.include_router(summaries_router)
    app.include_router(users_router)
    return app


app = create_app()
