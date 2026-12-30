"""sheet pipeline tables; drop the unused candidatelink experiment

Revision ID: 0007_sheet_pipeline
Revises: 0006_edition_booktw_url
Create Date: 2026-12-30

Adds sheet_row, sync_run and pipeline_job for the Sheet → Postgres pipeline.
Drops candidatelink (0002/0004) and edition.source_language (0003): the code
stopped using them when the experimental lookups were removed.

Note: the archived pgvector experiment (tag archive/sprint-e-pgvector) has its
own "0007_pgvector" revision. A database migrated by that branch cannot run
this chain; use a fresh database.
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0007_sheet_pipeline"
down_revision = "0006_edition_booktw_url"
branch_labels = None
depends_on = None

_TS = sa.DateTime(timezone=True)


def upgrade() -> None:
    op.drop_index("ix_candidatelink_edition_id", table_name="candidatelink")
    op.drop_table("candidatelink")
    op.drop_column("edition", "source_language")

    op.create_table(
        "sheet_row",
        sa.Column("sheet_id", sa.String(), primary_key=True),
        sa.Column("tab", sa.String(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("title_en", sa.String(), nullable=False),
        sa.Column("title_zh", sa.String(), nullable=True),
        sa.Column("disabled", sa.Boolean(), nullable=False),
        sa.Column("content_hash", sa.String(), nullable=False),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("prior_status", sa.String(), nullable=True),
        sa.Column("first_seen_at", _TS, nullable=False),
        sa.Column("last_seen_at", _TS, nullable=False),
        sa.Column("changed_at", _TS, nullable=False),
    )
    op.create_index("ix_sheet_row_status", "sheet_row", ["status"])

    op.create_table(
        "sync_run",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("started_at", _TS, nullable=False),
        sa.Column("finished_at", _TS, nullable=True),
        sa.Column("ok", sa.Boolean(), nullable=False),
        sa.Column("total_rows", sa.Integer(), nullable=False),
        sa.Column("counts", postgresql.JSONB(), nullable=False),
        sa.Column("error", sa.String(), nullable=True),
        sa.Column("raw_snapshot", postgresql.JSONB(), nullable=False),
    )

    op.create_table(
        "pipeline_job",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("sheet_id", sa.String(), sa.ForeignKey("sheet_row.sheet_id"), nullable=False),
        sa.Column("step", sa.String(), nullable=False),
        sa.Column("content_hash", sa.String(), nullable=False),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("next_attempt_at", _TS, nullable=False),
        sa.Column("locked_at", _TS, nullable=True),
        sa.Column("result", postgresql.JSONB(), nullable=True),
        sa.Column("error", sa.String(), nullable=True),
        sa.Column("cost_usd", sa.Float(), nullable=False),
        sa.Column("created_at", _TS, nullable=False),
        sa.Column("finished_at", _TS, nullable=True),
        sa.UniqueConstraint("sheet_id", "step", "content_hash", name="uq_pipeline_job_version"),
    )
    op.create_index("ix_pipeline_job_sheet_id", "pipeline_job", ["sheet_id"])
    op.create_index("ix_pipeline_job_claim", "pipeline_job", ["status", "step", "next_attempt_at"])


def downgrade() -> None:
    op.drop_table("pipeline_job")
    op.drop_table("sync_run")
    op.drop_index("ix_sheet_row_status", table_name="sheet_row")
    op.drop_table("sheet_row")

    op.add_column("edition", sa.Column("source_language", sa.String(), nullable=True))
    op.create_table(
        "candidatelink",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("edition_id", sa.Integer(), nullable=False),
        sa.Column("confidence", sa.Float(), nullable=False),
        sa.Column("evidence_json", sa.Text(), nullable=False),
        sa.Column("source", sa.String(), nullable=False),
        sa.Column("external_id", sa.String(), nullable=True),
        sa.Column("candidate_title", sa.String(), nullable=False),
        sa.Column("candidate_author", sa.String(), nullable=False),
        sa.Column("candidate_language", sa.String(), nullable=True),
        sa.Column("candidate_year", sa.Integer(), nullable=True),
        sa.Column("candidate_isbn", sa.String(), nullable=True),
        sa.Column("rank", sa.Integer(), nullable=True),
        sa.Column("is_best", sa.Boolean(), nullable=False, server_default="false"),
        sa.Column("user_rating", sa.Integer(), nullable=True),
        sa.ForeignKeyConstraint(["edition_id"], ["edition.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_candidatelink_edition_id", "candidatelink", ["edition_id"])
