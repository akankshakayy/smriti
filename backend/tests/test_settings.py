from typing import Any

import pytest
from pydantic import SecretStr, ValidationError

from smriti_backend.settings import Settings

SECRET = "x" * 40


def make(**overrides: object) -> Settings:
    values: dict[str, Any] = {
        "postgres_password": SecretStr("pw"),
        "jwt_secret": SecretStr(SECRET),
    }
    values.update(overrides)
    return Settings(_env_file=None, **values)  # type: ignore[call-arg]


def test_database_url_built_from_parts() -> None:
    settings = make(postgres_host="db", postgres_port=5433, postgres_db="mydb", postgres_user="me")

    assert settings.database_url == "postgresql+psycopg://me:pw@db:5433/mydb"


def test_secrets_are_masked_in_repr() -> None:
    settings = make(postgres_password=SecretStr("pg-secret"))

    assert "pg-secret" not in repr(settings)
    assert SECRET not in repr(settings)


def test_jwt_secret_must_be_long() -> None:
    with pytest.raises(ValidationError):
        make(jwt_secret=SecretStr("short"))


def test_placeholder_jwt_secret_rejected_in_prod() -> None:
    placeholder = SecretStr("change-me-to-a-long-random-secret-of-32-plus-chars")

    make(app_env="dev", jwt_secret=placeholder)  # fine for local dev
    with pytest.raises(ValidationError):
        make(app_env="prod", jwt_secret=placeholder)


def test_empty_asr_language_means_detect(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ASR_LANGUAGE", "")
    assert make().asr_language is None
    monkeypatch.setenv("ASR_LANGUAGE", "hi")
    assert make().asr_language == "hi"


def test_heartbeat_must_be_shorter_than_the_lease() -> None:
    import pytest
    from pydantic import ValidationError

    from smriti_backend.settings import Settings

    with pytest.raises(ValidationError, match="JOB_HEARTBEAT_SECONDS"):
        Settings(job_lease_seconds=30, job_heartbeat_seconds=30)
    assert Settings(job_lease_seconds=30, job_heartbeat_seconds=10).job_heartbeat_seconds == 10
