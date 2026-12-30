"""Command line for the pipeline.

    uv run python -m app.pipeline sync [--dry-run]   read the public sheet into Postgres
    uv run python -m app.pipeline work [--limit N]   run queued jobs
    uv run python -m app.pipeline run                sync, then work
    uv run python -m app.pipeline status             where every book is
    uv run python -m app.pipeline redo <sheet_id>    run every step of one book again
"""

import argparse
import sys
from collections import Counter
from datetime import datetime, timezone

from sqlalchemy import func
from sqlmodel import Session, desc, select

from app.core.config import settings
from app.models import PipelineJob, SheetRow, SyncRun
from app.pipeline import jobs
from app.pipeline.db import make_engine
from app.pipeline.sheet import fetch_snapshot, http_fetch
from app.pipeline.steps import openlibrary
from app.pipeline.sync import SyncAlreadyRunning, run_sync
from app.pipeline.worker import run_worker

# Steps queued for every new or changed book, in order. Later rounds add
# Gemini (fill in), Claude (verify) and publish.
ENTRY_STEPS = [openlibrary.NAME]


def _steps() -> dict:
    return {openlibrary.NAME: openlibrary.OpenLibraryStep(openlibrary.make_client(settings.PIPELINE_HTTP_USER_AGENT))}


def cmd_sync(engine, dry_run: bool) -> int:
    fetch = http_fetch(settings.PIPELINE_HTTP_USER_AGENT)
    with Session(engine) as session:
        try:
            result = run_sync(
                session, lambda: fetch_snapshot(settings.sheet_csv_url_list, fetch),
                entry_steps=ENTRY_STEPS, dry_run=dry_run,
            )
        except SyncAlreadyRunning as e:
            print(f"sync: {e}")
            return 1
    label = "sync (dry run, nothing written)" if dry_run else "sync"
    if not result.ok:
        print(f"{label}: STOPPED, nothing changed: {result.error}")
        return 1
    counts = ", ".join(f"{k} {v}" for k, v in sorted(result.counts.items()) if v)
    print(f"{label}: {result.total_rows} rows; {counts}")
    return 0


def cmd_work(engine, limit: int) -> int:
    report = run_worker(
        lambda: Session(engine), _steps(), limit=limit,
        max_usd=settings.PIPELINE_MAX_USD_PER_RUN, max_attempts=settings.PIPELINE_MAX_ATTEMPTS,
    )
    print(f"work: {report.processed} jobs, ${report.spent_usd:.2f}, stopped: {report.stopped_by}")
    for (step, status), n in sorted(report.outcomes.items()):
        print(f"  {step}: {status} {n}")
    return 0


def cmd_status(engine) -> int:
    with Session(engine) as session:
        rows = Counter(dict(session.exec(select(SheetRow.status, func.count()).group_by(SheetRow.status)).all()))
        job_counts = session.exec(
            select(PipelineJob.step, PipelineJob.status, func.count()).group_by(PipelineJob.step, PipelineJob.status)
        ).all()
        last = session.exec(select(SyncRun).order_by(desc(SyncRun.started_at)).limit(1)).first()
    print("books: " + (", ".join(f"{k} {v}" for k, v in sorted(rows.items())) or "none"))
    for step, status, n in sorted(job_counts):
        print(f"  {step}: {status} {n}")
    if last:
        outcome = "ok" if last.ok else f"STOPPED: {last.error}"
        print(f"last sync: {last.started_at.astimezone(timezone.utc):%Y-%m-%d %H:%M} UTC, {last.total_rows} rows, {outcome}")
    return 0


def cmd_redo(engine, sheet_id: str) -> int:
    with Session(engine) as session:
        try:
            n = jobs.redo(session, sheet_id, now=datetime.now(timezone.utc))
        except KeyError:
            print(f"redo: no sheet row {sheet_id}")
            return 1
    print(f"redo: {sheet_id}, {n} jobs queued again")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.pipeline", description="Sheet → Postgres pipeline")
    sub = parser.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("sync", help="read the public sheet into Postgres")
    p.add_argument("--dry-run", action="store_true", help="report what would change, write nothing")
    p = sub.add_parser("work", help="run queued jobs")
    p.add_argument("--limit", type=int, default=settings.PIPELINE_BATCH_SIZE)
    p = sub.add_parser("run", help="sync, then work")
    p.add_argument("--limit", type=int, default=settings.PIPELINE_BATCH_SIZE)
    sub.add_parser("status", help="where every book is")
    p = sub.add_parser("redo", help="run every step of one book again")
    p.add_argument("sheet_id")
    args = parser.parse_args(argv)

    engine = make_engine(settings.DATABASE_URL)
    if args.cmd == "sync":
        return cmd_sync(engine, args.dry_run)
    if args.cmd == "work":
        return cmd_work(engine, args.limit)
    if args.cmd == "run":
        return cmd_sync(engine, False) or cmd_work(engine, args.limit)
    if args.cmd == "status":
        return cmd_status(engine)
    return cmd_redo(engine, args.sheet_id)


if __name__ == "__main__":
    sys.exit(main())
