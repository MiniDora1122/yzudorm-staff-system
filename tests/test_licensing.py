import sqlite3
from datetime import datetime, timedelta
from io import BytesIO
from uuid import uuid4

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from app.services.licensing import TW, check_license, verify
from scripts.license_manager import sign
from .conftest import login


@pytest.fixture()
def signer(app, tmp_path):
    app.config["LICENSE_DIR"] = tmp_path
    key = Ed25519PrivateKey.generate()
    (tmp_path / "license_public.txt").write_text(key.public_key().public_bytes_raw().hex())
    return key


def upload(client, token):
    return client.post("/admin/license", data={"license": (BytesIO(token), "test.lic")}, follow_redirects=True)


def test_activate_renew_and_reject_bad_uploads(client, signer):
    assert client.get("/healthz").status_code == 200
    assert login(client, "student-test", "StudentTest!2026").status_code == 403
    login(client)
    assert client.get("/admin/license").status_code == 200
    assert client.get("/admin/reports/monthly-hours.xlsx").status_code == 200
    uid = check_license().installation
    today = datetime.now(TW).date().isoformat()
    token = sign(signer, uid, "Demo", 1, today)
    assert "今天到期" in upload(client, token).text
    assert "更新" in upload(client, sign(signer, uid, "Demo", 2, None)).text
    for invalid in [token, b"{}", b"a"*17000, sign(signer, str(uuid4()), "Demo", 3, None),
                    sign(signer, uid, "Demo", 3, None).replace(b"Demo", b"test")]:
        upload(client, invalid)
        assert check_license().revision == 2
        assert check_license().end is None


def test_existing_session_and_clock_rollback(app, client, signer, tmp_path):
    uid = check_license().installation
    check_license(sign(signer, uid, "Demo", 1, None))
    login(client, "student-test", "StudentTest!2026")
    assert client.get("/admin/license").status_code == 403
    with sqlite3.connect(tmp_path / "state.sqlite3") as conn:
        conn.execute("UPDATE state SET last_day='2099-12-31'")
    assert client.get("/student/").status_code == 403
    assert not check_license().active
    assert client.get("/healthz").status_code == 200


def test_boundary_and_offline_card(signer):
    now = datetime.now(TW)
    tomorrow = now.date() + timedelta(days=1)
    token = sign(signer, "x", "Demo", 1, now.date().isoformat())
    assert verify(token, signer.public_key(), "x", now.date()).active
    expired = verify(token, signer.public_key(), "x", tomorrow)
    assert not expired.active
    assert expired.accepts_card(now)
    assert not expired.accepts_card(now + timedelta(days=1))


def test_csrf(app, client, signer):
    login(client)
    app.config["WTF_CSRF_ENABLED"] = True
    assert upload(client, sign(signer, check_license().installation, "Demo", 1, None)).status_code == 400
    assert not check_license().active


def test_developer_tool(monkeypatch, tmp_path, app):
    import secrets
    from scripts import license_manager as manager

    monkeypatch.setattr(manager, "HOME", tmp_path)
    app.config["LICENSE_DIR"] = tmp_path
    secret = secrets.token_hex(16)
    monkeypatch.setattr(manager, "getpass", lambda _: secret)
    monkeypatch.setattr("sys.argv", ["manager", "init"])
    manager.main()
    uid = check_license().installation
    end = (datetime.now(TW).date() + timedelta(days=90)).isoformat()
    for action, values in [
        ("create", ["YZU-001", uid, "Demo", end, "y"]),
        ("renew", [uid, datetime.now(TW).date().isoformat(), "y"]),
        ("permanent", [uid, "y"]),
        ("history", ["1"]),
        ("status", []),
        ("password", []),
    ]:
        monkeypatch.setattr("sys.argv", ["manager", action])
        monkeypatch.setattr("builtins.input", lambda _: values.pop(0))
        manager.main()
    for rev in (1, 2, 3):
        result = check_license((tmp_path / uid / f"license-{rev}.lic").read_bytes())
        assert result.active and result.revision == rev
    monkeypatch.setattr(manager, "getpass", lambda _: "wrong")
    with pytest.raises(ValueError):
        manager.main()


def test_invalid_installation_can_cancel(monkeypatch, capsys):
    from scripts.license_manager import read_installation

    answers = iter(["YZU-001", ""])
    monkeypatch.setattr("builtins.input", lambda _: next(answers))
    assert read_installation() is None
    output = capsys.readouterr().out
    assert "系統授權" in output and "格式錯誤" in output
    assert "badly formed" not in output


def test_restricted_maintenance(app, signer, monkeypatch):
    from app.services import maintenance

    called = []
    for task in ("run_backup_if_due", "run_restore_drill_if_due", "run_work_log_mail_if_due",
                 "run_cleanup_if_due", "refresh_notifications_for_user"):
        monkeypatch.setattr(maintenance, task, lambda *args, name=task: called.append(name))
    maintenance._maintenance_tick(app)
    assert called == ["run_backup_if_due", "run_restore_drill_if_due"]


def test_expired_punch_api(app, client, monkeypatch):
    from app.services import attendance
    from app.services.licensing import License
    from .test_attendance import FIXED_NOW, setup_attendance, signed_post
    from .test_attendance_workflow import punch

    setup_attendance(app)
    monkeypatch.setattr(attendance, "utc_now", lambda: FIXED_NOW)
    day = FIXED_NOW.astimezone(TW).date()
    expired = License("已到期", start=day - timedelta(days=2), end=day - timedelta(days=1))
    monkeypatch.setattr("app.license_routes.check_license", lambda: expired)
    for method, offline in [("ACCOUNT", False), ("CARD", False), ("CARD", True)]:
        response = signed_post(client, "/attendance-api/punch", {
            "method": method, "offline": offline, "occurred_at": FIXED_NOW.isoformat(),
        })
        assert response.status_code == 403
        assert response.json["error"]["code"] == "LICENSE_REQUIRED"
    punch(client, 1, (FIXED_NOW - timedelta(days=1)).isoformat(), offline=True)
