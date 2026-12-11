"""Runtime configuration, read from environment variables (prefix ``WHOLESALE_``)."""

from __future__ import annotations

from enum import StrEnum
from functools import lru_cache
from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

REPO_ROOT = Path(__file__).resolve().parents[2]


class Mode(StrEnum):
    FIXTURES = "fixtures"
    LIVE = "live"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="WHOLESALE_", env_file=".env", extra="ignore")

    database_url: str = Field(
        default="postgresql+psycopg://wholesale:wholesale@localhost:5432/wholesale",
        description="SQLAlchemy URL of the pipeline database (psycopg 3 driver).",
    )
    fixtures_dir: Path = REPO_ROOT / "tests" / "fixtures" / "snapshots"

    # HTTP behaviour (live mode).
    http_timeout_s: float = 30.0
    http_max_attempts: int = 4
    http_backoff_base_s: float = 1.0
    page_size: int = 1000

    # Data quality thresholds.
    dq_min_volume_ratio: float = Field(
        default=0.5, description="Fail if a source returns < ratio * previous successful count."
    )
    dq_max_quarantine_ratio: float = Field(
        default=0.2,
        description="Fail if more than this share of a source's records is quarantined.",
    )

    # Spatial enrichment.
    proximity_radius_m: float = 402.336  # 0.25 statute miles

    socrata_app_token: str | None = None


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
