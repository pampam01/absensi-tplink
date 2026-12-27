from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time

from app.core.clock import combine_jakarta_utc, to_jakarta
from app.core.config import Settings
from app.core.enums import AttendanceStatus


@dataclass(frozen=True, slots=True)
class AttendancePolicy:
    """Konfigurasi kebijakan kehadiran & lembur (asumsi awal, konfirmasi perusahaan wajib)."""

    work_start: time = time(8, 0, 0)
    work_end: time = time(17, 0, 0)
    overtime_cutoff: time = time(21, 0, 0)
    overtime_max_minutes: int = 240
    reminder_check_in: time = time(7, 50, 0)
    reminder_check_out: time = time(16, 50, 0)
    reminder_stale_after_minutes: int = 20
    # Keputusan kebijakan yang perlu dikonfirmasi sebelum produksi:
    # batas inklusif tepat 08:00:00 (tepat waktu) dan 21:00:00 (sah),
    # pembulatan menit lembur ke bawah (floor), hari kerja Senin-Jumat.
    check_in_inclusive: bool = True
    overtime_cutoff_inclusive: bool = True
    overtime_request_before_work_end: bool = True
    approval_before_check_out: bool = True

    @classmethod
    def from_settings(cls, settings: Settings) -> AttendancePolicy:
        return cls(
            work_start=settings.work_start_time,
            work_end=settings.work_end_time,
            overtime_cutoff=settings.overtime_cutoff_time,
            overtime_max_minutes=settings.overtime_max_minutes,
            reminder_check_in=settings.reminder_check_in_time,
            reminder_check_out=settings.reminder_check_out_time,
            reminder_stale_after_minutes=settings.reminder_stale_after_minutes,
        )


def classify_check_in(
    event_utc: datetime, work_date: date, policy: AttendancePolicy
) -> tuple[AttendanceStatus, bool, int]:
    """Kembalikan (status, is_late, late_seconds)."""
    local_dt = to_jakarta(event_utc)
    if local_dt.date() != work_date:
        return AttendanceStatus.NEEDS_REVIEW, False, 0

    deadline_utc = combine_jakarta_utc(work_date, policy.work_start)
    end_utc = combine_jakarta_utc(work_date, policy.work_end)
    if event_utc > end_utc:
        return AttendanceStatus.NEEDS_REVIEW, True, int((event_utc - deadline_utc).total_seconds())

    delta = int((event_utc - deadline_utc).total_seconds())
    is_late = delta > 0 if policy.check_in_inclusive else delta >= 0
    if is_late:
        return AttendanceStatus.LATE, True, max(0, delta)
    return AttendanceStatus.ON_TIME, False, 0


def is_early_leave(event_utc: datetime, work_date: date, policy: AttendancePolicy) -> bool:
    end_utc = combine_jakarta_utc(work_date, policy.work_end)
    return event_utc < end_utc


def compute_overtime_minutes(
    *,
    check_out_utc: datetime | None,
    work_date: date,
    approved: bool,
    policy: AttendancePolicy,
) -> tuple[int, bool]:
    """Kembalikan (durasi_menit_sah, is_forfeited).

    Tanpa persetujuan durasi sah = 0. Bila tidak absen pulang atau melewati batas
    21:00:00 WIB, lembur hangus (durasi sah = 0, is_forfeited = True).
    """
    if not approved:
        return 0, False
    if check_out_utc is None:
        return 0, True

    cutoff_utc = combine_jakarta_utc(work_date, policy.overtime_cutoff)
    if policy.overtime_cutoff_inclusive:
        if check_out_utc > cutoff_utc:
            return 0, True
    elif check_out_utc >= cutoff_utc:
        return 0, True

    start_utc = combine_jakarta_utc(work_date, policy.work_end)
    if check_out_utc <= start_utc:
        return 0, False

    raw_minutes = int((check_out_utc - start_utc).total_seconds() // 60)
    return min(raw_minutes, policy.overtime_max_minutes), False


def can_request_overtime(now_utc: datetime, work_date: date, policy: AttendancePolicy) -> bool:
    if not policy.overtime_request_before_work_end:
        return True
    end_utc = combine_jakarta_utc(work_date, policy.work_end)
    return now_utc < end_utc
