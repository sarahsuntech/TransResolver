"""The worker runs jobs until the limit, the spending cap, or an empty queue."""

from sqlmodel import Session, select

from app.models import JobStatus, PipelineJob
from app.pipeline.steps import StepError, StepOutcome
from app.pipeline.sync import run_sync
from app.pipeline.worker import run_worker
from tests.pipeline.conftest import csv_text, snapshot

STEP = "original.openlibrary"


class FakeStep:
    name = STEP

    def __init__(self, cost=0.0, error=None):
        self.cost, self.error, self.seen = cost, error, []

    def run(self, ctx):
        self.seen.append(ctx.row.sheet_id)
        if self.error:
            raise self.error
        return StepOutcome(JobStatus.DONE, {"title": ctx.row.title_en}, self.cost)


def seed(pg, n):
    with Session(pg) as s:
        rows = [(f"N{i:03}", f"Book {i}", "", "FALSE") for i in range(n)]
        assert run_sync(s, lambda: snapshot(("0", csv_text(*rows))), entry_steps=[STEP]).ok


def work(pg, step, limit=10, max_usd=5.0):
    return run_worker(lambda: Session(pg), {STEP: step}, limit=limit, max_usd=max_usd, max_attempts=3)


def statuses(pg):
    with Session(pg) as s:
        return [j.status for j in s.exec(select(PipelineJob).order_by(PipelineJob.id)).all()]


def test_runs_every_queued_job_then_stops(pg):
    seed(pg, 3)
    step = FakeStep()
    report = work(pg, step)
    assert (report.processed, report.stopped_by, step.seen) == (3, "queue empty", ["N000", "N001", "N002"])
    assert statuses(pg) == [JobStatus.DONE] * 3


def test_stops_at_the_job_limit(pg):
    seed(pg, 3)
    report = work(pg, FakeStep(), limit=2)
    assert report.stopped_by == "job limit" and statuses(pg).count(JobStatus.QUEUED) == 1


def test_stops_at_the_spending_cap(pg):
    seed(pg, 5)
    report = work(pg, FakeStep(cost=2.0), max_usd=5.0)
    assert (report.processed, report.stopped_by) == (3, "spending cap")  # $6 spent after 3; the rest waits
    assert statuses(pg).count(JobStatus.QUEUED) == 2


def test_step_error_is_retried_later(pg):
    seed(pg, 1)
    report = work(pg, FakeStep(error=StepError("429")))
    assert report.outcomes[(STEP, "error→queued")] == 1
    assert statuses(pg) == [JobStatus.QUEUED]


def test_a_bug_in_a_step_does_not_crash_the_worker(pg):
    seed(pg, 2)
    report = work(pg, FakeStep(error=KeyError("oops")))
    assert report.processed == 2
    with Session(pg) as s:
        assert all("KeyError" in j.error for j in s.exec(select(PipelineJob)).all())
