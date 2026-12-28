"""Adapter bot Telegram long polling (tanpa webhook publik)."""

from __future__ import annotations

import asyncio
import io
import logging
import threading
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.core.clock import Clock, from_utc_naive, to_jakarta, to_utc_naive, work_date_jakarta
from app.core.db import session_scope
from app.core.enums import (
    AttendanceAction,
    AttendanceChannel,
    OutboxStatus,
    OvertimeStatus,
    VerificationSessionKind,
    VerificationSessionState,
)
from app.core.models import (
    AttendanceRecord,
    Employee,
    NotificationOutbox,
    OvertimeRequest,
    TelegramAccount,
    VerificationSession,
)
from app.core.policy import AttendancePolicy
from app.modules.attendance.service import create_verification_session
from app.modules.employees.service import redeem_telegram_link_code
from app.modules.overtime.service import decide_overtime_request, submit_overtime_request
from app.scheduler.jobs import mark_outbox_failure
from app.vision.session_manager import SingleCameraSessionManager

logger = logging.getLogger(__name__)


class TelegramBotRunner:
    """Menjalankan bot Telegram long polling pada thread daemon terpisah."""

    def __init__(
        self,
        *,
        token: str,
        enabled: bool,
        session_factory: sessionmaker[Session] | None = None,
        clock: Clock | None = None,
        policy: AttendancePolicy | None = None,
        session_manager: SingleCameraSessionManager | None = None,
        active_timeout_seconds: float = 15.0,
        max_link_attempts: int = 5,
        photo_queue: dict[str, bytes] | None = None,
    ) -> None:
        self._token = token.strip()
        self._enabled = enabled
        self._session_factory = session_factory
        self._clock = clock
        self._policy = policy or AttendancePolicy()
        self._session_manager = session_manager
        self._active_timeout_seconds = active_timeout_seconds
        self._max_link_attempts = max_link_attempts
        self._photo_queue = photo_queue

        self._running = False
        self._last_error: str | None = None
        self._thread: threading.Thread | None = None
        self._stop_event = threading.Event()

    def health(self) -> dict[str, Any]:
        if not self._enabled:
            return {"enabled": False, "running": False, "detail": "Dinonaktifkan pada konfigurasi."}
        if not self._token:
            return {"enabled": True, "running": False, "detail": "TELEGRAM_BOT_TOKEN belum diisi."}
        return {
            "enabled": True,
            "running": self._running,
            "detail": self._last_error
            or ("Long polling aktif." if self._running else "Menunggu koneksi bot..."),
        }

    def start_background(self) -> None:
        if not self._enabled or not self._token:
            return
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(
            target=self._thread_entry,
            name="telegram-bot-polling",
            daemon=True,
        )
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        self._running = False
        if self._thread is not None:
            self._thread.join(timeout=3.0)
            self._thread = None

    def _resolve_linked_employee(self, telegram_user_id: int) -> tuple[int, str] | None:
        if self._session_factory is None:
            return None
        with session_scope(self._session_factory) as db:
            row = db.execute(
                select(Employee, TelegramAccount)
                .join(TelegramAccount, TelegramAccount.employee_id == Employee.id)
                .where(
                    TelegramAccount.telegram_user_id == telegram_user_id,
                    TelegramAccount.is_verified.is_(True),
                    Employee.is_active.is_(True),
                )
            ).first()
            if row is None:
                return None
            emp, _tg = row
            return int(emp.id), emp.full_name

    def _thread_entry(self) -> None:
        try:
            asyncio.run(self._run_polling())
        except Exception as exc:
            self._running = False
            self._last_error = f"Bot berhenti: {type(exc).__name__}"
            logger.warning("Telegram bot loop error: %s", type(exc).__name__)

    async def _run_polling(self) -> None:
        from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
        from telegram.ext import (
            ApplicationBuilder,
            CallbackQueryHandler,
            CommandHandler,
            ContextTypes,
        )

        def _is_private(update: Update) -> bool:
            chat = update.effective_chat
            return chat is not None and chat.type == "private"

        def _menu_markup() -> InlineKeyboardMarkup:
            return InlineKeyboardMarkup(
                [
                    [
                        InlineKeyboardButton("Absen Masuk", callback_data="att:check_in"),
                        InlineKeyboardButton("Absen Pulang", callback_data="att:check_out"),
                    ],
                    [
                        InlineKeyboardButton("Status Hari Ini", callback_data="info:today"),
                        InlineKeyboardButton("Riwayat", callback_data="info:history"),
                    ],
                    [
                        InlineKeyboardButton("Batal Sesi Kamera", callback_data="att:cancel"),
                    ],
                ]
            )

        async def cmd_start(update: Update, _ctx: ContextTypes.DEFAULT_TYPE) -> None:
            if not _is_private(update) or update.message is None:
                return
            user = update.effective_user
            linked = self._resolve_linked_employee(user.id) if user else None
            if linked is None:
                await update.message.reply_text(
                    "Halo! Akun Telegram ini belum tertaut ke karyawan.\n"
                    "Minta kode tautan sekali pakai dari HRD, lalu kirim:\n"
                    "/link <KODE>"
                )
                return
            _, full_name = linked
            await update.message.reply_text(
                f"Halo, {full_name}. Pilih menu absensi di bawah ini.\n"
                "Untuk lembur: /lembur <alasan>\n"
                "Untuk batal lembur pending: /lembur_batal",
                reply_markup=_menu_markup(),
            )

        async def cmd_menu(update: Update, _ctx: ContextTypes.DEFAULT_TYPE) -> None:
            await cmd_start(update, _ctx)

        async def cmd_link(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
            if not _is_private(update) or update.message is None or update.effective_user is None:
                return
            if self._session_factory is None or self._clock is None:
                await update.message.reply_text("Layanan database belum siap.")
                return
            if not ctx.args:
                await update.message.reply_text("Format: /link <KODE_TAUTAN>")
                return
            code = ctx.args[0]
            tg_user = update.effective_user
            try:
                with session_scope(self._session_factory) as db:
                    ok, msg = redeem_telegram_link_code(
                        db,
                        self._clock,
                        code=code,
                        telegram_user_id=tg_user.id,
                        telegram_username=tg_user.username,
                        max_attempts=self._max_link_attempts,
                    )
            except Exception as exc:
                logger.warning("Gagal menautkan Telegram: %s", type(exc).__name__)
                await update.message.reply_text("Gagal menautkan akun. Coba minta kode baru dari HRD.")
                return
            if ok:
                await update.message.reply_text(msg, reply_markup=_menu_markup())
            else:
                await update.message.reply_text(msg)

        async def cmd_overtime(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
            if not _is_private(update) or update.message is None or update.effective_user is None:
                return
            if self._session_factory is None or self._clock is None:
                await update.message.reply_text("Layanan database belum siap.")
                return
            linked = self._resolve_linked_employee(update.effective_user.id)
            if linked is None:
                await update.message.reply_text("Akun belum tertaut atau nonaktif.")
                return
            emp_id, _ = linked
            reason = " ".join(ctx.args).strip()
            if not reason:
                await update.message.reply_text("Format: /lembur <alasan lembur>")
                return
            with session_scope(self._session_factory) as db:
                res = submit_overtime_request(
                    db,
                    self._clock,
                    self._policy,
                    employee_id=emp_id,
                    reason=reason,
                    requested_via="telegram",
                )
            await update.message.reply_text(res.message)

        async def cmd_overtime_cancel(update: Update, _ctx: ContextTypes.DEFAULT_TYPE) -> None:
            if not _is_private(update) or update.message is None or update.effective_user is None:
                return
            if self._session_factory is None or self._clock is None:
                return
            linked = self._resolve_linked_employee(update.effective_user.id)
            if linked is None:
                await update.message.reply_text("Akun belum tertaut atau nonaktif.")
                return
            emp_id, _ = linked
            today = work_date_jakarta(self._clock.now_utc())
            with session_scope(self._session_factory) as db:
                ot = db.execute(
                    select(OvertimeRequest).where(
                        OvertimeRequest.employee_id == emp_id,
                        OvertimeRequest.work_date == today,
                        OvertimeRequest.status == OvertimeStatus.PENDING.value,
                    )
                ).scalar_one_or_none()
                if ot is None:
                    await update.message.reply_text("Tidak ada lembur pending hari ini.")
                    return
                res = decide_overtime_request(
                    db,
                    self._clock,
                    self._policy,
                    request_id=ot.id,
                    actor_user_id=None,
                    new_status=OvertimeStatus.CANCELLED,
                    decision_reason="Dibatalkan melalui Telegram.",
                )
            await update.message.reply_text(res.message)

        async def on_callback(update: Update, _ctx: ContextTypes.DEFAULT_TYPE) -> None:
            query = update.callback_query
            if query is None or not _is_private(update) or update.effective_user is None:
                return
            await query.answer()
            if self._session_factory is None or self._clock is None:
                await query.message.reply_text("Layanan database belum siap.")  # type: ignore[union-attr]
                return

            linked = self._resolve_linked_employee(update.effective_user.id)
            if linked is None:
                await query.message.reply_text("Akun belum tertaut atau nonaktif.")  # type: ignore[union-attr]
                return
            emp_id, _ = linked
            data = query.data or ""

            if data in ("att:check_in", "att:check_out"):
                action = (
                    AttendanceAction.CHECK_IN
                    if data == "att:check_in"
                    else AttendanceAction.CHECK_OUT
                )
                today = work_date_jakarta(self._clock.now_utc())
                with session_scope(self._session_factory) as db:
                    rec = db.execute(
                        select(AttendanceRecord).where(
                            AttendanceRecord.employee_id == emp_id,
                            AttendanceRecord.work_date == today,
                        )
                    ).scalar_one_or_none()
                    if action == AttendanceAction.CHECK_IN and rec and rec.check_in_utc is not None:
                        block_msg = (
                            "Anda sudah Absen Masuk hari ini. Silakan Absen Pulang terlebih dahulu."
                            if rec.check_out_utc is None
                            else "Anda sudah menyelesaikan Absen Masuk dan Absen Pulang hari ini."
                        )
                        await query.message.reply_text(block_msg)  # type: ignore[union-attr]
                        return
                    if action == AttendanceAction.CHECK_OUT and rec and rec.check_out_utc is not None:
                        await query.message.reply_text("Anda sudah Absen Pulang hari ini.")  # type: ignore[union-attr]
                        return

                idem = f"tg:{emp_id}:{action.value}:{int(self._clock.now_utc().timestamp())}"
                with session_scope(self._session_factory) as db:
                    vs, _raw, msg = create_verification_session(
                        db,
                        self._clock,
                        employee_id=emp_id,
                        kind=VerificationSessionKind.ATTENDANCE,
                        action=action,
                        channel=AttendanceChannel.TELEGRAM,
                        idempotency_key=idem,
                    )
                    vs_id = vs.id if vs else None
                    tok_hash = vs.token_hash if vs else ""
                if vs_id is None or self._session_manager is None:
                    await query.message.reply_text(msg)  # type: ignore[union-attr]
                    return
                ok, qmsg, pos = self._session_manager.enqueue(
                    session_id=vs_id,
                    employee_id=emp_id,
                    kind=VerificationSessionKind.ATTENDANCE,
                    action=action,
                    channel=AttendanceChannel.TELEGRAM,
                    token_hash=tok_hash,
                    active_timeout_seconds=self._active_timeout_seconds,
                )
                label = "Absen Masuk" if action == AttendanceAction.CHECK_IN else "Absen Pulang"
                text = (
                    f"{label}: {qmsg} (posisi antrean: {pos}). Silakan menghadap kamera Tapo."
                    if ok
                    else f"{label}: {qmsg}"
                )
                await query.message.reply_text(text)  # type: ignore[union-attr]
                return

            if data == "att:cancel":
                cancelled = (
                    self._session_manager.cancel_by_employee(emp_id)
                    if self._session_manager is not None
                    else []
                )
                if cancelled:
                    with session_scope(self._session_factory) as db:
                        for sid in cancelled:
                            vs = db.get(VerificationSession, sid)
                            if vs is not None and vs.state in (
                                VerificationSessionState.QUEUED.value,
                                VerificationSessionState.ACTIVE.value,
                            ):
                                vs.state = VerificationSessionState.CANCELLED.value
                                vs.result_note = "Dibatalkan oleh pengguna melalui Telegram."
                    await query.message.reply_text("Sesi kamera Anda telah dibatalkan.")  # type: ignore[union-attr]
                else:
                    await query.message.reply_text("Tidak ada sesi kamera aktif atau antre.")  # type: ignore[union-attr]
                return

            if data == "info:today":
                today = work_date_jakarta(self._clock.now_utc())
                with session_scope(self._session_factory) as db:
                    rec = db.execute(
                        select(AttendanceRecord).where(
                            AttendanceRecord.employee_id == emp_id,
                            AttendanceRecord.work_date == today,
                        )
                    ).scalar_one_or_none()
                    if rec is None:
                        text = f"Tanggal {today.isoformat()}: belum ada catatan absensi."
                    else:
                        cin = (
                            to_jakarta(from_utc_naive(rec.check_in_utc)).strftime("%H:%M:%S")
                            if rec.check_in_utc
                            else "-"
                        )
                        cout = (
                            to_jakarta(from_utc_naive(rec.check_out_utc)).strftime("%H:%M:%S")
                            if rec.check_out_utc
                            else "-"
                        )
                        text = (
                            f"Tanggal {today.isoformat()}\n"
                            f"Masuk: {cin} WIB\n"
                            f"Pulang: {cout} WIB\n"
                            f"Status: {rec.status}\n"
                            f"Lembur sah: {rec.overtime_minutes} menit"
                        )
                await query.message.reply_text(text)  # type: ignore[union-attr]
                return

            if data == "info:history":
                with session_scope(self._session_factory) as db:
                    recs = (
                        db.execute(
                            select(AttendanceRecord)
                            .where(AttendanceRecord.employee_id == emp_id)
                            .order_by(AttendanceRecord.work_date.desc())
                            .limit(5)
                        )
                        .scalars()
                        .all()
                    )
                    if not recs:
                        text = "Belum ada riwayat absensi."
                    else:
                        lines = [f"{len(recs)} catatan absensi terakhir:"]
                        for r in recs:
                            cin = (
                                to_jakarta(from_utc_naive(r.check_in_utc)).strftime("%H:%M")
                                if r.check_in_utc
                                else "-"
                            )
                            cout = (
                                to_jakarta(from_utc_naive(r.check_out_utc)).strftime("%H:%M")
                                if r.check_out_utc
                                else "-"
                            )
                            lines.append(f"- {r.work_date.isoformat()}: {cin} / {cout} ({r.status})")
                        text = "\n".join(lines)
                await query.message.reply_text(text)  # type: ignore[union-attr]

        application = ApplicationBuilder().token(self._token).build()
        application.add_handler(CommandHandler("start", cmd_start))
        application.add_handler(CommandHandler("menu", cmd_menu))
        application.add_handler(CommandHandler("link", cmd_link))
        application.add_handler(CommandHandler("lembur", cmd_overtime))
        application.add_handler(CommandHandler("lembur_batal", cmd_overtime_cancel))
        application.add_handler(CallbackQueryHandler(on_callback))

        await application.initialize()
        from telegram import BotCommand

        await application.bot.set_my_commands(
            [
                BotCommand("menu", "Tampilkan tombol absensi"),
                BotCommand("start", "Mulai dan cek status akun"),
                BotCommand("link", "Tautkan akun dengan kode HRD"),
                BotCommand("lembur", "Ajukan lembur hari ini"),
                BotCommand("lembur_batal", "Batalkan lembur pending"),
            ]
        )
        await application.start()
        assert application.updater is not None
        await application.updater.start_polling(drop_pending_updates=True)
        self._running = True
        self._last_error = None
        logger.info("Telegram bot long polling aktif.")

        try:
            while not self._stop_event.is_set():
                if self._session_factory is not None and self._clock is not None:
                    await self._flush_outbox(application.bot)
                await asyncio.sleep(2.0)
        finally:
            self._running = False
            await application.updater.stop()
            await application.stop()
            await application.shutdown()
            logger.info("Telegram bot long polling dihentikan.")

    async def _flush_outbox(self, bot: Any) -> None:
        if self._session_factory is None or self._clock is None:
            return
        now_naive = to_utc_naive(self._clock.now_utc())
        with session_scope(self._session_factory) as db:
            items = (
                db.execute(
                    select(NotificationOutbox)
                    .where(
                        NotificationOutbox.status == OutboxStatus.PENDING.value,
                        NotificationOutbox.next_retry_utc <= now_naive,
                        NotificationOutbox.telegram_user_id.is_not(None),
                    )
                    .order_by(NotificationOutbox.id.asc())
                    .limit(10)
                )
                .scalars()
                .all()
            )
            pending = [
                (i.id, i.dedup_key, int(i.telegram_user_id), i.message)
                for i in items
                if i.telegram_user_id
            ]

        for outbox_id, dedup_key, chat_id, message in pending:
            photo_bytes = (
                self._photo_queue.get(dedup_key) if self._photo_queue is not None else None
            )
            try:
                if photo_bytes:
                    await bot.send_photo(
                        chat_id=chat_id,
                        photo=io.BytesIO(photo_bytes),
                        caption=message,
                    )
                    if self._photo_queue is not None:
                        self._photo_queue.pop(dedup_key, None)
                else:
                    await bot.send_message(chat_id=chat_id, text=message)
                with session_scope(self._session_factory) as db:
                    row = db.get(NotificationOutbox, outbox_id)
                    if row is not None:
                        row.status = OutboxStatus.SENT.value
                        row.sent_at_utc = to_utc_naive(self._clock.now_utc())
            except Exception as exc:
                with session_scope(self._session_factory) as db:
                    row = db.get(NotificationOutbox, outbox_id)
                    if row is not None:
                        mark_outbox_failure(row, self._clock, type(exc).__name__)
