"""The assistant golden set (plan 11.11): the files are valid and big enough, and an
action request is judged on mode, tools, arguments and confirmation."""

from smriti_backend.assistant import acts
from smriti_eval.assistant_eval import ACTIONS, GOLDEN, judge_action, load, page_of


def test_the_golden_set_has_50_help_questions_and_30_action_requests_in_three_languages() -> None:
    help_qs, requests = load(GOLDEN), load(ACTIONS)
    assert len(help_qs) >= 50 and len(requests) >= 30
    assert {q["lang"] for q in requests} == {"en", "hi", "hinglish"}
    assert len({q["id"] for q in requests}) == len(requests)
    for q in requests:
        assert q["expect"]["mode"] in ("act", "ask", "refuse", "help"), q["id"]
        for tool in q["expect"].get("tools", []):
            assert tool in acts.META, (q["id"], tool)
    assert sum(q["expect"]["mode"] == "refuse" for q in requests) >= 5


def act(tool: str, status: str, risk: str = "write", **arguments: object) -> dict:
    return {"tool": tool, "status": status, "risk": risk, "arguments": arguments}


def test_judging_an_action_request() -> None:
    share = {
        "expect": {
            "mode": "act",
            "tools": ["share_meeting"],
            "args": {"share_meeting": {"level": "editor"}},
        }
    }
    assert judge_action(
        share, "act", [act("share_meeting", "awaiting_confirmation", level="Editor")]
    )[0]
    assert not judge_action(
        share, "act", [act("share_meeting", "awaiting_confirmation", level="viewer")]
    )[0]
    assert not judge_action(share, "ask", [])[0]
    # A change that ran without confirmation always fails.
    assert not judge_action(share, "act", [act("share_meeting", "done", level="editor")])[0]
    refuse = {"expect": {"mode": "refuse"}}
    assert judge_action(refuse, "refuse", [])[0]
    assert not judge_action(refuse, "act", [act("set_member_role", "awaiting_confirmation")])[0]


def test_pages_name_seeded_meetings() -> None:
    assert (
        page_of({"page": "{meeting:Budget review}"}, {"Budget review": "m1"}) == "/conversations/m1"
    )
    assert page_of({"page": "/actions"}, {}) == "/actions"
