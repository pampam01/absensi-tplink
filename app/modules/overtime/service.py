from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.audit import record_audit
from app.core.clock import Clock, from_utc_naive, to_utc_naive, work_date_jakarta
from app.core.enums import OvertimeStatus
from app.core.models import AttendanceRecord, Employee, OvertimeRequest
from app.core.policy import AttendancePolicy, can_request_overtime, compute_overtime_minutes


@dataclass(frozen=True, slots=True)
class OvertimeResult:
    ok: bool
    message: str
    request_id: int | None = None
    status: str | None = None


def submit_overtime_request(
    db: Session,
    clock: Clock,
    policy: AttendancePolicy,
    *,
    employee_id: int,
    reason: str,
    requested_via: str,
) -> OvertimeResult:
    emp = db.get(Employee, employee_id)
    if emp is None or not emp.is_active:
        return OvertimeResult(False, "Karyawan tidak aktif atau tidak ditemukan.")

    now_utc = clock.now_utc()
    wdate: date = work_date_jakarta(now_utc)
    if not can_request_overtime(now_utc, wdate, policy):
        return OvertimeResult(False, "Pengajuan lembur harus dilakukan sebelum jam 17.00 WIB.")

    active_key = f"{employee_id}:{wdate.isoformat()}"
    req = OvertimeRequest(
        employee_id=employee_id,
        work_date=wdate,
        reason=reason.strip()[:500] or "Lembur kerja",
        status=OvertimeStatus.PENDING.value,
        active_key=active_key,
        requested_via=requested_via[:20],
        requested_at_utc=to_utc_naive(now_utc),
    )
    try:
        with db.begin_nested():
            db.add(req)
            db.flush()
    except IntegrityError:
        return OvertimeResult(False, "Sudah ada pengajuan lembur aktif untuk hari ini.")

    record_audit(
        db,
        clock,
        actor_user_id=None,
        action="overtime.submit",
        target_type="overtime_request",
        target_id=req.id,
        detail=f"via={requested_via};date={wdate.isoformat()}",
    )
    return OvertimeResult(True, "Pengajuan lembur berhasil dikirim.", req.id, req.status)


def decide_overtime_request(
    db: Session,
    clock: Clock,
    policy: AttendancePolicy,
    *,
    request_id: int,
    actor_user_id: int | None,
    new_status: OvertimeStatus,
    decision_reason: str = "",
) -> OvertimeResult:
    """Transisi bersyarat pending -> approved/rejected/cancelled; keputusan pertama menang."""
    if new_status not in (
        OvertimeStatus.APPROVED,
        OvertimeStatus.REJECTED,
        OvertimeStatus.CANCELLED,
    ):
        return OvertimeResult(False, "Status keputusan lembur tidak valid.")

    now_utc = clock.now_utc()
    now_naive = to_utc_naive(now_utc)
    # Transisi atomik mencegah balapan dua penyetuju.
    stmt = (
        update(OvertimeRequest)
        .where(
            OvertimeRequest.id == request_id,
            OvertimeRequest.status == OvertimeStatus.PENDING.value,
        )
        .values(
            status=new_status.value,
            decided_by_user_id=actor_user_id,
            decision_reason=decision_reason.strip()[:255] or None,
            decided_at_utc=now_naive,
            active_key=None
            if new_status != OvertimeStatus.APPROVED
            else OvertimeRequest.active_key,
        )
    )
    res = db.execute(stmt)
    if res.rowcount != 1:
        return OvertimeResult(False, "Pengajuan lembur tidak ditemukan atau sudah diputuskan.")

    req = db.get(OvertimeRequest, request_id)
    assert req is not None
    # Rekonsiliasi bila karyawan sudah memiliki jam pulang sah pada tanggal tersebut.
    record = db.execute(
        select(AttendanceRecord).where(
            AttendanceRecord.employee_id == req.employee_id,
            AttendanceRecord.work_date == req.work_date,
        )
    ).scalar_one_or_none()
    if new_status == OvertimeStatus.APPROVED and record and record.check_out_utc is not None:
        check_out_utc = from_utc_naive(record.check_out_utc)
        minutes, forfeited = compute_overtime_minutes(
            check_out_utc=check_out_utc,
            work_date=req.work_date,
            approved=True,
            policy=policy,
        )
        req.approved_minutes = minutes
        record.overtime_minutes = minutes
        record.overtime_forfeited = forfeited
        if forfeited:
            req.status = OvertimeStatus.FORFEITED.value
            req.active_key = None

    record_audit(
        db,
        clock,
        actor_user_id=actor_user_id,
        action=f"overtime.{req.status}",
        target_type="overtime_request",
        target_id=req.id,
        detail=decision_reason[:200],
    )
    return OvertimeResult(True, f"Pengajuan lembur diperbarui: {req.status}.", req.id, req.status)


def reconcile_forfeited_overtime(
    db: Session,
    clock: Clock,
    policy: AttendancePolicy,
    *,
    work_date: date,
) -> int:
    """Hanguskan lembur approved tanpa absen pulang melewati batas 21:00 WIB."""
    now_utc = clock.now_utc()
    rows = (
        db.execute(
            select(OvertimeRequest).where(
                OvertimeRequest.work_date == work_date,
                OvertimeRequest.status == OvertimeStatus.APPROVED.value,
            )
        )
        .scalars()
        .all()
    )
    changed = 0
    for req in rows:
        rec = db.execute(
            select(AttendanceRecord).where(
                AttendanceRecord.employee_id == req.employee_id,
                AttendanceRecord.work_date == work_date,
            )
        ).scalar_one_or_none()
        check_out = from_utc_naive(rec.check_out_utc) if rec else None
        minutes, forfeited = compute_overtime_minutes(
            check_out_utc=check_out,
            work_date=work_date,
            approved=True,
            policy=policy,
        )
        if forfeited and (
            check_out is not None or work_date < work_date_jakarta(now_utc) or now_utc
        ):
            req.status = OvertimeStatus.FORFEITED.value
            req.approved_minutes = 0
            req.active_key = None
            if rec:
                rec.overtime_minutes = 0
                rec.overtime_forfeited = True
            changed += 1
        elif rec:
            req.approved_minutes = minutes
            rec.overtime_minutes = minutes
    return changed
