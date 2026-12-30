"""The job queue, kept in Postgres: enqueue, claim, complete, fail.

A job is one step for one version (content_hash) of one sheet row. Workers
claim jobs with FOR UPDATE SKIP LOCKED, so two workers never take the same
job, and each claim is committed at once so a crash leaves a job "running"
that is reclaimed after RECLAIM_AFTER.
"""

from datetime import datetime, timedelta

from sqlalchemy import and_, or_, update
from sqlalchemy.dialects.postgresql import insert
from sqlmodel import Session, col, select

from app.models import JobStatus, PipelineJob, SheetRow, SheetRowStatus

RECLAIM_AFTER = timedelta(minutes=15)


def enqueue(session: Session, sheet_id: str, content_hash: str, steps: list[str]) -> None:
    """Queue each step for this version; a step already queued or done is left alone."""
    if not steps:
        return
    session.exec(
        insert(PipelineJob)
        .values([{
            "sheet_id": sheet_id, "step": step, "content_hash": content_hash,
            "status": JobStatus.QUEUED, "attempts": 0, "cost_usd": 0.0,
        } for step in steps])
        .on_conflict_do_nothing(constraint="uq_pipeline_job_version")
    )
    # Work queued for an older version of the row is no longer wanted.
    session.exec(
        update(PipelineJob)
        .where(
            PipelineJob.sheet_id == sheet_id,
            PipelineJob.content_hash != content_hash,
            col(PipelineJob.status).in_([JobStatus.QUEUED, JobStatus.RUNNING]),
        )
        .values(status=JobStatus.STALE)
    )


def claim(session: Session, *, steps: list[str], now: datetime) -> PipelineJob | None:
    """Take the next runnable job, easiest book first, and commit the claim."""
    stmt = (
        select(PipelineJob)
        .join(SheetRow, SheetRow.sheet_id == PipelineJob.sheet_id)
        .where(
            col(PipelineJob.step).in_(steps),
            PipelineJob.content_hash == SheetRow.content_hash,
            col(SheetRow.status).not_in([SheetRowStatus.DISABLED, SheetRowStatus.MISSING]),
            or_(
                and_(PipelineJob.status == JobStatus.QUEUED, PipelineJob.next_attempt_at <= now),
                and_(PipelineJob.status == JobStatus.RUNNING, PipelineJob.locked_at < now - RECLAIM_AFTER),
            ),
        )
        .order_by(SheetRow.tab, SheetRow.position, PipelineJob.id)
        .limit(1)
        .with_for_update(of=PipelineJob, skip_locked=True)
    )
    job = session.exec(stmt).first()
    if job is None:
        session.rollback()
        return None
    job.status = JobStatus.RUNNING
    job.locked_at = now
    job.attempts += 1
    session.add(job)
    session.commit()
    session.refresh(job)
    return job


def _still_current(session: Session, job: PipelineJob) -> bool:
    """Lock the row and check the sheet has not changed since the job was queued."""
    row = session.exec(
        select(SheetRow).where(SheetRow.sheet_id == job.sheet_id).with_for_update()
    ).one()
    return row.content_hash == job.content_hash


def complete(session: Session, job_id: int, *, status: str, result: dict, cost_usd: float, now: datetime) -> bool:
    """Store a finished step. Returns False (and marks it stale) if the row changed meanwhile."""
    job = session.get(PipelineJob, job_id, with_for_update=True)
    current = _still_current(session, job)
    job.status = status if current else JobStatus.STALE
    job.result = result if current else None
    job.cost_usd += cost_usd
    job.error = None
    job.finished_at = now
    session.add(job)
    session.commit()
    return current


def fail(session: Session, job_id: int, *, error: str, cost_usd: float, max_attempts: int, now: datetime) -> str:
    """Record a failed attempt: retry later with backoff, or give up after max_attempts."""
    job = session.get(PipelineJob, job_id, with_for_update=True)
    job.error = error[:2000]
    job.cost_usd += cost_usd
    if job.attempts >= max_attempts:
        job.status = JobStatus.FAILED
        job.finished_at = now
    else:
        job.status = JobStatus.QUEUED
        job.next_attempt_at = now + timedelta(minutes=2 ** job.attempts)
    session.add(job)
    session.commit()
    return job.status


def prior_results(session: Session, job: PipelineJob) -> dict[str, dict]:
    """Results of the row's other finished steps for the same version, by step."""
    done = session.exec(
        select(PipelineJob).where(
            PipelineJob.sheet_id == job.sheet_id,
            PipelineJob.content_hash == job.content_hash,
            PipelineJob.status == JobStatus.DONE,
            PipelineJob.id != job.id,
        )
    ).all()
    return {j.step: j.result or {} for j in done}


def redo(session: Session, sheet_id: str, *, now: datetime) -> int:
    """Queue every step of the row's current version again. Returns jobs requeued."""
    row = session.get(SheetRow, sheet_id, with_for_update=True)
    if row is None:
        raise KeyError(sheet_id)
    jobs = session.exec(
        select(PipelineJob).where(PipelineJob.sheet_id == sheet_id, PipelineJob.content_hash == row.content_hash)
    ).all()
    for job in jobs:
        job.status, job.attempts, job.result, job.error = JobStatus.QUEUED, 0, None, None
        job.next_attempt_at, job.locked_at, job.finished_at = now, None, None
        session.add(job)
    if row.status not in (SheetRowStatus.DISABLED, SheetRowStatus.MISSING):
        row.status = SheetRowStatus.PENDING
        session.add(row)
    session.commit()
    return len(jobs)
