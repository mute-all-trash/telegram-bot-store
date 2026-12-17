import pytest
from pydantic import ValidationError

from app.core.config import Settings


def test_production_settings_reject_debug_mode() -> None:
    with pytest.raises(ValidationError, match="DEBUG must be false"):
        Settings(
            _env_file=None,
            app_env="production",
            debug=True,
            admin_token_secret="unique-production-secret-with-more-than-32-chars",
            database_url="postgresql+asyncpg://store:secret@db.internal:5432/store",
        )


def test_production_settings_reject_development_database_credentials() -> None:
    with pytest.raises(ValidationError, match="development database password"):
        Settings(
            _env_file=None,
            app_env="production",
            debug=False,
            admin_token_secret="unique-production-secret-with-more-than-32-chars",
            database_url="postgresql+asyncpg://store:store_dev_password@db.internal:5432/store",
        )


def test_production_settings_accept_explicit_secure_configuration() -> None:
    settings = Settings(
        _env_file=None,
        app_env="production",
        debug=False,
        admin_token_secret="unique-production-secret-with-more-than-32-chars",
        database_url="postgresql+asyncpg://store:strong-password@db.internal:5432/store",
    )

    assert settings.app_env == "production"
    assert settings.debug is False


@pytest.mark.parametrize("host", ["localhost", "127.0.0.1", "[::1]"])
def test_production_settings_reject_loopback_database_hosts(host: str) -> None:
    with pytest.raises(ValidationError, match="non-local database host"):
        Settings(
            _env_file=None,
            app_env="production",
            debug=False,
            admin_token_secret="unique-production-secret-with-more-than-32-chars",
            database_url=f"postgresql+asyncpg://store:secret@{host}:5432/store",
        )


def test_production_settings_reject_non_postgresql_database() -> None:
    with pytest.raises(ValidationError, match="must use PostgreSQL"):
        Settings(
            _env_file=None,
            app_env="production",
            debug=False,
            admin_token_secret="unique-production-secret-with-more-than-32-chars",
            database_url="sqlite:///production.db",
        )
