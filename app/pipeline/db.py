"""Postgres engine for the pipeline (the API's in-memory engine is separate)."""

from sqlalchemy import Engine
from sqlmodel import create_engine


def make_engine(url: str) -> Engine:
    if not url.startswith("postgresql"):
        raise ValueError("the pipeline needs Postgres (row locks, SKIP LOCKED, JSONB)")
    return create_engine(url, pool_pre_ping=True)
