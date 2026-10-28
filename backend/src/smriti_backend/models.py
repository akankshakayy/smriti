"""Imports every ORM model so Base.metadata is complete (used by Alembic)."""

from smriti_backend.jobs.models import Job

__all__ = ["Job"]
