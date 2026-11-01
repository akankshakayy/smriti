"""The prompt registry: every LLM prompt is a versioned template file here.

Layout: `prompts/<name>/v<version>.toml`, for example `summary.extract/v2.toml`:

    name = "summary.extract"
    version = 2
    description = "What it is for"

    [[messages]]
    role = "system"
    content = '''... ${language} ...'''

Placeholders use `${var}` (string.Template), so JSON braces in a prompt need no
escaping; `$$` is a literal dollar. A published version is never edited: change a
prompt by adding the next version, run the golden evaluations in /eval, then move
the caller's pinned version. Context blocks go inside explicit XML tags
(`<meeting_transcript>`, ...).
"""

import tomllib
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from string import Template

from smriti_backend.llm.client import Message

PROMPTS_DIR = Path(__file__).resolve().parent
ROLES = {"system", "user", "assistant"}


class PromptError(Exception):
    """A template is missing, malformed, or rendered with the wrong variables."""


@dataclass(frozen=True)
class RenderedPrompt:
    """The exact messages sent to the LLM, and the template they came from."""

    template_name: str
    template_version: int
    messages: list[Message]

    @property
    def template_ref(self) -> str:
        return f"{self.template_name}@{self.template_version}"


@dataclass(frozen=True)
class PromptTemplate:
    name: str
    version: int
    description: str
    messages: tuple[tuple[str, Template], ...]

    @property
    def variables(self) -> set[str]:
        return {name for _role, template in self.messages for name in template.get_identifiers()}

    def render(self, **values: str) -> RenderedPrompt:
        missing = self.variables - values.keys()
        extra = values.keys() - self.variables
        if missing or extra:
            raise PromptError(
                f"{self.name}@{self.version}: missing {sorted(missing)}, unexpected {sorted(extra)}"
            )
        return RenderedPrompt(
            self.name,
            self.version,
            [
                {"role": role, "content": template.substitute(values)}
                for role, template in self.messages
            ],
        )


def _load(path: Path) -> PromptTemplate:
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise PromptError(f"cannot read prompt {path}: {exc}") from exc
    name, version = data.get("name"), data.get("version")
    if name != path.parent.name or path.name != f"v{version}.toml":
        raise PromptError(f"{path}: name/version {name!r}@{version!r} do not match its path")
    messages = data.get("messages")
    if not isinstance(messages, list) or not messages:
        raise PromptError(f"{path}: no messages")
    parsed: list[tuple[str, Template]] = []
    for message in messages:
        role, content = message.get("role"), message.get("content")
        if role not in ROLES or not isinstance(content, str) or not content.strip():
            raise PromptError(f"{path}: bad message {message!r}")
        template = Template(content.strip())
        if not template.is_valid():
            raise PromptError(f"{path}: invalid placeholder in a {role} message")
        parsed.append((role, template))
    return PromptTemplate(name, version, str(data.get("description", "")), tuple(parsed))


@lru_cache
def get_prompt(name: str, version: int) -> PromptTemplate:
    """A pinned template version. Callers always name the exact version they use."""
    return _load(PROMPTS_DIR / name / f"v{version}.toml")


def all_prompts() -> list[PromptTemplate]:
    """Every template file in the registry (for checks and the operator console)."""
    return [_load(path) for path in sorted(PROMPTS_DIR.glob("*/v*.toml"))]
