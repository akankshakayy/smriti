"""The app check's rules (14.21): each page check finds the problem it is meant to find
and nothing on a clean page. Made-up page records only."""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app_check"))
import rules  # noqa: E402

YEAR = rules.this_year()


def page(**over: object) -> dict:
    base = {
        "role": "member", "path": "/actions", "title": "Action points – Smriti",
        "console_errors": [], "failed_api": [], "dead": [], "plain_emails": [],
        "plain_phones": [], "placeholders": [], "images": [], "overflow": {},
        "broken_link_from": None, "bad_hrefs": [], "logo_missing": [], "footer_year": None,
        "crashed": [],
    }  # fmt: skip
    return {**base, **over}


def site(**over: object) -> dict:
    base = {
        "robots_disallows_all": True, "noindex": True, "description": True, "og_image": True,
        "signin_footer_year": YEAR, "signin": {"overflow": {}, "logo_missing": []},
        "first_load": [{"path": "/", "lcp_ms": 1300, "ok": True, "largest": "h1"}],
    }  # fmt: skip
    return {**base, **over}


def img(**over: object) -> dict:
    return {"src": "/x.webp", "lazy": True, "below": False, "w": 200, "shown": 100,
            "sized": True, "bytes": 10_000, **over}  # fmt: skip


def test_a_clean_app_has_no_problems() -> None:
    pages = [
        page(),
        page(path="/no-such-page", title="Page not found – Smriti", not_found_page=True),
        page(path="/settings/help", title="Help – Smriti", footer_year=YEAR),
    ]
    assert rules.problems(pages, site()) == []


@pytest.mark.parametrize(
    ("over", "expected"),
    [
        ({"broken_link_from": "/conversations"}, "broken link"),
        ({"bad_hrefs": ["/action-points/undefined"]}, "broken address"),
        ({"logo_missing": [360]}, "logo does not link home at [360]"),
        ({"overflow": {768: 812}}, "sideways scroll"),
        ({"crashed": ["1280-dark"]}, "crash page"),
        ({"title": "Smriti"}, "no page title"),
        ({"path": "/settings/help", "footer_year": "2019"}, "footer year '2019'"),
        ({"path": "/no-such-page", "not_found_page": False}, "no 'Page not found' page"),
    ],
)
def test_each_page_rule_finds_its_problem(over: dict, expected: str) -> None:
    found = rules.problems([page(**over)], site())
    assert len(found) == 1 and expected in found[0], found


@pytest.mark.parametrize(
    ("over", "expected"),
    [
        ({"noindex": False}, "noindex missing"),
        ({"signin_footer_year": "2025"}, "sign-in footer year"),
        ({"signin": {"overflow": {360: 400}, "logo_missing": []}}, "sign-in page sideways"),
        ({"signin": {"overflow": {}, "logo_missing": [1280]}}, "sign-in page logo"),
        ({"first_load": [{"path": "/", "lcp_ms": 2700, "ok": False, "largest": "h1"}]},
         "first load of / over 2500 ms"),
    ],
)  # fmt: skip
def test_each_site_rule_finds_its_problem(over: dict, expected: str) -> None:
    found = rules.problems([], site(**over))
    assert len(found) == 1 and expected in found[0], found


@pytest.mark.parametrize(
    ("over", "why"),
    [
        ({"src": "/photo.png"}, "format"),
        ({"below": True, "lazy": False}, "not lazy"),
        ({"sized": False}, "no width/height"),
        ({"w": 1600, "shown": 200}, "1600 px shown at 200 px"),
        ({"bytes": 400 * 1024}, "400 KB"),
    ],
)
def test_image_rules(over: dict, why: str) -> None:
    assert rules.image_problems([img()]) == []
    assert rules.image_problems([img(**over)])[0]["why"] == [why]


def test_bad_addresses() -> None:
    for bad in ("/action-points/undefined", "/u/null", "mailto:", "tel:"):
        assert rules.BAD_HREF.search(bad)
    for good in ("/actions", "mailto:help@example.com", "/nullable-things"):
        assert not rules.BAD_HREF.search(good)


def test_a_slow_first_load_on_a_busy_machine_still_fails_and_says_so() -> None:
    slow = [{"path": "/", "lcp_ms": 2700, "ok": False, "largest": "h1"}]

    idle = rules.problems([], site(first_load=slow, load_per_cpu=0.1))
    busy = rules.problems([], site(first_load=slow, load_per_cpu=0.9))

    assert len(idle) == 1 and "busy" not in idle[0]
    assert len(busy) == 1 and "rerun when it is idle" in busy[0]
