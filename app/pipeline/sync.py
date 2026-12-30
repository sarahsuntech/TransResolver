"""Apply a sheet snapshot to Postgres in one transaction, and queue the work.

Per row (see PLAN.md, Sprint G):
  new id                  → pending (disabled if 停用=TRUE); queue the entry steps
  titles changed          → back to pending, even if it was published (the site
                            keeps the published data until the new version passes)
  停用 FALSE → TRUE        → disabled; remembers the status to return to
  停用 TRUE → FALSE        → back to that status
  gone from the sheet     → missing; kept, never deleted
  back in the sheet       → back to the status it had
Every run is recorded in sync_run with the CSV exactly as downloaded.
"""

from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timezone

from sqlalchemy import text
from sqlmodel import Session, desc, select

from app.models import SheetRow, SheetRowStatus, SyncRun
from app.pipeline import jobs
from app.pipeline.normalize import content_hash
from app.pipeline.sheet import SheetContractError, Snapshot

# Stop when a sync sees fewer than this share of the rows the last good sync saw:
# a broken formula or permission usually empties the public sheet, and that
# must not mark every book missing.
MIN_ROW_RATIO = 0.5
# pg_try_advisory_xact_lock key shared by every sync.
_SYNC_LOCK_KEY = 7_204_001


class SyncAlreadyRunning(Exception):
    pass


@dataclass
class SyncResult:
    ok: bool
    counts: Counter = field(default_factory=Counter)
    total_rows: int = 0
    error: str | None = None
    dry_run: bool = False


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _back_to(row: SheetRow) -> None:
    row.status = row.prior_status or SheetRowStatus.PENDING
    row.prior_status = None


def _apply(session: Session, snap: Snapshot, entry_steps: list[str], now: datetime) -> Counter:
    counts: Counter = Counter()
    existing = {r.sheet_id: r for r in session.exec(select(SheetRow).with_for_update()).all()}
    seen: set[str] = set()
    for data in snap.rows:
        seen.add(data.sheet_id)
        h = content_hash(data.title_en, data.title_zh)
        row = existing.get(data.sheet_id)
        if row is None:
            row = SheetRow(
                sheet_id=data.sheet_id, tab=data.tab, position=data.position,
                title_en=data.title_en, title_zh=data.title_zh, disabled=data.disabled,
                content_hash=h, first_seen_at=now, last_seen_at=now, changed_at=now,
                status=SheetRowStatus.DISABLED if data.disabled else SheetRowStatus.PENDING,
                prior_status=SheetRowStatus.PENDING if data.disabled else None,
            )
            session.add(row)
            session.flush()
            counts["added"] += 1
        else:
            if row.status == SheetRowStatus.MISSING:
                _back_to(row)
                counts["reappeared"] += 1
            if h != row.content_hash:
                row.title_en, row.title_zh, row.content_hash, row.changed_at = data.title_en, data.title_zh, h, now
                if row.status == SheetRowStatus.DISABLED:
                    row.prior_status = SheetRowStatus.PENDING
                else:
                    row.status = SheetRowStatus.PENDING
                counts["changed"] += 1
            else:
                # Same fingerprint: keep the stored spelling in step with the sheet.
                row.title_en, row.title_zh = data.title_en, data.title_zh
            if data.disabled and row.status != SheetRowStatus.DISABLED:
                row.prior_status, row.status = row.status, SheetRowStatus.DISABLED
                counts["disabled"] += 1
            elif not data.disabled and row.status == SheetRowStatus.DISABLED:
                _back_to(row)
                counts["re_enabled"] += 1
            row.disabled, row.tab, row.position, row.last_seen_at = data.disabled, data.tab, data.position, now
            session.add(row)
        if row.status == SheetRowStatus.PENDING:
            jobs.enqueue(session, row.sheet_id, row.content_hash, entry_steps)
    for sheet_id, row in existing.items():
        if sheet_id not in seen and row.status != SheetRowStatus.MISSING:
            row.prior_status, row.status = row.status, SheetRowStatus.MISSING
            session.add(row)
            counts["missing"] += 1
    counts["unchanged"] = len(snap.rows) - counts["added"] - counts["changed"]
    return counts


def _record(session: Session, *, started: datetime, result: SyncResult, raw: dict) -> None:
    session.add(SyncRun(
        started_at=started, finished_at=_now(), ok=result.ok, total_rows=result.total_rows,
        counts=dict(result.counts), error=result.error, raw_snapshot=raw,
    ))


def run_sync(session: Session, fetch_snapshot, *, entry_steps: list[str], dry_run: bool = False) -> SyncResult:
    """Fetch, check and apply the sheet. A dry run reports what would change and writes nothing."""
    started = _now()
    try:
        snap = fetch_snapshot()
    except SheetContractError as e:
        result = SyncResult(ok=False, error=str(e), dry_run=dry_run)
        if not dry_run:
            _record(session, started=started, result=result, raw=getattr(e, "raw", {}))
            session.commit()
        return result

    if not session.exec(text("SELECT pg_try_advisory_xact_lock(:k)"), params={"k": _SYNC_LOCK_KEY}).one()[0]:
        session.rollback()
        raise SyncAlreadyRunning("another sync is running")

    result = SyncResult(ok=True, total_rows=len(snap.rows), dry_run=dry_run)
    last_ok = session.exec(
        select(SyncRun).where(SyncRun.ok).order_by(desc(SyncRun.started_at)).limit(1)
    ).first()
    if last_ok and len(snap.rows) < last_ok.total_rows * MIN_ROW_RATIO:
        result.ok = False
        result.error = (
            f"the sheet has {len(snap.rows)} rows, under {MIN_ROW_RATIO:.0%} of the last good sync "
            f"({last_ok.total_rows}); stopping so books are not marked missing by mistake"
        )
    else:
        try:
            result.counts = _apply(session, snap, entry_steps, started)
        except Exception as e:
            session.rollback()
            result.ok, result.error = False, f"{type(e).__name__}: {e}"

    if dry_run:
        session.rollback()
        return result
    if not result.ok:
        session.rollback()  # nothing from this run is kept but its record
    _record(session, started=started, result=result, raw=snap.raw)
    session.commit()
    return result
