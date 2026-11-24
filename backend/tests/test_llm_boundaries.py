"""Harness rules that are easy to break by accident, checked on the source:
only the gateway talks to the LLM, and prompts are not inline strings."""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SOURCES = [ROOT / "backend" / "src", ROOT / "worker" / "src"]
LLM_PACKAGE = ROOT / "backend" / "src" / "smriti_backend" / "llm"


def python_files() -> list[Path]:
    return [p for src in SOURCES for p in src.rglob("*.py") if LLM_PACKAGE not in p.parents]


def test_only_the_llm_package_uses_the_client() -> None:
    offenders = [
        str(path.relative_to(ROOT))
        for path in python_files()
        if re.search(
            r"llm\.client|OpenAICompatibleChat|chat/completions|llm\.claude_cli|ClaudeCliChat",
            path.read_text(),
        )
    ]
    assert offenders == [], "call the LLM through smriti_backend.llm.get_gateway()"


def test_no_inline_prompts() -> None:
    # A role/content message literal outside the registry is an inline prompt.
    pattern = re.compile(r"""["']role["']\s*:\s*["'](system|user|assistant)["']""")
    offenders = [
        str(path.relative_to(ROOT)) for path in python_files() if pattern.search(path.read_text())
    ]
    assert offenders == [], "put prompts in smriti_backend/llm/prompts as versioned templates"
