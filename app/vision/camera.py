from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote

import numpy as np
from numpy.typing import NDArray

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class CapturedFrame:
    frame_number: int
    monotonic_ts: float
    image: NDArray[np.uint8]


def build_rtsp_url(host: str, port: int, path: str, username: str, password: str) -> str:
    clean_path = path.lstrip("/")
    if username and password:
        return f"rtsp://{quote(username, safe='')}:{quote(password, safe='')}@{host}:{port}/{clean_path}"
    if username:
        return f"rtsp://{quote(username, safe='')}@{host}:{port}/{clean_path}"
    return f"rtsp://{host}:{port}/{clean_path}"


def mask_rtsp_url(host: str, port: int, path: str) -> str:
    """Format URL aman untuk log dan UI tanpa username/password."""
    return f"rtsp://***@{host}:{port}/{path.lstrip('/')}"


class TapoCameraStream:
    """Satu koneksi RTSP Tapo C200C dengan buffer hanya frame terbaru dan reconnect backoff.

    Tidak merekam video terus-menerus dan tidak pernah menuliskan kredensial ke log.
    """

    def __init__(
        self,
        *,
        host: str,
        port: int = 554,
        path: str = "stream1",
        username: str = "",
        password: str = "",
        timeout_sec: float = 5.0,
        fixture_path: str | None = None,
    ) -> None:
        self._host = host
        self._port = port
        self._path = path
        self._username = username
        self._password = password
        self._timeout_sec = timeout_sec
        self._fixture_path = fixture_path

        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._latest: CapturedFrame | None = None
        self._connected = False
        self._frame_seq = 0
        self._last_error: str | None = None

    @property
    def host(self) -> str:
        return self._host

    @property
    def masked_source(self) -> str:
        if self._fixture_path:
            return f"fixture:{self._fixture_path}"
        return mask_rtsp_url(self._host, self._port, self._path)

    def update_host(self, new_host: str, *, restart: bool = True) -> None:
        cleaned = new_host.strip()
        if not cleaned:
            raise ValueError("Host/IP kamera tidak boleh kosong.")
        was_running = self._thread is not None and self._thread.is_alive()
        self.stop()
        self._host = cleaned
        with self._lock:
            self._last_error = None
        if restart and (was_running or (self._username and self._password)):
            self.start()

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(
            target=self._run_loop, name="tapo-rtsp-capture", daemon=True
        )
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        if self._thread is not None:
            self._thread.join(timeout=3.0)
            self._thread = None
        with self._lock:
            self._connected = False
            self._latest = None

    def health(self) -> dict[str, Any]:
        with self._lock:
            latest = self._latest
            age = (time.monotonic() - latest.monotonic_ts) if latest else None
            return {
                "connected": self._connected,
                "source": self.masked_source,
                "frame_number": self._frame_seq,
                "frame_age_sec": round(age, 3) if age is not None else None,
                "last_error": self._last_error,
            }

    def get_latest_frame(
        self,
        *,
        min_frame_number: int = 0,
        max_age_sec: float = 2.0,
    ) -> CapturedFrame | None:
        with self._lock:
            frame = self._latest
        if frame is None:
            return None
        if frame.frame_number <= min_frame_number:
            return None
        if (time.monotonic() - frame.monotonic_ts) > max_age_sec:
            return None
        return frame

    def _run_loop(self) -> None:
        import os

        # Paksa RTSP memakai TCP agar bebas packet loss H.264 di jaringan Wi-Fi Tapo.
        os.environ.setdefault(
            "OPENCV_FFMPEG_CAPTURE_OPTIONS",
            "rtsp_transport;tcp|stimeout;5000000",
        )
        import cv2  # type: ignore[import-untyped]

        backoff = 1.0
        while not self._stop_event.is_set():
            source = (
                self._fixture_path
                if self._fixture_path
                else build_rtsp_url(
                    self._host, self._port, self._path, self._username, self._password
                )
            )
            cap = (
                cv2.VideoCapture(source, cv2.CAP_FFMPEG)
                if not self._fixture_path
                else cv2.VideoCapture(source)
            )
            if not self._fixture_path:
                cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
                timeout_ms = int(self._timeout_sec * 1000)
                cap.set(cv2.CAP_PROP_OPEN_TIMEOUT_MSEC, timeout_ms)
                cap.set(cv2.CAP_PROP_READ_TIMEOUT_MSEC, timeout_ms)

            if not cap.isOpened():
                with self._lock:
                    self._connected = False
                    self._latest = None
                    self._last_error = "Gagal membuka stream kamera."
                cap.release()
                logger.warning(
                    "Koneksi kamera gagal (%s); coba lagi dalam %.1fs", self.masked_source, backoff
                )
                self._stop_event.wait(backoff)
                backoff = min(backoff * 2.0, 30.0)
                continue

            backoff = 1.0
            with self._lock:
                self._connected = True
                self._last_error = None
                self._latest = None  # Buang frame lama saat reconnect.

            try:
                while not self._stop_event.is_set():
                    ok, raw_frame = cap.read()
                    if not ok or raw_frame is None:
                        if self._fixture_path:
                            cap.set(cv2.CAP_PROP_POS_FRAMES, 0)
                            continue
                        with self._lock:
                            self._connected = False
                            self._latest = None
                            self._last_error = "Frame kamera terputus."
                        break
                    arr = np.asarray(raw_frame, dtype=np.uint8)
                    with self._lock:
                        self._frame_seq += 1
                        self._latest = CapturedFrame(
                            frame_number=self._frame_seq,
                            monotonic_ts=time.monotonic(),
                            image=arr,
                        )
            finally:
                cap.release()
                with self._lock:
                    self._connected = False
            if not self._stop_event.is_set():
                self._stop_event.wait(backoff)
                backoff = min(backoff * 2.0, 30.0)
