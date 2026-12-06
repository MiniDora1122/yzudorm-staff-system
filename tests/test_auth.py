# Copyright (c) 2026 Tay Yang Long. All Rights Reserved. Designed & Developed by Tay Yang Long.
from app.extensions import db
from app.models import User

from .conftest import login


def test_login_success_redirects_admin(client):
    response = login(client)
    assert response.status_code == 302
    assert response.headers["Location"].endswith("/admin/")

    dashboard = client.get("/admin/")
    assert dashboard.status_code == 200
    assert "管理員儀表板".encode() in dashboard.data


def test_login_failure_returns_401(client):
    response = login(client, password="wrong-password")
    assert response.status_code == 401
    assert "帳號或密碼錯誤".encode() in response.data


def test_admin_can_unlock_account_after_repeated_password_failures(client, app):
    for _ in range(5):
        assert login(client, password="wrong-password").status_code == 401
    assert login(client, password="wrong-password").status_code == 429
    with app.app_context():
        user = db.session.scalar(db.select(User).where(User.username == "admin-test"))
        assert user.login_locked_until is not None
        user_id = user.id
        unlocker = User(username="admin-unlocker", role=user.role)
        unlocker.set_password("Unlocker!2026")
        db.session.add(unlocker)
        db.session.commit()
    admin_client = app.test_client()
    login(admin_client, "admin-unlocker", "Unlocker!2026")
    response = admin_client.post(f"/admin/accounts/{user_id}/unlock-login", follow_redirects=False)
    assert response.status_code in {302, 303}
    with app.app_context():
        user = db.session.get(User, user_id)
        assert user.login_locked_until is None
        assert user.failed_login_count == 0


def test_logout_clears_session(client):
    login(client)
    response = client.post("/auth/logout", follow_redirects=False)
    assert response.status_code == 302
    assert response.headers["Location"].endswith("/auth/login")

    blocked = client.get("/admin/", follow_redirects=False)
    assert blocked.status_code == 302
    assert "/auth/login" in blocked.headers["Location"]


def test_protected_page_requires_login(client):
    response = client.get("/admin/", follow_redirects=False)
    assert response.status_code == 302
    assert "/auth/login" in response.headers["Location"]


def test_student_cannot_access_admin_route(client):
    login(client, "student-test", "StudentTest!2026")
    dashboard = client.get("/student/")
    assert dashboard.status_code == 200
    assert "測試學生".encode() in dashboard.data
    assert b"studentCalendar" in dashboard.data

    response = client.get("/admin/")
    assert response.status_code == 403


def test_archived_account_loses_existing_session(client, app):
    login(client, "student-test", "StudentTest!2026")
    with app.app_context():
        user = db.session.scalar(db.select(User).where(User.username == "student-test"))
        user.is_active = False
        user.invalidate_sessions()
        db.session.commit()

    response = client.get("/student/", follow_redirects=False)
    assert response.status_code == 302
    assert "/auth/login" in response.headers["Location"]
    with client.session_transaction() as browser_session:
        assert "_user_id" not in browser_session
        assert "session_version" not in browser_session


def test_password_reset_invalidates_other_sessions(app):
    first = app.test_client()
    second = app.test_client()
    login(first, "student-test", "StudentTest!2026")
    login(second)
    with app.app_context():
        user = db.session.scalar(db.select(User).where(User.username == "student-test"))
        user.invalidate_sessions()
        db.session.commit()

    response = first.get("/student/", follow_redirects=False)
    assert response.status_code == 302
    assert "/auth/login" in response.headers["Location"]


def test_password_is_not_stored_as_plaintext(app):
    with app.app_context():
        user = db.session.scalar(db.select(User).where(User.username == "student-test"))
        assert user.password_hash != "StudentTest!2026"
        assert user.password_hash.startswith("$argon2")
        assert user.check_password("StudentTest!2026")


def test_change_password(client, app):
    login(client, "student-test", "StudentTest!2026")
    response = client.post(
        "/auth/change-password",
        data={
            "current_password": "StudentTest!2026",
            "new_password": "ChangedPass!2026",
            "confirm_password": "ChangedPass!2026",
        },
        follow_redirects=False,
    )
    assert response.status_code == 302
    with app.app_context():
        user = db.session.scalar(db.select(User).where(User.username == "student-test"))
        assert user.check_password("ChangedPass!2026")


def test_eight_character_password_is_allowed_but_seven_is_rejected(client, app):
    login(client, "student-test", "StudentTest!2026")
    rejected = client.post(
        "/auth/change-password",
        data={
            "current_password": "StudentTest!2026",
            "new_password": "Abcd123",
            "confirm_password": "Abcd123",
        },
    )
    assert rejected.status_code == 200
    assert "密碼長度需為 8 至 128 個字元".encode() in rejected.data

    accepted = client.post(
        "/auth/change-password",
        data={
            "current_password": "StudentTest!2026",
            "new_password": "Abcd123!",
            "confirm_password": "Abcd123!",
        },
        follow_redirects=False,
    )
    assert accepted.status_code == 302
    with app.app_context():
        user = db.session.scalar(db.select(User).where(User.username == "student-test"))
        assert user.check_password("Abcd123!")
