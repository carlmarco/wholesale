"""Load and execute the packaged SQL models.

Convention: one statement per ``;`` at end of line, no ``$$`` bodies (functions live in
migrations). Statements are executed in order on the caller's connection, so the caller
owns the transaction boundary.
"""

from __future__ import annotations

import re
from importlib import resources
from typing import Any

from sqlalchemy import Connection, text

_SPLIT = re.compile(r";[ \t]*(?:--[^\n]*)?\n")


def load(name: str) -> str:
    return resources.files("wholesaler.sql").joinpath(name).read_text(encoding="utf-8")


def statements(sql: str) -> list[str]:
    parts = _SPLIT.split(sql + "\n")
    out = []
    for part in parts:
        body = "\n".join(
            line for line in part.splitlines() if not line.strip().startswith("--")
        ).strip()
        if body:
            out.append(body)
    return out


def execute(conn: Connection, name: str, params: dict[str, Any]) -> list[int]:
    """Run every statement of ``name``; return their rowcounts."""
    counts = []
    for stmt in statements(load(name)):
        counts.append(conn.execute(text(stmt), params).rowcount)
    return counts
