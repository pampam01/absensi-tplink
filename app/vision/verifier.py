from __future__ import annotations

from dataclasses import dataclass

import numpy as np
from numpy.typing import NDArray

from app.vision.onnx_models import FaceDetection, cosine_similarity


@dataclass(frozen=True, slots=True)
class QualityCheckResult:
    ok: bool
    reason: str
    sharpness: float
    brightness: float


@dataclass(frozen=True, slots=True)
class VerificationFrameResult:
    matched: bool
    similarity: float
    reason: str


def check_face_in_roi(
    detections: list[FaceDetection],
    frame_shape: tuple[int, int],
    roi_norm: tuple[float, float, float, float] = (0.15, 0.10, 0.85, 0.90),
) -> tuple[FaceDetection | None, str]:
    """Pastikan tepat satu wajah berada di dalam ROI."""
    h, w = frame_shape
    rx1, ry1, rx2, ry2 = roi_norm[0] * w, roi_norm[1] * h, roi_norm[2] * w, roi_norm[3] * h
    inside: list[FaceDetection] = []
    for det in detections:
        cx = (det.x1 + det.x2) / 2.0
        cy = (det.y1 + det.y2) / 2.0
        if rx1 <= cx <= rx2 and ry1 <= cy <= ry2:
            inside.append(det)
    if len(inside) == 0:
        return None, "Wajah tidak terdeteksi di dalam area (ROI)."
    if len(inside) > 1:
        return None, "Lebih dari satu wajah terdeteksi di area kamera."
    return inside[0], "OK"


def evaluate_face_quality(
    crop_bgr: NDArray[np.uint8],
    *,
    min_size_px: int = 80,
    min_sharpness: float = 40.0,
    min_brightness: float = 45.0,
    max_brightness: float = 225.0,
) -> QualityCheckResult:
    h, w = crop_bgr.shape[:2]
    if min(h, w) < min_size_px:
        return QualityCheckResult(False, "Ukuran wajah terlalu kecil.", 0.0, 0.0)

    import cv2  # type: ignore[import-untyped]

    gray = cv2.cvtColor(crop_bgr, cv2.COLOR_BGR2GRAY)
    sharpness = float(cv2.Laplacian(gray, cv2.CV_64F).var())
    brightness = float(np.mean(gray))
    if sharpness < min_sharpness:
        return QualityCheckResult(False, "Gambar wajah terlalu buram.", sharpness, brightness)
    if brightness < min_brightness or brightness > max_brightness:
        return QualityCheckResult(False, "Pencahayaan wajah kurang ideal.", sharpness, brightness)
    return QualityCheckResult(True, "OK", sharpness, brightness)


class OneToOneVerifier:
    """Verifikasi 1:1 berbasis cosine similarity terhadap template pemilik sesi.

    Tidak pernah menggunakan confidence YOLO sebagai skor identitas.
    """

    def __init__(self, *, threshold: float = 0.45, min_consistent_frames: int = 3) -> None:
        self._threshold = threshold
        self._min_consistent_frames = min_consistent_frames

    def verify_embedding(
        self,
        *,
        probe_embedding: NDArray[np.float32],
        probe_model_version: str,
        reference_embeddings: list[tuple[str, NDArray[np.float32]]],
    ) -> VerificationFrameResult:
        if not reference_embeddings:
            return VerificationFrameResult(False, 0.0, "Template wajah karyawan belum terdaftar.")
        compatible = [vec for ver, vec in reference_embeddings if ver == probe_model_version]
        if not compatible:
            return VerificationFrameResult(
                False,
                0.0,
                "Versi model embedding tidak cocok dengan template terdaftar. Lakukan registrasi ulang.",
            )
        scores = [cosine_similarity(probe_embedding, ref) for ref in compatible]
        best = max(scores)
        if best >= self._threshold:
            return VerificationFrameResult(True, best, "Cocok.")
        return VerificationFrameResult(False, best, "Identitas wajah tidak sesuai pemilik sesi.")

    def check_consistency(
        self, recent_matches: list[VerificationFrameResult]
    ) -> tuple[bool, float]:
        if len(recent_matches) < self._min_consistent_frames:
            return False, 0.0
        window = recent_matches[-self._min_consistent_frames :]
        if all(item.matched for item in window):
            return True, float(np.mean([item.similarity for item in window]))
        return False, float(np.mean([item.similarity for item in window]))
