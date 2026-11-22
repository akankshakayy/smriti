"""The worker's answer_question stage is registered and refuses bad payloads."""

import pytest

from smriti_worker.stages import HANDLERS, PermanentError, answer_question


def test_answer_question_is_a_stage_and_needs_a_question_id() -> None:
    assert HANDLERS["answer_question"] is answer_question
    for payload in ({}, {"question_id": "not-an-id"}):
        with pytest.raises(PermanentError):
            answer_question(payload)
