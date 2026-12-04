"""10.37: an unclear line is never evidence for an action point (synthetic lines)."""

import uuid

from smriti_backend.actions.extraction import Line, Log, parse_reply
from smriti_backend.context.transcript import TranscriptLine


def line(ref: str, text: str, unclear: bool = False) -> Line:
    return Line(ref, TranscriptLine(uuid.uuid4(), 0, "mic", "Speaker 1", text, unclear=unclear))


LINES = [
    line("S1", "Ravi will send the report by Monday."),
    line("S2", "[unclear]", unclear=True),
]


def test_a_citation_to_an_unclear_line_is_not_evidence() -> None:
    reply = """{"action_points": [
        {"title": "Send the report", "citations": ["S1", "S2"]},
        {"title": "Guessed from noise", "citations": ["S2"]}
    ]}"""
    log = Log()

    out = parse_reply(reply, LINES, uuid.uuid4(), log, part=1)

    assert [(c.title, c.refs) for c in out] == [("Send the report", ["S1"])]
    assert [d["title"] for d in log.dropped] == ["Guessed from noise"]
