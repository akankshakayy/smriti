"""The Smriti Assistant's tools (plans 11.7-11.8), registered with risk levels in the
same registry as every agent tool (kill switch per tool, traced, audited)."""

from pydantic import BaseModel, Field

from smriti_backend.agent.tools import RiskLevel, ToolContext, tool
from smriti_backend.assistant import guide
from smriti_backend.auth.models import Role


class GuideArgs(BaseModel):
    query: str = Field(min_length=1, max_length=500, description="The question, any language")
    page: str | None = Field(
        default=None, max_length=300, description="The app page, e.g. /actions"
    )


@tool(
    "search_app_guide",
    "Find the app guide sections that explain how to use Smriti (pages, recording, "
    "voice enrollment, sharing, action points). No meeting content.",
    GuideArgs,
    RiskLevel.READ,
)
def search_app_guide(ctx: ToolContext, args: GuideArgs) -> dict[str, object]:
    # The guide is the app's documentation, not data about anyone: nothing to audit
    # beyond the traced step. Admin pages are shown to admins only.
    found = guide.find(args.query, is_admin=ctx.user.role == Role.ADMIN, page=args.page, limit=6)
    return {"sections": [s.id for s in found]}
