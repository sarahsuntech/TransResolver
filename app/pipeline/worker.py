"""Run queued jobs: claim one, run its step, store the outcome, repeat.

Stops at the job limit, when the queue is empty, or once the run has spent
PIPELINE_MAX_USD_PER_RUN; the rest waits for the next run.
"""

from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timezone

from sqlmodel import Session

from app.models import SheetRow
from app.pipeline import jobs
from app.pipeline.steps import Step, StepContext, StepError


@dataclass
class WorkReport:
    processed: int = 0
    spent_usd: float = 0.0
    outcomes: Counter = field(default_factory=Counter)  # (step, status) → count
    stopped_by: str = "queue empty"


def _now() -> datetime:
    return datetime.now(timezone.utc)


def run_worker(
    session_factory: Callable[[], Session],
    steps: dict[str, Step],
    *,
    limit: int,
    max_usd: float,
    max_attempts: int,
    now: Callable[[], datetime] = _now,
) -> WorkReport:
    report = WorkReport()
    while True:
        if report.processed >= limit:
            report.stopped_by = "job limit"
            break
        if report.spent_usd >= max_usd:
            report.stopped_by = "spending cap"
            break
        with session_factory() as session:
            job = jobs.claim(session, steps=list(steps), now=now())
            if job is None:
                break
            row = session.get(SheetRow, job.sheet_id)
            ctx = StepContext(row=row, prior=jobs.prior_results(session, job))
            session.expunge_all()  # the step runs outside any transaction
        step = steps[job.step]
        with session_factory() as session:
            try:
                outcome = step.run(ctx)
            except Exception as e:  # StepError, or a bug in the step: either way, retry then give up
                error = str(e) if isinstance(e, StepError) else f"{type(e).__name__}: {e}"
                status = jobs.fail(session, job.id, error=error, cost_usd=0.0, max_attempts=max_attempts, now=now())
                report.outcomes[(job.step, f"error→{status}")] += 1
            else:
                kept = jobs.complete(session, job.id, status=outcome.status, result=outcome.result,
                                     cost_usd=outcome.cost_usd, now=now())
                report.spent_usd += outcome.cost_usd
                report.outcomes[(job.step, outcome.status if kept else "stale")] += 1
        report.processed += 1
    return report
