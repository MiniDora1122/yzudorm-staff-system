# Copyright (c) 2026 Tay Yang Long. All Rights Reserved. Designed & Developed by Tay Yang Long.
from datetime import datetime, timedelta, timezone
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
    from flask_migrate import upgrade

    key = "synthetic-restore-secret-at-least-32-chars"
    source_path = tmp_path / "snapshot.db"
    source = create_app({
        "TESTING": True, "SECRET_KEY": key,
        "SQLALCHEMY_DATABASE_URI": f"sqlite:///{source_path.as_posix()}",
        "DOCUMENT_STORAGE_DIR": str(tmp_path / "docs"),
        "DOCUMENT_KEY_DIR": str(tmp_path / "keys"),
        "DOCUMENT_KEY_BACKUP_DIR": str(tmp_path / "keys" / "backup"),
    })
    with source.app_context():
        upgrade()
        db.session.add(WorkLogMailMicrosoftSettings(id=1, tenant_id="tenant", client_id="client",
                       redirect_uri="https://example.test/callback",
                       encrypted_secret=_cipher().encrypt(b"dummy").decode()))
        db.session.commit()
        db.session.remove()
        db.engine.dispose()

    archive = tmp_path / "backup.zip"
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

    monkeypatch.setitem(app.config, "AUTOMATIC_BACKUP_DIR", str(tmp_path))
    with app.app_context():
        run = BackupRun(status="SUCCESS", filename=archive.name)
        db.session.add(run)
        db.session.commit()
        write_archive(key)
        assert run_restore_drill(run, actor_user_id=1), run.last_drill_message
        assert db.session.scalar(db.select(db.func.count()).select_from(User)) == 3
        write_archive("different-synthetic-restore-secret-32-chars")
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
        monkeypatch.setattr(backups, "backup_policy", lambda: {"enabled": True})
        monkeypatch.setattr(backups, "utc_now", lambda: now)
        calls = []
        monkeypatch.setattr(backups, "run_restore_drill", lambda run, actor_user_id: calls.append(run.id))
        backups.run_restore_drill_if_due()
        assert calls == [run.id]
        run.last_drill_status, run.last_drill_at = "FAILED", now - timedelta(hours=23)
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
