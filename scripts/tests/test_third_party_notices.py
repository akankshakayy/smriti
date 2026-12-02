"""THIRD_PARTY_NOTICES.md (scripts/third_party_notices.py): licence flag rules, and the
committed file is up to date and names what restricts offering Smriti as a service."""

import pytest

import third_party_notices as notices


@pytest.mark.parametrize(
    ("licence", "flag"),
    [
        ("MIT", "ok"),
        ("Apache-2.0", "ok"),
        ("BSD-3-Clause AND 0BSD AND MIT AND Zlib AND CC0-1.0", "ok"),
        ("AGPL-3.0-only", "restricts"),
        ("SSPL-1.0", "restricts"),
        ("BUSL-1.1", "restricts"),
        ("CC-BY-NC-4.0", "restricts"),
        ("CC-BY-NC-SA-4.0", "restricts"),
        ("LicenseRef-Indic-Open-Model-License-1.0", "restricts"),
        ("MIT OR GPL-3.0", "ok"),
        ("Apache-2.0 AND GPL-2.0", "copyleft"),
        ("(MIT OR AGPL-3.0) AND LGPL-2.1-or-later", "copyleft"),
        ("LGPL-3.0-only", "copyleft"),
        ("MPL-2.0", "copyleft"),
        ("GPL-2.0 WITH Classpath-exception-2.0", "copyleft"),
        ("unknown", "unknown"),
        ("verify", "unknown"),
        ("", "unknown"),
        ("Some Custom Licence", "unknown"),
        ("MIT AND verify", "unknown"),
        ("AGPL-3.0 AND unknown", "restricts"),
        ("BSL-1.0", "ok"),  # the Boost licence, not Business Source
    ],
)
def test_flags(licence: str, flag: str) -> None:
    assert notices.classify(notices.normalise(licence)) == flag


@pytest.mark.parametrize(
    ("raw", "spdx"),
    [
        ("MIT License", "MIT"),
        ("Apache 2.0", "Apache-2.0"),
        ("Apache Software License", "Apache-2.0"),
        ("3-Clause BSD License", "BSD-3-Clause"),
        ("Mozilla Public License 2.0 (MPL 2.0)", "MPL-2.0"),
        ("MIT or Apache-2.0", "MIT OR Apache-2.0"),
        (None, "unknown"),
    ],
)
def test_normalise(raw: str | None, spdx: str) -> None:
    assert notices.normalise(raw) == spdx


def test_committed_file_is_up_to_date() -> None:
    assert notices.OUTPUT.read_text() == notices.render(), "run `make notices` and commit"


def test_indic_transcribe_needs_written_approval() -> None:
    text = notices.OUTPUT.read_text()
    attention = text.split("## Needs attention", 1)[1].split("\n## ", 1)[0]
    rows = [line for line in attention.splitlines() if "Indic-Transcribe" in line]
    assert len(rows) == 2  # core and flex
    for row in rows:
        assert row.startswith("| RESTRICTS SERVICE |")
        assert "Written approval" in row and "as a service" in row


def test_every_model_and_service_is_listed() -> None:
    text = notices.OUTPUT.read_text()
    for name in (
        "faster-whisper-large-v3-turbo",
        "pyannote",
        "wespeaker",
        "bge-m3",
        "Qwen2.5-7B-Instruct",
        "silero",
        "indic-conformer-600m",
        "Trelis/tara",
        "Trelis/tiron",
        "Claude Code CLI",
        "Sarvam",
    ):
        assert name in text, name
