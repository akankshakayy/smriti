"""LLM_PROVIDER=claude_cli: the locally installed Claude Code, in headless mode.

A **cloud** model, so development only and only for CLOUD_ALLOWED_RECORDINGS
(CLAUDE.md rule 1): the gateway checks that before this client is called, and
the settings refuse claude_cli outside ENVIRONMENT=development.

One call = one `claude -p` process:

    claude -p --output-format json --no-session-persistence
           --tools "" --disallowedTools "mcp__*" --strict-mcp-config --setting-sources ""
           --model <LLM_CLAUDE_MODEL> --max-turns <LLM_CLAUDE_MAX_TURNS>
           --system-prompt <the template's system message>
           --json-schema <the reply schema of the template>      (structured output)

The prompt (the template's user message, exactly as the registry rendered it)
goes on stdin, so long meetings are not limited by the command-line length. No
tools, MCP servers, hooks, settings or project files: the model sees only the
prompt. It runs in an empty temporary directory, so no CLAUDE.md is loaded.

The reply is the JSON result object: `structured_output` (with --json-schema) or
`result`, `usage` (input, cache and output tokens), `modelUsage` (the exact
model), `total_cost_usd` (stored on the snapshot), `is_error`, `api_error_status`,
`subtype`. Failures become clear errors: not logged in, usage limit, timeout, Claude Code missing.
"""

import json
import os
import shutil
import subprocess
import tempfile
from collections.abc import Callable
from datetime import datetime
from typing import Any

from smriti_backend.llm.client import ChatResult, LLMConfigError, LLMError, Message
from smriti_backend.llm.usage_limit import reset_time
from smriti_backend.settings import Settings

Runner = Callable[..., subprocess.CompletedProcess[str]]

# Removed from Claude Code's environment with LLM_CLAUDE_AUTH=login, so a stale
# key in the shell cannot override the Claude Code login.
API_KEY_VARS = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN")


class ClaudeNotLoggedInError(LLMConfigError):
    """Claude Code has no valid login or key; a person must log in (`claude`, /login)."""


class ClaudeUsageLimitError(LLMError):
    """The Claude plan's usage or rate limit is reached; it resets later. `resets_at`
    is when (from Claude's message, plan 10.19), or None if it said no time; the
    runner then waits until then instead of using up the stage's attempts."""

    def __init__(self, message: str, resets_at: "datetime | None" = None) -> None:
        super().__init__(message)
        self.resets_at = resets_at


class ClaudeTimeoutError(LLMError):
    """Claude Code did not answer within LLM_CLAUDE_TIMEOUT_SECONDS (retryable)."""


def _int(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _contains(text: str, *needles: str) -> bool:
    low = text.lower()
    return any(n in low for n in needles)


def split_messages(messages: list[Message]) -> tuple[str, str]:
    """(system prompt, stdin) from the rendered messages. Templates have one system
    and one user message; any other turns are kept in order, labelled."""
    system = "\n\n".join(m["content"] for m in messages if m["role"] == "system")
    rest = [m for m in messages if m["role"] != "system"]
    if len(rest) == 1 and rest[0]["role"] == "user":
        return system, rest[0]["content"]
    return system, "\n\n".join(f"[{m['role']}]\n{m['content']}" for m in rest)


class ClaudeCliChat:
    provider = "claude_cli"
    is_cloud = True
    supports_json_schema = True

    def __init__(self, settings: Settings, runner: Runner = subprocess.run) -> None:
        self._settings = settings
        self._run = runner
        self.model_name = settings.llm_claude_model
        command = settings.llm_claude_command
        self.endpoint = f"claude-cli:{shutil.which(command) or command}"
        self.params: dict[str, Any] = {
            "max_turns": settings.llm_claude_max_turns,
            "timeout_seconds": settings.llm_claude_timeout_seconds,
            "tools": "none",
            "auth": settings.llm_claude_auth,
        }

    def command(self, system: str, json_schema: dict[str, Any] | None) -> list[str]:
        s = self._settings
        cmd = [
            s.llm_claude_command,
            "-p",
            "--output-format", "json",
            "--no-session-persistence",
            "--tools", "",
            "--disallowedTools", "mcp__*",
            "--strict-mcp-config",
            "--setting-sources", "",
            "--model", s.llm_claude_model,
            "--max-turns", str(s.llm_claude_max_turns),
        ]  # fmt: skip
        if system:
            cmd += ["--system-prompt", system]
        if json_schema is not None:
            cmd += ["--json-schema", json.dumps(json_schema, separators=(",", ":"))]
        return cmd

    def _env(self) -> dict[str, str]:
        env = dict(os.environ)
        if self._settings.llm_claude_auth == "login":
            for var in API_KEY_VARS:
                env.pop(var, None)
        return env

    def complete_json(
        self, messages: list[Message], json_schema: dict[str, Any] | None = None
    ) -> ChatResult:
        system, prompt = split_messages(messages)
        cmd = self.command(system, json_schema)
        timeout = self._settings.llm_claude_timeout_seconds
        try:
            with tempfile.TemporaryDirectory(prefix="smriti-claude-") as empty:
                done = self._run(
                    cmd,
                    input=prompt,
                    capture_output=True,
                    text=True,
                    timeout=timeout,
                    cwd=empty,
                    env=self._env(),
                    check=False,
                )
        except FileNotFoundError as exc:
            raise LLMConfigError(
                f"Claude Code not found ({self._settings.llm_claude_command!r}): install it "
                "or set LLM_CLAUDE_COMMAND"
            ) from exc
        except subprocess.TimeoutExpired as exc:
            raise ClaudeTimeoutError(
                f"Claude Code did not answer within {timeout:.0f} s (LLM_CLAUDE_TIMEOUT_SECONDS)"
            ) from exc
        return self._parse(done, json_schema is not None)

    def _parse(self, done: subprocess.CompletedProcess[str], structured: bool) -> ChatResult:
        data = _result_object(done.stdout)
        stderr = (done.stderr or "").strip()
        if data is None:
            detail = stderr or (done.stdout or "").strip() or f"exit code {done.returncode}"
            if _contains(detail, "not logged in", "please run /login", "invalid api key"):
                raise ClaudeNotLoggedInError(_not_logged_in(detail))
            raise LLMError(f"Claude Code gave no JSON result: {detail[:500]}")
        message = str(data.get("result") or "")
        status, kind = data.get("api_error_status"), str(data.get("api_error_type") or "")
        subtype = str(data.get("subtype") or "")
        if data.get("is_error") or done.returncode != 0:
            if (
                status == 401
                or kind == "authentication_error"
                or _contains(message, "not logged in", "/login", "invalid api key")
            ):
                raise ClaudeNotLoggedInError(_not_logged_in(message))
            if (
                status == 429
                or kind == "rate_limit_error"
                or _contains(message, "usage limit", "limit reached", "rate limit")
            ):
                raise ClaudeUsageLimitError(
                    f"Claude usage limit reached; try again after it resets: {message[:300]}",
                    resets_at=reset_time(message),
                )
            if subtype == "error_max_turns":
                raise LLMError(
                    "Claude Code stopped at LLM_CLAUDE_MAX_TURNS before replying "
                    f"({self._settings.llm_claude_max_turns})"
                )
            if isinstance(status, int) and 400 <= status < 500 and status != 408:
                raise LLMConfigError(f"Claude rejected the request ({status}): {message[:300]}")
            raise LLMError(
                f"Claude Code failed ({subtype or 'error'}"
                f"{f', HTTP {status}' if status else ''}): {(message or stderr)[:300]}"
            )
        if structured:
            if data.get("structured_output") is None:
                raise LLMError(
                    "Claude Code returned no structured output (the model declined or "
                    f"could not match the schema): {message[:300]}"
                )
            text = json.dumps(data["structured_output"], ensure_ascii=False)
        else:
            text = message
        usage = data.get("usage") if isinstance(data.get("usage"), dict) else {}
        parts = [
            _int(usage.get(k))
            for k in ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")
        ]
        prompt_tokens = sum(p for p in parts if p is not None) if any(parts) else None
        models = data.get("modelUsage")
        model = next(iter(models), None) if isinstance(models, dict) and models else None
        return ChatResult(
            text=text,
            prompt_tokens=prompt_tokens,
            completion_tokens=_int(usage.get("output_tokens")),
            finish_reason=str(data.get("terminal_reason") or data.get("stop_reason") or "")[:50]
            or None,
            model=model,
            cost_usd=_float(data.get("total_cost_usd")),
        )


def _float(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return float(value) if value >= 0 else None


def _not_logged_in(detail: str) -> str:
    return (
        "Claude Code is not logged in (or its key is invalid): run `claude` and /login, "
        f"check `claude auth status`, or set LLM_CLAUDE_AUTH. Detail: {detail[:200]}"
    )


def _result_object(stdout: str | None) -> dict[str, Any] | None:
    """The JSON result object on stdout (Claude Code may print notices before it)."""
    try:
        whole = json.loads(stdout or "")
        if isinstance(whole, dict):
            return whole
    except ValueError:
        pass
    for line in reversed((stdout or "").strip().splitlines()):
        line = line.strip()
        if line.startswith("{"):
            try:
                data = json.loads(line)
            except ValueError:
                continue
            if isinstance(data, dict):
                return data
    return None
