"""Application configuration.

Tenant auth is intentionally minimal (static bearer tokens mapped to a
tenant id). In production this would be an identity provider / API-key
service, but the data model and every query are already tenant-scoped, so
swapping the auth source is isolated to this module and ``auth.py``.
"""
from __future__ import annotations

import json
from datetime import date
from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="QUILLON_", env_file=".env")

    # Where the SQLite file lives. Override with QUILLON_DATABASE_URL.
    database_url: str = "sqlite:///./data/quillon.db"

    # Staleness horizon (days) used by the priority score.
    stale_contact_days: int = 60

    # Measure-year deadline (see deadline.py). Leave the dates unset in
    # production: as-of is then today in the plan's timezone, and the measure
    # year ends on 31 December of that year.
    as_of_date: date | None = None
    measure_year_end: date | None = None
    plan_timezone: str = "America/New_York"
    deadline_boost_enabled: bool = True

    # Today's 20 only: hold members whose export opt-out is blank until
    # compliance decides what a blank means.
    hold_blank_opt_out: bool = True

    # Ingest queue (see jobs.py). The lease must outlast the longest job.
    queue_worker_enabled: bool = True
    queue_max_attempts: int = 5
    queue_max_depth: int = 100  # unfinished jobs per tenant
    queue_backoff_base_s: float = 2
    queue_backoff_max_s: float = 300
    queue_lease_s: float = 300
    queue_poll_s: float = 1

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
