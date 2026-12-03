"""The on-prem LLM relay (plan 10.24): the server's Ollama for the app's containers,
which cannot reach it.

App side, `RelayChat` (provider `ollama_relay`, on premises): a chat client behind the
gateway like any other, so every call still has its snapshot, the kill switch and the
budgets. It writes the call as an `llm_relay_requests` row, waits for the reply and
deletes the row (only the snapshot keeps the call). No relay alive (no claim within
LLM_RELAY_ALIVE_SECONDS): `RelayUnavailableError` at once (retryable: the job retries).

Host side, `serve` (`python -m smriti_worker llm-relay`, a user systemd service like
the Indic worker): claims calls over HTTPS with its service token (scope `llm`,
`/worker/llm/*`), runs each on the host's Ollama (LLM_BASE_URL) and sends back the
reply. It holds a call only while running it; nothing is written to disk.
"""

import logging
import time
import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session, sessionmaker

from smriti_backend.llm.client import ChatResult, LLMError, Message, OpenAICompatibleChat
from smriti_backend.llm.relay_models import LLMRelayRequest
from smriti_backend.remote_asr.models import SCOPE_LLM, ServiceToken
from smriti_backend.settings import Settings

logger = logging.getLogger(__name__)
PROVIDER = "ollama_relay"


class RelayUnavailableError(LLMError):
    """The relay is down or did not answer in time (retry later)."""


class RelayFailedError(LLMError):
    """The relay ran the call and Ollama failed (its error type only)."""


def relay_alive(db: Session, settings: Settings) -> bool:
    since = datetime.now(UTC) - timedelta(seconds=settings.llm_relay_alive_seconds)
    return bool(
        db.scalar(
            select(func.count())
            .select_from(ServiceToken)
            .where(
                ServiceToken.scope == SCOPE_LLM,
                ServiceToken.revoked_at.is_(None),
                ServiceToken.last_seen_at >= since,
            )
        )
    )


class RelayChat:
    provider = PROVIDER
    is_cloud = False

    def __init__(
        self,
        settings: Settings,
        sessions: sessionmaker[Session],
        model: str | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._settings = settings
        self._sessions = sessions
        self._sleep = sleep
        self.model_name = model or settings.llm_relay_model
        self.endpoint = "relay:host-ollama"
        self.params: dict[str, Any] = {
            "temperature": settings.llm_temperature,
            "response_format": {"type": "json_object"},
        }
        # Set by the gateway before each call, for the row's meeting (cascade).
        self.conversation_id: uuid.UUID | None = None
        self.purpose = ""

    def complete_json(self, messages: list[Message]) -> ChatResult:
        s = self._settings
        with self._sessions.begin() as db:
            if not relay_alive(db, s):
                raise RelayUnavailableError("the on-prem LLM relay is not running")
            row = LLMRelayRequest(
                conversation_id=self.conversation_id,
                purpose=self.purpose[:100],
                model=self.model_name,
                messages=[dict(m) for m in messages],
                params=self.params,
            )
            db.add(row)
            db.flush()
            rid = row.id
        deadline = time.monotonic() + s.llm_relay_timeout_seconds
        try:
            while True:
                with self._sessions() as db:
                    row = db.get(LLMRelayRequest, rid)
                    if row is None:  # its meeting was deleted meanwhile
                        raise RelayFailedError("the call was removed")
                    if row.status == "done":
                        return ChatResult(
                            row.reply or "",
                            prompt_tokens=row.prompt_tokens,
                            completion_tokens=row.completion_tokens,
                            finish_reason="stop",
                            model=row.reply_model,
                        )
                    if row.status == "failed":
                        raise RelayFailedError(row.error or "failed")
                if time.monotonic() > deadline:
                    raise RelayUnavailableError("the on-prem LLM relay did not answer in time")
                self._sleep(s.llm_relay_poll_seconds)
        finally:
            with self._sessions.begin() as db:
                db.execute(delete(LLMRelayRequest).where(LLMRelayRequest.id == rid))


# --- host side ---------------------------------------------------------------------


class RelayClient:
    """The relay's calls to the app (service token)."""

    def __init__(self, settings: Settings, transport: httpx.BaseTransport | None = None) -> None:
        token = settings.llm_relay_token.get_secret_value() if settings.llm_relay_token else ""
        if not token or not settings.llm_relay_app_url:
            raise SystemExit("LLM_RELAY_TOKEN and LLM_RELAY_APP_URL are needed")
        self._http = httpx.Client(
            base_url=settings.llm_relay_app_url.rstrip("/") + "/api/worker/llm/",
            headers={"Authorization": f"Bearer {token}"},
            timeout=60,
            transport=transport,
        )

    def claim(self) -> dict[str, Any] | None:
        r = self._http.post("claim")
        if r.status_code == 204:
            return None
        r.raise_for_status()
        return dict(r.json())

    def result(self, call: dict[str, Any], reply: ChatResult) -> None:
        self._http.post(
            f"requests/{call['id']}/result",
            json={
                "lease_token": call["lease_token"],
                "reply": reply.text,
                "model": reply.model,
                "prompt_tokens": reply.prompt_tokens,
                "completion_tokens": reply.completion_tokens,
            },
        ).raise_for_status()

    def fail(self, call: dict[str, Any], error: str) -> None:
        self._http.post(
            f"requests/{call['id']}/fail",
            json={"lease_token": call["lease_token"], "error": error},
        ).raise_for_status()


def run_call(call: dict[str, Any], settings: Settings, client: RelayClient) -> str:
    """One call on the host's Ollama; returns how it ended (no content logged)."""
    ollama = OpenAICompatibleChat(
        settings.model_copy(
            update={"llm_provider": "ollama", "llm_model": call["model"] or settings.llm_model}
        )
    )
    started = time.monotonic()
    try:
        reply = ollama.complete_json(call["messages"])
    except Exception as exc:  # noqa: BLE001 - reported by type only
        # The underlying cause (ConnectError, ReadTimeout) says more than the wrapper.
        kind = type(exc.__cause__ or exc).__name__
        client.fail(call, kind)
        return f"failed ({kind})"
    client.result(call, reply)
    return f"done in {time.monotonic() - started:.1f} s"


def serve(settings: Settings, once: bool = False) -> int:
    client = RelayClient(settings)
    logger.info("LLM relay ready: %s -> %s", settings.llm_relay_app_url, settings.llm_base_url)
    while True:
        try:
            call = client.claim()
        except httpx.HTTPError as exc:
            logger.warning("claim failed (%s); retrying", type(exc).__name__)
            call = None
        if call is not None:
            outcome = run_call(call, settings, client)
            logger.info("call %s (%s): %s", call["id"], call.get("purpose", ""), outcome)
        if once:
            return 0
        if call is None:
            time.sleep(settings.llm_relay_poll_seconds)
