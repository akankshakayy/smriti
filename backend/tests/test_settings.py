from pydantic import SecretStr

from smriti_backend.settings import Settings


def test_database_url_built_from_parts() -> None:
    settings = Settings(
        _env_file=None,  # type: ignore[call-arg]
        postgres_host="db",
        postgres_port=5433,
        postgres_db="mydb",
        postgres_user="me",
        postgres_password=SecretStr("pw"),
    )

    assert settings.database_url == "postgresql+psycopg://me:pw@db:5433/mydb"


def test_secrets_are_masked_in_repr() -> None:
    settings = Settings(
        _env_file=None,  # type: ignore[call-arg]
        postgres_password=SecretStr("pg-secret"),
    )

    assert "pg-secret" not in repr(settings)
