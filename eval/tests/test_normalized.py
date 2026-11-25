"""The normalization as a derived version in the eval (synthetic text)."""

from smriti_backend.transcript_normalize import default_normalizer
from smriti_eval.normalized import derived, parse_glossary
from smriti_worker.asr import AsrResult, AsrSegment, AsrWord


def test_the_derived_version_leaves_the_input_unchanged() -> None:
    words = [AsrWord(0, 400, " ौमीटिंग", 0.9), AsrWord(400, 800, " कल", 0.9)]
    raw = AsrResult("hi", 0.9, 1000, [AsrSegment(0, 800, "ौमीटिंग कल", None, -0.1, 0.0, words)])

    out = derived(default_normalizer())(raw)

    assert out.segments[0].text == "meeting कल"
    assert [w.word for w in out.segments[0].words] == [" meeting", " कल"]
    assert raw.segments[0].text == "ौमीटिंग कल"  # untouched (rule 2)


def test_glossary_file_lines() -> None:
    entries = parse_glossary("# comment\nAePS\tएईपीएस | a e p s\nCSP\n")

    assert [(e.canonical, e.aliases) for e in entries] == [
        ("AePS", ("एईपीएस", "a e p s")),
        ("CSP", ()),
    ]
