# Copyright (c) 2026 Tay Yang Long. All Rights Reserved. Designed & Developed by Tay Yang Long.
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from pathlib import Path
from zoneinfo import ZoneInfo

from app.extensions import db
from app.models import AuditLog, BackupPolicy, BackupRun, BackupScheduleMode, User
from app.services import backups

from .conftest import login


def test_admin_can_choose_interval_or_daily_backup_schedule(client, app):
    login(client)
    response = client.post(
        "/admin/operations/backup-settings",
        data={
            "enabled": "1",
            "mode": "INTERVAL",
            "interval_hours": "6",
            "daily_time": "03:30",
            "month": "2026-08",
        },
    )
    assert response.status_code == 302
    with app.app_context():
        policy = db.session.get(BackupPolicy, 1)
        assert policy.enabled is True
        assert policy.mode == BackupScheduleMode.INTERVAL
        assert policy.interval_hours == 6
        assert db.session.scalar(
            db.select(AuditLog).where(AuditLog.action == "BACKUP_POLICY_UPDATED")
        )

    page = client.get("/admin/operations?month=2026-08")
    assert b'name="mode"' in page.data
    assert b'name="interval_hours"' in page.data
    assert b'name="daily_time"' in page.data
    assert "每隔 6 小時".encode("utf-8") in page.data


def test_backup_directory_switch_preserves_verified_legacy_locations(client, app, tmp_path, monkeypatch):
    login(client)
    default = Path(app.config["AUTOMATIC_BACKUP_DIR"])
    approved = tmp_path / "secondary"
    unavailable = tmp_path / "unavailable"
    approved.mkdir()
    monkeypatch.setitem(app.config, "AUTOMATIC_BACKUP_ALLOWED_DIRS", f"{approved};{unavailable}")
    assert client.get("/admin/operations").status_code == 200
    assert not default.exists()
    default.mkdir()
    old_archive = default / "automatic-original.zip"
    old_archive.write_bytes(b"previous backup")
    with app.app_context():
        run = BackupRun(status="SUCCESS", filename=old_archive.name, sha256=sha256(old_archive.read_bytes()).hexdigest())
        db.session.add(run)
        db.session.commit()
        run_id = run.id

    form = {"enabled": "1", "mode": "DAILY", "interval_hours": "24", "daily_time": "02:00"}
    for invalid in (str(tmp_path / "not-approved"), str(unavailable)):
        response = client.post("/admin/operations/backup-settings", data={**form, "directory": invalid},
                               follow_redirects=True)
        assert response.status_code == 200
        with app.app_context():
            assert db.session.get(BackupPolicy, 1) is None
    assert not unavailable.exists()

    response = client.post("/admin/operations/backup-settings", data={**form, "directory": str(approved)},
                           follow_redirects=True)
    assert "備份設定已儲存".encode() in response.data
    assert old_archive.is_file()
    with app.app_context():
        assert backups.backup_policy()["directory"] == approved
        assert db.session.get(BackupRun, run_id).directory == str(default)
        monkeypatch.setattr(backups, "run_backup", lambda: "due")
        assert backups.run_backup_if_due() == "due"

    checked = []
    monkeypatch.setattr(backups, "verify_backup", lambda path: checked.append(path) or {})
    monkeypatch.setattr(backups, "_smoke_test_restored_backup", lambda *args: None)
    response = client.post(f"/admin/operations/backup-drill/{run_id}", follow_redirects=True)
    assert "隔離復原演練通過".encode() in response.data
    assert checked == [old_archive]
    assert "目前目錄尚待復原演練".encode() in response.data


def test_admin_can_create_and_reselect_backup_directory_without_host_configuration(client, app, tmp_path):
    login(client)
    default = app.config["AUTOMATIC_BACKUP_DIR"]
    destination = tmp_path / "new-backups"
    form = {"enabled": "1", "mode": "DAILY", "interval_hours": "24", "daily_time": "02:00", "directory": default}
    existing = tmp_path / "existing"
    existing.mkdir()
    for invalid in ("relative-path", str(existing), str(tmp_path / "htdocs" / "backups"),
                    str(Path(app.config["DOCUMENT_STORAGE_DIR"]) / "backups"),
                    str(tmp_path / "missing-parent" / "backups")):
        response = client.post("/admin/operations/backup-settings", data={**form, "new_directory": invalid},
                               follow_redirects=True)
        assert "備份設定已儲存".encode() not in response.data
    with app.app_context():
        assert db.session.get(BackupPolicy, 1) is None

    response = client.post("/admin/operations/backup-settings", data={**form, "new_directory": str(destination)},
                           follow_redirects=True)
    assert "備份設定已儲存".encode() in response.data
    assert destination.is_dir()
    with app.app_context():
        assert backups.backup_policy()["directory"] == destination
        assert backups.backup_directories() == (Path(default), destination)

    client.post("/admin/operations/backup-settings", data=form)
    with app.app_context():
        assert backups.backup_policy()["directory"] == Path(default)
        assert backups._approved_directory(destination) == destination
    client.post("/admin/operations/backup-settings", data={**form, "directory": str(destination)})
    with app.app_context():
        assert backups.backup_policy()["directory"] == destination


def test_backup_unavailable_directory_stays_visible_and_retries(client, app, tmp_path, monkeypatch):
    unavailable = tmp_path / "offline"
    unavailable.write_bytes(b"not a directory")
    monkeypatch.setitem(app.config, "AUTOMATIC_BACKUP_DIR", str(unavailable))
    login(client)
    response = client.post("/admin/operations/backup", follow_redirects=True)
    assert response.status_code == 200
    assert "備份失敗".encode() in response.data
    with app.app_context():
        failed = db.session.scalar(db.select(BackupRun))
        assert failed.status == "FAILED"
        assert failed.finished_at
        monkeypatch.setitem(app.config, "AUTOMATIC_BACKUP_ENABLED", True)
        monkeypatch.setattr(backups, "local_now", lambda: backups.utc_now() + timedelta(hours=1))
        monkeypatch.setattr(backups, "run_backup", lambda: "retry")
        assert backups.run_backup_if_due() == "retry"


def test_locked_expired_backup_does_not_remove_new_archive(app, monkeypatch):
    directory = Path(app.config["AUTOMATIC_BACKUP_DIR"])
    directory.mkdir()
    locked = directory / "automatic-locked.zip"
    unrelated = directory / "automatic-unregistered.zip"
    for path in (locked, unrelated):
        path.write_bytes(b"keep")

    original_unlink = Path.unlink
    def unlink(path, *args, **kwargs):
        if path == locked:
            raise PermissionError
        return original_unlink(path, *args, **kwargs)

    def create_backup(destination, **kwargs):
        destination.write_bytes(b"verified backup")
        return {"file_count": 1}

    monkeypatch.setattr(Path, "unlink", unlink)
    monkeypatch.setattr(backups, "create_backup", create_backup)
    with app.app_context():
        old = datetime.now(timezone.utc) - timedelta(days=60)
        db.session.add(BackupRun(status="SUCCESS", filename=locked.name, directory=str(directory),
                                 started_at=old, finished_at=old))
        db.session.commit()
        run = backups.run_backup()
        assert run.status == "SUCCESS"
        assert (directory / run.filename).read_bytes() == b"verified backup"
        assert locked.is_file() and unrelated.is_file()


def test_backup_failure_retries_after_short_retry_interval(app, monkeypatch):
    taipei = ZoneInfo("Asia/Taipei")
    now = datetime(2026, 8, 23, 12, 0, tzinfo=taipei)
    with app.app_context():
        admin = db.session.scalar(db.select(User).where(User.username == "admin-test"))
        db.session.add(
            BackupPolicy(
                id=1,
                enabled=True,
                mode=BackupScheduleMode.INTERVAL,
                interval_hours=6,
                daily_hour=2,
                daily_minute=0,
                updated_by=admin.id,
            )
        )
        db.session.add(
            BackupRun(
                status="FAILED",
                started_at=(now - timedelta(minutes=20)).astimezone(timezone.utc),
                finished_at=(now - timedelta(minutes=20)).astimezone(timezone.utc),
            )
        )
        db.session.commit()
        monkeypatch.setattr(backups, "local_now", lambda: now)
        assert backups.run_backup_if_due() is None

        expected = object()
        monkeypatch.setattr(backups, "local_now", lambda: now + timedelta(minutes=11))
        monkeypatch.setattr(backups, "run_backup", lambda: expected)
        assert backups.run_backup_if_due() is expected


def test_failed_daily_backup_is_not_retried_every_five_minutes(app, monkeypatch):
    taipei = ZoneInfo("Asia/Taipei")
    now = datetime(2026, 8, 23, 2, 5, tzinfo=taipei)
    with app.app_context():
        admin = db.session.scalar(db.select(User).where(User.username == "admin-test"))
        db.session.add(
            BackupPolicy(
                id=1,
                enabled=True,
                mode=BackupScheduleMode.DAILY,
                interval_hours=24,
                daily_hour=2,
                daily_minute=0,
                updated_by=admin.id,
            )
        )
        db.session.add(
            BackupRun(
                status="FAILED",
                started_at=(now - timedelta(minutes=5)).astimezone(timezone.utc),
                finished_at=(now - timedelta(minutes=5)).astimezone(timezone.utc),
            )
        )
        db.session.commit()
        monkeypatch.setattr(backups, "local_now", lambda: now)
        assert backups.run_backup_if_due() is None
def test_restore_drill_boots_migrated_copy_without_touching_live_database(app, tmp_path, monkeypatch):
    import json
    from zipfile import ZipFile
    from hashlib import sha256

    from app import create_app
    from app.extensions import db
    from app.models import BackupRun, User
    from app.services.backups import run_restore_drill
    from app.services.work_log_oauth import _cipher
    from app.models import WorkLogMailMicrosoftSettings
    from deployment import create_portable_backup
    from flask_migrate import upgrade

    key = "synthetic-restore-secret-at-least-32-chars"
    source_path = tmp_path / "snapshot.db"
    source = create_app({
        "TESTING": True, "SECRET_KEY": key,
        "SQLALCHEMY_DATABASE_URI": f"sqlite:///{source_path.as_posix()}",
        "DOCUMENT_STORAGE_DIR": str(tmp_path / "docs"),
        "DOCUMENT_KEY_DIR": str(tmp_path / "keys"),
        "DOCUMENT_KEY_BACKUP_DIR": str(tmp_path / "keys" / "backup"),
        "DOCUMENT_ENCRYPTION_KEY": None,
    })
    with source.app_context():
        upgrade()
        db.session.add(WorkLogMailMicrosoftSettings(id=1, tenant_id="tenant", client_id="client",
                       redirect_uri="https://example.test/callback",
                       encrypted_secret=_cipher().encrypt(b"dummy").decode()))
        db.session.commit()
        db.session.remove()
        db.engine.dispose()

    backup_dir = tmp_path / "archives"
    backup_dir.mkdir()
    (tmp_path / ".env").write_text(
        f"SECRET_KEY={key}\nDATABASE_URL=sqlite:///{source_path.as_posix()}\n"
        "DOCUMENT_KEY_DIR=keys\nDOCUMENT_STORAGE_DIR=docs\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(create_portable_backup, "PROJECT_ROOT", tmp_path)

    def write_archive(secret):
        payloads = {".env": f"SECRET_KEY={secret}\n".encode(),
                    "instance/dorm_staff.db": source_path.read_bytes()}
        files = {name: {"size": len(data), "sha256": sha256(data).hexdigest()} for name, data in payloads.items()}
        with ZipFile(archive, "w") as output:
            for name, data in payloads.items():
                output.writestr(name, data)
            output.writestr("PORTABLE_BACKUP_MANIFEST.json", json.dumps({
                "format": "dorm-staff-portable-backup-v1", "file_count": len(files), "files": files,
            }))

    monkeypatch.setitem(app.config, "AUTOMATIC_BACKUP_DIR", str(backup_dir))
    with app.app_context():
        run = backups.run_backup(actor_user_id=1)
        assert run.status == "SUCCESS", run.validation_message
        archive = backup_dir / run.filename
        assert archive.is_file()
        assert run_restore_drill(run, actor_user_id=1), run.last_drill_message
        assert db.session.scalar(db.select(db.func.count()).select_from(User)) == 3
        write_archive("different-synthetic-restore-secret-32-chars")
        run.sha256 = sha256(archive.read_bytes()).hexdigest()
        assert not run_restore_drill(run, actor_user_id=1)


def test_automatic_restore_drill_retries_daily_then_waits_thirty_days(app, monkeypatch):
    from datetime import timedelta
    from app.extensions import db
    from app.models import BackupRun, utc_now
    from app.services import backups

    with app.app_context():
        now = utc_now()
        run = BackupRun(status="SUCCESS", finished_at=now)
        db.session.add(run)
        db.session.commit()
        monkeypatch.setitem(app.config, "AUTOMATIC_BACKUP_ENABLED", True)
        monkeypatch.setattr(backups, "utc_now", lambda: now)
        calls = []
        monkeypatch.setattr(backups, "run_restore_drill", lambda run, actor_user_id: calls.append(run.id))
        backups.run_restore_drill_if_due()
        assert calls == [run.id]
        run.last_drill_status, run.last_drill_at = "FAILED", now - timedelta(hours=23)
        db.session.add(BackupRun(status="SUCCESS", finished_at=now - timedelta(days=3),
                                 last_drill_status="SUCCESS", last_drill_at=now - timedelta(days=3),
                                 last_drill_message="Isolated app passed migration"))
        db.session.commit()
        backups.run_restore_drill_if_due()
        assert len(calls) == 1
        run.last_drill_at = now - timedelta(days=2)
        db.session.commit()
        backups.run_restore_drill_if_due()
        assert len(calls) == 2
        run.last_drill_status, run.last_drill_message = "SUCCESS", "Isolated app passed migration"
        db.session.commit()
        backups.run_restore_drill_if_due()
        assert len(calls) == 2
