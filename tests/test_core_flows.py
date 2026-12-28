from __future__ import annotations

from datetime import date, time
from pathlib import Path

import numpy as np

from app.core.clock import FixedClock, combine_jakarta_utc
from app.core.db import Base, build_engine, build_session_factory, session_scope
from app.core.enums import (
    AttendanceAction,
    AttendanceChannel,
    EnrollmentPose,
    OvertimeStatus,
    ReminderKind,
    UserRole,
    VerificationSessionKind,
    VerificationSessionState,
)
from app.core.policy import AttendancePolicy
from app.core.security import EmbeddingCipher, generate_token
from app.modules.attendance.service import (
    commit_verified_attendance,
    decide_correction,
    request_correction,
)
from app.modules.employees.service import (
    create_employee,
    issue_telegram_link_code,
    redeem_telegram_link_code,
)
from app.modules.enrollment.service import (
    PoseEmbeddingInput,
    load_active_embeddings,
    replace_embeddings_atomic,
)
from app.modules.overtime.service import decide_overtime_request, submit_overtime_request
from app.modules.reports.service import (
    build_pdf_bytes,
    build_xlsx_bytes,
    query_attendance_rows,
    sanitize_cell_text,
)
from app.scheduler.jobs import queue_daily_reminders
from app.vision.camera import mask_rtsp_url
from app.vision.session_manager import SingleCameraSessionManager
from app.vision.verifier import OneToOneVerifier


def _make_factory(tmp_path: Path):
    engine = build_engine(f"sqlite:///{tmp_path / 'test.db'}")
    Base.metadata.create_all(bind=engine)
    return build_session_factory(engine)


def test_schema_creates_all_13_tables(tmp_path: Path) -> None:
    engine = build_engine(f"sqlite:///{tmp_path / 'schema.db'}")
    Base.metadata.create_all(bind=engine)
    expected = {
        "employees",
        "users",
        "telegram_accounts",
        "face_embeddings",
        "attendance_events",
        "attendance_records",
        "attendance_corrections",
        "overtime_requests",
        "work_calendars",
        "verification_sessions",
        "notification_outbox",
        "audit_logs",
        "system_settings",
    }
    assert expected.issubset(set(Base.metadata.tables.keys()))


def test_attendance_idempotency_and_no_auto_convert(tmp_path: Path) -> None:
    factory = _make_factory(tmp_path)
    wdate = date(2026, 12, 28)  # Senin
    clock = FixedClock(combine_jakarta_utc(wdate, time(7, 55, 0)))
    policy = AttendancePolicy()

    with session_scope(factory) as db:
        emp = create_employee(
            db, clock, actor_user_id=None, employee_code="ABI001", full_name="Budi Santoso"
        )
        res1 = commit_verified_attendance(
            db,
            clock,
            policy,
            employee_id=emp.id,
            action=AttendanceAction.CHECK_IN,
            channel=AttendanceChannel.TELEGRAM,
            idempotency_key="idem-1",
            similarity_score=0.72,
        )
        res2 = commit_verified_attendance(
            db,
            clock,
            policy,
            employee_id=emp.id,
            action=AttendanceAction.CHECK_IN,
            channel=AttendanceChannel.WEB_LOCAL,
            idempotency_key="idem-1",
            similarity_score=0.72,
        )
        assert res1.ok and not res1.duplicate
        assert res2.ok and res2.duplicate and res2.event_id == res1.event_id

        # Pulang tanpa masuk pada karyawan kedua harus needs_review, bukan otomatis jadi masuk.
        emp2 = create_employee(
            db, clock, actor_user_id=None, employee_code="ABI002", full_name="Sari Dewi"
        )
        res_out = commit_verified_attendance(
            db,
            clock,
            policy,
            employee_id=emp2.id,
            action=AttendanceAction.CHECK_OUT,
            channel=AttendanceChannel.WEB_LOCAL,
            idempotency_key="idem-2",
        )
        assert res_out.ok and res_out.status == "needs_review"


def test_correction_requires_different_approver(tmp_path: Path) -> None:
    factory = _make_factory(tmp_path)
    wdate = date(2026, 12, 28)
    clock = FixedClock(combine_jakarta_utc(wdate, time(8, 5, 0)))
    policy = AttendancePolicy()
    with session_scope(factory) as db:
        emp1 = create_employee(
            db,
            clock,
            actor_user_id=None,
            employee_code="E1",
            full_name="Satu",
            username="u1",
            password="pw1",
            role=UserRole.HRD,
        )
        emp2 = create_employee(
            db,
            clock,
            actor_user_id=None,
            employee_code="E2",
            full_name="Dua",
            username="u2",
            password="pw2",
            role=UserRole.MANAGER,
        )
        att = commit_verified_attendance(
            db,
            clock,
            policy,
            employee_id=emp1.id,
            action=AttendanceAction.CHECK_IN,
            channel=AttendanceChannel.WEB_LOCAL,
            idempotency_key="k1",
        )
        assert att.record_id is not None
        assert emp1.user is not None and emp2.user is not None
        ok, _, corr_id = request_correction(
            db,
            clock,
            attendance_record_id=att.record_id,
            requested_by_user_id=emp1.user.id,
            field_name="status",
            new_value="on_time",
            reason="Uji koreksi",
        )
        assert ok and corr_id is not None
        same_ok, _ = decide_correction(
            db, clock, correction_id=corr_id, approver_user_id=emp1.user.id, approve=True
        )
        assert not same_ok
        diff_ok, _ = decide_correction(
            db, clock, correction_id=corr_id, approver_user_id=emp2.user.id, approve=True
        )
        assert diff_ok


def test_overtime_first_decision_wins(tmp_path: Path) -> None:
    factory = _make_factory(tmp_path)
    wdate = date(2026, 12, 28)
    clock = FixedClock(combine_jakarta_utc(wdate, time(16, 0, 0)))
    policy = AttendancePolicy()
    with session_scope(factory) as db:
        emp = create_employee(db, clock, actor_user_id=None, employee_code="OT1", full_name="Rina")
        sub = submit_overtime_request(
            db, clock, policy, employee_id=emp.id, reason="Deploy", requested_via="telegram"
        )
        assert sub.ok and sub.request_id is not None
        # Pengajuan aktif kedua pada hari yang sama harus ditolak.
        dup = submit_overtime_request(
            db, clock, policy, employee_id=emp.id, reason="Lagi", requested_via="web_local"
        )
        assert not dup.ok
        d1 = decide_overtime_request(
            db,
            clock,
            policy,
            request_id=sub.request_id,
            actor_user_id=None,
            new_status=OvertimeStatus.APPROVED,
        )
        d2 = decide_overtime_request(
            db,
            clock,
            policy,
            request_id=sub.request_id,
            actor_user_id=None,
            new_status=OvertimeStatus.REJECTED,
        )
        assert d1.ok and d1.status == "approved"
        assert not d2.ok


def test_telegram_link_code_and_reminder_dedup(tmp_path: Path) -> None:
    factory = _make_factory(tmp_path)
    wdate = date(2026, 12, 28)
    clock = FixedClock(combine_jakarta_utc(wdate, time(7, 50, 0)))
    policy = AttendancePolicy()
    with session_scope(factory) as db:
        emp = create_employee(db, clock, actor_user_id=None, employee_code="TG1", full_name="Andi")
        issued = issue_telegram_link_code(
            db, clock, actor_user_id=None, employee_id=emp.id, ttl_seconds=300
        )
        assert issued.ok and issued.code
        linked, _ = redeem_telegram_link_code(
            db, clock, code=issued.code, telegram_user_id=123456789, telegram_username="andi"
        )
        assert linked
        # Pengingat 07.50 WIB dibuat sekali, pemanggilan ulang ter-deduplikasi.
        c1 = queue_daily_reminders(db, clock, policy, kind=ReminderKind.CHECK_IN)
        c2 = queue_daily_reminders(db, clock, policy, kind=ReminderKind.CHECK_IN)
        assert c1 == 1 and c2 == 0


def test_atomic_enrollment_and_model_version_guard(tmp_path: Path) -> None:
    factory = _make_factory(tmp_path)
    clock = FixedClock(combine_jakarta_utc(date(2026, 12, 28), time(9, 0, 0)))
    cipher = EmbeddingCipher(generate_token(32))
    rng = np.random.default_rng(7)
    base_vec = rng.normal(size=512).astype(np.float32)

    poses = [
        PoseEmbeddingInput(
            pose=p,
            vector=base_vec + 0.01 * rng.normal(size=512).astype(np.float32),
            quality_score=0.9,
        )
        for p in (
            EnrollmentPose.FRONT,
            EnrollmentPose.LEFT,
            EnrollmentPose.RIGHT,
            EnrollmentPose.UP,
            EnrollmentPose.DOWN,
        )
    ]
    with session_scope(factory) as db:
        emp = create_employee(db, clock, actor_user_id=None, employee_code="EN1", full_name="Dedi")
        ok = replace_embeddings_atomic(
            db,
            clock,
            cipher,
            actor_user_id=None,
            employee_id=emp.id,
            model_version="v1",
            poses=poses,
        )
        assert ok.ok
        loaded = load_active_embeddings(db, cipher, employee_id=emp.id)
        assert len(loaded) == 5

        verifier = OneToOneVerifier(threshold=0.45, min_consistent_frames=1)
        mismatch = verifier.verify_embedding(
            probe_embedding=base_vec, probe_model_version="v2", reference_embeddings=loaded
        )
        assert not mismatch.matched
        match = verifier.verify_embedding(
            probe_embedding=base_vec, probe_model_version="v1", reference_embeddings=loaded
        )
        assert match.matched


def test_session_manager_fifo_and_camera_masking() -> None:
    mgr = SingleCameraSessionManager(max_queue_size=2, queue_ttl_seconds=60.0)
    ok1, _, pos1 = mgr.enqueue(
        session_id=1,
        employee_id=10,
        kind=VerificationSessionKind.ATTENDANCE,
        action=AttendanceAction.CHECK_IN,
        channel=AttendanceChannel.TELEGRAM,
        token_hash="a",
        active_timeout_seconds=15.0,
    )
    ok_dup, _, _ = mgr.enqueue(
        session_id=2,
        employee_id=10,
        kind=VerificationSessionKind.ATTENDANCE,
        action=AttendanceAction.CHECK_IN,
        channel=AttendanceChannel.WEB_LOCAL,
        token_hash="b",
        active_timeout_seconds=15.0,
    )
    assert ok1 and pos1 == 1 and not ok_dup
    active = mgr.activate_next(current_frame_seq=5)
    assert (
        active is not None
        and active.session_id == 1
        and active.state == VerificationSessionState.ACTIVE
    )
    finished = mgr.finish_active(session_id=1, state=VerificationSessionState.SUCCEEDED)
    assert finished is not None
    assert "secret" not in mask_rtsp_url("192.168.1.19", 554, "stream1")


def test_reports_export_and_formula_sanitization(tmp_path: Path) -> None:
    assert sanitize_cell_text("=CMD|' /C calc'!A0").startswith("'")
    factory = _make_factory(tmp_path)
    wdate = date(2026, 12, 28)
    clock = FixedClock(combine_jakarta_utc(wdate, time(8, 0, 0)))
    with session_scope(factory) as db:
        emp = create_employee(
            db, clock, actor_user_id=None, employee_code="RP1", full_name="=SUM(1,2)"
        )
        commit_verified_attendance(
            db,
            clock,
            AttendancePolicy(),
            employee_id=emp.id,
            action=AttendanceAction.CHECK_IN,
            channel=AttendanceChannel.WEB_LOCAL,
            idempotency_key="rp-1",
        )
        rows = query_attendance_rows(db, start_date=wdate, end_date=wdate)
        assert len(rows) == 1
        assert str(rows[0]["nama"]).startswith("'")
        assert len(build_xlsx_bytes(rows)) > 500
        assert build_pdf_bytes(rows).startswith(b"%PDF")


def test_block_double_check_in_and_midnight_auto_close(tmp_path: Path) -> None:
    from app.core.models import AttendanceRecord

    factory = _make_factory(tmp_path)
    day1 = date(2026, 12, 28)
    day2 = date(2026, 12, 29)
    clock = FixedClock(combine_jakarta_utc(day1, time(8, 0, 0)))
    policy = AttendancePolicy()

    with session_scope(factory) as db:
        emp = create_employee(db, clock, actor_user_id=None, employee_code="DC1", full_name="Joko")
        r1 = commit_verified_attendance(
            db,
            clock,
            policy,
            employee_id=emp.id,
            action=AttendanceAction.CHECK_IN,
            channel=AttendanceChannel.TELEGRAM,
            idempotency_key="dc-1",
        )
        assert r1.ok

        # Absen masuk kedua sebelum absen pulang harus ditolak.
        clock.advance(minutes=30)
        r2 = commit_verified_attendance(
            db,
            clock,
            policy,
            employee_id=emp.id,
            action=AttendanceAction.CHECK_IN,
            channel=AttendanceChannel.TELEGRAM,
            idempotency_key="dc-2",
        )
        assert not r2.ok

        # Besok pagi (melewati tengah malam): hari kemarin otomatis check-out 23:59:59 WIB.
        clock.set(combine_jakarta_utc(day2, time(7, 55, 0)))
        r3 = commit_verified_attendance(
            db,
            clock,
            policy,
            employee_id=emp.id,
            action=AttendanceAction.CHECK_IN,
            channel=AttendanceChannel.TELEGRAM,
            idempotency_key="dc-3",
        )
        assert r3.ok
        rec_day1 = db.get(AttendanceRecord, r1.record_id)
        assert rec_day1 is not None
        assert rec_day1.check_out_utc is not None
        assert rec_day1.needs_review is True
