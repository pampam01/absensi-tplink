# Absensi Karyawan PT Armada Bahtera Internasional

Sistem absensi satu kamera kantor (TP-Link Tapo C200C) berbasis Flask modular monolith, MySQL lokal (InnoDB), ONNX Runtime CPU (YOLO11n face + landmark + ArcFace), Telegram long polling, APScheduler pengingat hari kerja WIB, dan lembur.

> **Status Arah Desain UI (antislop R-37):** belum ada `DESIGN.md` eksternal; antarmuka dibuat sebagai *draft without direction* dengan tema terang maritim-slate (`ENERGY 1 / RHYTHM 2 / MOTION 1`), tanpa emoji, tanpa aset eksternal CDN, dan kontras WCAG AA.

> **Catatan Revisi BAB I §1.3:** dokumen awal menyebut satu subjek; implementasi ini mendukung banyak karyawan, pemicu Telegram, dan halaman web cadangan lokal saat internet putus. Catat perluasan tersebut pada revisi BAB I.

## 1. Struktur Proyek

- `app/core/`: konfigurasi (`config.py`), `clock.py` (UTC & `Asia/Jakarta`), `enums.py`, `policy.py`, `security.py` (Argon2id + Fernet), `db.py`, `models.py` (13 tabel), `audit.py`.
- `app/vision/`: `camera.py` (satu koneksi RTSP Tapo C200C, buffer frame terbaru, reconnect backoff, URL tersamarkan), `onnx_models.py` (loader tunggal ONNX), `session_manager.py` (antrean FIFO 1 kamera, timeout 15 detik saat aktif), `verifier.py` (verifikasi 1:1 cosine similarity).
- `app/modules/`: `employees/`, `enrollment/` (5 pose atomik terenkripsi), `attendance/` (transaksi atomik & koreksi pemohon berbeda), `overtime/` (maks 240 menit, hangus > 21.00.00 WIB), `reports/` (PDF & XLSX aman formula injection), `web/` (route Flask & RBAC).
- `app/telegram/bot.py`: adapter bot Telegram long polling.
- `app/scheduler/jobs.py`: pengingat hari kerja 07.50 & 16.50 WIB + deduplikasi & backoff retry.
- `app/templates/` & `app/static/`: UI Jinja2, CSS, dan JS ringan dalam Bahasa Indonesia.
- `migrations/`: skema Alembic (`0001_initial.py`, 13 tabel InnoDB).
- `notebooks/face_detection_training.ipynb`: notebook Google Colab YOLO11n lengkap (29 sel).
- `tests/`: pengujian pytest parametrik & integrasi alur inti.
- `TASKS.md`: rincian tugas, dependensi, kriteria lulus, dan status.

## 2. Persiapan Lingkungan Lokal (Windows, CPython 3.12.0, `uv`)

```powershell
# 1. Buat salinan konfigurasi (jangan commit .env)
Copy-Item .env.example .env

# 2. Pasang dependensi (gunakan salah satu varian OpenCV saja!)
# Catatan: venv awal sudah memiliki opencv-python untuk test.py.
# Untuk server runtime headless tanpa konflik:
#   uv pip uninstall --python venv\Scripts\python.exe opencv-python
#   uv pip install --python venv\Scripts\python.exe -r requirements.txt -r requirements-dev.txt
```

Isi rahasia di `.env`:
- `APP_SECRET_KEY`: nilai acak kuat.
- `EMBEDDING_ENCRYPTION_KEY`: kunci Fernet 32-byte urlsafe base64 (simpan di luar database).
- `DATABASE_URL`: contoh `mysql+pymysql://absensi_app:<password>@127.0.0.1:3306/absensi_abi?charset=utf8mb4` (gunakan akun MySQL least-privilege, jangan buka port 3306 ke internet).
- `TAPO_RTSP_USERNAME` & `TAPO_RTSP_PASSWORD`: akun RTSP khusus absensi (jangan memakai ulang sandi kamera yang dibagikan).
- `TELEGRAM_BOT_TOKEN`: token bot Telegram (long polling, tidak memerlukan webhook publik).

## 3. Migrasi Database & Akun Admin Awal (Tanpa Sandi Default)

```powershell
venv\Scripts\python.exe -m alembic upgrade head
```

Buat akun admin pertama secara eksplisit (ubah password sesuai kebutuhan):

```powershell
venv\Scripts\python.exe -c "from app import create_app; from app.core.db import session_scope; from app.core.enums import UserRole; from app.core.clock import SystemClock; from app.modules.employees.service import create_employee; app = create_app(); import getpass; pw = getpass.getpass('Password admin awal: ');
with session_scope(app.extensions['session_factory']) as db: create_employee(db, SystemClock(), actor_user_id=None, employee_code='ADM001', full_name='Administrator', username='admin', password=pw, role=UserRole.ADMIN)"
```

## 4. Menjalankan Server Waitress (Satu Proses)

```powershell
venv\Scripts\python.exe wsgi.py
```

Tidak ada debug/reloader; single-instance lock (`instance/server.lock`) mencegah dua proses menjalankan bot atau scheduler secara ganda.

## 5. Training Model di Google Colab

1. Unggah `notebooks/face_detection_training.ipynb` ke Google Colab (runtime GPU).
2. Pasang dependensi Colab sesuai `requirements-colab.txt` (sel instalasi sudah tersedia di notebook).
3. Sediakan dataset FaceDetector v8 via `ROBOFLOW_API_KEY` di Colab Secrets atau unggah `facedetector_v8.zip`.
4. Jalankan **Restart and Run All** dari sel pertama hingga ekspor `*_artifacts.zip`.
5. Salin `face_detector.onnx` dan `face_detector.manifest.json` ke folder `models/` lokal (beserta model landmark & ArcFace yang sudah diverifikasi izinnya).

## 6. Backup & Pemulihan MySQL

```powershell
# Backup
C:\laragon\bin\mysql\mysql-8.0.30-winx64\bin\mysqldump.exe -u absensi_app -p absensi_abi > backups\absensi_abi.sql

# Pemulihan
C:\laragon\bin\mysql\mysql-8.0.30-winx64\bin\mysql.exe -u absensi_app -p absensi_abi < backups\absensi_abi.sql
```

## 7. Pemeriksaan Kualitas & Pengujian

```powershell
venv\Scripts\python.exe -m ruff check .
venv\Scripts\python.exe -m pyright
venv\Scripts\python.exe -m pytest -q
```

## 8. Batasan & Pengujian Fisik yang Belum Dijalankan

- **Belum dijalankan di sandbox:** training GPU Colab, benchmark ONNX nyata (model `.onnx` belum tersedia), koneksi RTSP fisik ke Tapo C200C (`192.168.1.19`), pengiriman pesan Telegram nyata, uji konkurensi langsung ke server MySQL localhost, dan evaluasi biometrik FAR/FRR/TAR/ROC pada subjek manusia yang menyetujui pengujian.
- **Jangan** mengklaim sistem siap produksi berdasarkan pengujian unit/simulasi saja. Konfirmasikan kebijakan batas waktu inklusif, hari kerja, pembulatan lembur, dan prosedur koreksi dengan perusahaan sebelum digunakan.
