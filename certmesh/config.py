from functools import lru_cache

from pydantic import model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

DEV_MASTER_KEY = "certmesh-development-only-master-key"


class Settings(BaseSettings):
    """All settings come from CERTMESH_* environment variables (or a local .env)."""

    model_config = SettingsConfigDict(env_prefix="CERTMESH_", env_file=".env", extra="ignore")

    env: str = "development"
    database_url: str = "postgresql://certmesh:certmesh@localhost:5432/certmesh"
    redis_url: str = "redis://localhost:6379/0"
    edge_url: str = "http://localhost:9000"

    # Access key required on every /api call. Optional in development only.
    api_key: str = ""
    # Encrypts the CA private key at rest.
    master_key: str = DEV_MASTER_KEY

    db_pool_size: int = 12
    cache_ttl_seconds: int = 60
    overview_ttl_seconds: int = 2

    worker_concurrency: int = 16
    job_lease_seconds: float = 30
    job_max_attempts: int = 6
    retry_base_seconds: float = 0.5
    retry_cap_seconds: float = 60
    shutdown_grace_seconds: float = 20

    scheduler_enabled: bool = True
    scheduler_interval_seconds: float = 5
    probe_interval_seconds: float = 20
    validation_interval_hours: float = 24
    job_retention_days: int = 7

    expiring_days: int = 30
    critical_days: int = 7
    auto_renew_days: int = 14

    edge_timeout_seconds: float = 3
    # Edge simulator: share of requests that fail at random, and added latency.
    edge_fault_rate: float = 0.04
    edge_latency_ms: int = 25

    @model_validator(mode="after")
    def _require_secrets(self):
        if self.env == "production":
            if len(self.api_key) < 24:
                raise ValueError("CERTMESH_API_KEY must be at least 24 characters in production")
            if self.master_key == DEV_MASTER_KEY or len(self.master_key) < 24:
                raise ValueError("CERTMESH_MASTER_KEY must be set to a private value in production")
        return self


@lru_cache
def get_settings() -> Settings:
    return Settings()
