from __future__ import annotations

from dataclasses import dataclass
from datetime import date, time

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.audit import record_audit
from app.core.clock import (
    Clock,
    combine_jakarta_utc,
    from_utc_naive,
    to_utc_naive,
    work_date_jakarta,
)
from app.core.enums import (
    AttendanceAction,
    AttendanceChannel,
    AttendanceStatus,
    CorrectionStatus,
    OutboxStatus,
    OvertimeStatus,
    VerificationSessionKind,
    VerificationSessionState,
)
from app.core.models import (
    AttendanceCorrection,
    AttendanceEvent,
    AttendanceRecord,
    Employee,
    NotificationOutbox,
    OvertimeRequest,
    TelegramAccount,
    VerificationSession,
)
from app.core.policy import (
    AttendancePolicy,
    classify_check_in,
    compute_overtime_minutes,
    is_early_leave,
)
from app.core.security import generate_token, sha256_hex


@dataclass(frozen=True, slots=True)
class AttendanceCommitResult:
    ok: bool
    message: str
    event_id: int | None = None
    record_id: int | None = None
    status: str | None = None
    duplicate: bool = False


def create_verification_session(
    db: Session,
    clock: Clock,
    *,
    employee_id: int,
    kind: VerificationSessionKind,
    action: AttendanceAction | None,
    channel: AttendanceChannel,
    idempotency_key: str,
) -> tuple[VerificationSession | None, str, str]:
    emp = db.get(Employee, employee_id)
    if emp is None or not emp.is_active:
        return None, "", "Karyawan tidak ditemukan atau nonaktif."

    existing = db.execute(
        select(VerificationSession).where(VerificationSession.idempotency_key == idempotency_key)
    ).scalar_one_or_none()
    if existing is not None:
        return existing, "", "Permintaan duplikat membaca sesi yang sudah ada."

    raw_token = generate_token(24)
    now_naive = to_utc_naive(clock.now_utc())
    sess = VerificationSession(
        token_hash=sha256_hex(raw_token),
        idempotency_key=idempotency_key,
        employee_id=employee_id,
        kind=kind.value,
        action=action.value if action else None,
        channel=channel.value,
        state=VerificationSessionState.QUEUED.value,
        requested_at_utc=now_naive,
    )
    db.add(sess)
    db.flush()
    return sess, raw_token, "Sesi verifikasi dibuat."


def auto_close_stale_records(
    db: Session,
    clock: Clock,
    *,
    employee_id: int | None = None,
) -> int:
    """Tutup catatan absen hari lalu yang belum check-out pada 23:59:59 WIB.

    Ditandai needs_review dan dicatat sebagai event sistem agar muncul di riwayat.
    """
    today_wib = work_date_jakarta(clock.now_utc())
    stmt = select(AttendanceRecord).where(
        AttendanceRecord.work_date < today_wib,
        AttendanceRecord.check_in_utc.is_not(None),
        AttendanceRecord.check_out_utc.is_(None),
    )
    if employee_id is not None:
        stmt = stmt.where(AttendanceRecord.employee_id == employee_id)

    stale = db.execute(stmt).scalars().all()
    closed = 0
    for rec in stale:
        midnight_utc = combine_jakarta_utc(rec.work_date, time(23, 59, 59))
        midnight_naive = to_utc_naive(midnight_utc)
        rec.check_out_utc = midnight_naive
        rec.needs_review = True
        rec.review_reason = "Otomatis ditutup 23:59:59 WIB (lupa absen pulang)."
        rec.overtime_minutes = 0
        rec.overtime_forfeited = True
        rec.updated_at_utc = to_utc_naive(clock.now_utc())

        db.add(
            AttendanceEvent(
                idempotency_key=f"auto_close:{rec.employee_id}:{rec.work_date.isoformat()}",
                employee_id=rec.employee_id,
                verification_session_id=None,
                work_date=rec.work_date,
                action=AttendanceAction.CHECK_OUT.value,
                channel="system_auto",
                occurred_at_utc=midnight_naive,
                similarity_score=None,
                accepted=True,
                note="Auto-close tengah malam (lupa absen pulang).",
            )
        )
        # Hanguskan lembur approved bila ada pada hari yang lupa absen pulang.
        ot = db.execute(
            select(OvertimeRequest).where(
                OvertimeRequest.employee_id == rec.employee_id,
                OvertimeRequest.work_date == rec.work_date,
                OvertimeRequest.status == OvertimeStatus.APPROVED.value,
            )
        ).scalar_one_or_none()
        if ot is not None:
            ot.status = OvertimeStatus.FORFEITED.value
            ot.approved_minutes = 0
            ot.active_key = None

        record_audit(
            db,
            clock,
            actor_user_id=None,
            action="attendance.auto_close_midnight",
            target_type="attendance_record",
            target_id=rec.id,
            detail=f"work_date={rec.work_date.isoformat()};closed_at=23:59:59_WIB",
        )
        closed += 1
    if closed:
        db.flush()
    return closed


def commit_verified_attendance(
    db: Session,
    clock: Clock,
    policy: AttendancePolicy,
    *,
    employee_id: int,
    action: AttendanceAction,
    channel: AttendanceChannel,
    idempotency_key: str,
    verification_session_id: int | None = None,
    similarity_score: float | None = None,
    note: str = "",
) -> AttendanceCommitResult:
    """Simpan event asli, rekap harian, konsumsi sesi, dan outbox secara atomik.

    Memakai waktu server saat verifikasi berhasil, bukan waktu tombol ditekan.
    """
    existing_event = db.execute(
        select(AttendanceEvent).where(AttendanceEvent.idempotency_key == idempotency_key)
    ).scalar_one_or_none()
    if existing_event is not None:
        rec = db.execute(
            select(AttendanceRecord).where(
                AttendanceRecord.employee_id == existing_event.employee_id,
                AttendanceRecord.work_date == existing_event.work_date,
            )
        ).scalar_one_or_none()
        return AttendanceCommitResult(
            ok=True,
            message="Permintaan ulang membaca hasil absensi sebelumnya.",
            event_id=existing_event.id,
            record_id=rec.id if rec else None,
            status=rec.status if rec else None,
            duplicate=True,
        )

    emp = db.get(Employee, employee_id)
    if emp is None or not emp.is_active:
        return AttendanceCommitResult(False, "Karyawan tidak aktif atau tidak ditemukan.")

    if verification_session_id is not None:
        vs = db.execute(
            select(VerificationSession)
            .where(VerificationSession.id == verification_session_id)
            .with_for_update()
        ).scalar_one_or_none()
        if vs is None or vs.employee_id != employee_id:
            return AttendanceCommitResult(
                False, "Sesi verifikasi tidak valid atau milik akun lain."
            )
        if vs.state not in (
            VerificationSessionState.QUEUED.value,
            VerificationSessionState.ACTIVE.value,
        ):
            return AttendanceCommitResult(False, "Sesi verifikasi sudah digunakan atau dibatalkan.")
        vs.state = VerificationSessionState.SUCCEEDED.value
        vs.similarity_score = similarity_score
        vs.result_note = note[:255] or "Terverifikasi."
        vs.completed_at_utc = to_utc_naive(clock.now_utc())

    now_utc = clock.now_utc()
    now_naive = to_utc_naive(now_utc)
    wdate: date = work_date_jakarta(now_utc)

    # Tutup otomatis catatan hari lalu yang lupa absen pulang pada 23:59:59 WIB.
    auto_close_stale_records(db, clock, employee_id=employee_id)

    record = db.execute(
        select(AttendanceRecord)
        .where(
            AttendanceRecord.employee_id == employee_id,
            AttendanceRecord.work_date == wdate,
        )
        .with_for_update()
    ).scalar_one_or_none()

    # Cegah absen masuk ganda dalam satu hari kerja (baik belum pulang maupun sudah pulang).
    if action == AttendanceAction.CHECK_IN and record is not None and record.check_in_utc is not None:
        msg = (
            "Anda sudah Absen Masuk hari ini. Silakan Absen Pulang terlebih dahulu."
            if record.check_out_utc is None
            else "Anda sudah menyelesaikan Absen Masuk dan Absen Pulang hari ini."
        )
        if verification_session_id is not None:
            vs_cur = db.get(VerificationSession, verification_session_id)
            if vs_cur is not None:
                vs_cur.state = VerificationSessionState.FAILED.value
                vs_cur.result_note = msg[:255]
                vs_cur.completed_at_utc = now_naive
        return AttendanceCommitResult(
            False,
            msg,
            record_id=record.id,
            status=record.status,
        )

    # Cegah absen pulang ganda dalam satu hari kerja.
    if action == AttendanceAction.CHECK_OUT and record is not None and record.check_out_utc is not None:
        msg = "Anda sudah Absen Pulang hari ini."
        if verification_session_id is not None:
            vs_cur = db.get(VerificationSession, verification_session_id)
            if vs_cur is not None:
                vs_cur.state = VerificationSessionState.FAILED.value
                vs_cur.result_note = msg[:255]
                vs_cur.completed_at_utc = now_naive
        return AttendanceCommitResult(
            False,
            msg,
            record_id=record.id,
            status=record.status,
        )

    event = AttendanceEvent(
        idempotency_key=idempotency_key,
        employee_id=employee_id,
        verification_session_id=verification_session_id,
        work_date=wdate,
        action=action.value,
        channel=channel.value,
        occurred_at_utc=now_naive,
        similarity_score=similarity_score,
        accepted=True,
        note=note[:255] or None,
    )
    db.add(event)
    db.flush()

    if record is None:
        try:
            with db.begin_nested():
                record = AttendanceRecord(
                    employee_id=employee_id,
                    work_date=wdate,
                    status=AttendanceStatus.INCOMPLETE.value,
                    updated_at_utc=now_naive,
                )
                db.add(record)
                db.flush()
        except IntegrityError:
            record = db.execute(
                select(AttendanceRecord)
                .where(
                    AttendanceRecord.employee_id == employee_id,
                    AttendanceRecord.work_date == wdate,
                )
                .with_for_update()
            ).scalar_one()

    if action == AttendanceAction.CHECK_IN:
        if record.check_in_utc is None:
            status, is_late, late_seconds = classify_check_in(now_utc, wdate, policy)
            record.check_in_utc = now_naive
            record.status = status.value
            record.is_late = is_late
            record.late_seconds = late_seconds
            if status == AttendanceStatus.NEEDS_REVIEW:
                record.needs_review = True
                record.review_reason = "Absen masuk pertama tercatat setelah jam kerja berakhir."
        else:
            record.needs_review = True
            record.review_reason = "Percobaan absen masuk ganda dicatat untuk tinjauan."
    else:
        # Tidak pernah mengubah absen pulang menjadi absen masuk secara otomatis.
        if record.check_in_utc is None:
            record.check_out_utc = now_naive
            record.status = AttendanceStatus.NEEDS_REVIEW.value
            record.needs_review = True
            record.review_reason = "Absen pulang tanpa catatan absen masuk."
        else:
            if record.check_out_utc is None:
                record.check_out_utc = now_naive
                record.is_early_leave = is_early_leave(now_utc, wdate, policy)
                if record.is_early_leave and not record.is_late:
                    record.status = AttendanceStatus.EARLY_LEAVE.value
            else:
                record.needs_review = True
                record.review_reason = "Percobaan absen pulang ganda dicatat untuk tinjauan."

        # Hitung lembur berdasarkan pengajuan yang disetujui sebelum pulang.
        ot = db.execute(
            select(OvertimeRequest).where(
                OvertimeRequest.employee_id == employee_id,
                OvertimeRequest.work_date == wdate,
                OvertimeRequest.status == OvertimeStatus.APPROVED.value,
            )
        ).scalar_one_or_none()
        if ot is not None:
            decided_utc = from_utc_naive(ot.decided_at_utc)
            valid_approval = (not policy.approval_before_check_out) or (
                decided_utc is not None and decided_utc <= now_utc
            )
            minutes, forfeited = compute_overtime_minutes(
                check_out_utc=now_utc,
                work_date=wdate,
                approved=valid_approval,
                policy=policy,
            )
            record.overtime_minutes = minutes
            record.overtime_forfeited = forfeited
            ot.approved_minutes = minutes
            if forfeited:
                ot.status = OvertimeStatus.FORFEITED.value
                ot.active_key = None

    record.updated_at_utc = now_naive

    tg = db.execute(
        select(TelegramAccount).where(
            TelegramAccount.employee_id == employee_id,
            TelegramAccount.is_verified.is_(True),
        )
    ).scalar_one_or_none()
    if tg is not None and tg.telegram_user_id is not None:
        action_label = "Absen Masuk" if action == AttendanceAction.CHECK_IN else "Absen Pulang"
        db.add(
            NotificationOutbox(
                dedup_key=f"att:{idempotency_key}",
                employee_id=employee_id,
                telegram_user_id=tg.telegram_user_id,
                kind="attendance_confirmed",
                message=f"{action_label} tercatat pada tanggal {wdate.isoformat()}. Status: {record.status}.",
                status=OutboxStatus.PENDING.value,
                next_retry_utc=now_naive,
                created_at_utc=now_naive,
            )
        )

    record_audit(
        db,
        clock,
        actor_user_id=None,
        action=f"attendance.{action.value}",
        target_type="attendance_record",
        target_id=record.id,
        detail=f"channel={channel.value};status={record.status}",
    )
    db.flush()
    return AttendanceCommitResult(
        ok=True,
        message="Absensi berhasil dicatat.",
        event_id=event.id,
        record_id=record.id,
        status=record.status,
    )


def request_correction(
    db: Session,
    clock: Clock,
    *,
    attendance_record_id: int,
    requested_by_user_id: int,
    field_name: str,
    new_value: str,
    reason: str,
) -> tuple[bool, str, int | None]:
    record = db.get(AttendanceRecord, attendance_record_id)
    if record is None:
        return False, "Catatan absensi tidak ditemukan.", None
    old_val = getattr(record, field_name, None)
    corr = AttendanceCorrection(
        attendance_record_id=record.id,
        requested_by_user_id=requested_by_user_id,
        field_name=field_name[:40],
        old_value=str(old_val) if old_val is not None else None,
        new_value=new_value[:255],
        reason=reason[:500],
        status=CorrectionStatus.PENDING.value,
        created_at_utc=to_utc_naive(clock.now_utc()),
    )
    db.add(corr)
    db.flush()
    return True, "Permohonan koreksi disimpan.", corr.id


def decide_correction(
    db: Session,
    clock: Clock,
    *,
    correction_id: int,
    approver_user_id: int,
    approve: bool,
    decision_note: str = "",
) -> tuple[bool, str]:
    corr = db.execute(
        select(AttendanceCorrection)
        .where(AttendanceCorrection.id == correction_id)
        .with_for_update()
    ).scalar_one_or_none()
    if corr is None:
        return False, "Koreksi tidak ditemukan."
    if corr.requested_by_user_id == approver_user_id:
        return False, "Penyetuju koreksi harus berbeda dari pemohon."
    if corr.status != CorrectionStatus.PENDING.value:
        return False, "Koreksi sudah diputuskan sebelumnya."

    corr.status = CorrectionStatus.APPROVED.value if approve else CorrectionStatus.REJECTED.value
    corr.approved_by_user_id = approver_user_id
    corr.decision_note = decision_note[:255] or None
    corr.decided_at_utc = to_utc_naive(clock.now_utc())
    record_audit(
        db,
        clock,
        actor_user_id=approver_user_id,
        action="attendance.correction.decide",
        target_type="attendance_correction",
        target_id=corr.id,
        detail=f"status={corr.status}",
    )
    return True, f"Koreksi {corr.status}."
