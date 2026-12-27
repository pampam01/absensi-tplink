from __future__ import annotations

import io
from datetime import date

from openpyxl import Workbook
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.clock import from_utc_naive, to_jakarta
from app.core.models import AttendanceRecord, Employee

_CSV_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


def sanitize_cell_text(value: object) -> str:
    """Cegah spreadsheet formula injection saat ekspor teks tak tepercaya."""
    text = "" if value is None else str(value)
    if text and text[0] in _CSV_FORMULA_PREFIXES:
        return "'" + text
    return text


def query_attendance_rows(
    db: Session,
    *,
    start_date: date,
    end_date: date,
    employee_id: int | None = None,
) -> list[dict[str, str | int]]:
    stmt = (
        select(AttendanceRecord, Employee)
        .join(Employee, Employee.id == AttendanceRecord.employee_id)
        .where(
            AttendanceRecord.work_date >= start_date,
            AttendanceRecord.work_date <= end_date,
        )
        .order_by(AttendanceRecord.work_date.desc(), Employee.employee_code.asc())
    )
    if employee_id is not None:
        stmt = stmt.where(AttendanceRecord.employee_id == employee_id)

    rows: list[dict[str, str | int]] = []
    for rec, emp in db.execute(stmt).all():
        cin = from_utc_naive(rec.check_in_utc)
        cout = from_utc_naive(rec.check_out_utc)
        rows.append(
            {
                "tanggal": rec.work_date.isoformat(),
                "kode": sanitize_cell_text(emp.employee_code),
                "nama": sanitize_cell_text(emp.full_name),
                "departemen": sanitize_cell_text(emp.department),
                "masuk_wib": to_jakarta(cin).strftime("%H:%M:%S") if cin else "-",
                "pulang_wib": to_jakarta(cout).strftime("%H:%M:%S") if cout else "-",
                "status": sanitize_cell_text(rec.status),
                "terlambat_detik": int(rec.late_seconds),
                "lembur_menit": int(rec.overtime_minutes),
            }
        )
    return rows


def build_xlsx_bytes(rows: list[dict[str, str | int]], title: str = "Laporan Absensi") -> bytes:
    wb = Workbook()
    ws = wb.active
    assert ws is not None
    ws.title = "Absensi"
    ws.append([sanitize_cell_text(title)])
    headers = [
        "Tanggal",
        "Kode",
        "Nama",
        "Departemen",
        "Masuk (WIB)",
        "Pulang (WIB)",
        "Status",
        "Terlambat (detik)",
        "Lembur (menit)",
    ]
    ws.append(headers)
    for row in rows:
        ws.append(
            [
                row["tanggal"],
                row["kode"],
                row["nama"],
                row["departemen"],
                row["masuk_wib"],
                row["pulang_wib"],
                row["status"],
                row["terlambat_detik"],
                row["lembur_menit"],
            ]
        )
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def build_pdf_bytes(rows: list[dict[str, str | int]], title: str = "Laporan Absensi") -> bytes:
    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=landscape(A4), title=title)
    styles = getSampleStyleSheet()
    elements = [Paragraph(sanitize_cell_text(title), styles["Title"]), Spacer(1, 12)]
    data: list[list[str]] = [
        [
            "Tanggal",
            "Kode",
            "Nama",
            "Departemen",
            "Masuk (WIB)",
            "Pulang (WIB)",
            "Status",
            "Telat (dtk)",
            "Lembur (mnt)",
        ]
    ]
    for row in rows:
        data.append(
            [
                str(row["tanggal"]),
                str(row["kode"]),
                str(row["nama"]),
                str(row["departemen"]),
                str(row["masuk_wib"]),
                str(row["pulang_wib"]),
                str(row["status"]),
                str(row["terlambat_detik"]),
                str(row["lembur_menit"]),
            ]
        )
    if len(data) == 1:
        data.append(
            ["-", "-", "Belum ada data absensi pada rentang ini.", "-", "-", "-", "-", "0", "0"]
        )
    table = Table(data, repeatRows=1)
    table.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#1f2937")),
                ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                ("FONTSIZE", (0, 0), (-1, -1), 8),
                ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#d1d5db")),
                ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f3f4f6")]),
            ]
        )
    )
    elements.append(table)
    doc.build(elements)
    return buf.getvalue()
