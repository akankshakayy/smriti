from enum import StrEnum


class EventType(StrEnum):
    TRANSCRIPT_EDITED = "transcript_edited"
    SUMMARY_ITEM_EDITED = "summary_item_edited"
    ANSWER_COPIED = "answer_copied"
    SUMMARY_ACCEPTED = "summary_accepted"
    QUESTION_ASKED = "question_asked"
    APPROVAL_DECIDED = "approval_decided"
    ACTION_POINT_EDITED = "action_point_edited"
    # The worker finished a job (properties: stage, outcome, attempt, duration_ms, ...).
    PIPELINE_STAGE_FINISHED = "pipeline_stage_finished"
    # Speaker identification (10.13-10.15): a suggestion accepted or rejected (score,
    # decision), and every speaker-editor change (kind). No names, no voiceprints.
    SPEAKER_SUGGESTION_DECIDED = "speaker_suggestion_decided"
    SPEAKER_EDITED = "speaker_edited"


# Events that carry before/after text; their edit distance is computed.
EDIT_EVENTS = frozenset(
    {EventType.TRANSCRIPT_EDITED, EventType.SUMMARY_ITEM_EDITED, EventType.ACTION_POINT_EDITED}
)
