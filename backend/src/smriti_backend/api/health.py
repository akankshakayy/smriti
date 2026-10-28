import logging
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Response, status
from pydantic import BaseModel

from smriti_backend.health import HealthCheck, default_checks

logger = logging.getLogger(__name__)

router = APIRouter(tags=["health"])


class CheckResult(BaseModel):
    status: Literal["ok", "error"]
    # Exception type only; full details go to the server log, not the response.
    error: str | None = None


class HealthResponse(BaseModel):
    status: Literal["ok", "degraded"]
    checks: dict[str, CheckResult]


@router.get("/health", response_model=HealthResponse)
def health(
    response: Response,
    checks: Annotated[dict[str, HealthCheck], Depends(default_checks)],
) -> HealthResponse:
    results: dict[str, CheckResult] = {}
    for name, check in checks.items():
        try:
            check()
        except Exception as exc:
            logger.warning("health check %s failed: %s", name, exc, exc_info=True)
            results[name] = CheckResult(status="error", error=type(exc).__name__)
        else:
            results[name] = CheckResult(status="ok")

    healthy = all(result.status == "ok" for result in results.values())
    if not healthy:
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    return HealthResponse(status="ok" if healthy else "degraded", checks=results)
