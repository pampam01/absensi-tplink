from __future__ import annotations

from datetime import date, datetime

import pytest

from app.core.clock import combine_jakarta_utc
from app.core.enums import AttendanceStatus
from app.core.policy import (
    AttendancePolicy,
    classify_check_in,
    compute_overtime_minutes,
    is_early_leave,
)


@pytest.mark.parametrize(
    ("hh", "mm", "ss", "expected_status", "expected_late"),
    [
        (7, 59, 59, AttendanceStatus.ON_TIME, False),
        (8, 0, 0, AttendanceStatus.ON_TIME, False),
        (8, 0, 1, AttendanceStatus.LATE, True),
        (9, 15, 0, AttendanceStatus.LATE, True),
        (17, 0, 1, AttendanceStatus.NEEDS_REVIEW, True),
    ],
)
def test_check_in_boundaries(
    hh: int, mm: int, ss: int, expected_status: AttendanceStatus, expected_late: bool
) -> None:
    policy = AttendancePolicy()
    wdate = date(2026, 12, 28)
    ts = combine_jakarta_utc(wdate, datetime(2026, 12, 28, hh, mm, ss).time())
    status, is_late, _secs = classify_check_in(ts, wdate, policy)
    assert status == expected_status
    assert is_late is expected_late


@pytest.mark.parametrize(
    ("hh", "mm", "ss", "approved", "expected_minutes", "expected_forfeited"),
    [
        (16, 59, 59, True, 0, False),
        (17, 0, 0, True, 0, False),
        (18, 30, 0, False, 0, False),
        (18, 30, 0, True, 90, False),
        (21, 0, 0, True, 240, False),
        (21, 0, 1, True, 0, True),
    ],
)
def test_overtime_boundaries(
    hh: int,
    mm: int,
    ss: int,
    approved: bool,
    expected_minutes: int,
    expected_forfeited: bool,
) -> None:
    policy = AttendancePolicy()
    wdate = date(2026, 12, 28)
    ts = combine_jakarta_utc(wdate, datetime(2026, 12, 28, hh, mm, ss).time())
    minutes, forfeited = compute_overtime_minutes(
        check_out_utc=ts, work_date=wdate, approved=approved, policy=policy
    )
    assert minutes == expected_minutes
    assert forfeited is expected_forfeited


def test_overtime_forfeited_without_checkout() -> None:
    minutes, forfeited = compute_overtime_minutes(
        check_out_utc=None, work_date=date(2026, 12, 28), approved=True, policy=AttendancePolicy()
    )
    assert minutes == 0
    assert forfeited is True


def test_early_leave_flag() -> None:
    wdate = date(2026, 12, 28)
    policy = AttendancePolicy()
    assert is_early_leave(
        combine_jakarta_utc(wdate, datetime(2026, 12, 28, 16, 59, 59).time()), wdate, policy
    )
    assert not is_early_leave(
        combine_jakarta_utc(wdate, datetime(2026, 12, 28, 17, 0, 0).time()), wdate, policy
    )
