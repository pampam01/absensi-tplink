from __future__ import annotations

import atexit
import logging

from waitress import serve

from app import create_app
from app.core.config import Settings

logger = logging.getLogger(__name__)


def main() -> None:
    settings = Settings()
    app = create_app(settings, create_tables=False, start_services=True)

    def _shutdown() -> None:
        app.extensions["session_manager"].cancel_all("Server dimatikan.")
        app.extensions["verification_worker"].stop()
        app.extensions["camera"].stop()
        app.extensions["telegram_bot"].stop()
        app.extensions["engine"].dispose()
        lock = app.extensions.get("instance_lock")
        if lock is not None:
            lock.close()
        logger.info("Aplikasi dihentikan dengan rapi.")

    atexit.register(_shutdown)
    logger.info(
        "Menjalankan Waitress satu proses pada %s:%s (threads=%s)",
        settings.app_host,
        settings.app_port,
        settings.waitress_threads,
    )
    serve(
        app,
        host=settings.app_host,
        port=settings.app_port,
        threads=settings.waitress_threads,
    )


if __name__ == "__main__":
    main()
