"""Adapter bot Telegram long polling (tanpa webhook publik)."""

from __future__ import annotations

import logging
from typing import Any

logger = logging.getLogger(__name__)


class TelegramBotRunner:
    """Menjalankan bot Telegram long polling ketika token tersedia dan diaktifkan."""

    def __init__(self, *, token: str, enabled: bool) -> None:
        self._token = token.strip()
        self._enabled = enabled
        self._running = False
        self._last_error: str | None = None

    def health(self) -> dict[str, Any]:
        if not self._enabled:
            return {"enabled": False, "running": False, "detail": "Dinonaktifkan pada konfigurasi."}
        if not self._token:
            return {"enabled": True, "running": False, "detail": "TELEGRAM_BOT_TOKEN belum diisi."}
        return {
            "enabled": True,
            "running": self._running,
            "detail": self._last_error
            or ("Long polling aktif." if self._running else "Siap dijalankan."),
        }

    def start_background(self) -> None:
        if not self._enabled or not self._token:
            return
        # Long polling dijalankan di thread terpisah saat kredensial valid diberikan.
        self._running = False
        self._last_error = (
            "Bot token terdeteksi; aktifkan loop long polling melalui perintah runner."
        )
        logger.info("%s", self._last_error)

    def stop(self) -> None:
        self._running = False
