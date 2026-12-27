from __future__ import annotations

from enum import StrEnum


class UserRole(StrEnum):
    ADMIN = "admin"
    HRD = "hrd"
    MANAGER = "manager"
    EMPLOYEE = "employee"


class AttendanceAction(StrEnum):
    CHECK_IN = "check_in"
    CHECK_OUT = "check_out"


class AttendanceChannel(StrEnum):
    TELEGRAM = "telegram"
    WEB_LOCAL = "web_local"


class AttendanceStatus(StrEnum):
    ON_TIME = "on_time"
    LATE = "late"
    EARLY_LEAVE = "early_leave"
    INCOMPLETE = "incomplete"
    NEEDS_REVIEW = "needs_review"


class VerificationSessionKind(StrEnum):
    ATTENDANCE = "attendance"
    ENROLLMENT = "enrollment"


class VerificationSessionState(StrEnum):
    QUEUED = "queued"
    ACTIVE = "active"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    TIMEOUT = "timeout"
    CANCELLED = "cancelled"


class OvertimeStatus(StrEnum):
    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"
    CANCELLED = "cancelled"
    FORFEITED = "forfeited"


class CorrectionStatus(StrEnum):
    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"


class OutboxStatus(StrEnum):
    PENDING = "pending"
    SENT = "sent"
    FAILED = "failed"
    SKIPPED = "skipped"


class ReminderKind(StrEnum):
    CHECK_IN = "reminder_check_in"
    CHECK_OUT = "reminder_check_out"


class EnrollmentPose(StrEnum):
    FRONT = "front"
    LEFT = "left"
    RIGHT = "right"
    UP = "up"
    DOWN = "down"
