from __future__ import annotations

import threading
import time
from collections import deque
from dataclasses import dataclass, field

from app.core.enums import (
    AttendanceAction,
    AttendanceChannel,
    VerificationSessionKind,
    VerificationSessionState,
)


@dataclass(slots=True)
class QueuedSession:
    session_id: int
    employee_id: int
    kind: VerificationSessionKind
    action: AttendanceAction | None
    channel: AttendanceChannel
    token_hash: str
    enqueued_monotonic: float
    ttl_seconds: float
    active_timeout_seconds: float
    state: VerificationSessionState = VerificationSessionState.QUEUED
    activated_monotonic: float | None = None
    activation_frame_seq: int = 0
    note: str = ""
    done_event: threading.Event = field(default_factory=threading.Event)


class SingleCameraSessionManager:
    """Satu kamera hanya melayani satu sesi aktif (absensi atau registrasi).

    Antrean FIFO terbatas, satu permintaan aktif/antre per karyawan, dan timeout
    15 detik hanya berjalan setelah sesi menjadi ACTIVE (bukan saat menunggu).
    """

    def __init__(self, *, max_queue_size: int = 20, queue_ttl_seconds: float = 180.0) -> None:
        self._max_queue_size = max_queue_size
        self._queue_ttl_seconds = queue_ttl_seconds
        self._lock = threading.Lock()
        self._queue: deque[QueuedSession] = deque()
        self._active: QueuedSession | None = None

    def enqueue(
        self,
        *,
        session_id: int,
        employee_id: int,
        kind: VerificationSessionKind,
        action: AttendanceAction | None,
        channel: AttendanceChannel,
        token_hash: str,
        active_timeout_seconds: float,
    ) -> tuple[bool, str, int]:
        now = time.monotonic()
        with self._lock:
            self._prune_expired_locked(now)
            if self._active and self._active.employee_id == employee_id:
                return False, "Anda masih memiliki sesi aktif pada kamera.", 0
            if any(item.employee_id == employee_id for item in self._queue):
                return False, "Permintaan Anda sudah ada di dalam antrean kamera.", 0
            if len(self._queue) >= self._max_queue_size:
                return False, "Antrean kamera penuh. Silakan coba beberapa saat lagi.", -1

            item = QueuedSession(
                session_id=session_id,
                employee_id=employee_id,
                kind=kind,
                action=action,
                channel=channel,
                token_hash=token_hash,
                enqueued_monotonic=now,
                ttl_seconds=self._queue_ttl_seconds,
                active_timeout_seconds=active_timeout_seconds,
            )
            self._queue.append(item)
            position = len(self._queue)
            return True, "Permintaan masuk antrean kamera.", position

    def activate_next(self, *, current_frame_seq: int = 0) -> QueuedSession | None:
        now = time.monotonic()
        with self._lock:
            self._prune_expired_locked(now)
            if self._active is not None:
                return self._active
            if not self._queue:
                return None
            nxt = self._queue.popleft()
            nxt.state = VerificationSessionState.ACTIVE
            nxt.activated_monotonic = now
            nxt.activation_frame_seq = current_frame_seq
            self._active = nxt
            return nxt

    def is_active_timed_out(self) -> bool:
        now = time.monotonic()
        with self._lock:
            if self._active is None or self._active.activated_monotonic is None:
                return False
            return (now - self._active.activated_monotonic) >= self._active.active_timeout_seconds

    def finish_active(
        self,
        *,
        session_id: int,
        state: VerificationSessionState,
        note: str = "",
    ) -> QueuedSession | None:
        with self._lock:
            if self._active is None or self._active.session_id != session_id:
                return None
            finished = self._active
            finished.state = state
            finished.note = note
            finished.done_event.set()
            self._active = None
            return finished

    def cancel_by_employee(self, employee_id: int) -> list[int]:
        cancelled_ids: list[int] = []
        with self._lock:
            remaining: deque[QueuedSession] = deque()
            while self._queue:
                item = self._queue.popleft()
                if item.employee_id == employee_id:
                    item.state = VerificationSessionState.CANCELLED
                    item.done_event.set()
                    cancelled_ids.append(item.session_id)
                else:
                    remaining.append(item)
            self._queue = remaining
            if self._active and self._active.employee_id == employee_id:
                self._active.state = VerificationSessionState.CANCELLED
                self._active.done_event.set()
                cancelled_ids.append(self._active.session_id)
                self._active = None
        return cancelled_ids

    def cancel_all(self, reason: str = "Layanan dihentikan atau dimulai ulang.") -> list[int]:
        ids: list[int] = []
        with self._lock:
            if self._active is not None:
                self._active.state = VerificationSessionState.CANCELLED
                self._active.note = reason
                self._active.done_event.set()
                ids.append(self._active.session_id)
                self._active = None
            while self._queue:
                item = self._queue.popleft()
                item.state = VerificationSessionState.CANCELLED
                item.note = reason
                item.done_event.set()
                ids.append(item.session_id)
        return ids

    def snapshot(self) -> dict[str, object]:
        now = time.monotonic()
        with self._lock:
            self._prune_expired_locked(now)
            active_info: dict[str, object] | None = None
            if self._active is not None:
                elapsed = (
                    round(now - self._active.activated_monotonic, 1)
                    if self._active.activated_monotonic is not None
                    else 0.0
                )
                active_info = {
                    "session_id": self._active.session_id,
                    "employee_id": self._active.employee_id,
                    "kind": self._active.kind.value,
                    "action": self._active.action.value if self._active.action else None,
                    "channel": self._active.channel.value,
                    "elapsed_sec": elapsed,
                    "timeout_sec": self._active.active_timeout_seconds,
                }
            return {
                "active": active_info,
                "queue_length": len(self._queue),
                "queue": [
                    {
                        "session_id": item.session_id,
                        "employee_id": item.employee_id,
                        "kind": item.kind.value,
                        "action": item.action.value if item.action else None,
                        "channel": item.channel.value,
                    }
                    for item in self._queue
                ],
            }

    def _prune_expired_locked(self, now: float) -> None:
        fresh: deque[QueuedSession] = deque()
        while self._queue:
            item = self._queue.popleft()
            if (now - item.enqueued_monotonic) >= item.ttl_seconds:
                item.state = VerificationSessionState.TIMEOUT
                item.note = "Antrean kedaluwarsa sebelum giliran kamera aktif."
                item.done_event.set()
            else:
                fresh.append(item)
        self._queue = fresh
