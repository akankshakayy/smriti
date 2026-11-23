"""Plan 10.9: the action points golden set: matching, scoring, loading, a run
(with stubs: no LLM). Synthetic data only."""

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from smriti_eval import actions_eval as ae
from smriti_eval.golden import GoldenError


def point(
    key: str, title: str, people: list[str], deadline: str | None, segs: list[str]
) -> ae.ExpectedPoint:
    return ae.ExpectedPoint(key, title, people, deadline, [], segs)


EXPECTED = [
    point("a1", "Send the budget deck", ["Priya"], "by Friday", ["s1"]),
    point("a2", "Book the venue", ["Speaker 2"], None, ["s2"]),
    point("a3", "Hire a designer", [], None, ["s9"]),
]
PREDICTED = [
    ae.PredictedPoint("Send budget deck to everyone", ["प्रिया"], "Friday", ["s1"]),  # same lines
    ae.PredictedPoint("Book the venue", ["Speaker 1"], None, ["s7"]),  # same title, wrong person
    ae.PredictedPoint("Order lunch", [], None, ["s5"]),  # not in the reference
]


def test_people_and_deadlines_compare_across_scripts_and_wording() -> None:
    assert ae.same_people(["Priya"], ["प्रिया"]) and ae.same_people([], [])
    assert not ae.same_people(["Speaker 2"], ["Speaker 1"])
    assert ae.same_deadline("by Friday", "Friday") and ae.same_deadline(None, None)
    assert not ae.same_deadline("by Friday", None) and not ae.same_deadline("Monday", "Friday")
    assert ae.title_similarity("Book the venue", "book the VENUE") == 1.0


def test_matching_is_one_to_one_and_scores_follow() -> None:
    assert ae.match(EXPECTED, PREDICTED) == [(0, 0), (1, 1)]
    s = ae.score_meeting(EXPECTED, PREDICTED)
    assert (s.expected, s.predicted, s.matched, s.assignee_right, s.deadline_right) == (
        3,
        3,
        2,
        1,
        2,
    )


def write(root: Path, sub: str, name: str, data: dict) -> None:
    (root / sub).mkdir(parents=True, exist_ok=True)
    (root / sub / f"{name}.json").write_text(json.dumps(data))


def test_loading_refuses_malformed_files(tmp_path: Path) -> None:
    write(
        tmp_path,
        "meetings",
        "m",
        {"conversation_id": "c", "reference_status": "maybe", "action_points": []},
    )
    with pytest.raises(GoldenError, match="reference_status"):
        ae.load_meetings(tmp_path)
    write(
        tmp_path,
        "meetings",
        "m",
        {"conversation_id": "c", "reference_status": "draft", "action_points": [{"title": "x"}]},
    )
    with pytest.raises(GoldenError, match="segment_ids"):
        ae.load_meetings(tmp_path)
    write(
        tmp_path,
        "followups",
        "f",
        {
            "reference_status": "draft",
            "meeting_a": "m",
            "action_point_key": "a1",
            "meeting_b": "b",
            "expected_status": "finished",
        },
    )
    with pytest.raises(GoldenError, match="expected_status"):
        ae.load_followups(tmp_path)


def test_a_run_reports_precision_recall_and_accuracies(tmp_path: Path) -> None:
    meetings = [ae.GoldenMeeting("m1", "c1", "verified", EXPECTED)]
    followups = [
        ae.FollowUpCase("f1", "verified", "m1", "a1", "c2", "done"),
        ae.FollowUpCase("f2", "verified", "m1", "a2", "c2", "none"),
    ]
    result, path = ae.run(
        meetings,
        followups,
        extract=lambda cid: PREDICTED,
        follow=lambda p, b: "done" if p.key == "a1" else "blocked",
        config={"model": "stub"},
        results_dir=tmp_path,
        now=lambda: datetime(2026, 11, 23, tzinfo=UTC),
    )
    assert result["totals"] == {
        "precision": 0.6667,
        "recall": 0.6667,
        "assignee_accuracy": 0.5,
        "deadline_accuracy": 1.0,
        "follow_up_accuracy": 0.5,
        "meetings": 1,
        "follow_up_cases": 2,
    }
    assert (
        path.name.startswith("20261123T000000Z-")
        and json.loads(path.read_text())["suite"] == "actions"
    )
    assert "follow-up accuracy: 0.50" in ae.format_table(result)
    with pytest.raises(GoldenError, match="no action point"):
        ae.run(
            meetings,
            [ae.FollowUpCase("f3", "verified", "m1", "zz", "c2", "done")],
            lambda c: [],
            lambda p, b: "none",
            config={},
            results_dir=tmp_path,
        )
