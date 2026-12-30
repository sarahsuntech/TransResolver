from datetime import datetime, timezone
from typing import Optional

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB
from sqlmodel import Field, Relationship, SQLModel


class Work(SQLModel, table=True):
    """An abstract literary work — the 'original' book.

    One Work can have many Editions across different languages and publishers.
    e.g. Work='The Checklist Manifesto' → Editions=[檢查表, 清單革命].
    """

    id: Optional[int] = Field(default=None, primary_key=True)
    original_title: str
    original_author: str
    original_language: str  # ISO-ish: "en", "ja", "fr", etc.
    original_isbn: Optional[str] = None  # public-domain books may have no canonical ISBN
    amazon_url: Optional[str] = None

    editions: list["Edition"] = Relationship(back_populates="work")


class Edition(SQLModel, table=True):
    """A specific published instance of a Work in a given language/market.

    Includes the Traditional Chinese translations sold in Taiwan, but the
    schema is language-neutral so any language edition can be stored.
    work_id is nullable: newly ingested zh-TW translations start unresolved.
    """

    id: Optional[int] = Field(default=None, primary_key=True)
    language: str = Field(index=True)  # "zh-TW", "en", "ja", "fr" ...
    title: str = Field(index=True)  # indexed: resolver queries by this with LIKE
    author: str
    isbn: Optional[str] = None
    booktw_url: Optional[str] = None
    work_id: Optional[int] = Field(default=None, foreign_key="work.id")

    work: Optional[Work] = Relationship(back_populates="editions")


# --- Sheet → Postgres pipeline -------------------------------------------------
#
# The public Google Sheet is the only source of which books are listed; these
# tables are written only by app/pipeline. Postgres is the to-do list: each
# SheetRow's status says where the book is, and PipelineJob rows are the work
# a worker claims, so nobody looks books up by hand.


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


# JSON on Postgres is JSONB; plain JSON elsewhere so SQLite test schemas build.
_JSON = sa.JSON().with_variant(JSONB(), "postgresql")


class SheetRowStatus:
    PENDING = "pending"  # new or changed in the sheet: needs filling in
    VERIFYING = "verifying"  # filled in, waiting for the checks
    PUBLISHED = "published"  # passed the checks, shown on the site
    REJECTED = "rejected"  # failed the checks; listed in the run report
    DISABLED = "disabled"  # 停用=TRUE in the sheet: hidden from the site
    MISSING = "missing"  # gone from the sheet: kept, never deleted


class SheetRow(SQLModel, table=True):
    """One row of the public sheet, keyed by the sheet's own id (e.g. N001)."""

    __tablename__ = "sheet_row"

    sheet_id: str = Field(primary_key=True)
    tab: str  # which tab (gid) the row came from
    position: int  # 1-based order in its tab: the list is sorted by difficulty
    title_en: str
    title_zh: Optional[str] = None  # blank in the sheet for some books
    disabled: bool = False
    content_hash: str  # fingerprint of the normalized titles
    status: str = Field(default=SheetRowStatus.PENDING, index=True)
    # Status to return to when a disabled row is re-enabled or a missing row reappears.
    prior_status: Optional[str] = None
    first_seen_at: datetime = Field(default_factory=_utcnow, sa_type=sa.DateTime(timezone=True))
    last_seen_at: datetime = Field(default_factory=_utcnow, sa_type=sa.DateTime(timezone=True))
    changed_at: datetime = Field(default_factory=_utcnow, sa_type=sa.DateTime(timezone=True))


class SyncRun(SQLModel, table=True):
    """One sync of the sheet: its outcome, counts, and the raw CSV it read."""

    __tablename__ = "sync_run"

    id: Optional[int] = Field(default=None, primary_key=True)
    started_at: datetime = Field(default_factory=_utcnow, sa_type=sa.DateTime(timezone=True))
    finished_at: Optional[datetime] = Field(default=None, sa_type=sa.DateTime(timezone=True))
    ok: bool = False
    total_rows: int = 0
    counts: dict = Field(default_factory=dict, sa_type=_JSON)
    error: Optional[str] = None
    # The CSV text of every tab exactly as downloaded, for audit and replay.
    raw_snapshot: dict = Field(default_factory=dict, sa_type=_JSON)


class JobStatus:
    QUEUED = "queued"
    RUNNING = "running"
    DONE = "done"
    NOT_FOUND = "not_found"  # the source answered, but has nothing for this book
    FAILED = "failed"  # gave up after PIPELINE_MAX_ATTEMPTS
    STALE = "stale"  # the sheet row changed after the job was queued


class PipelineJob(SQLModel, table=True):
    """One step for one version of one sheet row (e.g. Open Library lookup).

    Unique per (sheet_id, step, content_hash): a step done for a version is
    never redone; editing the row's titles changes the hash and queues it anew.
    """

    __tablename__ = "pipeline_job"
    __table_args__ = (
        sa.UniqueConstraint("sheet_id", "step", "content_hash", name="uq_pipeline_job_version"),
        sa.Index("ix_pipeline_job_claim", "status", "step", "next_attempt_at"),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    sheet_id: str = Field(foreign_key="sheet_row.sheet_id", index=True)
    step: str
    content_hash: str
    status: str = Field(default=JobStatus.QUEUED)
    attempts: int = 0
    next_attempt_at: datetime = Field(default_factory=_utcnow, sa_type=sa.DateTime(timezone=True))
    locked_at: Optional[datetime] = Field(default=None, sa_type=sa.DateTime(timezone=True))
    result: Optional[dict] = Field(default=None, sa_type=_JSON)
    error: Optional[str] = None
    cost_usd: float = 0.0
    created_at: datetime = Field(default_factory=_utcnow, sa_type=sa.DateTime(timezone=True))
    finished_at: Optional[datetime] = Field(default=None, sa_type=sa.DateTime(timezone=True))
