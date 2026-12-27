from __future__ import annotations

from datetime import time
from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    app_env: str = "development"
    app_host: str = "127.0.0.1"
    app_port: int = 5000
    app_secret_key: str = "dev-insecure-key-ganti-di-env-produksi"
    app_base_url: str = "http://127.0.0.1:5000"
    session_cookie_secure: bool = False
    preferred_timezone: str = "Asia/Jakarta"

    database_url: str = "sqlite:///instance/absensi_dev.sqlite"
    embedding_encryption_key: str = ""

    tapo_rtsp_host: str = "192.168.1.19"
    tapo_rtsp_port: int = 554
    tapo_rtsp_path: str = "stream1"
    tapo_rtsp_username: str = ""
    tapo_rtsp_password: str = ""
    tapo_rtsp_timeout_sec: float = 5.0

    face_detector_onnx_path: str = "models/face_detector.onnx"
    face_detector_manifest_path: str = "models/face_detector.manifest.json"
    face_landmark_onnx_path: str = "models/face_landmark.onnx"
    arcface_onnx_path: str = "models/arcface.onnx"
    face_model_version: str = "unset"
    face_match_threshold: float = Field(default=0.45, ge=0.0, le=1.0)
    face_min_consistent_frames: int = Field(default=3, ge=1, le=20)

    telegram_bot_token: str = ""
    telegram_enabled: bool = False
    telegram_link_code_ttl_seconds: int = Field(default=300, ge=30, le=3600)
    telegram_max_attempts: int = Field(default=5, ge=1, le=20)

    scheduler_enabled: bool = False

    work_start_time: time = time(8, 0, 0)
    work_end_time: time = time(17, 0, 0)
    overtime_cutoff_time: time = time(21, 0, 0)
    overtime_max_minutes: int = Field(default=240, ge=0, le=720)
    reminder_check_in_time: time = time(7, 50, 0)
    reminder_check_out_time: time = time(16, 50, 0)
    reminder_stale_after_minutes: int = Field(default=20, ge=1, le=180)

    session_active_timeout_seconds: int = Field(default=15, ge=5, le=120)
    enrollment_timeout_seconds: int = Field(default=120, ge=30, le=600)
    queue_max_size: int = Field(default=20, ge=1, le=200)
    queue_item_ttl_seconds: int = Field(default=180, ge=15, le=1800)

    login_max_attempts: int = Field(default=5, ge=1, le=20)
    login_window_seconds: int = Field(default=300, ge=30, le=3600)

    waitress_threads: int = Field(default=8, ge=2, le=64)
    log_level: str = "INFO"
    log_max_bytes: int = 5 * 1024 * 1024
    log_backup_count: int = 3
    enable_single_instance_lock: bool = True

    @property
    def is_production(self) -> bool:
        return self.app_env.lower() == "production"

    def ensure_dirs(self) -> None:
        Path("instance").mkdir(parents=True, exist_ok=True)
        Path("logs").mkdir(parents=True, exist_ok=True)
        Path("models").mkdir(parents=True, exist_ok=True)
