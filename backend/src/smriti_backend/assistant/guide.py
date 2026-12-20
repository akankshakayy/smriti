"""The app guide the Smriti Assistant answers help questions from (plan 11.7).

`guide.toml` holds one section per page and per task. Sections are found by their
keywords and words across scripts (Devanagari and Roman, `textnorm`), filtered by who
may use them (admin sections only for admins), and shown to the LLM as data blocks.
`docs/app-guide.md` is generated from the same file (`render_markdown`).
"""

import re
import tomllib
from dataclasses import dataclass
from functools import cache
from importlib import resources

from smriti_backend import textnorm

WHO = ("everyone", "owner_or_editor", "owner", "admin")
WHO_TEXT = {
    "everyone": "Everyone",
    "owner_or_editor": "The meeting's owner and editors",
    "owner": "The meeting's owner",
    "admin": "Admins",
}
_STOP_TEXT = """
a an and are as at be by can do does for from how i in is it its me my of on or the to
what when where which who why will with you your
kaise kya kahan hai hain ka ki ke ko se mein main mujhe karna karu karun kare mera meri mere
कैसे करें करूं करना कहाँ क्या मेरा मेरी मेरे में का की के को से है हैं
"""
STOPWORDS = frozenset(_STOP_TEXT.split())


class GuideError(Exception):
    """The guide file is not valid."""


@dataclass(frozen=True)
class Section:
    id: str
    route: str
    title: str
    who: str
    keywords: tuple[str, ...]
    body: str
    page: bool = False

    @property
    def admin_only(self) -> bool:
        return self.who == "admin"


@cache
def sections() -> tuple[Section, ...]:
    raw = tomllib.loads(
        resources.files("smriti_backend.assistant").joinpath("guide.toml").read_text("utf-8")
    )
    out: list[Section] = []
    seen: set[str] = set()
    for item in raw.get("section", []):
        sid = str(item.get("id", ""))
        if not re.fullmatch(r"[a-z][a-z0-9_]*", sid) or sid in seen:
            raise GuideError(f"bad or repeated section id {sid!r}")
        seen.add(sid)
        who = str(item.get("who", ""))
        if who not in WHO:
            raise GuideError(f"section {sid}: who must be one of {WHO}")
        route = str(item.get("route", ""))
        if not route.startswith("/"):
            raise GuideError(f"section {sid}: route must start with /")
        body = str(item.get("body", "")).strip()
        if not body or not item.get("title"):
            raise GuideError(f"section {sid}: needs a title and a body")
        out.append(
            Section(
                id=sid,
                route=route,
                title=str(item["title"]),
                who=who,
                keywords=tuple(str(k) for k in item.get("keywords", [])),
                body=body,
                page=bool(item.get("page", False)),
            )
        )
    return tuple(out)


def by_id() -> dict[str, Section]:
    return {s.id: s for s in sections()}


def visible(is_admin: bool) -> list[Section]:
    """The sections this person may be told about (admin pages only for admins)."""
    return [s for s in sections() if is_admin or not s.admin_only]


@cache
def _stop_keys() -> frozenset[str]:
    # Stopwords as they look after cross-script normalization ("kaise" -> "kis").
    return frozenset(STOPWORDS | {k for w in STOPWORDS for k in textnorm.words(w)})


def _terms(text: str) -> set[str]:
    stop = _stop_keys()
    return {w for w in textnorm.words(text) if w not in stop and len(w) > 1}


@cache
def _index() -> dict[str, tuple[set[str], set[str]]]:
    """Per section: its keyword terms (strong) and its title/body terms (weak)."""
    return {
        s.id: (
            set().union(*(_terms(k) for k in s.keywords)) if s.keywords else set(),
            _terms(f"{s.title} {s.body}"),
        )
        for s in sections()
    }


def find(query: str, *, is_admin: bool, page: str | None = None, limit: int = 5) -> list[Section]:
    """The sections that best match `query` (keywords count three times as much as
    words of the text), the current page's section first among equals. Always at
    least the current page's section when there is one, so "what is this page?"
    works."""
    terms = _terms(query)
    index = _index()
    here = page_section(page, is_admin=is_admin) if page else None
    scored: list[tuple[float, int, Section]] = []
    for order, s in enumerate(visible(is_admin)):
        strong, weak = index[s.id]
        score = 3.0 * len(terms & strong) + len(terms & weak)
        if here is not None and s.id == here.id:
            score += 0.5
        if score > 0:
            scored.append((score, -order, s))
    scored.sort(key=lambda t: (t[0], t[1]), reverse=True)
    found = [s for _, _, s in scored[:limit]]
    if here is not None and here not in found:
        found = [*found[: limit - 1], here]
    return found


def _route_pattern(route: str) -> re.Pattern[str]:
    parts = [("[^/]+" if p.startswith(":") else re.escape(p)) for p in route.strip("/").split("/")]
    return re.compile("^/" + "/".join(parts) + "/?$" if parts != [""] else "^/?$")


def page_section(path: str | None, *, is_admin: bool) -> Section | None:
    """The page section for an app path such as /conversations/<id>/label."""
    if not path:
        return None
    path = path.split("?")[0].split("#")[0] or "/"
    for s in visible(is_admin):
        if s.page and _route_pattern(s.route).match(path):
            return s
    return None


def link_for(section: Section, current_path: str | None) -> str:
    """Where a section's link goes: its route, with `:id` taken from the current page
    when the person is on that meeting; else the list it lives under."""
    if ":" not in section.route:
        return section.route
    if current_path:
        m = re.match(r"^/conversations/([^/?#]+)", current_path)
        if m and section.route.startswith("/conversations/:id"):
            return section.route.replace(":id", m.group(1))
        if section.route.startswith("/settings/:section"):
            return "/settings"
    return "/conversations" if section.route.startswith("/conversations") else "/"


def render_markdown() -> str:
    """docs/app-guide.md (generated: `make app-guide`)."""
    lines = [
        "# Smriti app guide",
        "",
        "Generated from `backend/src/smriti_backend/assistant/guide.toml` by `make app-guide`;",
        "do not edit by hand. The Smriti Assistant answers help questions from it (plan 11.7).",
        "",
    ]
    for s in sections():
        lines += [
            f"## {s.title}",
            "",
            f"Page: `{s.route}` · For: {WHO_TEXT[s.who]}",
            "",
            s.body,
            "",
        ]
    return "\n".join(lines)
