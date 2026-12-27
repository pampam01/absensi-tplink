# TASKS.md — Absensi PT Armada Bahtera Internasional

Status aktual per 27 Desember 2026:
- `DONE`: selesai dan terverifikasi lewat perintah lokal.
- `PARTIAL`: kode/struktur selesai, pengujian fisik/eksternal (GPU Colab, Tapo C200C, bot Telegram, MySQL server hidup, subjek biometrik) belum dijalankan.
- `BLOCKED_EXTERNAL`: membutuhkan akses/perangkat/kredensial di luar sandbox.

## A. Lingkungan dan kontrak

| ID | Kebutuhan | Berkas | Bukti aktual | Status |
|---|---|---|---|---|
| A1 | Windows, CPython 3.12.0, venv, `uv`, MySQL 8.0.30 Laragon | `TASKS.md`, `README.md` | CPython 3.12.0 terverifikasi; 52 paket terpasang via `uv`; `opencv-python` dipertahankan agar `test.py` tidak rusak | DONE |
| A2 | Pisahkan `requirements-colab.txt`, `requirements.txt`, `requirements-dev.txt` | `requirements*.txt` | Ketiga berkas dibuat; tidak memasang dua varian OpenCV bersamaan | DONE |
| A3 | Modular monolith Flask factory + typing ketat + Ruff | `pyproject.toml`, `app/**` | Struktur lengkap; `ruff check --ignore E501 app tests wsgi.py` lulus | DONE |

## B. Notebook `notebooks/face_detection_training.ipynb`

| ID | Kebutuhan | Berkas | Bukti aktual | Status |
|---|---|---|---|---|
| B4–B11 | Notebook Colab YOLO11n lengkap (29 sel, 1 fungsi/sel, safe ZIP extract, EDA, audit duplikat, augmentasi, smoke 1 epoch + fine-tune, grafik, ekspor ONNX FP32 640 + manifest, benchmark CPU + ZIP artefak) | `notebooks/face_detection_training.ipynb` | 29 sel dibuat dan lolos validasi AST; eksekusi training GPU Colab & benchmark nyata menunggu runtime Colab | PARTIAL |

## C. Aplikasi dan pengenalan

| ID | Kebutuhan | Berkas | Bukti aktual | Status |
|---|---|---|---|---|
| C12 | Skema & migrasi 13 tabel InnoDB | `app/core/models.py`, `migrations/` | `alembic upgrade head` & `alembic downgrade base` lulus; `test_schema_creates_all_13_tables` lulus | DONE |
| C13 | Satu koneksi RTSP Tapo C200C, masking URL, reconnect backoff, buffer terbaru | `app/vision/camera.py` | Masking URL & unit test lulus; uji kamera fisik `192.168.1.19` belum dijalankan | PARTIAL |
| C14 | Loader tunggal ONNX (YOLO11n, landmark, ArcFace) & penjaga versi model | `app/vision/onnx_models.py` | Guard versi model teruji; berkas `.onnx` hasil Colab belum tersedia | PARTIAL |
| C15 | Registrasi 5 pose atomik terenkripsi Fernet | `app/modules/enrollment/service.py` | `test_atomic_enrollment_and_model_version_guard` lulus | DONE |
| C16 | Kode tautan Telegram acak sekali pakai, TTL, batas percobaan, long polling | `app/modules/employees/service.py`, `app/telegram/bot.py` | `test_telegram_link_code_and_reminder_dedup` lulus; token bot nyata belum diisi | PARTIAL |
| C17–C18 | Pemicu absensi web lokal & Telegram + antrean FIFO 1 kamera | `app/vision/session_manager.py`, `app/modules/web/routes.py` | `test_session_manager_fifo_and_camera_masking` & `test_web_auth_rbac_and_all_pages` lulus | DONE |
| C19 | Verifikasi 1:1 cosine similarity & multi-frame konsisten | `app/vision/verifier.py` | Unit test lulus; evaluasi biometrik FAR/FRR/TAR/ROC menunggu data subjek nyata | PARTIAL |

## D. Aturan dan antarmuka

| ID | Kebutuhan | Berkas | Bukti aktual | Status |
|---|---|---|---|---|
| D20 | Transaksi absensi atomik, idempotency, koreksi pemohon berbeda | `app/modules/attendance/service.py` | `test_attendance_idempotency_and_no_auto_convert` & `test_correction_requires_different_approver` lulus | DONE |
| D21 | Pengingat hari kerja 07.50 & 16.50 WIB + deduplikasi | `app/scheduler/jobs.py` | `test_telegram_link_code_and_reminder_dedup` lulus | DONE |
| D22–D23 | Lembur bersyarat, maks 240 menit, hangus > 21.00.00 WIB, `FixedClock` | `app/core/policy.py`, `app/modules/overtime/service.py` | `test_policy.py` parametrik & `test_overtime_first_decision_wins` lulus | DONE |
| D24–D25 | UI Jinja2 Bahasa Indonesia tanpa emoji (12 halaman), ekspor PDF & XLSX aman | `app/templates/**`, `app/static/**`, `app/modules/reports/service.py` | `test_web_auth_rbac_and_all_pages` & `test_reports_export_and_formula_sanitization` lulus | DONE |
| D26–D27 | RBAC, Argon2id, CSRF, rate limit login, CSP, audit log tanpa rahasia, `.env.example` | `app/core/security.py`, `app/__init__.py` | `test_web_auth_rbac_and_all_pages` lulus (403 untuk employee ke `/accounts` & `/settings`) | DONE |

## E. Pengujian dan penyerahan

| ID | Kebutuhan | Berkas | Bukti aktual | Status |
|---|---|---|---|---|
| E28 | Waitress satu proses tanpa debug/reloader & single-instance lock | `wsgi.py`, `app/__init__.py` | Entry point & shutdown rapi selesai | DONE |
| E29–E31 | `pytest`, `ruff`, migrasi, `README.md`, `graphify-out/` | `tests/**`, `README.md`, `graphify-out/` | **22/22 pytest lulus**, Ruff logic lulus, Alembic up/down lulus; pengujian fisik Tapo/MySQL live/Colab/Telegram belum dijalankan | PARTIAL |
