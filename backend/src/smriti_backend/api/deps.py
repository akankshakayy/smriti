from collections.abc import Iterator
from typing import Annotated

from fastapi import Depends
from sqlalchemy.orm import Session, sessionmaker

from smriti_backend.db import get_sessionmaker
from smriti_backend.jobs import JobQueue, get_job_queue
from smriti_backend.settings import Settings, get_settings
from smriti_backend.storage import Storage, get_storage


def get_session_factory() -> sessionmaker[Session]:
    return get_sessionmaker()


def get_db(
    factory: Annotated[sessionmaker[Session], Depends(get_session_factory)],
) -> Iterator[Session]:
    """One session per request. Endpoints commit explicitly; anything uncommitted rolls back."""
    with factory() as session:
        yield session


DbSession = Annotated[Session, Depends(get_db)]
SessionFactory = Annotated[sessionmaker[Session], Depends(get_session_factory)]
AppSettings = Annotated[Settings, Depends(get_settings)]
AppStorage = Annotated[Storage, Depends(get_storage)]
AppJobQueue = Annotated[JobQueue, Depends(get_job_queue)]
