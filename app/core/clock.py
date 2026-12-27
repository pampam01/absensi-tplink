from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta
from typing import Protocol
from zoneinfo import ZoneInfo

JAKARTA_TZ = ZoneInfo("Asia/Jakarta")


class Clock(Protocol):
    def now_utc(self) -> datetime: ...


class SystemClock:
    def now_utc(self) -> datetime:
        return datetime.now(UTC)


class FixedClock:
    """Clock deterministik untuk simulasi kebijakan dan pengujian batas waktu."""

    def __init__(self, current_utc: datetime) -> None:
        self._current = ensure_utc(current_utc)

    def now_utc(self) -> datetime:
        return self._current

    def set(self, new_utc: datetime) -> None:
        self._current = ensure_utc(new_utc)

    def advance(self, **kwargs: float) -> datetime:
        self._current = self._current + timedelta(**kwargs)
        return self._current


def ensure_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def to_jakarta(dt: datetime) -> datetime:
    return ensure_utc(dt).astimezone(JAKARTA_TZ)


def to_utc_naive(dt: datetime) -> datetime:
    """Konversi untuk kolom DATETIME MySQL/SQLite agar konsisten menyimpan UTC."""
    return ensure_utc(dt).replace(tzinfo=None)


def from_utc_naive(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    return ensure_utc(dt)


def work_date_jakarta(dt: datetime) -> date:
    return to_jakarta(dt).date()


def combine_jakarta_utc(target_date: date, target_time: time) -> datetime:
    return datetime.combine(target_date, target_time, tzinfo=JAKARTA_TZ).astimezone(UTC)
