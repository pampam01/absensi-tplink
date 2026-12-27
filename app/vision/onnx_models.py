from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
from numpy.typing import NDArray

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class FaceDetection:
    x1: float
    y1: float
    x2: float
    y2: float
    confidence: float


@dataclass(frozen=True, slots=True)
class ModelContractStatus:
    detector_loaded: bool
    landmark_loaded: bool
    arcface_loaded: bool
    model_version: str
    providers: tuple[str, ...]
    detail: str


def letterbox_image(
    image: NDArray[np.uint8], target_size: int = 640
) -> tuple[NDArray[np.uint8], float, tuple[int, int]]:
    """Resize menjaga rasio aspek ke persegi dengan padding abu-abu 114."""
    h, w = image.shape[:2]
    scale = min(target_size / h, target_size / w)
    new_w, new_h = round(w * scale), round(h * scale)
    pad_w = (target_size - new_w) // 2
    pad_h = (target_size - new_h) // 2

    canvas = np.full((target_size, target_size, 3), 114, dtype=np.uint8)
    import cv2  # type: ignore[import-untyped]

    resized = cv2.resize(image, (new_w, new_h), interpolation=cv2.INTER_LINEAR)
    canvas[pad_h : pad_h + new_h, pad_w : pad_w + new_w] = resized
    return canvas, scale, (pad_w, pad_h)


def nms_boxes(boxes: list[FaceDetection], iou_threshold: float = 0.45) -> list[FaceDetection]:
    if not boxes:
        return []
    ordered = sorted(boxes, key=lambda b: b.confidence, reverse=True)
    kept: list[FaceDetection] = []
    for candidate in ordered:
        if all(_iou(candidate, prev) <= iou_threshold for prev in kept):
            kept.append(candidate)
    return kept


def _iou(a: FaceDetection, b: FaceDetection) -> float:
    ix1, iy1 = max(a.x1, b.x1), max(a.y1, b.y1)
    ix2, iy2 = min(a.x2, b.x2), min(a.y2, b.y2)
    inter = max(0.0, ix2 - ix1) * max(0.0, iy2 - iy1)
    area_a = max(0.0, a.x2 - a.x1) * max(0.0, a.y2 - a.y1)
    area_b = max(0.0, b.x2 - b.x1) * max(0.0, b.y2 - b.y1)
    denom = area_a + area_b - inter
    return inter / denom if denom > 0 else 0.0


def l2_normalize(vec: NDArray[np.float32]) -> NDArray[np.float32]:
    norm = float(np.linalg.norm(vec))
    if norm <= 1e-12 or not np.isfinite(norm):
        return np.zeros_like(vec, dtype=np.float32)
    return (vec / norm).astype(np.float32)


def cosine_similarity(a: NDArray[np.float32], b: NDArray[np.float32]) -> float:
    an = l2_normalize(a)
    bn = l2_normalize(b)
    if an.shape != bn.shape or an.size == 0:
        raise ValueError("Dimensi embedding tidak kompatibel.")
    return float(np.clip(np.dot(an, bn), -1.0, 1.0))


class OnnxVisionBundle:
    """Loader tunggal ONNX CPU untuk YOLO11n face, landmark, dan ArcFace.

    Bila file model belum tersedia di disk, bundle tetap hidup dalam status
    unloaded sehingga aplikasi menampilkan kesehatan model yang jujur.
    """

    def __init__(
        self,
        *,
        detector_path: str,
        manifest_path: str,
        landmark_path: str,
        arcface_path: str,
        model_version: str,
    ) -> None:
        self._detector_path = Path(detector_path)
        self._manifest_path = Path(manifest_path)
        self._landmark_path = Path(landmark_path)
        self._arcface_path = Path(arcface_path)
        self._model_version = model_version
        self._manifest: dict[str, Any] = {}
        self._detector_session: Any = None
        self._landmark_session: Any = None
        self._arcface_session: Any = None
        self._providers: tuple[str, ...] = ()
        self._detail = "Model ONNX belum dimuat."

    @property
    def model_version(self) -> str:
        return str(self._manifest.get("model_version", self._model_version))

    def load_once(self) -> ModelContractStatus:
        if self._manifest_path.exists():
            try:
                loaded = json.loads(self._manifest_path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    self._manifest = loaded
            except Exception as exc:
                self._detail = f"Manifest model tidak valid: {exc}"
                return self.status()

        try:
            import onnxruntime as ort  # type: ignore[import-untyped]

            providers = ["CPUExecutionProvider"]
            self._providers = tuple(ort.get_available_providers())
            loaded_names: list[str] = []
            missing_names: list[str] = []

            if self._detector_path.exists():
                self._detector_session = ort.InferenceSession(
                    str(self._detector_path), providers=providers
                )
                loaded_names.append(self._detector_path.name)
            else:
                missing_names.append(self._detector_path.name)

            if self._landmark_path.exists():
                self._landmark_session = ort.InferenceSession(
                    str(self._landmark_path), providers=providers
                )
                loaded_names.append(self._landmark_path.name)

            if self._arcface_path.exists():
                self._arcface_session = ort.InferenceSession(
                    str(self._arcface_path), providers=providers
                )
                loaded_names.append(self._arcface_path.name)
            else:
                missing_names.append(self._arcface_path.name)

            if loaded_names and not missing_names:
                self._detail = (
                    f"Model ONNX aktif pada CPUExecutionProvider ({', '.join(loaded_names)})."
                )
            elif loaded_names:
                self._detail = (
                    f"Aktif sebagian ({', '.join(loaded_names)}); "
                    f"belum tersedia: {', '.join(missing_names)}."
                )
            else:
                self._detail = f"Berkas model belum tersedia: {', '.join(missing_names)}"
        except Exception as exc:
            self._detail = f"Gagal memuat ONNX Runtime: {exc}"
            logger.warning("%s", self._detail)
        return self.status()

    def status(self) -> ModelContractStatus:
        return ModelContractStatus(
            detector_loaded=self._detector_session is not None,
            landmark_loaded=self._landmark_session is not None,
            arcface_loaded=self._arcface_session is not None,
            model_version=self.model_version,
            providers=self._providers,
            detail=self._detail,
        )

    def detect_faces(
        self,
        frame_bgr: NDArray[np.uint8],
        conf_threshold: float = 0.45,
        iou_threshold: float = 0.45,
    ) -> list[FaceDetection]:
        if self._detector_session is None:
            raise RuntimeError("Detector ONNX belum tersedia.")
        img_size = int(self._manifest.get("input_size", 640))
        canvas, scale, (pad_w, pad_h) = letterbox_image(frame_bgr, target_size=img_size)
        rgb = canvas[:, :, ::-1].astype(np.float32) / 255.0
        tensor = np.transpose(rgb, (2, 0, 1))[np.newaxis, ...]
        input_name = self._detector_session.get_inputs()[0].name
        raw_out = self._detector_session.run(None, {input_name: tensor})[0]
        preds = np.squeeze(raw_out)
        if preds.ndim == 2 and preds.shape[0] in (5, 6) and preds.shape[1] > preds.shape[0]:
            preds = preds.T
        if preds.ndim != 2 or preds.shape[1] < 5:
            return []

        boxes: list[FaceDetection] = []
        h, w = frame_bgr.shape[:2]
        for row in preds:
            cx, cy, bw, bh, score = (
                float(row[0]),
                float(row[1]),
                float(row[2]),
                float(row[3]),
                float(row[4]),
            )
            if score < conf_threshold:
                continue
            x1 = max(0.0, min(float(w), (cx - bw / 2 - pad_w) / scale))
            y1 = max(0.0, min(float(h), (cy - bh / 2 - pad_h) / scale))
            x2 = max(0.0, min(float(w), (cx + bw / 2 - pad_w) / scale))
            y2 = max(0.0, min(float(h), (cy + bh / 2 - pad_h) / scale))
            if x2 > x1 and y2 > y1:
                boxes.append(FaceDetection(x1=x1, y1=y1, x2=x2, y2=y2, confidence=score))
        return nms_boxes(boxes, iou_threshold=iou_threshold)

    def extract_embedding(self, aligned_face_bgr: NDArray[np.uint8]) -> NDArray[np.float32]:
        if self._arcface_session is None:
            raise RuntimeError("Model ArcFace ONNX belum tersedia.")
        import cv2  # type: ignore[import-untyped]

        resized = cv2.resize(aligned_face_bgr, (112, 112), interpolation=cv2.INTER_LINEAR)
        rgb = resized[:, :, ::-1].astype(np.float32)
        normalized = (rgb - 127.5) / 128.0
        tensor = np.transpose(normalized, (2, 0, 1))[np.newaxis, ...]
        input_name = self._arcface_session.get_inputs()[0].name
        out = np.asarray(self._arcface_session.run(None, {input_name: tensor})[0], dtype=np.float32)
        return l2_normalize(out.reshape(-1))
