"""Sarvam as the reference (plan 10.27): agreement numbers, disagreement passages and
verdicts that survive a re-run. Synthetic drafts only."""

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from smriti_backend.metrics.evals import sanitize
from smriti_eval import sarvam_reference as sr
from smriti_eval.golden_import import DraftLine

NOW = datetime(2026, 12, 3, 10, 0, tzinfo=UTC)


def _draft(sample: Path, name: str, lines: list[tuple[int, int, str]], on_prem: bool) -> None:
    (sample / "drafts").mkdir(parents=True, exist_ok=True)
    data = {
        "name": name, "provider": name, "model": "m", "on_prem": on_prem,
        "produced": "2026-12-01", "notes": "",
        "lines": [{"track": "call", "start_ms": s, "end_ms": e, "speaker": "A", "text": t}
                  for s, e, t in lines],
    }  # fmt: skip
    (sample / "drafts" / f"{name}.json").write_text(json.dumps(data), encoding="utf-8")


@pytest.fixture
def root(tmp_path: Path) -> Path:
    sample = tmp_path / "c1"
    sample.mkdir()
    (sample / "meta.json").write_text(json.dumps({"id": "c1"}))
    _draft(
        sample,
        sr.REFERENCE,
        [(0, 4000, "hello sir the balance is low today"),
         (12000, 15000, "please send the form by friday evening")],
        on_prem=False,
    )  # fmt: skip
    _draft(
        sample,
        sr.INDIC,
        [(0, 4000, "hello sir the balance is low today"),
         (12000, 15000, "police end a farm bye fried evening")],
        on_prem=True,
    )  # fmt: skip
    # A sample without a Sarvam draft is not scored.
    other = tmp_path / "c2"
    other.mkdir()
    (other / "meta.json").write_text(json.dumps({"id": "c2"}))
    _draft(other, sr.INDIC, [(0, 1000, "words here")], on_prem=True)
    return tmp_path


def test_scores_agreement_with_sarvam_and_says_it_is_not_accuracy(root: Path) -> None:
    samples = sr.sample_dirs(root=root)
    assert [s.name for s in samples] == ["c1"]

    result = sr.score(samples)

    assert result["label"] == "agreement with Sarvam, not accuracy"
    indic = result["systems"][sr.INDIC]
    assert indic["calls"] == 1
    assert 0 < indic["wer_vs_sarvam"] < 1
    assert indic["sarvam_words"] == 14
    assert result["samples"][0]["id"] == f"c1:{sr.INDIC}"


def test_repeats_counts_a_decoder_loop() -> None:
    assert sr.repeats("a a a b c c") == 3


def test_passages_put_the_most_different_window_first() -> None:
    sarvam = [DraftLine("call", 0, 4000, "A", "same words in both of them"),
              DraftLine("call", 12000, 15000, "A", "please send the form by friday")]  # fmt: skip
    indic = [DraftLine("call", 0, 4000, "A", "same words in both of them"),
             DraftLine("call", 12000, 15000, "A", "police end a farm bye fried")]  # fmt: skip

    found = sr.passages(sarvam, indic)

    assert [(p.start_ms, p.end_ms) for p in found] == [(10000, 20000), (0, 10000)]
    assert found[0].disagreement > 0.2
    assert found[1].disagreement == 0.0
    assert found[0].id == "call-10000-20000"


def test_verdicts_are_kept_when_passages_are_computed_again(root: Path) -> None:
    out = sr.run(root=root, results_dir=root / "results", now=NOW)
    sample = root / "c1"
    passage = json.loads((sample / sr.DISAGREEMENTS_FILE).read_text())["passages"][0]

    judged = sr.judge(sample, passage["id"], "sarvam", "Tester (u@h)", NOW)
    assert judged["verdict"] == "sarvam"
    with pytest.raises(ValueError):
        sr.judge(sample, passage["id"], "maybe", "Tester", NOW)
    with pytest.raises(KeyError):
        sr.judge(sample, "call-1-2", "indic", "Tester", NOW)

    sr.run(root=root, results_dir=root / "results", now=NOW)
    again = json.loads((sample / sr.DISAGREEMENTS_FILE).read_text())["passages"]
    kept = next(p for p in again if p["id"] == passage["id"])
    assert (kept["verdict"], kept["judged_by"]) == ("sarvam", "Tester (u@h)")
    assert sr.verdict_counts([sample])["sarvam"] == 1

    # The result is a normal eval result (numbers only) for the dashboard.
    result = json.loads(out.read_text())
    clean = sanitize(result)
    assert clean["suite"] == "sarvam-reference"
    assert clean["sample_count"] == 1
    assert any(k.startswith(f"{sr.INDIC}.wer_vs_sarvam") for k in clean["totals"])
    assert "farm" not in json.dumps(result)  # no transcript text in results
