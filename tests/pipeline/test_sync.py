"""Sync applies the sheet to Postgres: one transaction, every row kind handled."""

import pytest
from sqlalchemy import text
from sqlmodel import Session, select

from app.models import JobStatus, PipelineJob, SheetRow, SheetRowStatus as S, SyncRun
from app.pipeline import sync as sync_mod
from app.pipeline.sheet import SheetContractError
from app.pipeline.sync import SyncAlreadyRunning, run_sync
from tests.pipeline.conftest import csv_text, snapshot

STEPS = ["original.openlibrary"]


def sync(session, *rows, tab="0", dry_run=False):
    return run_sync(session, lambda: snapshot((tab, csv_text(*rows))), entry_steps=STEPS, dry_run=dry_run)


def row(session, sheet_id) -> SheetRow:
    session.expire_all()
    return session.get(SheetRow, sheet_id)


def jobs_of(session, sheet_id):
    session.expire_all()
    return session.exec(select(PipelineJob).where(PipelineJob.sheet_id == sheet_id).order_by(PipelineJob.id)).all()


A = ("N001", "Atomic Habits", "原子習慣", "FALSE")
B = ("N002", "Fish!", "", "FALSE")


def test_new_rows_are_pending_and_queued(session):
    result = sync(session, A, B)
    assert result.ok and result.counts["added"] == 2
    assert row(session, "N001").status == S.PENDING
    assert row(session, "N002").title_zh is None  # a blank 繁中書名 is fine
    assert [(j.step, j.status) for j in jobs_of(session, "N001")] == [("original.openlibrary", JobStatus.QUEUED)]


def test_new_disabled_row_is_not_queued(session):
    sync(session, ("N001", "A", "甲", "TRUE"))
    assert row(session, "N001").status == S.DISABLED
    assert jobs_of(session, "N001") == []


def test_unchanged_row_is_not_queued_again(session):
    sync(session, A)
    result = sync(session, A)
    assert result.counts["unchanged"] == 1 and result.counts["changed"] == 0
    assert len(jobs_of(session, "N001")) == 1


def test_spacing_only_edit_is_no_change(session):
    sync(session, A)
    result = sync(session, ("N001", "Atomic  Habits ", "原子習慣", "FALSE"))
    assert result.counts["changed"] == 0
    assert len(jobs_of(session, "N001")) == 1


def test_title_change_requeues_and_stales_old_work(session):
    sync(session, A)
    sync(session, ("N001", "Atomic Habits", "原子習慣（新版）", "FALSE"))
    jobs = jobs_of(session, "N001")
    assert [j.status for j in jobs] == [JobStatus.STALE, JobStatus.QUEUED]
    assert row(session, "N001").title_zh == "原子習慣（新版）"


def test_published_row_changed_goes_back_to_pending(session):
    sync(session, A)
    r = row(session, "N001"); r.status = S.PUBLISHED; session.add(r); session.commit()
    sync(session, ("N001", "Atomic Habits!", "原子習慣", "FALSE"))
    assert row(session, "N001").status == S.PENDING


def test_disable_then_re_enable_returns_to_prior_status(session):
    sync(session, A)
    r = row(session, "N001"); r.status = S.PUBLISHED; session.add(r); session.commit()
    assert sync(session, ("N001", "Atomic Habits", "原子習慣", "TRUE")).counts["disabled"] == 1
    assert row(session, "N001").status == S.DISABLED
    assert sync(session, A).counts["re_enabled"] == 1
    assert row(session, "N001").status == S.PUBLISHED


def test_changed_while_disabled_comes_back_pending(session):
    sync(session, ("N001", "A", "甲", "TRUE"))
    sync(session, ("N001", "A2", "甲", "TRUE"))
    assert row(session, "N001").status == S.DISABLED
    sync(session, ("N001", "A2", "甲", "FALSE"))
    assert row(session, "N001").status == S.PENDING
    assert [j.status for j in jobs_of(session, "N001")] == [JobStatus.QUEUED]


def test_missing_row_is_kept_then_comes_back(session):
    sync(session, A, B)
    assert sync(session, A).counts["missing"] == 1
    assert row(session, "N002").status == S.MISSING  # not deleted
    assert sync(session, A, B).counts["reappeared"] == 1
    assert row(session, "N002").status == S.PENDING


def test_same_chinese_title_on_two_ids_is_fine(session):
    result = sync(session, ("N103", "Becoming（青少年版）", "成為這樣的我", "FALSE"),
                  ("N159", "Becoming（成人版）", "成為這樣的我", "FALSE"))
    assert result.ok and result.counts["added"] == 2


def test_position_and_tab_follow_the_sheet(session):
    sync(session, A, B)
    sync(session, B, A)
    assert (row(session, "N001").position, row(session, "N002").position) == (2, 1)


def test_contract_error_writes_nothing_but_the_run_record(session):
    sync(session, A)

    def broken():
        e = SheetContractError("tab 0 row 2: error value '#REF!'")
        e.raw = {"0": "id,..."}
        raise e

    result = run_sync(session, broken, entry_steps=STEPS)
    assert not result.ok
    assert row(session, "N001").status == S.PENDING
    last = session.exec(select(SyncRun).order_by(SyncRun.id.desc())).first()
    assert (last.ok, last.error, last.raw_snapshot) == (False, "tab 0 row 2: error value '#REF!'", {"0": "id,..."})


def test_row_count_drop_stops_without_marking_missing(session):
    sync(session, *[(f"N{i:03}", f"Book {i}", "", "FALSE") for i in range(10)])
    result = sync(session, ("N000", "Book 0", "", "FALSE"))
    assert not result.ok and "under 50%" in result.error
    assert row(session, "N005").status == S.PENDING


def test_dry_run_writes_nothing(session):
    result = sync(session, A, dry_run=True)
    assert result.ok and result.counts["added"] == 1
    assert row(session, "N001") is None
    assert session.exec(select(SyncRun)).all() == []


def test_successful_run_keeps_raw_snapshot(session):
    sync(session, A)
    run = session.exec(select(SyncRun)).one()
    assert run.ok and run.total_rows == 1 and "Atomic Habits" in run.raw_snapshot["0"]


def test_error_midway_rolls_back_the_whole_sync(session, monkeypatch):
    calls = []

    def flaky_enqueue(*a, **kw):
        calls.append(1)
        if len(calls) == 2:
            raise RuntimeError("boom")

    monkeypatch.setattr(sync_mod.jobs, "enqueue", flaky_enqueue)
    result = sync(session, A, B)
    assert not result.ok and "boom" in result.error
    assert row(session, "N001") is None and row(session, "N002") is None


def test_second_sync_at_the_same_time_is_refused(pg):
    with Session(pg) as holder:
        holder.exec(text("SELECT pg_advisory_xact_lock(:k)"), params={"k": sync_mod._SYNC_LOCK_KEY})
        with Session(pg) as other, pytest.raises(SyncAlreadyRunning):
            sync(other, A)
        holder.rollback()
