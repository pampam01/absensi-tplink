from __future__ import annotations

from dataclasses import dataclass

import numpy as np
from numpy.typing import NDArray
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.audit import record_audit
from app.core.clock import Clock, to_utc_naive
from app.core.enums import EnrollmentPose
from app.core.models import Employee, FaceEmbedding
from app.core.security import EmbeddingCipher
from app.vision.onnx_models import cosine_similarity, l2_normalize

REQUIRED_POSES: tuple[EnrollmentPose, ...] = (
    EnrollmentPose.FRONT,
    EnrollmentPose.LEFT,
    EnrollmentPose.RIGHT,
)

OPTIONAL_POSES: tuple[EnrollmentPose, ...] = (
    EnrollmentPose.UP,
    EnrollmentPose.DOWN,
)

ALLOWED_POSES: tuple[EnrollmentPose, ...] = REQUIRED_POSES + OPTIONAL_POSES


@dataclass(frozen=True, slots=True)
class PoseEmbeddingInput:
    pose: EnrollmentPose
    vector: NDArray[np.float32]
    quality_score: float


@dataclass(frozen=True, slots=True)
class EnrollmentResult:
    ok: bool
    message: str
    possible_duplicate_employee_id: int | None = None
    pose_similarities: dict[str, float] | None = None


def replace_embeddings_atomic(
    db: Session,
    clock: Clock,
    cipher: EmbeddingCipher,
    *,
    actor_user_id: int | None,
    employee_id: int,
    model_version: str,
    poses: list[PoseEmbeddingInput],
    consistency_threshold: float = 0.35,
    duplicate_threshold: float = 0.72,
) -> EnrollmentResult:
    """Ganti embedding pose secara atomik (3 pose wajib + maksimal 2 pose pendukung opsional).

    Pose wajib (depan, kiri, kanan) diperiksa konsistensi identitasnya terhadap pose depan
    bila consistency_threshold > 0. Pose pendukung (atas, bawah) disimpan sebagai matriks
    tambahan tanpa pernah memblokir pendaftaran bila cosine rendah.
    """
    emp = db.get(Employee, employee_id)
    if emp is None or not emp.is_active:
        return EnrollmentResult(False, "Karyawan tidak ditemukan atau nonaktif.")

    provided_poses = {p.pose for p in poses}
    if not set(REQUIRED_POSES).issubset(provided_poses):
        return EnrollmentResult(
            False,
            "Registrasi membutuhkan minimal tiga pose wajib: depan, kiri, dan kanan.",
        )
    if not provided_poses.issubset(set(ALLOWED_POSES)) or len(poses) != len(provided_poses):
        return EnrollmentResult(False, "Daftar pose tidak valid atau terdapat duplikasi pose.")

    normalized_map: dict[EnrollmentPose, tuple[NDArray[np.float32], float]] = {}
    for item in poses:
        vec = l2_normalize(np.asarray(item.vector, dtype=np.float32).reshape(-1))
        if vec.size == 0 or not np.all(np.isfinite(vec)) or float(np.linalg.norm(vec)) == 0.0:
            return EnrollmentResult(False, f"Embedding pose {item.pose.value} tidak valid.")
        normalized_map[item.pose] = (vec, float(item.quality_score))

    front_vec = normalized_map[EnrollmentPose.FRONT][0]
    pose_sims: dict[str, float] = {EnrollmentPose.FRONT.value: 1.0}
    low_notes: list[str] = []
    for pose, (vec, _) in normalized_map.items():
        if pose == EnrollmentPose.FRONT:
            continue
        sim = cosine_similarity(front_vec, vec)
        pose_sims[pose.value] = round(float(sim), 4)
        is_required = pose in REQUIRED_POSES
        if is_required and consistency_threshold > 0.0 and sim < consistency_threshold:
            return EnrollmentResult(
                False,
                f"Konsistensi identitas pose wajib {pose.value} terhadap pose depan terlalu rendah "
                f"(cosine {sim:.2f} < {consistency_threshold:.2f}). Coba tengok lebih tipis.",
                pose_similarities=pose_sims,
            )
        if sim < 0.30:
            tag = "wajib" if is_required else "pendukung"
            low_notes.append(f"{pose.value} [{tag}]={sim:.2f}")

    # Tinjau dugaan identitas duplikat lintas karyawan pada versi model yang sama.
    others = (
        db.execute(
            select(FaceEmbedding).where(
                FaceEmbedding.is_active.is_(True),
                FaceEmbedding.employee_id != employee_id,
                FaceEmbedding.model_version == model_version,
            )
        )
        .scalars()
        .all()
    )
    for other in others:
        raw = cipher.decrypt_bytes(other.encrypted_vector)
        other_vec = np.frombuffer(raw, dtype=np.float32)
        if (
            other_vec.shape == front_vec.shape
            and cosine_similarity(front_vec, other_vec) >= duplicate_threshold
        ):
            return EnrollmentResult(
                False,
                "Dugaan identitas duplikat lintas karyawan terdeteksi. Perlu tinjauan HRD.",
                possible_duplicate_employee_id=other.employee_id,
                pose_similarities=pose_sims,
            )

    # Nonaktifkan versi lama dan simpan seluruh pose baru dalam satu transaksi DB.
    old_rows = (
        db.execute(
            select(FaceEmbedding).where(
                FaceEmbedding.employee_id == employee_id,
                FaceEmbedding.is_active.is_(True),
            )
        )
        .scalars()
        .all()
    )
    for row in old_rows:
        row.is_active = False

    now_naive = to_utc_naive(clock.now_utc())
    saved_poses = [p for p in ALLOWED_POSES if p in normalized_map]
    for pose in saved_poses:
        vec, quality = normalized_map[pose]
        encrypted = cipher.encrypt_bytes(vec.astype(np.float32).tobytes())
        db.add(
            FaceEmbedding(
                employee_id=employee_id,
                pose=pose.value,
                model_version=model_version,
                embedding_dim=int(vec.size),
                encrypted_vector=encrypted,
                quality_score=quality,
                is_active=True,
                enrolled_by_user_id=actor_user_id,
                created_at_utc=now_naive,
            )
        )
    db.flush()

    record_audit(
        db,
        clock,
        actor_user_id=actor_user_id,
        action="enrollment.replace_atomic",
        target_type="employee",
        target_id=employee_id,
        detail=f"model_version={model_version};poses={len(saved_poses)}",
    )
    base_msg = f"{len(saved_poses)} template wajah berhasil disimpan secara atomik."
    if low_notes:
        return EnrollmentResult(
            True,
            f"{base_msg} Catatan kemiripan rendah: {', '.join(low_notes)}.",
            pose_similarities=pose_sims,
        )
    return EnrollmentResult(True, base_msg, pose_similarities=pose_sims)


def load_active_embeddings(
    db: Session,
    cipher: EmbeddingCipher,
    *,
    employee_id: int,
) -> list[tuple[str, NDArray[np.float32]]]:
    rows = (
        db.execute(
            select(FaceEmbedding).where(
                FaceEmbedding.employee_id == employee_id,
                FaceEmbedding.is_active.is_(True),
            )
        )
        .scalars()
        .all()
    )
    result: list[tuple[str, NDArray[np.float32]]] = []
    for row in rows:
        raw = cipher.decrypt_bytes(row.encrypted_vector)
        vec = np.frombuffer(raw, dtype=np.float32).copy()
        result.append((row.model_version, vec))
    return result
