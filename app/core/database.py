from collections.abc import Generator
from pathlib import Path

from sqlalchemy import Engine
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine

import app.models  # noqa: F401  -- registers tables
from app.core.config import settings
from app.services import loader


def build_books_engine(csv_path: Path) -> Engine:
    """An in-memory SQLite DB holding the official book list.

    The list is small and read-only, so it is loaded once at startup instead of
    living in Postgres. StaticPool keeps the one in-memory connection alive and
    shared; the API only reads, so sharing it across requests is safe.
    """
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    SQLModel.metadata.create_all(engine)
    with Session(engine) as session:
        loader.load_books(session, str(csv_path))
    return engine


engine = build_books_engine(settings.BOOKS_CSV)


def get_session() -> Generator[Session, None, None]:
    with Session(engine) as session:
        yield session
