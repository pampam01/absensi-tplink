from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.audit import record_audit
from app.core.clock import Clock, from_utc_naive, to_utc_naive
from app.core.enums import UserRole
from app.core.models import Employee, TelegramAccount, User
from app.core.security import generate_link_code, hash_password, sha256_hex


@dataclass(frozen=True, slots=True)
class LinkCodeResult:
    ok: bool
    message: str
    code: str | None = None


def create_employee(
    db: Session,
    clock: Clock,
    *,
    actor_user_id: int | None,
    employee_code: str,
    full_name: str,
    department: str = "Umum",
    position: str = "Staf",
    username: str | None = None,
    password: str | None = None,
    role: UserRole = UserRole.EMPLOYEE,
) -> Employee:
    now_naive = to_utc_naive(clock.now_utc())
    emp = Employee(
        employee_code=employee_code.strip().upper(),
        full_name=full_name.strip(),
        department=department.strip() or "Umum",
        position=position.strip() or "Staf",
        is_active=True,
        created_at_utc=now_naive,
        updated_at_utc=now_naive,
    )
    db.add(emp)
    db.flush()

    if username and password:
        db.add(
            User(
                employee_id=emp.id,
                username=username.strip().lower(),
                password_hash=hash_password(password),
                role=role.value,
                is_active=True,
                session_version=1,
                created_at_utc=now_naive,
            )
        )
    record_audit(
        db,
        clock,
        actor_user_id=actor_user_id,
        action="employee.create",
        target_type="employee",
        target_id=emp.id,
        detail=f"code={emp.employee_code}",
    )
    return emp


def issue_telegram_link_code(
    db: Session,
    clock: Clock,
    *,
    actor_user_id: int | None,
    employee_id: int,
    ttl_seconds: int = 300,
) -> LinkCodeResult:
    emp = db.get(Employee, employee_id)
    if emp is None or not emp.is_active:
        return LinkCodeResult(False, "Karyawan tidak ditemukan atau nonaktif.")

    now = clock.now_utc()
    code = generate_link_code(8)
    acct = db.execute(
        select(TelegramAccount).where(TelegramAccount.employee_id == employee_id)
    ).scalar_one_or_none()
    if acct is None:
        acct = TelegramAccount(
            employee_id=employee_id,
            updated_at_utc=to_utc_naive(now),
        )
        db.add(acct)
    acct.link_code_hash = sha256_hex(code)
    acct.link_code_expires_utc = to_utc_naive(now + timedelta(seconds=ttl_seconds))
    acct.link_attempts = 0
    acct.updated_at_utc = to_utc_naive(now)
    db.flush()

    record_audit(
        db,
        clock,
        actor_user_id=actor_user_id,
        action="telegram.link_code.issue",
        target_type="employee",
        target_id=employee_id,
        detail=f"ttl={ttl_seconds}s",
    )
    return LinkCodeResult(True, "Kode tautan Telegram dibuat.", code=code)


def redeem_telegram_link_code(
    db: Session,
    clock: Clock,
    *,
    code: str,
    telegram_user_id: int,
    telegram_username: str | None,
    max_attempts: int = 5,
) -> tuple[bool, str]:
    normalized = code.strip().upper()
    if not normalized:
        return False, "Kode tautan tidak boleh kosong."

    existing_tg = db.execute(
        select(TelegramAccount).where(TelegramAccount.telegram_user_id == telegram_user_id)
    ).scalar_one_or_none()
    if existing_tg is not None:
        if existing_tg.is_verified:
            return False, "Akun Telegram ini sudah terhubung dengan karyawan lain."
        # Lepaskan ID lama dari akun yang sudah dinonaktifkan agar tidak bentrok UNIQUE constraint.
        existing_tg.telegram_user_id = None
        existing_tg.telegram_username = None
        db.flush()

    code_hash = sha256_hex(normalized)
    acct = db.execute(
        select(TelegramAccount).where(TelegramAccount.link_code_hash == code_hash)
    ).scalar_one_or_none()
    if acct is None:
        return False, "Kode tautan tidak valid."

    emp = db.get(Employee, acct.employee_id)
    if emp is None or not emp.is_active:
        return False, "Akun karyawan tidak aktif."

    now = clock.now_utc()
    expires = from_utc_naive(acct.link_code_expires_utc)
    if acct.link_attempts >= max_attempts:
        return False, "Batas percobaan kode tautan telah terlampaui."
    if expires is None or now > expires:
        return False, "Kode tautan sudah kedaluwarsa."

    acct.telegram_user_id = telegram_user_id
    acct.telegram_username = (telegram_username or "")[:64] or None
    acct.is_verified = True
    acct.link_code_hash = None
    acct.link_code_expires_utc = None
    acct.link_attempts = 0
    acct.linked_at_utc = to_utc_naive(now)
    acct.updated_at_utc = to_utc_naive(now)
    db.flush()

    # Cabut sesi web lama saat tautan Telegram berubah.
    user = db.execute(select(User).where(User.employee_id == emp.id)).scalar_one_or_none()
    if user is not None:
        user.session_version += 1

    record_audit(
        db,
        clock,
        actor_user_id=None,
        action="telegram.linked",
        target_type="employee",
        target_id=emp.id,
        detail=f"tg_user_id={telegram_user_id}",
    )
    return True, f"Akun Telegram berhasil ditautkan ke {emp.full_name}."


def set_employee_active(
    db: Session,
    clock: Clock,
    *,
    actor_user_id: int | None,
    employee_id: int,
    active: bool,
) -> tuple[bool, str]:
    """Nonaktifkan (soft-delete) atau aktifkan kembali karyawan (re-hire).

    Riwayat absensi dan audit tetap utuh. Saat dinonaktifkan, akses web, tautan
    Telegram, dan template wajah aktif langsung dicabut. Saat diaktifkan kembali,
    Telegram dan registrasi wajah wajib diverifikasi ulang oleh HRD.
    """
    from app.core.models import FaceEmbedding

    emp = db.get(Employee, employee_id)
    if emp is None:
        return False, "Karyawan tidak ditemukan."

    now_naive = to_utc_naive(clock.now_utc())
    emp.is_active = active
    emp.updated_at_utc = now_naive

    user = db.execute(select(User).where(User.employee_id == emp.id)).scalar_one_or_none()
    if user is not None:
        user.is_active = active
        user.session_version += 1

    if not active:
        tg = db.execute(
            select(TelegramAccount).where(TelegramAccount.employee_id == emp.id)
        ).scalar_one_or_none()
        if tg is not None:
            tg.is_verified = False
            tg.telegram_user_id = None
            tg.telegram_username = None
            tg.link_code_hash = None
            tg.link_code_expires_utc = None
            tg.updated_at_utc = now_naive

        embs = (
            db.execute(
                select(FaceEmbedding).where(
                    FaceEmbedding.employee_id == emp.id,
                    FaceEmbedding.is_active.is_(True),
                )
            )
            .scalars()
            .all()
        )
        for emb in embs:
            emb.is_active = False

    record_audit(
        db,
        clock,
        actor_user_id=actor_user_id,
        action="employee.activate" if active else "employee.deactivate",
        target_type="employee",
        target_id=emp.id,
        detail=f"code={emp.employee_code}",
    )
    if active:
        return (
            True,
            f"{emp.full_name} diaktifkan kembali. Terbitkan kode Telegram baru dan daftar ulang wajah.",
        )
    return True, f"{emp.full_name} dinonaktifkan. Riwayat lama tetap tersimpan."
