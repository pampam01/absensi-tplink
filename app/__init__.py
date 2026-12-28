from __future__ import annotations

import logging
import os
import secrets
from logging.handlers import RotatingFileHandler
from pathlib import Path

from flask import Flask, Response, g, request, session
from sqlalchemy import text
from sqlalchemy.orm import Session, sessionmaker

from app.core.clock import Clock, SystemClock
from app.core.config import Settings
from app.core.db import Base, build_engine, build_session_factory
from app.core.policy import AttendancePolicy
from app.telegram.bot import TelegramBotRunner
from app.vision.camera import TapoCameraStream
from app.vision.onnx_models import OnnxVisionBundle
from app.vision.session_manager import SingleCameraSessionManager
from app.vision.worker import VerificationWorker


def _configure_logging(settings: Settings) -> None:
    log_dir = Path("logs")
    log_dir.mkdir(parents=True, exist_ok=True)
    root = logging.getLogger()
    root.setLevel(settings.log_level.upper())
    if not root.handlers:
        fmt = logging.Formatter("%(asctime)s %(levelname)s [%(name)s] %(message)s")
        file_handler = RotatingFileHandler(
            log_dir / "app.log",
            maxBytes=settings.log_max_bytes,
            backupCount=settings.log_backup_count,
            encoding="utf-8",
        )
        file_handler.setFormatter(fmt)
        stream_handler = logging.StreamHandler()
        stream_handler.setFormatter(fmt)
        root.addHandler(file_handler)
        root.addHandler(stream_handler)
    # Cegah httpx/httpcore mencetak URL Telegram yang memuat bot token ke log.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)


def _acquire_single_instance_lock() -> object | None:
    lock_path = Path("instance/server.lock")
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    handle = lock_path.open("a+b")
    try:
        if os.name == "nt":
            import msvcrt

            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        return handle
    except OSError:
        handle.close()
        return None


def create_app(
    settings: Settings | None = None,
    *,
    clock: Clock | None = None,
    create_tables: bool = False,
    start_services: bool = False,
) -> Flask:
    cfg = settings or Settings()
    cfg.ensure_dirs()
    _configure_logging(cfg)

    app = Flask(
        __name__,
        template_folder=str(Path(__file__).resolve().parent / "templates"),
        static_folder=str(Path(__file__).resolve().parent / "static"),
    )
    app.config["SECRET_KEY"] = cfg.app_secret_key
    app.config["SESSION_COOKIE_HTTPONLY"] = True
    app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
    app.config["SESSION_COOKIE_SECURE"] = cfg.session_cookie_secure
    app.config["MAX_CONTENT_LENGTH"] = 2 * 1024 * 1024

    engine = build_engine(cfg.database_url)
    session_factory: sessionmaker[Session] = build_session_factory(engine)
    if create_tables:
        from app.core import models  # noqa: F401

        Base.metadata.create_all(bind=engine)

    app_clock: Clock = clock or SystemClock()
    policy = AttendancePolicy.from_settings(cfg)
    camera = TapoCameraStream(
        host=cfg.tapo_rtsp_host,
        port=cfg.tapo_rtsp_port,
        path=cfg.tapo_rtsp_path,
        username=cfg.tapo_rtsp_username,
        password=cfg.tapo_rtsp_password,
        timeout_sec=cfg.tapo_rtsp_timeout_sec,
    )
    vision = OnnxVisionBundle(
        detector_path=cfg.face_detector_onnx_path,
        manifest_path=cfg.face_detector_manifest_path,
        landmark_path=cfg.face_landmark_onnx_path,
        arcface_path=cfg.arcface_onnx_path,
        model_version=cfg.face_model_version,
    )
    vision.load_once()
    session_mgr = SingleCameraSessionManager(
        max_queue_size=cfg.queue_max_size,
        queue_ttl_seconds=float(cfg.queue_item_ttl_seconds),
    )
    telegram_photo_queue: dict[str, bytes] = {}
    telegram_bot = TelegramBotRunner(
        token=cfg.telegram_bot_token,
        enabled=cfg.telegram_enabled,
        session_factory=session_factory,
        clock=app_clock,
        policy=policy,
        session_manager=session_mgr,
        active_timeout_seconds=float(cfg.session_active_timeout_seconds),
        max_link_attempts=cfg.telegram_max_attempts,
        photo_queue=telegram_photo_queue,
    )

    verification_worker = VerificationWorker(
        settings=cfg,
        session_factory=session_factory,
        clock=app_clock,
        policy=policy,
        camera=camera,
        vision=vision,
        session_manager=session_mgr,
        photo_queue=telegram_photo_queue,
    )

    app.extensions["settings"] = cfg
    app.extensions["engine"] = engine
    app.extensions["session_factory"] = session_factory
    app.extensions["clock"] = app_clock
    app.extensions["policy"] = policy
    app.extensions["camera"] = camera
    app.extensions["vision"] = vision
    app.extensions["session_manager"] = session_mgr
    app.extensions["verification_worker"] = verification_worker
    app.extensions["telegram_bot"] = telegram_bot
    app.extensions["telegram_photo_queue"] = telegram_photo_queue
    app.extensions["login_attempts"] = {}
    app.extensions["enrollment_staging"] = {}
    app.extensions["instance_lock"] = None

    if start_services:
        if cfg.enable_single_instance_lock:
            lock = _acquire_single_instance_lock()
            if lock is None:
                raise RuntimeError("Instans aplikasi lain sedang berjalan (lock aktif).")
            app.extensions["instance_lock"] = lock
        # Muat override IP kamera bila pernah diubah melalui dashboard.
        try:
            from app.core.db import session_scope
            from app.core.models import SystemSetting

            with session_scope(session_factory) as db:
                saved_host = db.get(SystemSetting, "tapo_rtsp_host")
                if saved_host is not None and saved_host.value.strip():
                    camera.update_host(saved_host.value.strip(), restart=False)
        except Exception:
            pass
        if cfg.tapo_rtsp_username and cfg.tapo_rtsp_password:
            camera.start()
        verification_worker.start()
        telegram_bot.start_background()

    @app.before_request
    def _ensure_csrf_token() -> None:
        if "csrf_token" not in session:
            session["csrf_token"] = secrets.token_urlsafe(24)
        g.csrf_token = session["csrf_token"]

    @app.after_request
    def _security_headers(response: Response) -> Response:
        response.headers.setdefault(
            "Content-Security-Policy",
            "default-src 'self'; img-src 'self' data:; style-src 'self'; script-src 'self'; "
            "frame-ancestors 'none'; base-uri 'self'; form-action 'self'",
        )
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "same-origin")
        return response

    @app.context_processor
    def _inject_template_helpers() -> dict[str, object]:
        return {
            "csrf_token": session.get("csrf_token", ""),
            "current_path": request.path,
            "current_user_name": session.get("username"),
            "current_user_role": session.get("role"),
        }

    def db_health() -> bool:
        try:
            with engine.connect() as conn:
                conn.execute(text("SELECT 1"))
            return True
        except Exception:
            return False

    app.extensions["db_health"] = db_health

    from app.modules.web.routes import web_bp

    app.register_blueprint(web_bp)
    return app
