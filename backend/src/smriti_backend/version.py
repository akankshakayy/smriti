"""What is running: the package version and the deployment's release (r0040...)."""

import os
from importlib import metadata


def app_version() -> str:
    try:
        return metadata.version("smriti-backend")
    except metadata.PackageNotFoundError:
        return "unknown"


def release() -> str | None:
    """Set by eko-deploy (EKO_RELEASE); None in development."""
    return os.environ.get("EKO_RELEASE") or None
