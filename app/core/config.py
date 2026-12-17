from functools import lru_cache

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.engine import make_url

from app.core.currencies import SUPPORTED_CURRENCIES

WEAK_ADMIN_SECRET_PREFIXES = ("dev-only", "change-this")
DEVELOPMENT_ENVIRONMENTS = {"development", "test"}


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    app_name: str = "Telegram Bot Store"
    app_env: str = "development"
    debug: bool = False
    db_echo: bool = False
    log_level: str = "INFO"

    database_url: str = Field(
        default="postgresql+asyncpg://store:store_dev_password@localhost:5432/store"
    )
    redis_url: str = "redis://localhost:6379/0"

    bot_mode: str = "polling"
    bot_token: str = ""
    telegram_payment_provider_token: str = ""
    payment_currency: str = "EUR"
    payment_spool_path: str = "data/payment-spool.jsonl"
    payment_worker_interval_seconds: float = Field(default=2.0, gt=0, le=60)
    payment_worker_batch_size: int = Field(default=20, ge=1, le=500)
    payment_worker_max_attempts: int = Field(default=8, ge=1, le=50)
    payment_worker_stale_seconds: int = Field(default=300, ge=30, le=3600)

    admin_token_secret: str = "dev-only-change-this-admin-token-secret"
    admin_access_token_minutes: int = Field(default=30, ge=5, le=1440)
    admin_bootstrap_email: str = ""
    admin_bootstrap_password: str = ""
    admin_bootstrap_name: str = "Store Owner"
    cors_origins: str = ""
    admin_login_max_attempts: int = Field(default=10, ge=1, le=1000)
    admin_login_ip_max_attempts: int = Field(default=30, ge=1, le=10000)
    admin_login_window_seconds: int = Field(default=900, ge=60, le=86400)

    @field_validator("payment_currency")
    @classmethod
    def validate_payment_currency(cls, value: str) -> str:
        normalized = value.strip().upper()
        if normalized not in SUPPORTED_CURRENCIES:
            supported = ", ".join(sorted(SUPPORTED_CURRENCIES))
            raise ValueError(
                f"PAYMENT_CURRENCY must be one of: {supported}; got {value!r}."
            )
        return normalized

    @property
    def cors_origin_list(self) -> list[str]:
        return [origin.strip() for origin in self.cors_origins.split(",") if origin.strip()]

    @model_validator(mode="after")
    def validate_admin_security(self) -> "Settings":
        if self.app_env.lower() in DEVELOPMENT_ENVIRONMENTS:
            return self
        if len(self.admin_token_secret) < 32 or self.admin_token_secret.startswith(
            WEAK_ADMIN_SECRET_PREFIXES
        ):
            raise ValueError(
                "ADMIN_TOKEN_SECRET must be a unique secret of at least 32 characters "
                "outside development and test."
            )
        if self.app_env.lower() in {"production", "prod"}:
            if self.debug:
                raise ValueError("DEBUG must be false in production.")
            try:
                database_url = make_url(self.database_url)
            except Exception as exc:
                raise ValueError(
                    "DATABASE_URL must be a valid PostgreSQL URL in production."
                ) from exc
            if not database_url.drivername.startswith("postgresql"):
                raise ValueError("DATABASE_URL must use PostgreSQL in production.")
            host = (database_url.host or "").strip("[]").lower()
            if not host or host in {"localhost", "127.0.0.1", "::1"}:
                raise ValueError(
                    "DATABASE_URL must point to a non-local database host in production."
                )
            if database_url.password == "store_dev_password":
                raise ValueError(
                    "DATABASE_URL must not use the development database password in production."
                )
        return self


@lru_cache
def get_settings() -> Settings:
    return Settings()


settings = get_settings()
