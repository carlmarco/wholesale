"""Database engine helpers. SQLAlchemy Core only; no ORM."""

from __future__ import annotations

from functools import lru_cache

from sqlalchemy import Engine, create_engine

from wholesaler.config import get_settings


@lru_cache(maxsize=4)
def get_engine(url: str | None = None) -> Engine:
    url = url or get_settings().database_url
    return create_engine(url, pool_pre_ping=True, future=True)
