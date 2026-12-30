"""The Postgres job queue: claim order, no double claims, retries, stale results."""

from datetime import datetime, timedelta, timezone

from sqlmodel import Session, select

from app.models import JobStatus, PipelineJob, SheetRow, SheetRowStatus as S
from app.pipeline import jobs
from app.pipeline.sync import run_sync
from tests.pipeline.conftest import csv_text, snapshot

STEP = "original.openlibrary"
# Jobs are queued at the real clock; the test clock runs an hour ahead of it.
NOW = datetime.now(timezone.utc).replace(microsecond=0) + timedelta(hours=1)


def seed(session, *rows, tab="0"):
    assert run_sync(session, lambda: snapshot((tab, csv_text(*rows))), entry_steps=[STEP]).ok


def job_of(session, sheet_id) -> PipelineJob:
    session.expire_all()
    return session.exec(select(PipelineJob).where(PipelineJob.sheet_id == sheet_id).order_by(PipelineJob.id.desc())).first()


def test_claims_easiest_book_first(session):
    seed(session, ("N002", "B", "", "FALSE"), ("N001", "A", "", "FALSE"))
    assert jobs.claim(session, steps=[STEP], now=NOW).sheet_id == "N002"  # first row of the tab


def test_two_workers_never_take_the_same_job(pg):
    with Session(pg) as s:
        seed(s, ("N001", "A", "", "FALSE"), ("N002", "B", "", "FALSE"))
    with Session(pg) as w1, Session(pg) as w2:
        stmt = (select(PipelineJob).where(PipelineJob.status == JobStatus.QUEUED)
                .order_by(PipelineJob.id).limit(1).with_for_update(skip_locked=True))
        held = w1.exec(stmt).first()  # worker 1 is mid-claim, row locked
        other = jobs.claim(w2, steps=[STEP], now=NOW)
        assert other is not None and other.id != held.id
        w1.rollback()


def test_disabled_and_missing_books_are_not_claimed(session):
    seed(session, ("N001", "A", "", "FALSE"), ("N002", "B", "", "FALSE"))
    for sid, status in (("N001", S.DISABLED), ("N002", S.MISSING)):
        r = session.get(SheetRow, sid); r.status = status; session.add(r)
    session.commit()
    assert jobs.claim(session, steps=[STEP], now=NOW) is None


def test_claim_counts_the_attempt_and_locks(session):
    seed(session, ("N001", "A", "", "FALSE"))
    job = jobs.claim(session, steps=[STEP], now=NOW)
    assert (job.status, job.attempts, job.locked_at) == (JobStatus.RUNNING, 1, NOW)
    assert jobs.claim(session, steps=[STEP], now=NOW) is None  # taken


def test_crashed_job_is_reclaimed_later(session):
    seed(session, ("N001", "A", "", "FALSE"))
    jobs.claim(session, steps=[STEP], now=NOW)
    assert jobs.claim(session, steps=[STEP], now=NOW + timedelta(minutes=5)) is None
    again = jobs.claim(session, steps=[STEP], now=NOW + timedelta(minutes=16))
    assert again is not None and again.attempts == 2


def test_complete_stores_the_result(session):
    seed(session, ("N001", "A", "", "FALSE"))
    job = jobs.claim(session, steps=[STEP], now=NOW)
    assert jobs.complete(session, job.id, status=JobStatus.DONE, result={"x": 1}, cost_usd=0.02, now=NOW)
    j = job_of(session, "N001")
    assert (j.status, j.result, j.cost_usd, j.finished_at) == (JobStatus.DONE, {"x": 1}, 0.02, NOW)


def test_result_is_dropped_if_the_sheet_changed_meanwhile(pg):
    with Session(pg) as s:
        seed(s, ("N001", "A", "", "FALSE"))
        job = jobs.claim(s, steps=[STEP], now=NOW)
    with Session(pg) as s:  # the sheet is edited while the step runs
        seed(s, ("N001", "A edited", "", "FALSE"))
    with Session(pg) as s:
        assert not jobs.complete(s, job.id, status=JobStatus.DONE, result={"x": 1}, cost_usd=0, now=NOW)
        stale = s.get(PipelineJob, job.id)
        assert (stale.status, stale.result) == (JobStatus.STALE, None)


def test_failure_retries_with_backoff_then_gives_up(session):
    seed(session, ("N001", "A", "", "FALSE"))
    t = NOW
    for attempt in (1, 2):
        job = jobs.claim(session, steps=[STEP], now=t)
        assert jobs.fail(session, job.id, error="429", cost_usd=0, max_attempts=3, now=t) == JobStatus.QUEUED
        assert job_of(session, "N001").next_attempt_at == t + timedelta(minutes=2 ** attempt)
        assert jobs.claim(session, steps=[STEP], now=t) is None  # not before the backoff
        t += timedelta(minutes=2 ** attempt)
    job = jobs.claim(session, steps=[STEP], now=t)
    assert jobs.fail(session, job.id, error="429", cost_usd=0, max_attempts=3, now=t) == JobStatus.FAILED
    assert job_of(session, "N001").error == "429"


def test_redo_requeues_the_current_version(session):
    seed(session, ("N001", "A", "", "FALSE"))
    job = jobs.claim(session, steps=[STEP], now=NOW)
    jobs.complete(session, job.id, status=JobStatus.DONE, result={"x": 1}, cost_usd=0, now=NOW)
    r = session.get(SheetRow, "N001"); r.status = S.PUBLISHED; session.add(r); session.commit()
    assert jobs.redo(session, "N001", now=NOW) == 1
    j = job_of(session, "N001")
    assert (j.status, j.attempts, j.result) == (JobStatus.QUEUED, 0, None)
    assert session.get(SheetRow, "N001").status == S.PENDING


def test_prior_results_only_from_the_same_version(session):
    seed(session, ("N001", "A", "", "FALSE"))
    jobs.enqueue(session, "N001", session.get(SheetRow, "N001").content_hash, ["original.gemini"])
    session.commit()
    gemini = session.exec(select(PipelineJob).where(PipelineJob.step == "original.gemini")).one()
    gemini.status, gemini.result = JobStatus.DONE, {"original_author": "James Clear"}
    session.add(gemini); session.commit()
    ol = jobs.claim(session, steps=[STEP], now=NOW)
    assert jobs.prior_results(session, ol) == {"original.gemini": {"original_author": "James Clear"}}
