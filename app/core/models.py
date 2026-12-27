from __future__ import annotations

from datetime import date, datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.db import Base

_TABLE_ARGS_MYSQL: dict[str, str] = {
    "mysql_engine": "InnoDB",
    "mysql_charset": "utf8mb4",
    "mysql_collate": "utf8mb4_unicode_ci",
}


class Employee(Base):
    __tablename__ = "employees"
    __table_args__ = (_TABLE_ARGS_MYSQL,)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    employee_code: Mapped[str] = mapped_column(String(32), unique=True, nullable=False, index=True)
    full_name: Mapped[str] = mapped_column(String(120), nullable=False)
    department: Mapped[str] = mapped_column(String(80), nullable=False, default="Umum")
    position: Mapped[str] = mapped_column(String(80), nullable=False, default="Staf")
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, index=True)
    created_at_utc: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    updated_at_utc: Mapped[datetime] = mapped_column(DateTime, nullable=False)

    user: Mapped[User | None] = relationship(back_populates="employee", uselist=False)
    telegram_account: Mapped[TelegramAccount | None] = relationship(
        back_populates="employee", uselist=False
    )


class User(Base):
    __tablename__ = "users"
    __table_args__ = (_TABLE_ARGS_MYSQL,)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    employee_id: Mapped[int | None] = mapped_column(
        ForeignKey("employees.id", ondelete="SET NULL"), unique=True, nullable=True
    )
    username: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, index=True)
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    role: Mapped[str] = mapped_column(String(20), nullable=False, index=True)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    session_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    last_login_utc: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at_utc: Mapped[datetime] = mapped_column(DateTime, nullable=False)

    employee: Mapped[Employee | None] = relationship(back_populates="user")


class TelegramAccount(Base):
    __tablename__ = "telegram_accounts"
    __table_args__ = (_TABLE_ARGS_MYSQL,)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    employee_id: Mapped[int] = mapped_column(
        ForeignKey("employees.id", ondelete="CASCADE"), unique=True, nullable=False
    )
    telegram_user_id: Mapped[int | None] = mapped_column(
        BigInteger, unique=True, nullable=True, index=True
    )
    telegram_username: Mapped[str | None] = mapped_column(String(64), nullable=True)
    link_code_hash: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    link_code_expires_utc: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    link_attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    is_verified: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    linked_at_utc: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    updated_at_utc: Mapped[datetime] = mapped_column(DateTime, nullable=False)

    employee: Mapped[Employee] = relationship(back_populates="telegram_account")


class FaceEmbedding(Base):
    __tablename__ = "face_embeddings"
    __table_args__ = (
        UniqueConstraint("employee_id", "pose", "model_version", name="uq_face_pose_version"),
        Index("ix_face_employee_active", "employee_id", "is_active"),
        _TABLE_ARGS_MYSQL,
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    employee_id: Mapped[int] = mapped_column(
        ForeignKey("employees.id", ondelete="CASCADE"), nullable=False, index=True
    )
    pose: Mapped[str] = mapped_column(String(16), nullable=False)
    model_version: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    embedding_dim: Mapped[int] = mapped_column(Integer, nullable=False)
    encrypted_vector: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    quality_score: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    enrolled_by_user_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    created_at_utc: Mapped[datetime] = mapped_column(DateTime, nullable=False)


class VerificationSession(Base):
    __tablename__ = "verification_sessions"
    __table_args__ = (_TABLE_ARGS_MYSQL,)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, index=True)
    idempotency_key: Mapped[str] = mapped_column(
        String(96), unique=True, nullable=False, index=True
    )
    employee_id: Mapped[int] = mapped_column(
        ForeignKey("employees.id", ondelete="CASCADE"), nullable=False, index=True
    )
    kind: Mapped[str] = mapped_column(String(20), nullable=False)
    action: Mapped[str | None] = mapped_column(String(20), nullable=True)
    channel: Mapped[str] = mapped_column(String(20), nullable=False)
    state: Mapped[str] = mapped_column(String(20), nullable=False, index=True)
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    similarity_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    result_note: Mapped[str | None] = mapped_column(String(255), nullable=True)
    requested_at_utc: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    activated_at_utc: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    expires_at_utc: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    completed_at_utc: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class AttendanceEvent(Base):
    __tablename__ = "attendance_events"
    __table_args__ = (
        Index("ix_att_events_emp_date", "employee_id", "work_date"),
        _TABLE_ARGS_MYSQL,
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    idempotency_key: Mapped[str] = mapped_column(
        String(96), unique=True, nullable=False, index=True
    )
    employee_id: Mapped[int] = mapped_column(
        ForeignKey("employees.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    verification_session_id: Mapped[int | None] = mapped_column(
        ForeignKey("verification_sessions.id", ondelete="SET NULL"), nullable=True
    )
    work_date: Mapped[date] = mapped_column(Date, nullable=False, index=True)
    action: Mapped[str] = mapped_column(String(20), nullable=False)
    channel: Mapped[str] = mapped_column(String(20), nullable=False)
    occurred_at_utc: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    similarity_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    accepted: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    note: Mapped[str | None] = mapped_column(String(255), nullable=True)


class AttendanceRecord(Base):
    __tablename__ = "attendance_records"
    __table_args__ = (
        UniqueConstraint("employee_id", "work_date", name="uq_attendance_emp_date"),
        Index("ix_att_records_date_status", "work_date", "status"),
        _TABLE_ARGS_MYSQL,
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    employee_id: Mapped[int] = mapped_column(
        ForeignKey("employees.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    work_date: Mapped[date] = mapped_column(Date, nullable=False, index=True)
    check_in_utc: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    check_out_utc: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="incomplete")
    is_late: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    late_seconds: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    is_early_leave: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    overtime_minutes: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    overtime_forfeited: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    needs_review: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    review_reason: Mapped[str | None] = mapped_column(String(255), nullable=True)
    updated_at_utc: Mapped[datetime] = mapped_column(DateTime, nullable=False)


class AttendanceCorrection(Base):
    __tablename__ = "attendance_corrections"
    __table_args__ = (_TABLE_ARGS_MYSQL,)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    attendance_record_id: Mapped[int] = mapped_column(
        ForeignKey("attendance_records.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    requested_by_user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    approved_by_user_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT"), nullable=True
    )
    field_name: Mapped[str] = mapped_column(String(40), nullable=False)
    old_value: Mapped[str | None] = mapped_column(String(255), nullable=True)
    new_value: Mapped[str] = mapped_column(String(255), nullable=False)
    reason: Mapped[str] = mapped_column(String(500), nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="pending", index=True)
    decision_note: Mapped[str | None] = mapped_column(String(255), nullable=True)
    created_at_utc: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    decided_at_utc: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class OvertimeRequest(Base):
    __tablename__ = "overtime_requests"
    __table_args__ = (
        Index("ix_ot_emp_date_status", "employee_id", "work_date", "status"),
        _TABLE_ARGS_MYSQL,
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    employee_id: Mapped[int] = mapped_column(
        ForeignKey("employees.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    work_date: Mapped[date] = mapped_column(Date, nullable=False, index=True)
    reason: Mapped[str] = mapped_column(String(500), nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="pending", index=True)
    active_key: Mapped[str | None] = mapped_column(String(64), unique=True, nullable=True)
    requested_via: Mapped[str] = mapped_column(String(20), nullable=False)
    requested_at_utc: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    decided_by_user_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    decision_reason: Mapped[str | None] = mapped_column(String(255), nullable=True)
    decided_at_utc: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    approved_minutes: Mapped[int] = mapped_column(Integer, nullable=False, default=0)


class WorkCalendar(Base):
    __tablename__ = "work_calendars"
    __table_args__ = (_TABLE_ARGS_MYSQL,)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    work_date: Mapped[date] = mapped_column(Date, unique=True, nullable=False, index=True)
    is_workday: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    description: Mapped[str] = mapped_column(String(160), nullable=False, default="")


class NotificationOutbox(Base):
    __tablename__ = "notification_outbox"
    __table_args__ = (
        UniqueConstraint("dedup_key", name="uq_outbox_dedup"),
        Index("ix_outbox_status_next", "status", "next_retry_utc"),
        _TABLE_ARGS_MYSQL,
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    dedup_key: Mapped[str] = mapped_column(String(120), nullable=False)
    employee_id: Mapped[int | None] = mapped_column(
        ForeignKey("employees.id", ondelete="SET NULL"), nullable=True
    )
    telegram_user_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    kind: Mapped[str] = mapped_column(String(40), nullable=False)
    message: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="pending")
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    max_attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=5)
    next_retry_utc: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    last_error: Mapped[str | None] = mapped_column(String(255), nullable=True)
    created_at_utc: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    sent_at_utc: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class AuditLog(Base):
    __tablename__ = "audit_logs"
    __table_args__ = (
        Index("ix_audit_created", "created_at_utc"),
        _TABLE_ARGS_MYSQL,
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    actor_user_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    action: Mapped[str] = mapped_column(String(80), nullable=False, index=True)
    target_type: Mapped[str] = mapped_column(String(60), nullable=False)
    target_id: Mapped[str] = mapped_column(String(64), nullable=False)
    detail: Mapped[str] = mapped_column(Text, nullable=False, default="")
    ip_address: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at_utc: Mapped[datetime] = mapped_column(DateTime, nullable=False)


class SystemSetting(Base):
    __tablename__ = "system_settings"
    __table_args__ = (_TABLE_ARGS_MYSQL,)

    key: Mapped[str] = mapped_column(String(80), primary_key=True)
    value: Mapped[str] = mapped_column(Text, nullable=False, default="")
    description: Mapped[str] = mapped_column(String(255), nullable=False, default="")
    updated_at_utc: Mapped[datetime] = mapped_column(DateTime, nullable=False)
