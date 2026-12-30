"""Pipeline steps. Each step fills in or checks some fields of one sheet row.

A step's run() gets a StepContext and returns a StepOutcome, or raises
StepError for a failure worth retrying (network, rate limit, bad response).
"""

from dataclasses import dataclass, field
from typing import Protocol

from app.models import JobStatus, SheetRow


class StepError(Exception):
    """A failed attempt; the job is retried later, up to PIPELINE_MAX_ATTEMPTS."""


@dataclass
class StepContext:
    row: SheetRow
    prior: dict[str, dict] = field(default_factory=dict)  # other steps' results, by step


@dataclass
class StepOutcome:
    status: str  # JobStatus.DONE or JobStatus.NOT_FOUND
    result: dict
    cost_usd: float = 0.0


class Step(Protocol):
    name: str

    def run(self, ctx: StepContext) -> StepOutcome: ...


__all__ = ["JobStatus", "Step", "StepContext", "StepError", "StepOutcome"]
