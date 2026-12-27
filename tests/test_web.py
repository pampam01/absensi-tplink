from __future__ import annotations

from pathlib import Path

from app import create_app
from app.core.clock import SystemClock
from app.core.config import Settings
from app.core.db import session_scope
from app.core.enums import UserRole
from app.modules.employees.service import create_employee


def test_web_auth_rbac_and_all_pages(tmp_path: Path) -> None:
    cfg = Settings(
        app_env="testing",
        app_secret_key="test-secret-key-not-for-prod",
        database_url=f"sqlite:///{tmp_path / 'web.db'}",
        enable_single_instance_lock=False,
    )
    app = create_app(cfg, create_tables=True, start_services=False)
    app.config["TESTING"] = True

    with session_scope(app.extensions["session_factory"]) as db:
        create_employee(
            db,
            SystemClock(),
            actor_user_id=None,
            employee_code="ADM1",
            full_name="Admin Uji",
            username="admin_uji",
            password="StrongTestPassword123!",
            role=UserRole.ADMIN,
        )
        create_employee(
            db,
            SystemClock(),
            actor_user_id=None,
            employee_code="EMP1",
            full_name="Karyawan Uji",
            username="emp_uji",
            password="StrongTestPassword123!",
            role=UserRole.EMPLOYEE,
        )

    client = app.test_client()
    assert client.get("/api/health").status_code == 200
    assert client.get("/dashboard").status_code == 302

    login_page = client.get("/login")
    assert login_page.status_code == 200
    with client.session_transaction() as sess:
        csrf = sess["csrf_token"]

    # Login sebagai employee: hanya boleh akses halaman miliknya, /accounts & /settings harus 403.
    resp = client.post(
        "/login",
        data={"username": "emp_uji", "password": "StrongTestPassword123!", "csrf_token": csrf},
        follow_redirects=False,
    )
    assert resp.status_code == 302
    assert client.get("/dashboard").status_code == 200
    assert client.get("/local-attendance").status_code == 200
    assert client.get("/history").status_code == 200
    assert client.get("/overtime").status_code == 200
    assert client.get("/accounts").status_code == 403
    assert client.get("/settings").status_code == 403

    # Logout & login sebagai admin: semua 12 halaman utama harus 200.
    with client.session_transaction() as sess:
        csrf = sess["csrf_token"]
    client.post("/logout", data={"csrf_token": csrf})
    client.get("/login")
    with client.session_transaction() as sess:
        csrf = sess["csrf_token"]
    client.post(
        "/login",
        data={"username": "admin_uji", "password": "StrongTestPassword123!", "csrf_token": csrf},
    )
    for route in (
        "/dashboard",
        "/employees",
        "/enrollment",
        "/sessions",
        "/local-attendance",
        "/history",
        "/overtime",
        "/reports",
        "/accounts",
        "/audit",
        "/settings",
    ):
        assert client.get(route).status_code == 200, f"Route failed: {route}"
