from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="INVOICEIQ_", env_file=".env", extra="ignore")

    database_url: str = "sqlite:///invoiceiq.db"
    data_dir: str = "data"
    api_key: str | None = None  # if set, required as X-API-Key (except /healthz, /metrics)
    max_upload_bytes: int = 10_000_000

    # storage: "local" or "s3" (MinIO or any S3-compatible)
    storage_backend: str = "local"
    s3_endpoint: str | None = None
    s3_bucket: str = "invoiceiq"
    s3_access_key: str | None = None
    s3_secret_key: str | None = None
    encryption_key: str | None = None  # Fernet key; else generated into data_dir/.fernet

    # model adapter: "stub" (deterministic, offline) or "openai" (OpenAI-compatible HTTP)
    model_backend: str = "stub"
    llm_base_url: str = "https://api.openai.com/v1"
    llm_api_key: str | None = None
    llm_model: str = "gpt-4o-mini"
    max_repairs: int = 2

    # routing
    approve_threshold: float = 0.85

    # queue / worker
    lease_seconds: int = 60
    max_attempts: int = 3
    poll_interval: float = 0.5
    metrics_port: int = 9100

    # webhooks
    webhook_max_attempts: int = 6
    webhook_backoff_base: float = 2.0
    webhook_timeout: float = 5.0

    # privacy
    retention_days: int = 90


@lru_cache
def get_settings() -> Settings:
    return Settings()
