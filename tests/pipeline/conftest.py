"""Pipeline tests run on a real Postgres (row locks, SKIP LOCKED, JSONB).

Set TEST_DATABASE_URL to a database used only for tests: every test empties it.
"""

import pytest
from sqlalchemy import text
from sqlmodel import Session, SQLModel

import app.models  # noqa: F401  -- registers tables
from app.core.config import settings
from app.pipeline.db import make_engine
from app.pipeline.sheet import Snapshot, parse_tab

HEADER = "id,英文書名,繁中書名,停用\n"


@pytest.fixture(scope="session")
def pg_engine():
    url = settings.TEST_DATABASE_URL
    if not url:
        pytest.skip("TEST_DATABASE_URL is not set")
    if url == settings.DATABASE_URL:
        pytest.fail("TEST_DATABASE_URL must not be DATABASE_URL: the tests empty it")
    engine = make_engine(url)
    SQLModel.metadata.drop_all(engine)
    SQLModel.metadata.create_all(engine)
    yield engine
    engine.dispose()


@pytest.fixture
def pg(pg_engine):
    with pg_engine.begin() as conn:
        conn.execute(text("TRUNCATE pipeline_job, sync_run, sheet_row, edition, work RESTART IDENTITY CASCADE"))
    return pg_engine


@pytest.fixture
def session(pg):
    with Session(pg) as s:
        yield s


def csv_text(*rows: tuple) -> str:
    """rows of (id, 英文書名, 繁中書名, 停用) → the CSV a tab exports."""
    lines = [HEADER.rstrip("\n")]
    for r in rows:
        lines.append(",".join(f'"{c}"' for c in r))
    return "\n".join(lines) + "\n"


def snapshot(*tabs: tuple[str, str]) -> Snapshot:
    """(tab, csv text) pairs → a Snapshot, as fetch_snapshot would build it."""
    snap = Snapshot()
    for tab, text_ in tabs:
        snap.raw[tab] = text_
        snap.rows.extend(parse_tab(tab, text_))
    return snap
