from __future__ import annotations

import io
import time
from collections.abc import Callable
from datetime import date, timedelta
from functools import wraps
from typing import Any, TypeVar

from flask import (
    Blueprint,
    Response,
    abort,
    current_app,
    flash,
    jsonify,
    redirect,
    render_template,
    request,
    send_file,
    session,
    url_for,
)
from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from app.core.audit import record_audit
from app.core.clock import Clock, from_utc_naive, to_jakarta, to_utc_naive, work_date_jakarta
from app.core.config import Settings
from app.core.db import session_scope
from app.core.enums import (
    AttendanceAction,
    AttendanceChannel,
    OvertimeStatus,
    UserRole,
    VerificationSessionKind,
)
from app.core.models import (
    AttendanceRecord,
    AuditLog,
    Employee,
    FaceEmbedding,
    OvertimeRequest,
    SystemSetting,
    TelegramAccount,
    User,
    VerificationSession,
)
from app.core.policy import AttendancePolicy
from app.core.security import constant_time_eq, verify_password
from app.modules.attendance.service import create_verification_session
from app.modules.employees.service import create_employee, issue_telegram_link_code
from app.modules.overtime.service import decide_overtime_request, submit_overtime_request
from app.modules.reports.service import build_pdf_bytes, build_xlsx_bytes, query_attendance_rows

web_bp = Blueprint("web", __name__)
F = TypeVar("F", bound=Callable[..., Any])


def _get_factory() -> sessionmaker[Session]:
    return current_app.extensions["session_factory"]


def _get_clock() -> Clock:
    return current_app.extensions["clock"]


def _get_policy() -> AttendancePolicy:
    return current_app.extensions["policy"]


def _get_settings() -> Settings:
    return current_app.extensions["settings"]


def _check_csrf() -> None:
    expected = str(session.get("csrf_token", ""))
    provided = request.form.get("csrf_token") or request.headers.get("X-CSRF-Token", "")
    if not expected or not constant_time_eq(expected, provided):
        abort(400, description="Token CSRF tidak valid.")


def _current_user() -> User | None:
    uid = session.get("user_id")
    if uid is None:
        return None
    with session_scope(_get_factory()) as db:
        user = db.get(User, int(uid))
        if user is None or not user.is_active:
            return None
        if int(session.get("session_version", -1)) != user.session_version:
            return None
        return user


def login_required(*roles: UserRole) -> Callable[[F], F]:
    def decorator(fn: F) -> F:
        @wraps(fn)
        def wrapper(*args: Any, **kwargs: Any) -> Any:
            user = _current_user()
            if user is None:
                session.clear()
                return redirect(url_for("web.login"))
            if roles and user.role not in {r.value for r in roles}:
                abort(403)
            return fn(*args, **kwargs)

        return wrapper  # type: ignore[return-value]

    return decorator


def _login_rate_limited(key: str) -> bool:
    settings = _get_settings()
    store: dict[str, list[float]] = current_app.extensions["login_attempts"]
    now = time.monotonic()
    recent = [ts for ts in store.get(key, []) if (now - ts) < settings.login_window_seconds]
    store[key] = recent
    return len(recent) >= settings.login_max_attempts


def _record_login_failure(key: str) -> None:
    store: dict[str, list[float]] = current_app.extensions["login_attempts"]
    store.setdefault(key, []).append(time.monotonic())


@web_bp.get("/")
def index() -> Response:
    if _current_user() is not None:
        return redirect(url_for("web.dashboard"))
    return redirect(url_for("web.login"))


@web_bp.route("/login", methods=["GET", "POST"])
def login() -> str | Response:
    if request.method == "POST":
        _check_csrf()
        username = request.form.get("username", "").strip().lower()
        password = request.form.get("password", "")
        rate_key = f"{request.remote_addr or 'local'}:{username}"
        if _login_rate_limited(rate_key):
            flash("Terlalu banyak percobaan login gagal. Coba lagi beberapa menit lagi.", "error")
            return render_template("login.html"), 429  # type: ignore[return-value]

        with session_scope(_get_factory()) as db:
            user = db.execute(select(User).where(User.username == username)).scalar_one_or_none()
            if (
                user is None
                or not user.is_active
                or not verify_password(user.password_hash, password)
            ):
                _record_login_failure(rate_key)
                flash("Username atau kata sandi tidak sesuai.", "error")
                return render_template("login.html"), 401  # type: ignore[return-value]
            user.last_login_utc = to_utc_naive(_get_clock().now_utc())
            record_audit(
                db,
                _get_clock(),
                actor_user_id=user.id,
                action="auth.login",
                target_type="user",
                target_id=user.id,
                ip_address=request.remote_addr,
            )
            session.clear()
            session["user_id"] = user.id
            session["employee_id"] = user.employee_id
            session["username"] = user.username
            session["role"] = user.role
            session["session_version"] = user.session_version
        return redirect(url_for("web.dashboard"))
    return render_template("login.html")


@web_bp.post("/logout")
def logout() -> Response:
    _check_csrf()
    session.clear()
    return redirect(url_for("web.login"))


@web_bp.get("/api/health")
def api_health() -> Response:
    db_ok: bool = current_app.extensions["db_health"]()
    cam_health = current_app.extensions["camera"].health()
    model_status = current_app.extensions["vision"].status()
    bot_health = current_app.extensions["telegram_bot"].health()
    session_snap = current_app.extensions["session_manager"].snapshot()
    return jsonify(
        {
            "database": {"ok": db_ok},
            "camera": cam_health,
            "models": {
                "detector_loaded": model_status.detector_loaded,
                "landmark_loaded": model_status.landmark_loaded,
                "arcface_loaded": model_status.arcface_loaded,
                "model_version": model_status.model_version,
                "detail": model_status.detail,
            },
            "telegram": bot_health,
            "session": session_snap,
        }
    )


@web_bp.get("/dashboard")
@login_required()
def dashboard() -> str:
    today = work_date_jakarta(_get_clock().now_utc())
    with session_scope(_get_factory()) as db:
        total_employees = int(
            db.execute(
                select(func.count(Employee.id)).where(Employee.is_active.is_(True))
            ).scalar_one()
        )
        present_today = int(
            db.execute(
                select(func.count(AttendanceRecord.id)).where(
                    AttendanceRecord.work_date == today,
                    AttendanceRecord.check_in_utc.is_not(None),
                )
            ).scalar_one()
        )
        late_today = int(
            db.execute(
                select(func.count(AttendanceRecord.id)).where(
                    AttendanceRecord.work_date == today,
                    AttendanceRecord.is_late.is_(True),
                )
            ).scalar_one()
        )
        pending_overtime = int(
            db.execute(
                select(func.count(OvertimeRequest.id)).where(
                    OvertimeRequest.status == OvertimeStatus.PENDING.value
                )
            ).scalar_one()
        )
        recent_records = db.execute(
            select(AttendanceRecord, Employee)
            .join(Employee, Employee.id == AttendanceRecord.employee_id)
            .order_by(AttendanceRecord.updated_at_utc.desc())
            .limit(8)
        ).all()
        recent = [
            {
                "date": r.work_date.isoformat(),
                "name": e.full_name,
                "code": e.employee_code,
                "check_in": to_jakarta(from_utc_naive(r.check_in_utc)).strftime("%H:%M:%S")
                if r.check_in_utc
                else "-",
                "check_out": to_jakarta(from_utc_naive(r.check_out_utc)).strftime("%H:%M:%S")
                if r.check_out_utc
                else "-",
                "status": r.status,
            }
            for r, e in recent_records
        ]

    health = {
        "db_ok": current_app.extensions["db_health"](),
        "camera": current_app.extensions["camera"].health(),
        "model": current_app.extensions["vision"].status(),
        "bot": current_app.extensions["telegram_bot"].health(),
    }
    return render_template(
        "dashboard.html",
        today=today.isoformat(),
        stats={
            "total_employees": total_employees,
            "present_today": present_today,
            "late_today": late_today,
            "pending_overtime": pending_overtime,
        },
        recent=recent,
        health=health,
        camera_host=current_app.extensions["camera"].host,
    )


@web_bp.post("/camera/ip")
@login_required(UserRole.ADMIN, UserRole.HRD)
def update_camera_ip() -> Response:
    import ipaddress

    _check_csrf()
    raw_ip = request.form.get("camera_ip", "").strip()
    if not raw_ip:
        flash("IP kamera tidak boleh kosong.", "error")
        return redirect(url_for("web.dashboard"))
    try:
        ipaddress.ip_address(raw_ip)
    except ValueError:
        flash("Format IP tidak valid (contoh: 192.168.1.19).", "error")
        return redirect(url_for("web.dashboard"))

    camera = current_app.extensions["camera"]
    camera.update_host(raw_ip, restart=True)
    now_naive = to_utc_naive(_get_clock().now_utc())
    with session_scope(_get_factory()) as db:
        row = db.get(SystemSetting, "tapo_rtsp_host")
        if row is None:
            db.add(
                SystemSetting(
                    key="tapo_rtsp_host",
                    value=raw_ip,
                    description="Override IP kamera Tapo C200C dari dashboard.",
                    updated_at_utc=now_naive,
                )
            )
        else:
            row.value = raw_ip
            row.updated_at_utc = now_naive
        record_audit(
            db,
            _get_clock(),
            actor_user_id=session.get("user_id"),
            action="camera.update_ip",
            target_type="system_setting",
            target_id="tapo_rtsp_host",
            detail=f"host={raw_ip}",
        )
    flash(f"IP kamera diperbarui ke {raw_ip}.", "success")
    return redirect(url_for("web.dashboard"))


@web_bp.post("/employees/<int:employee_id>/active")
@login_required(UserRole.ADMIN, UserRole.HRD)
def toggle_employee_active(employee_id: int) -> Response:
    from app.modules.employees.service import set_employee_active

    _check_csrf()
    active = request.form.get("active", "0") == "1"
    if not active and session.get("employee_id") == employee_id:
        flash("Tidak dapat menonaktifkan akun Anda sendiri yang sedang login.", "error")
        return redirect(url_for("web.employees"))
    with session_scope(_get_factory()) as db:
        ok, msg = set_employee_active(
            db,
            _get_clock(),
            actor_user_id=session.get("user_id"),
            employee_id=employee_id,
            active=active,
        )
    if ok and not active:
        current_app.extensions["session_manager"].cancel_by_employee(employee_id)
    flash(msg, "success" if ok else "error")
    return redirect(url_for("web.employees"))


@web_bp.route("/employees", methods=["GET", "POST"])
@login_required(UserRole.ADMIN, UserRole.HRD)
def employees() -> str | Response:
    if request.method == "POST":
        _check_csrf()
        code = request.form.get("employee_code", "")
        name = request.form.get("full_name", "")
        dept = request.form.get("department", "Umum")
        pos = request.form.get("position", "Staf")
        username = request.form.get("username", "").strip() or None
        password = request.form.get("password", "").strip() or None
        if not code or not name:
            flash("Kode dan nama karyawan wajib diisi.", "error")
        else:
            with session_scope(_get_factory()) as db:
                create_employee(
                    db,
                    _get_clock(),
                    actor_user_id=session.get("user_id"),
                    employee_code=code,
                    full_name=name,
                    department=dept,
                    position=pos,
                    username=username,
                    password=password,
                )
            flash("Karyawan baru berhasil ditambahkan.", "success")
        return redirect(url_for("web.employees"))

    q = request.args.get("q", "").strip()
    page = max(1, int(request.args.get("page", "1") or "1"))
    per_page = 20
    with session_scope(_get_factory()) as db:
        stmt = select(Employee).order_by(Employee.employee_code.asc())
        if q:
            like = f"%{q}%"
            stmt = stmt.where(Employee.full_name.ilike(like) | Employee.employee_code.ilike(like))
        all_rows = db.execute(stmt.offset((page - 1) * per_page).limit(per_page)).scalars().all()
        items = [
            {
                "id": e.id,
                "code": e.employee_code,
                "name": e.full_name,
                "department": e.department,
                "position": e.position,
                "is_active": e.is_active,
            }
            for e in all_rows
        ]
    return render_template("employees.html", items=items, q=q, page=page)


@web_bp.post("/employees/<int:employee_id>/link-code")
@login_required(UserRole.ADMIN, UserRole.HRD)
def issue_link_code(employee_id: int) -> Response:
    _check_csrf()
    settings = _get_settings()
    with session_scope(_get_factory()) as db:
        res = issue_telegram_link_code(
            db,
            _get_clock(),
            actor_user_id=session.get("user_id"),
            employee_id=employee_id,
            ttl_seconds=settings.telegram_link_code_ttl_seconds,
        )
    if res.ok and res.code:
        flash(f"Kode tautan Telegram (berlaku sekali): {res.code}", "success")
    else:
        flash(res.message, "error")
    return redirect(url_for("web.employees"))


@web_bp.get("/enrollment")
@login_required(UserRole.ADMIN, UserRole.HRD)
def enrollment() -> str:
    staging: dict[int, dict[str, Any]] = current_app.extensions.setdefault(
        "enrollment_staging", {}
    )
    with session_scope(_get_factory()) as db:
        emps = (
            db.execute(
                select(Employee)
                .where(Employee.is_active.is_(True))
                .order_by(Employee.full_name.asc())
            )
            .scalars()
            .all()
        )
        counts = dict(
            db.execute(
                select(FaceEmbedding.employee_id, func.count(FaceEmbedding.id))
                .where(FaceEmbedding.is_active.is_(True))
                .group_by(FaceEmbedding.employee_id)
            ).all()
        )
        items = [
            {
                "id": e.id,
                "code": e.employee_code,
                "name": e.full_name,
                "poses": int(counts.get(e.id, 0)),
                "staged": sorted(staging.get(e.id, {}).keys()),
            }
            for e in emps
        ]
    model_status = current_app.extensions["vision"].status()
    cam_health = current_app.extensions["camera"].health()
    selected_id = request.args.get("employee_id", type=int)
    if selected_id is None and items:
        selected_id = int(items[0]["id"])
    selected_staged = staging.get(selected_id, {}) if selected_id else {}
    return render_template(
        "enrollment.html",
        items=items,
        model_status=model_status,
        cam_health=cam_health,
        selected_id=selected_id,
        selected_staged=selected_staged,
    )


@web_bp.post("/enrollment/capture")
@login_required(UserRole.ADMIN, UserRole.HRD)
def enrollment_capture() -> Response:
    _check_csrf()
    from app.core.enums import EnrollmentPose
    from app.modules.enrollment.service import PoseEmbeddingInput
    from app.vision.verifier import check_face_in_roi, evaluate_face_quality

    employee_id = request.form.get("employee_id", type=int)
    raw_pose = request.form.get("pose", "")
    if not employee_id or raw_pose not in {p.value for p in EnrollmentPose}:
        flash("Pilih karyawan dan pose yang valid.", "error")
        return redirect(url_for("web.enrollment"))

    pose = EnrollmentPose(raw_pose)
    vision = current_app.extensions["vision"]
    status = vision.status()
    if not status.detector_loaded or not status.arcface_loaded:
        flash("Model ONNX belum lengkap (butuh face_detector.onnx dan arcface.onnx).", "error")
        return redirect(url_for("web.enrollment", employee_id=employee_id))

    frame = current_app.extensions["camera"].get_latest_frame(max_age_sec=3.0)
    if frame is None:
        flash("Belum ada frame terbaru dari kamera Tapo C200C.", "error")
        return redirect(url_for("web.enrollment", employee_id=employee_id))

    dets = vision.detect_faces(frame.image, conf_threshold=0.45)
    face, roi_msg = check_face_in_roi(dets, (frame.image.shape[0], frame.image.shape[1]))
    if face is None:
        flash(roi_msg, "error")
        return redirect(url_for("web.enrollment", employee_id=employee_id))

    h, w = frame.image.shape[:2]
    x1, y1 = max(0, int(face.x1)), max(0, int(face.y1))
    x2, y2 = min(w, int(face.x2)), min(h, int(face.y2))
    # Gunakan crop persegi terpusat agar rasio wajah tidak gepeng saat resize ke 112x112 ArcFace.
    bw, bh = max(1, x2 - x1), max(1, y2 - y1)
    side = int(max(bw, bh))
    cx, cy = (x1 + x2) // 2, (y1 + y2) // 2
    sx1, sy1 = max(0, cx - side // 2), max(0, cy - side // 2)
    sx2, sy2 = min(w, sx1 + side), min(h, sy1 + side)
    crop = frame.image[sy1:sy2, sx1:sx2]
    quality = evaluate_face_quality(crop, min_size_px=60, min_sharpness=20.0)
    if not quality.ok:
        flash(f"Kualitas gambar kurang ({quality.reason}). Coba ulangi.", "error")
        return redirect(url_for("web.enrollment", employee_id=employee_id))

    embedding = vision.extract_embedding(crop)
    staging: dict[int, dict[str, Any]] = current_app.extensions.setdefault(
        "enrollment_staging", {}
    )
    staging.setdefault(employee_id, {})[pose.value] = PoseEmbeddingInput(
        pose=pose,
        vector=embedding,
        quality_score=float(quality.sharpness),
    )
    captured_count = len(staging[employee_id])
    flash(
        f"Pose '{pose.value}' berhasil direkam dari kamera ({captured_count}/5). "
        "Tidak ada foto mentah yang disimpan.",
        "success",
    )
    return redirect(url_for("web.enrollment", employee_id=employee_id))


@web_bp.post("/enrollment/commit")
@login_required(UserRole.ADMIN, UserRole.HRD)
def enrollment_commit() -> Response:
    _check_csrf()
    from app.core.security import EmbeddingCipher
    from app.modules.enrollment.service import replace_embeddings_atomic

    employee_id = request.form.get("employee_id", type=int)
    if not employee_id:
        flash("Pilih karyawan terlebih dahulu.", "error")
        return redirect(url_for("web.enrollment"))

    staging: dict[int, dict[str, Any]] = current_app.extensions.setdefault(
        "enrollment_staging", {}
    )
    staged_map = staging.get(employee_id, {})
    if len(staged_map) < 5:
        flash("Ambil kelima pose terlebih dahulu sebelum menyimpan.", "error")
        return redirect(url_for("web.enrollment", employee_id=employee_id))

    settings = _get_settings()
    if not settings.embedding_encryption_key:
        flash("EMBEDDING_ENCRYPTION_KEY belum diisi di .env.", "error")
        return redirect(url_for("web.enrollment", employee_id=employee_id))

    cipher = EmbeddingCipher(settings.embedding_encryption_key)
    model_version = current_app.extensions["vision"].model_version
    with session_scope(_get_factory()) as db:
        res = replace_embeddings_atomic(
            db,
            _get_clock(),
            cipher,
            actor_user_id=session.get("user_id"),
            employee_id=employee_id,
            model_version=model_version,
            poses=list(staged_map.values()),
        )
    if res.ok:
        staging.pop(employee_id, None)
        flash(res.message, "success")
    else:
        flash(res.message, "error")
    return redirect(url_for("web.enrollment", employee_id=employee_id))


@web_bp.post("/enrollment/reset")
@login_required(UserRole.ADMIN, UserRole.HRD)
def enrollment_reset() -> Response:
    _check_csrf()
    employee_id = request.form.get("employee_id", type=int)
    staging: dict[int, dict[str, Any]] = current_app.extensions.setdefault(
        "enrollment_staging", {}
    )
    if employee_id:
        staging.pop(employee_id, None)
    flash("Draft pose sementara dihapus.", "success")
    return redirect(url_for("web.enrollment", employee_id=employee_id))


@web_bp.get("/enrollment/preview.jpg")
@login_required(UserRole.ADMIN, UserRole.HRD)
def enrollment_preview_jpg() -> Response:
    """Satu frame JPEG terbaru untuk pratinjau wizard (tidak menahan thread Waitress)."""
    import cv2  # type: ignore[import-untyped]
    import numpy as np

    frame = current_app.extensions["camera"].get_latest_frame(max_age_sec=3.0)
    if frame is None:
        return Response(status=204)

    img = np.asarray(frame.image, dtype=np.uint8).copy()
    img = cv2.flip(img, 1)  # Tampilan mirror agar arah kiri/kanan terasa alami seperti KYC HP.
    h, w = img.shape[:2]
    # Gambar kotak bantu ROI (tengah 70% x 80%) tanpa menyimpan foto ke disk.
    rx1, ry1 = int(0.15 * w), int(0.10 * h)
    rx2, ry2 = int(0.85 * w), int(0.90 * h)
    cv2.rectangle(img, (rx1, ry1), (rx2, ry2), (110, 180, 120), 2)

    if w > 640:
        scale = 640 / w
        img = cv2.resize(img, (640, int(h * scale)), interpolation=cv2.INTER_AREA)

    ok, buf = cv2.imencode(".jpg", img, [int(cv2.IMWRITE_JPEG_QUALITY), 75])
    if not ok:
        return Response(status=500)
    resp = Response(buf.tobytes(), mimetype="image/jpeg")
    resp.headers["Cache-Control"] = "no-store, max-age=0"
    return resp


@web_bp.post("/enrollment/wizard/create-employee")
@login_required(UserRole.ADMIN, UserRole.HRD)
def enrollment_wizard_create_employee() -> Response:
    _check_csrf()
    existing_id = request.form.get("employee_id", type=int)
    if existing_id:
        with session_scope(_get_factory()) as db:
            emp = db.get(Employee, existing_id)
            if emp is None or not emp.is_active:
                return jsonify({"ok": False, "message": "Karyawan tidak ditemukan atau nonaktif."}), 404  # type: ignore[return-value]
            data = {"id": emp.id, "code": emp.employee_code, "name": emp.full_name}
        current_app.extensions.setdefault("enrollment_staging", {}).pop(data["id"], None)
        return jsonify({"ok": True, **data})

    code = request.form.get("employee_code", "").strip()
    name = request.form.get("full_name", "").strip()
    dept = request.form.get("department", "Umum").strip() or "Umum"
    pos = request.form.get("position", "Staf").strip() or "Staf"
    username = request.form.get("username", "").strip() or None
    password = request.form.get("password", "").strip() or None
    if not code or not name:
        return jsonify({"ok": False, "message": "Kode dan nama karyawan wajib diisi."}), 400  # type: ignore[return-value]

    try:
        with session_scope(_get_factory()) as db:
            emp = create_employee(
                db,
                _get_clock(),
                actor_user_id=session.get("user_id"),
                employee_code=code,
                full_name=name,
                department=dept,
                position=pos,
                username=username,
                password=password,
            )
            data = {"id": emp.id, "code": emp.employee_code, "name": emp.full_name}
    except Exception as exc:
        return jsonify({"ok": False, "message": f"Gagal menambah karyawan (kode/username mungkin sudah ada): {exc}"}), 400  # type: ignore[return-value]

    current_app.extensions.setdefault("enrollment_staging", {}).pop(data["id"], None)
    return jsonify({"ok": True, **data})


@web_bp.post("/enrollment/wizard/capture")
@login_required(UserRole.ADMIN, UserRole.HRD)
def enrollment_wizard_capture() -> Response:
    _check_csrf()
    from app.core.enums import EnrollmentPose
    from app.modules.enrollment.service import PoseEmbeddingInput
    from app.vision.verifier import check_face_in_roi, evaluate_face_quality

    pose_order = [
        EnrollmentPose.FRONT.value,
        EnrollmentPose.LEFT.value,
        EnrollmentPose.RIGHT.value,
        EnrollmentPose.UP.value,
        EnrollmentPose.DOWN.value,
    ]
    employee_id = request.form.get("employee_id", type=int)
    raw_pose = request.form.get("pose", "")
    if not employee_id or raw_pose not in pose_order:
        return jsonify({"ok": False, "message": "Data karyawan atau pose tidak valid."}), 400  # type: ignore[return-value]

    pose = EnrollmentPose(raw_pose)
    vision = current_app.extensions["vision"]
    status = vision.status()
    if not status.detector_loaded or not status.arcface_loaded:
        return jsonify({"ok": False, "message": "Model ONNX belum lengkap (butuh face_detector.onnx dan arcface.onnx)."}), 503  # type: ignore[return-value]

    frame = current_app.extensions["camera"].get_latest_frame(max_age_sec=3.0)
    if frame is None:
        return jsonify({"ok": False, "message": "Kamera belum mengirim frame terbaru. Pastikan Tapo C200C terhubung."}), 503  # type: ignore[return-value]

    dets = vision.detect_faces(frame.image, conf_threshold=0.45)
    face, roi_msg = check_face_in_roi(dets, (frame.image.shape[0], frame.image.shape[1]))
    if face is None:
        return jsonify({"ok": False, "message": roi_msg}), 422  # type: ignore[return-value]

    h, w = frame.image.shape[:2]
    x1, y1 = max(0, int(face.x1)), max(0, int(face.y1))
    x2, y2 = min(w, int(face.x2)), min(h, int(face.y2))
    # Gunakan crop persegi terpusat agar rasio wajah tidak gepeng saat resize ke 112x112 ArcFace.
    bw, bh = max(1, x2 - x1), max(1, y2 - y1)
    side = int(max(bw, bh))
    cx, cy = (x1 + x2) // 2, (y1 + y2) // 2
    sx1, sy1 = max(0, cx - side // 2), max(0, cy - side // 2)
    sx2, sy2 = min(w, sx1 + side), min(h, sy1 + side)
    crop = frame.image[sy1:sy2, sx1:sx2]
    quality = evaluate_face_quality(crop, min_size_px=60, min_sharpness=20.0)
    if not quality.ok:
        return jsonify({"ok": False, "message": quality.reason}), 422  # type: ignore[return-value]

    embedding = vision.extract_embedding(crop)
    staging: dict[int, dict[str, Any]] = current_app.extensions.setdefault(
        "enrollment_staging", {}
    )
    emp_stage = staging.setdefault(employee_id, {})
    emp_stage[pose.value] = PoseEmbeddingInput(
        pose=pose,
        vector=embedding,
        quality_score=float(quality.sharpness),
    )

    # Buat pratinjau wajah berbingkai hanya di memori (data URL, tidak disimpan ke disk).
    import base64

    import cv2  # type: ignore[import-untyped]

    from app.vision.onnx_models import cosine_similarity

    boxed = frame.image.copy()
    cv2.rectangle(boxed, (x1, y1), (x2, y2), (15, 165, 110), 3)
    # Tampilkan frame penuh (mirror) agar jarak & potongan wajah terlihat utuh.
    boxed = cv2.flip(boxed, 1)
    if w > 640:
        boxed = cv2.resize(boxed, (640, int(h * (640 / w))), interpolation=cv2.INTER_AREA)
    ok_enc, jpg_buf = cv2.imencode(".jpg", boxed, [int(cv2.IMWRITE_JPEG_QUALITY), 80])
    preview_data_url = (
        "data:image/jpeg;base64," + base64.b64encode(jpg_buf.tobytes()).decode("ascii")
        if ok_enc
        else None
    )

    front_item = emp_stage.get(EnrollmentPose.FRONT.value)
    if pose == EnrollmentPose.FRONT:
        sim_vs_front = 1.0
    elif front_item is not None:
        sim_vs_front = round(float(cosine_similarity(front_item.vector, embedding)), 4)
    else:
        sim_vs_front = None

    idx = pose_order.index(pose.value)
    next_pose = pose_order[idx + 1] if idx + 1 < len(pose_order) else None
    return jsonify(
        {
            "ok": True,
            "message": f"Pose {pose.value} berhasil direkam.",
            "pose": pose.value,
            "captured_count": len(emp_stage),
            "next_pose": next_pose,
            "det_confidence": round(float(face.confidence) * 100.0, 1),
            "similarity_vs_front": sim_vs_front,
            "sharpness": round(float(quality.sharpness), 1),
            "preview_data_url": preview_data_url,
        }
    )


@web_bp.post("/enrollment/wizard/commit")
@login_required(UserRole.ADMIN, UserRole.HRD)
def enrollment_wizard_commit() -> Response:
    _check_csrf()
    from app.core.security import EmbeddingCipher
    from app.modules.enrollment.service import REQUIRED_POSES, replace_embeddings_atomic

    employee_id = request.form.get("employee_id", type=int)
    if not employee_id:
        return jsonify({"ok": False, "message": "Karyawan tidak valid."}), 400  # type: ignore[return-value]

    staging: dict[int, dict[str, Any]] = current_app.extensions.setdefault(
        "enrollment_staging", {}
    )
    staged_map = staging.get(employee_id, {})
    required_keys = {p.value for p in REQUIRED_POSES}
    if not required_keys.issubset(staged_map.keys()):
        return jsonify(
            {
                "ok": False,
                "message": "Lengkapi 3 pose wajib terlebih dahulu: depan, kiri, dan kanan.",
            }
        ), 400  # type: ignore[return-value]

    settings = _get_settings()
    if not settings.embedding_encryption_key:
        return jsonify({"ok": False, "message": "EMBEDDING_ENCRYPTION_KEY belum diisi di .env."}), 500  # type: ignore[return-value]

    cipher = EmbeddingCipher(settings.embedding_encryption_key)
    vision = current_app.extensions["vision"]
    model_version = vision.model_version
    # shortcut: tanpa face_landmark.onnx (alignment 5-titik), simpan pose dengan catatan skor rendah alih-alih memblokir pendaftaran.
    threshold = 0.35 if vision.status().landmark_loaded else 0.0
    with session_scope(_get_factory()) as db:
        res = replace_embeddings_atomic(
            db,
            _get_clock(),
            cipher,
            actor_user_id=session.get("user_id"),
            employee_id=employee_id,
            model_version=model_version,
            poses=list(staged_map.values()),
            consistency_threshold=threshold,
        )
    if not res.ok:
        return jsonify({"ok": False, "message": res.message}), 422  # type: ignore[return-value]
    staging.pop(employee_id, None)
    return jsonify({"ok": True, "message": res.message, "pose_similarities": res.pose_similarities})


@web_bp.get("/sessions")
@login_required(UserRole.ADMIN, UserRole.HRD, UserRole.MANAGER)
def sessions_page() -> str:
    snap = current_app.extensions["session_manager"].snapshot()
    with session_scope(_get_factory()) as db:
        rows = db.execute(
            select(VerificationSession, Employee)
            .join(Employee, Employee.id == VerificationSession.employee_id)
            .order_by(VerificationSession.requested_at_utc.desc())
            .limit(25)
        ).all()
        history = [
            {
                "id": vs.id,
                "name": e.full_name,
                "kind": vs.kind,
                "action": vs.action or "-",
                "channel": vs.channel,
                "state": vs.state,
                "note": vs.result_note or "-",
            }
            for vs, e in rows
        ]
    return render_template("sessions.html", snapshot=snap, history=history)


@web_bp.route("/local-attendance", methods=["GET", "POST"])
@login_required()
def local_attendance() -> str | Response:
    emp_id = session.get("employee_id")
    if request.method == "POST":
        _check_csrf()
        if emp_id is None:
            flash("Akun ini belum tertaut ke data karyawan.", "error")
            return redirect(url_for("web.local_attendance"))
        raw_action = request.form.get("action", "")
        if raw_action not in (AttendanceAction.CHECK_IN.value, AttendanceAction.CHECK_OUT.value):
            flash("Aksi absensi tidak valid.", "error")
            return redirect(url_for("web.local_attendance"))
        action = AttendanceAction(raw_action)
        idem = f"web:{emp_id}:{action.value}:{int(_get_clock().now_utc().timestamp())}"
        with session_scope(_get_factory()) as db:
            vs, _raw, msg = create_verification_session(
                db,
                _get_clock(),
                employee_id=int(emp_id),
                kind=VerificationSessionKind.ATTENDANCE,
                action=action,
                channel=AttendanceChannel.WEB_LOCAL,
                idempotency_key=idem,
            )
            vs_id = vs.id if vs else None
            tok_hash = vs.token_hash if vs else ""
        if vs_id is not None:
            ok, qmsg, pos = current_app.extensions["session_manager"].enqueue(
                session_id=vs_id,
                employee_id=int(emp_id),
                kind=VerificationSessionKind.ATTENDANCE,
                action=action,
                channel=AttendanceChannel.WEB_LOCAL,
                token_hash=tok_hash,
                active_timeout_seconds=float(_get_settings().session_active_timeout_seconds),
            )
            flash(f"{qmsg} (posisi antrean: {pos})" if ok else qmsg, "success" if ok else "error")
        else:
            flash(msg, "error")
        return redirect(url_for("web.local_attendance"))

    return render_template("local_attendance.html", has_employee=emp_id is not None)


@web_bp.get("/history")
@login_required()
def history() -> str:
    from pathlib import Path

    from app.core.models import AttendanceEvent

    today = work_date_jakarta(_get_clock().now_utc())
    start_str = request.args.get("start_date", (today - timedelta(days=30)).isoformat())
    end_str = request.args.get("end_date", today.isoformat())
    try:
        start_d = date.fromisoformat(start_str)
        end_d = date.fromisoformat(end_str)
    except ValueError:
        start_d, end_d = today - timedelta(days=30), today

    role = session.get("role")
    emp_filter: int | None = None
    if role == UserRole.EMPLOYEE.value:
        emp_filter = session.get("employee_id")

    photo_dir = Path("instance/attendance_photos")
    with session_scope(_get_factory()) as db:
        from app.modules.attendance.service import auto_close_stale_records

        auto_close_stale_records(db, _get_clock(), employee_id=emp_filter)
        rows = query_attendance_rows(db, start_date=start_d, end_date=end_d, employee_id=emp_filter)
        ev_stmt = select(AttendanceEvent).where(
            AttendanceEvent.work_date >= start_d,
            AttendanceEvent.work_date <= end_d,
        )
        if emp_filter is not None:
            ev_stmt = ev_stmt.where(AttendanceEvent.employee_id == emp_filter)
        events = db.execute(ev_stmt.order_by(AttendanceEvent.id.asc())).scalars().all()
        emp_codes = {
            e.id: e.employee_code
            for e in db.execute(select(Employee)).scalars().all()
        }
        photo_map: dict[tuple[str, str], dict[str, int]] = {}
        for ev in events:
            code = emp_codes.get(ev.employee_id, "")
            pfile = photo_dir / f"event_{ev.id}.jpg"
            if code and pfile.exists():
                key = (ev.work_date.isoformat(), code)
                photo_map.setdefault(key, {})[ev.action] = ev.id

    for row in rows:
        key = (str(row["tanggal"]), str(row["kode"]))
        found = photo_map.get(key, {})
        row["photo_in_id"] = found.get(AttendanceAction.CHECK_IN.value, 0)
        row["photo_out_id"] = found.get(AttendanceAction.CHECK_OUT.value, 0)

    return render_template(
        "history.html",
        rows=rows,
        start_date=start_d.isoformat(),
        end_date=end_d.isoformat(),
    )


@web_bp.get("/history/photo/<int:event_id>")
@login_required()
def history_photo(event_id: int) -> Response:
    from pathlib import Path

    from app.core.models import AttendanceEvent

    with session_scope(_get_factory()) as db:
        ev = db.get(AttendanceEvent, event_id)
        if ev is None:
            abort(404)
        role = session.get("role")
        if role == UserRole.EMPLOYEE.value and ev.employee_id != session.get("employee_id"):
            abort(403)

    photo_path = (Path("instance/attendance_photos") / f"event_{event_id}.jpg").resolve()
    base_dir = Path("instance/attendance_photos").resolve()
    if not str(photo_path).startswith(str(base_dir)) or not photo_path.exists():
        abort(404)
    return send_file(photo_path, mimetype="image/jpeg", max_age=300)


@web_bp.route("/overtime", methods=["GET", "POST"])
@login_required()
def overtime() -> str | Response:
    if request.method == "POST":
        _check_csrf()
        op_type = request.form.get("op", "submit")
        if op_type == "submit":
            emp_id = session.get("employee_id")
            if emp_id is None:
                flash("Akun ini tidak tertaut ke data karyawan.", "error")
            else:
                reason = request.form.get("reason", "").strip()
                with session_scope(_get_factory()) as db:
                    res = submit_overtime_request(
                        db,
                        _get_clock(),
                        _get_policy(),
                        employee_id=int(emp_id),
                        reason=reason,
                        requested_via="web_local",
                    )
                flash(res.message, "success" if res.ok else "error")
        elif op_type == "decide":
            if session.get("role") not in (
                UserRole.ADMIN.value,
                UserRole.HRD.value,
                UserRole.MANAGER.value,
            ):
                abort(403)
            req_id = int(request.form.get("request_id", "0") or "0")
            decision = request.form.get("decision", "")
            note = request.form.get("decision_reason", "")
            status_map = {
                "approved": OvertimeStatus.APPROVED,
                "rejected": OvertimeStatus.REJECTED,
                "cancelled": OvertimeStatus.CANCELLED,
            }
            if decision not in status_map:
                flash("Keputusan tidak valid.", "error")
            else:
                with session_scope(_get_factory()) as db:
                    res = decide_overtime_request(
                        db,
                        _get_clock(),
                        _get_policy(),
                        request_id=req_id,
                        actor_user_id=session.get("user_id"),
                        new_status=status_map[decision],
                        decision_reason=note,
                    )
                flash(res.message, "success" if res.ok else "error")
        return redirect(url_for("web.overtime"))

    role = session.get("role")
    with session_scope(_get_factory()) as db:
        stmt = (
            select(OvertimeRequest, Employee)
            .join(Employee, Employee.id == OvertimeRequest.employee_id)
            .order_by(OvertimeRequest.requested_at_utc.desc())
            .limit(50)
        )
        if role == UserRole.EMPLOYEE.value and session.get("employee_id") is not None:
            stmt = stmt.where(OvertimeRequest.employee_id == int(session["employee_id"]))
        items = [
            {
                "id": ot.id,
                "date": ot.work_date.isoformat(),
                "name": emp.full_name,
                "reason": ot.reason,
                "status": ot.status,
                "minutes": ot.approved_minutes,
            }
            for ot, emp in db.execute(stmt).all()
        ]
    can_decide = role in (UserRole.ADMIN.value, UserRole.HRD.value, UserRole.MANAGER.value)
    return render_template("overtime.html", items=items, can_decide=can_decide)


@web_bp.get("/reports")
@login_required(UserRole.ADMIN, UserRole.HRD, UserRole.MANAGER)
def reports() -> str | Response:
    today = work_date_jakarta(_get_clock().now_utc())
    start_str = request.args.get("start_date", (today - timedelta(days=30)).isoformat())
    end_str = request.args.get("end_date", today.isoformat())
    fmt = request.args.get("format", "")
    try:
        start_d = date.fromisoformat(start_str)
        end_d = date.fromisoformat(end_str)
    except ValueError:
        start_d, end_d = today - timedelta(days=30), today

    with session_scope(_get_factory()) as db:
        rows = query_attendance_rows(db, start_date=start_d, end_date=end_d)

    if fmt == "xlsx":
        data = build_xlsx_bytes(rows, title=f"Laporan Absensi {start_d} s.d. {end_d}")
        return send_file(
            io.BytesIO(data),
            as_attachment=True,
            download_name=f"absensi_{start_d}_{end_d}.xlsx",
            mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )
    if fmt == "pdf":
        data = build_pdf_bytes(rows, title=f"Laporan Absensi {start_d} s.d. {end_d}")
        return send_file(
            io.BytesIO(data),
            as_attachment=True,
            download_name=f"absensi_{start_d}_{end_d}.pdf",
            mimetype="application/pdf",
        )
    return render_template(
        "reports.html",
        rows=rows,
        start_date=start_d.isoformat(),
        end_date=end_d.isoformat(),
    )


@web_bp.get("/accounts")
@login_required(UserRole.ADMIN)
def accounts() -> str:
    with session_scope(_get_factory()) as db:
        rows = db.execute(select(User).order_by(User.username.asc())).scalars().all()
        items = [
            {
                "id": u.id,
                "username": u.username,
                "role": u.role,
                "is_active": u.is_active,
                "last_login": to_jakarta(from_utc_naive(u.last_login_utc)).strftime(
                    "%Y-%m-%d %H:%M"
                )
                if u.last_login_utc
                else "-",
            }
            for u in rows
        ]
        tg_rows = db.execute(
            select(TelegramAccount, Employee).join(
                Employee, Employee.id == TelegramAccount.employee_id
            )
        ).all()
        tg_items = [
            {
                "name": emp.full_name,
                "tg_id": tg.telegram_user_id or "-",
                "verified": tg.is_verified,
            }
            for tg, emp in tg_rows
        ]
    return render_template("accounts.html", items=items, tg_items=tg_items)


@web_bp.get("/audit")
@login_required(UserRole.ADMIN, UserRole.HRD)
def audit() -> str:
    with session_scope(_get_factory()) as db:
        rows = (
            db.execute(select(AuditLog).order_by(AuditLog.created_at_utc.desc()).limit(100))
            .scalars()
            .all()
        )
        items = [
            {
                "time": to_jakarta(from_utc_naive(a.created_at_utc)).strftime("%Y-%m-%d %H:%M:%S")
                if a.created_at_utc
                else "-",
                "action": a.action,
                "target": f"{a.target_type}:{a.target_id}",
                "detail": a.detail,
            }
            for a in rows
        ]
    return render_template("audit.html", items=items)


@web_bp.get("/settings")
@login_required(UserRole.ADMIN)
def settings_page() -> str:
    cfg = _get_settings()
    with session_scope(_get_factory()) as db:
        db_settings = db.execute(select(SystemSetting)).scalars().all()
        extras = [{"key": s.key, "value": s.value, "desc": s.description} for s in db_settings]
    return render_template(
        "settings.html",
        policy={
            "work_start": cfg.work_start_time.isoformat(),
            "work_end": cfg.work_end_time.isoformat(),
            "overtime_cutoff": cfg.overtime_cutoff_time.isoformat(),
            "overtime_max_minutes": cfg.overtime_max_minutes,
            "session_timeout_sec": cfg.session_active_timeout_seconds,
            "camera_source": current_app.extensions["camera"].masked_source,
            "model_version": current_app.extensions["vision"].model_version,
        },
        extras=extras,
    )
