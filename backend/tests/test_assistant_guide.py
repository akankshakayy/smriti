"""The app guide the Smriti Assistant answers from (plan 11.7): in sync with the web
app's routes and with docs/app-guide.md; found across scripts; admin pages only for
admins; links; reading the help reply."""

import re
from pathlib import Path

import pytest

from smriti_backend.assistant import guide
from smriti_backend.assistant.agent import AssistantOutputError, parse_items

ROOT = Path(__file__).resolve().parents[2]


def app_routes() -> set[str]:
    """Every route of web/src/App.tsx as an app path (/conversations/:id, ...)."""
    source = (ROOT / "web/src/App.tsx").read_text()
    paths = set(re.findall(r'path="([^"*]+)"', source))
    routes = {"/" + p.strip("/") for p in paths}
    if re.search(r"<Route index ", source):
        routes.add("/")
    return routes


def test_every_route_has_exactly_one_page_section_and_no_section_names_a_missing_route() -> None:
    routes = app_routes()
    pages = [s.route for s in guide.sections() if s.page]
    assert sorted(pages) == sorted(set(pages)), "a route has two page sections"
    assert set(pages) == routes, (
        f"routes without a page section: {sorted(routes - set(pages))}; "
        f"page sections without a route: {sorted(set(pages) - routes)}"
    )
    for s in guide.sections():
        assert s.route in routes, f"{s.id} names {s.route}, which is not a route"


def test_the_generated_guide_document_is_current() -> None:
    assert (ROOT / "docs/app-guide.md").read_text() == guide.render_markdown(), (
        "docs/app-guide.md is stale: run make app-guide"
    )


@pytest.mark.parametrize(
    ("question", "section"),
    [
        ("How do I record a meeting?", "record"),
        ("recording kaise shuru karu", "record"),
        ("voice enroll kaise karu", "voice"),
        ("मेरी आवाज़ कैसे दर्ज करें", "voice"),
        ("How do I share a meeting with a colleague?", "share"),
        ("deadline kaise accept karu", "deadline"),
        ("Where are my action points?", "actions"),
        ("how do I name a speaker", "speakers"),
    ],
)
def test_sections_are_found_in_three_languages(question: str, section: str) -> None:
    assert section in [s.id for s in guide.find(question, is_admin=False)]


def test_admin_pages_only_for_admins() -> None:
    member = [s.id for s in guide.find("invite people and set roles", is_admin=False)]
    admin = [s.id for s in guide.find("invite people and set roles", is_admin=True)]
    assert "admin_users" not in member and "admin_users" in admin
    assert all(not s.admin_only for s in guide.visible(False))


def test_the_page_you_are_on_and_links() -> None:
    assert guide.page_section("/actions", is_admin=False).id == "actions"  # type: ignore[union-attr]
    on = guide.page_section("/conversations/abc/label", is_admin=False)
    assert on is not None and on.id == "label"
    assert guide.page_section("/admin/users", is_admin=False) is None
    assert "actions" in [
        s.id for s in guide.find("what is this page", is_admin=False, page="/actions")
    ]
    share = guide.by_id()["share"]
    assert guide.link_for(share, "/conversations/abc") == "/conversations/abc"
    assert guide.link_for(share, "/actions") == "/conversations"
    assert guide.link_for(guide.by_id()["voice"], None) == "/voice"


def test_reading_the_reply_keeps_only_items_citing_shown_sections() -> None:
    reply = (
        '{"answer": [{"text": "Open Meetings.", "sections": ["meetings"]},'
        ' {"text": "Made up.", "sections": ["nowhere"]},'
        ' {"text": "No source.", "sections": []}], "follow_up": "Enroll your voice."}'
    )
    items, follow, dropped = parse_items(reply, {"meetings", "record"}, 6)
    assert [(i.text, i.sections) for i in items] == [("Open Meetings.", ["meetings"])]
    assert follow == "Enroll your voice." and len(dropped) == 2
    with pytest.raises(AssistantOutputError):
        parse_items("Sure, just click Record.", {"record"}, 6)
