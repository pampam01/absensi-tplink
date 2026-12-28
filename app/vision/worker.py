"""Worker latar belakang pemroses antrean kamera -> verifikasi 1:1 -> commit DB -> outbox."""

from __future__ import annotations

import logging
import threading
import time
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.core.clock import Clock, to_utc_naive
from app.core.config import Settings
from app.core.db import session_scope
from app.core.enums import (
    OutboxStatus,
    VerificationSessionKind,
    VerificationSessionState,
)
from app.core.models import NotificationOutbox, TelegramAccount, VerificationSession
from app.core.policy import AttendancePolicy
from app.core.security import EmbeddingCipher
from app.modules.attendance.service import commit_verified_attendance
from app.modules.enrollment.service import load_active_embeddings
from app.vision.camera import TapoCameraStream
from app.vision.onnx_models import OnnxVisionBundle
from app.vision.session_manager import QueuedSession, SingleCameraSessionManager
from app.vision.verifier import (
    OneToOneVerifier,
    VerificationFrameResult,
    check_face_in_roi,
    evaluate_face_quality,
)

logger = logging.getLogger(__name__)


class VerificationWorker:
    """Memproses satu sesi kamera aktif secara berurutan; AI berhenti total saat idle."""

    def __init__(
        self,
        *,
        settings: Settings,
        session_factory: sessionmaker[Session],
        clock: Clock,
        policy: AttendancePolicy,
        camera: TapoCameraStream,
        vision: OnnxVisionBundle,
        session_manager: SingleCameraSessionManager,
        photo_queue: dict[str, bytes] | None = None,
    ) -> None:
        self._settings = settings
        self._session_factory = session_factory
        self._clock = clock
        self._policy = policy
        self._camera = camera
        self._vision = vision
        self._session_manager = session_manager
        self._photo_queue = photo_queue
        self._verifier = OneToOneVerifier(
            threshold=settings.face_match_threshold,
            min_consistent_frames=settings.face_min_consistent_frames,
        )
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(
            target=self._run_loop, name="vision-verification-worker", daemon=True
        )
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        if self._thread is not None:
            self._thread.join(timeout=3.0)
            self._thread = None

    def _run_loop(self) -> None:
        while not self._stop_event.is_set():
            cam_health = self._camera.health()
            current_seq = int(cam_health.get("frame_number") or 0)
            active = self._session_manager.activate_next(current_frame_seq=current_seq)
            if active is None:
                self._stop_event.wait(0.2)
                continue
            if active.kind != VerificationSessionKind.ATTENDANCE or active.action is None:
                self._session_manager.finish_active(
                    session_id=active.session_id,
                    state=VerificationSessionState.FAILED,
                    note="Jenis sesi tidak ditangani oleh worker absensi.",
                )
                continue
            try:
                self._process_attendance_session(active)
            except Exception as exc:
                logger.warning("Kesalahan worker verifikasi: %s", type(exc).__name__)
                self._finalize_failure(
                    active,
                    VerificationSessionState.FAILED,
                    "Terjadi kesalahan internal saat verifikasi wajah.",
                )

    def _process_attendance_session(self, active: QueuedSession) -> None:
        status = self._vision.status()
        if not status.detector_loaded or not status.arcface_loaded:
            self._finalize_failure(
                active,
                VerificationSessionState.FAILED,
                "Model ONNX belum lengkap untuk verifikasi wajah.",
            )
            return
        if not self._settings.embedding_encryption_key:
            self._finalize_failure(
                active,
                VerificationSessionState.FAILED,
                "Kunci enkripsi embedding belum dikonfigurasi.",
            )
            return

        cipher = EmbeddingCipher(self._settings.embedding_encryption_key)
        with session_scope(self._session_factory) as db:
            refs = load_active_embeddings(db, cipher, employee_id=active.employee_id)
            vs = db.get(VerificationSession, active.session_id)
            if vs is not None:
                vs.state = VerificationSessionState.ACTIVE.value
                vs.activated_at_utc = to_utc_naive(self._clock.now_utc())
            idem_key = vs.idempotency_key if vs is not None else f"vs:{active.session_id}"

        if not refs:
            self._finalize_failure(
                active,
                VerificationSessionState.FAILED,
                "Template wajah Anda belum terdaftar. Hubungi HRD untuk registrasi.",
            )
            return

        last_seen_seq = active.activation_frame_seq
        matches: list[VerificationFrameResult] = []
        last_reason = "Wajah belum terdeteksi di dalam area kamera."

        while not self._stop_event.is_set():
            if self._session_manager.is_active_timed_out():
                self._finalize_failure(
                    active,
                    VerificationSessionState.TIMEOUT,
                    f"Waktu verifikasi habis ({last_reason}). Silakan coba lagi.",
                )
                return

            snap = self._session_manager.snapshot()
            active_snap = snap.get("active")
            if not isinstance(active_snap, dict) or active_snap.get("session_id") != active.session_id:
                return

            frame = self._camera.get_latest_frame(
                min_frame_number=last_seen_seq,
                max_age_sec=2.0,
            )
            if frame is None:
                time.sleep(0.1)
                continue
            last_seen_seq = frame.frame_number

            dets = self._vision.detect_faces(frame.image, conf_threshold=0.45)
            face, roi_msg = check_face_in_roi(dets, (frame.image.shape[0], frame.image.shape[1]))
            if face is None:
                last_reason = roi_msg
                matches.clear()
                continue

            h, w = frame.image.shape[:2]
            x1, y1 = max(0, int(face.x1)), max(0, int(face.y1))
            x2, y2 = min(w, int(face.x2)), min(h, int(face.y2))
            bw, bh = max(1, x2 - x1), max(1, y2 - y1)
            side = int(max(bw, bh))
            cx, cy = (x1 + x2) // 2, (y1 + y2) // 2
            sx1, sy1 = max(0, cx - side // 2), max(0, cy - side // 2)
            sx2, sy2 = min(w, sx1 + side), min(h, sy1 + side)
            crop = frame.image[sy1:sy2, sx1:sx2]

            quality = evaluate_face_quality(crop, min_size_px=60, min_sharpness=20.0)
            if not quality.ok:
                last_reason = quality.reason
                matches.clear()
                continue

            probe = self._vision.extract_embedding(crop)
            ver = self._verifier.verify_embedding(
                probe_embedding=probe,
                probe_model_version=self._vision.model_version,
                reference_embeddings=refs,
            )
            if ver.matched:
                matches.append(ver)
                consistent, avg_sim = self._verifier.check_consistency(matches)
                if consistent:
                    assert active.action is not None
                    # shortcut: simpan bukti foto JPEG berbingkai sesuai permintaan HRD/user (folder instance/ di-gitignore).
                    proof_bytes: bytes | None = None
                    import cv2  # type: ignore[import-untyped]

                    proof = frame.image.copy()
                    cv2.rectangle(proof, (x1, y1), (x2, y2), (15, 165, 110), 3)
                    proof = cv2.flip(proof, 1)
                    if w > 640:
                        proof = cv2.resize(
                            proof,
                            (640, int(h * (640 / w))),
                            interpolation=cv2.INTER_AREA,
                        )
                    ok_jpg, jpg_buf = cv2.imencode(
                        ".jpg", proof, [int(cv2.IMWRITE_JPEG_QUALITY), 80]
                    )
                    if ok_jpg:
                        proof_bytes = jpg_buf.tobytes()
                        if self._photo_queue is not None:
                            self._photo_queue[f"att:{idem_key}"] = proof_bytes

                    with session_scope(self._session_factory) as db:
                        res = commit_verified_attendance(
                            db,
                            self._clock,
                            self._policy,
                            employee_id=active.employee_id,
                            action=active.action,
                            channel=active.channel,
                            idempotency_key=idem_key,
                            verification_session_id=active.session_id,
                            similarity_score=round(avg_sim, 4),
                            note=f"Verifikasi 1:1 cocok (cosine {avg_sim:.2f}).",
                        )
                    if res.ok and res.event_id is not None and proof_bytes is not None:
                        photo_dir = Path("instance/attendance_photos")
                        photo_dir.mkdir(parents=True, exist_ok=True)
                        (photo_dir / f"event_{res.event_id}.jpg").write_bytes(proof_bytes)
                    final_state = (
                        VerificationSessionState.SUCCEEDED
                        if res.ok
                        else VerificationSessionState.FAILED
                    )
                    self._session_manager.finish_active(
                        session_id=active.session_id,
                        state=final_state,
                        note=res.message,
                    )
                    return
            else:
                last_reason = f"{ver.reason} (cosine {ver.similarity:.2f})"
                matches.clear()

    def _finalize_failure(
        self,
        active: QueuedSession,
        state: VerificationSessionState,
        note: str,
    ) -> None:
        now_naive = to_utc_naive(self._clock.now_utc())
        with session_scope(self._session_factory) as db:
            vs = db.get(VerificationSession, active.session_id)
            if vs is not None and vs.state in (
                VerificationSessionState.QUEUED.value,
                VerificationSessionState.ACTIVE.value,
            ):
                vs.state = state.value
                vs.result_note = note[:255]
                vs.completed_at_utc = now_naive
            tg = db.execute(
                select(TelegramAccount).where(
                    TelegramAccount.employee_id == active.employee_id,
                    TelegramAccount.is_verified.is_(True),
                    TelegramAccount.telegram_user_id.is_not(None),
                )
            ).scalar_one_or_none()
            if tg is not None and tg.telegram_user_id is not None:
                db.add(
                    NotificationOutbox(
                        dedup_key=f"vs_fail:{active.session_id}",
                        employee_id=active.employee_id,
                        telegram_user_id=tg.telegram_user_id,
                        kind="verification_failed",
                        message=f"Verifikasi gagal: {note}",
                        status=OutboxStatus.PENDING.value,
                        next_retry_utc=now_naive,
                        created_at_utc=now_naive,
                    )
                )
        self._session_manager.finish_active(
            session_id=active.session_id,
            state=state,
            note=note,
        )
