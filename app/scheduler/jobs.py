"""Scheduler pengingat hari kerja WIB dan retry outbox dengan backoff."""

from __future__ import annotations

import logging
from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.clock import Clock, combine_jakarta_utc, to_utc_naive, work_date_jakarta
from app.core.enums import OutboxStatus, ReminderKind
from app.core.models import (
    AttendanceRecord,
    Employee,
    NotificationOutbox,
    TelegramAccount,
    WorkCalendar,
)
from app.core.policy import AttendancePolicy

logger = logging.getLogger(__name__)


def is_workday(db: Session, target_date: datetime) -> bool:
    wdate = work_date_jakarta(target_date)
    override = db.execute(
        select(WorkCalendar).where(WorkCalendar.work_date == wdate)
    ).scalar_one_or_none()
    if override is not None:
        return override.is_workday
    return wdate.weekday() < 5


def queue_daily_reminders(
    db: Session,
    clock: Clock,
    policy: AttendancePolicy,
    *,
    kind: ReminderKind,
) -> int:
    """Antrekan pengingat 07.50 atau 16.50 WIB dengan deduplikasi dan tolak pengingat basi."""
    now_utc = clock.now_utc()
    if not is_workday(db, now_utc):
        return 0

    wdate = work_date_jakarta(now_utc)
    scheduled_time = (
        policy.reminder_check_in if kind == ReminderKind.CHECK_IN else policy.reminder_check_out
    )
    scheduled_utc = combine_jakarta_utc(wdate, scheduled_time)
    if (now_utc - scheduled_utc) > timedelta(minutes=policy.reminder_stale_after_minutes):
        logger.info("Pengingat %s dilewati karena basi.", kind.value)
        return 0

    rows = db.execute(
        select(Employee, TelegramAccount)
        .join(TelegramAccount, TelegramAccount.employee_id == Employee.id)
        .where(
            Employee.is_active.is_(True),
            TelegramAccount.is_verified.is_(True),
            TelegramAccount.telegram_user_id.is_not(None),
        )
    ).all()

    now_naive = to_utc_naive(now_utc)
    created = 0
    for emp, tg in rows:
        rec = db.execute(
            select(AttendanceRecord).where(
                AttendanceRecord.employee_id == emp.id,
                AttendanceRecord.work_date == wdate,
            )
        ).scalar_one_or_none()

        should_send = False
        message = ""
        if kind == ReminderKind.CHECK_IN and (rec is None or rec.check_in_utc is None):
            should_send = True
            message = "Pengingat: Anda belum melakukan Absen Masuk hari ini."
        elif (
            kind == ReminderKind.CHECK_OUT
            and rec is not None
            and rec.check_in_utc is not None
            and rec.check_out_utc is None
        ):
            should_send = True
            message = "Pengingat: Anda sudah Absen Masuk dan belum melakukan Absen Pulang."

        if not should_send:
            continue

        dedup_key = f"{kind.value}:{emp.id}:{wdate.isoformat()}"
        exists = db.execute(
            select(NotificationOutbox.id).where(NotificationOutbox.dedup_key == dedup_key)
        ).scalar_one_or_none()
        if exists is not None:
            continue

        db.add(
            NotificationOutbox(
                dedup_key=dedup_key,
                employee_id=emp.id,
                telegram_user_id=tg.telegram_user_id,
                kind=kind.value,
                message=message,
                status=OutboxStatus.PENDING.value,
                next_retry_utc=now_naive,
                created_at_utc=now_naive,
            )
        )
        db.flush()
        created += 1
    return created


def mark_outbox_failure(item: NotificationOutbox, clock: Clock, error: str) -> None:
    item.attempts += 1
    item.last_error = error[:255]
    if item.attempts >= item.max_attempts:
        item.status = OutboxStatus.FAILED.value
    else:
        backoff_sec = min(30 * (2 ** (item.attempts - 1)), 1800)
        item.next_retry_utc = to_utc_naive(clock.now_utc() + timedelta(seconds=backoff_sec))
