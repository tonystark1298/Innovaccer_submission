"""Application configuration.

Tenant auth is intentionally minimal (static bearer tokens mapped to a
tenant id). In production this would be an identity provider / API-key
service, but the data model and every query are already tenant-scoped, so
swapping the auth source is isolated to this module and ``auth.py``.
"""
from __future__ import annotations

import json
from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="QUILLON_", env_file=".env")

    # Where the SQLite file lives. Override with QUILLON_DATABASE_URL.
    database_url: str = "sqlite:///./data/quillon.db"

    # Staleness horizon (days) used by the priority score.
    stale_contact_days: int = 60

    # JSON mapping of bearer token -> tenant id. Override with
    # QUILLON_TENANT_TOKENS. Defaults provide two demo tenants so the
    # multi-tenant isolation is exercisable out of the box.
    tenant_tokens_json: str = json.dumps(
        {
            "quillon-dev-token": "quillon",
            "prairie-star-token": "prairie_star",
        }
    )

    @property
    def tenant_tokens(self) -> dict[str, str]:
        return json.loads(self.tenant_tokens_json)


@lru_cache
def get_settings() -> Settings:
    return Settings()
