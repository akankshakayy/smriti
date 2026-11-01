"""The prompt registry: every template file is valid, and rendering is strict."""

from pathlib import Path

import pytest

from smriti_backend.llm.prompts import PROMPTS_DIR, PromptError, _load, all_prompts, get_prompt


def test_every_registered_template_is_valid() -> None:
    prompts = all_prompts()
    assert {(p.name, p.version) for p in prompts} >= {("summary.extract", 2), ("summary.merge", 2)}
    files = sorted(PROMPTS_DIR.glob("*/*.toml"))
    assert len(files) == len(prompts)  # no stray files outside the v<N>.toml scheme
    for prompt in prompts:
        assert prompt.description, f"{prompt.name}@{prompt.version} needs a description"


def test_render_fills_placeholders_and_keeps_json_braces() -> None:
    rendered = get_prompt("summary.extract", 2).render(
        max_points="8", language="English", transcript="[S1] 00:00:01 Speaker 1, mic: Namaste"
    )

    assert rendered.template_ref == "summary.extract@2"
    system, user = rendered.messages
    assert system["role"] == "system" and '"summary":      [{"text"' in system["content"]
    assert "at most 8" in system["content"] and "${" not in system["content"]
    assert user == {
        "role": "user",
        "content": "<meeting_transcript>\n[S1] 00:00:01 Speaker 1, mic: Namaste\n"
        "</meeting_transcript>",
    }


def test_render_rejects_missing_and_unexpected_values() -> None:
    template = get_prompt("summary.merge", 2)
    with pytest.raises(PromptError, match="missing"):
        template.render(max_points="8", language="English")
    with pytest.raises(PromptError, match="unexpected"):
        template.render(max_points="8", language="English", points="x", extra="y")


def test_values_are_not_reinterpreted_as_placeholders() -> None:
    rendered = get_prompt("summary.merge", 2).render(
        max_points="8", language="English", points="[P1] costs $$5 and ${language}"
    )
    assert "[P1] costs $$5 and ${language}" in rendered.messages[1]["content"]


def test_unknown_version_is_an_error() -> None:
    with pytest.raises(PromptError):
        get_prompt("summary.extract", 999)


HEADER = 'name = "demo"\nversion = 1\n[[messages]]\n'


@pytest.mark.parametrize(
    ("filename", "body", "error"),
    [
        ("v1.toml", 'name = "other"\nversion = 1\n', "do not match"),
        ("v2.toml", 'name = "demo"\nversion = 1\n', "do not match"),
        ("v1.toml", 'name = "demo"\nversion = 1\n', "no messages"),
        ("v1.toml", HEADER + 'role = "robot"\ncontent = "x"\n', "bad message"),
        ("v1.toml", HEADER + 'role = "user"\ncontent = "cost $5"\n', "invalid placeholder"),
        ("v1.toml", "not toml [", "cannot read"),
    ],
)  # fmt: skip
def test_malformed_templates_are_rejected(
    tmp_path: Path, filename: str, body: str, error: str
) -> None:
    path = tmp_path / "demo" / filename
    path.parent.mkdir()
    path.write_text(body)
    with pytest.raises(PromptError, match=error):
        _load(path)
