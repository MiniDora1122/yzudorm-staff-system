# Copyright (c) 2026 Tay Yang Long. All Rights Reserved. Designed & Developed by Tay Yang Long.
from __future__ import annotations

import hashlib
import shutil
from tempfile import TemporaryDirectory
from datetime import timedelta, timezone
from pathlib import Path
from zipfile import ZipFile

from dotenv import dotenv_values
from flask import current_app

from deployment.create_portable_backup import create_backup
from deployment.create_portable_backup import verify_backup

from ..extensions import db
from ..models import BackupPolicy, BackupRun, BackupScheduleMode, utc_now
from ..time_utils import local_now
from .audit import add_audit
from .storage_lock import document_storage_serialized


def backup_directory() -> Path:
    path = Path(current_app.config["AUTOMATIC_BACKUP_DIR"])
    if not path.is_absolute():
        path = Path(current_app.root_path).parent / path
    path.mkdir(parents=True, exist_ok=True)
    return path.resolve()


def latest_backup_run() -> BackupRun | None:
    return db.session.scalar(db.select(BackupRun).order_by(BackupRun.started_at.desc()).limit(1))


def backup_policy() -> dict:
    policy = db.session.get(BackupPolicy, 1)
    if policy:
        return {
            "enabled": policy.enabled,
            "mode": policy.mode,
            "interval_hours": policy.interval_hours,
            "daily_hour": policy.daily_hour,
            "daily_minute": policy.daily_minute,
        }
    return {
        "enabled": bool(current_app.config.get("AUTOMATIC_BACKUP_ENABLED")),
        "mode": BackupScheduleMode.DAILY,
        "interval_hours": 24,
        "daily_hour": int(current_app.config["AUTOMATIC_BACKUP_HOUR"]),
        "daily_minute": int(current_app.config["AUTOMATIC_BACKUP_MINUTE"]),
    }


def save_backup_policy(
    *,
    enabled: bool,
    mode: BackupScheduleMode,
    interval_hours: int,
    daily_hour: int,
    daily_minute: int,
    actor_user_id: int,
) -> BackupPolicy:
    policy = db.session.get(BackupPolicy, 1)
    before = None if policy is None else {
        "enabled": policy.enabled,
        "mode": policy.mode.value,
        "interval_hours": policy.interval_hours,
        "daily_time": f"{policy.daily_hour:02d}:{policy.daily_minute:02d}",
    }
    if policy is None:
        policy = BackupPolicy(id=1, updated_by=actor_user_id)
        db.session.add(policy)
    policy.enabled = enabled
    policy.mode = mode
    policy.interval_hours = interval_hours
    policy.daily_hour = daily_hour
    policy.daily_minute = daily_minute
    policy.updated_by = actor_user_id
    schedule = (
        f"每隔 {interval_hours} 小時" if mode == BackupScheduleMode.INTERVAL
        else f"每日 {daily_hour:02d}:{daily_minute:02d}"
    )
    db.session.flush()
    add_audit(
        actor_user_id,
        "BACKUP_POLICY_UPDATED",
        "BackupPolicy",
        policy.id,
        f"自動備份{'啟用' if enabled else '停用'}，排程：{schedule}",
        changes={"before": before, "after": {"enabled": enabled, "mode": mode.value, "interval_hours": interval_hours, "daily_time": f"{daily_hour:02d}:{daily_minute:02d}"}},
    )
    db.session.commit()
    return policy


def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def prune_old_backups() -> int:
    days = max(1, int(current_app.config["AUTOMATIC_BACKUP_RETENTION_DAYS"]))
    cutoff = local_now() - timedelta(days=days)
    removed = 0
    for path in backup_directory().glob("automatic-*.zip"):
        modified = path.stat().st_mtime
        if modified < cutoff.timestamp():
            path.unlink(missing_ok=True)
            removed += 1
    return removed


@document_storage_serialized
def run_backup(*, actor_user_id: int | None = None) -> BackupRun:
    started = utc_now()
    run = BackupRun(status="RUNNING", started_at=started)
    db.session.add(run)
    db.session.commit()
    destination = backup_directory() / f"automatic-{local_now():%Y%m%d-%H%M%S}.zip"
    try:
        manifest = create_backup(destination, allow_running=True)
        run.status = "SUCCESS"
        run.filename = destination.name
        run.size_bytes = destination.stat().st_size
        run.sha256 = _file_sha256(destination)
        run.validation_message = (
            f"Validated {manifest['file_count']} files and SQLite integrity_check returned ok."
        )
        prune_old_backups()
        add_audit(
            actor_user_id,
            "SYSTEM_BACKUP_SUCCEEDED",
            "BackupRun",
            run.id,
            f"完整備份建立並驗證成功：{destination.name}",
        )
    except Exception as exc:
        destination.unlink(missing_ok=True)
        run.status = "FAILED"
        run.validation_message = str(exc)[:500]
        add_audit(
            actor_user_id,
            "SYSTEM_BACKUP_FAILED",
            "BackupRun",
            run.id,
            "完整備份建立或驗證失敗",
        )
    run.finished_at = utc_now()
    db.session.commit()
    return run


def run_backup_if_due() -> BackupRun | None:
    policy = backup_policy()
    if not policy["enabled"]:
        return None
    now = local_now()
    latest = latest_backup_run()
    last_attempt = latest.started_at if latest else None
    if last_attempt and last_attempt.tzinfo is None:
        last_attempt = last_attempt.replace(tzinfo=timezone.utc)
    if last_attempt:
        last_attempt = last_attempt.astimezone(now.tzinfo)

    # A failed run must be retried on the same day. Without this branch the
    # daily schedule treated the failure itself as a completed daily backup.
    if latest and latest.status == "FAILED" and last_attempt:
        retry_minutes = max(5, int(current_app.config["AUTOMATIC_BACKUP_RETRY_MINUTES"]))
        if now - last_attempt < timedelta(minutes=retry_minutes):
            return None
        return run_backup()

    if policy["mode"] == BackupScheduleMode.INTERVAL:
        if last_attempt and now - last_attempt < timedelta(hours=policy["interval_hours"]):
            return None
    else:
        due_time = (policy["daily_hour"], policy["daily_minute"])
        if (now.hour, now.minute) < due_time:
            return None
        if last_attempt and last_attempt.date() == now.date():
            return None
    return run_backup()


def _smoke_test_restored_backup(archive_path: Path, manifest: dict) -> None:
    from cachelib.file import FileSystemCache
    from flask_migrate import upgrade
    from secrets import token_urlsafe

    from .. import create_app
    from ..models import Role, StaffDocument, User, WorkLogMailAuthorization, WorkLogMailMicrosoftSettings
    from .documents import read_document
    from .work_log_oauth import _cipher

    migrations = Path(current_app.root_path).parent / "migrations"
    with TemporaryDirectory(prefix="dorm-staff-restore-drill-") as temporary:
        root = Path(temporary)
        files = set(manifest["files"])
        if not {".env", "instance/dorm_staff.db"} <= files:
            raise RuntimeError("Backup manifest is missing the database or environment.")
        with ZipFile(archive_path) as archive:
            for name in files:
                if name not in {".env", "instance/dorm_staff.db"} and not name.startswith(
                    ("instance/private_documents/", "instance/private_keys/")
                ):
                    continue
                destination = (root / name).resolve()
                if not destination.is_relative_to(root) or ":" in name or "\\" in name:
                    raise RuntimeError("Unsafe path in restore archive.")
                destination.parent.mkdir(parents=True, exist_ok=True)
                with archive.open(name) as source, destination.open("wb") as target:
                    shutil.copyfileobj(source, target)
        env = dotenv_values(root / ".env", interpolate=False)
        if not env.get("SECRET_KEY") or len(env["SECRET_KEY"]) < 32:
            raise RuntimeError("Restored environment has no usable application key.")
        instance = root / "instance"
        restored = create_app({
            "TESTING": True,
            "SECRET_KEY": env["SECRET_KEY"],
            "SQLALCHEMY_DATABASE_URI": f"sqlite:///{(instance / 'dorm_staff.db').as_posix()}",
            "SESSION_TYPE": "cachelib",
            "SESSION_CACHELIB": FileSystemCache(str(root / "sessions")),
            "SESSION_COOKIE_SECURE": False,
            "TRUST_PROXY": False,
            "WTF_CSRF_ENABLED": False,
            "MAINTENANCE_SCHEDULER_ENABLED": False,
            "AUTOMATIC_BACKUP_ENABLED": False,
            "DOCUMENT_STORAGE_DIR": str(instance / "private_documents"),
            "DOCUMENT_KEY_DIR": str(instance / "private_keys"),
            "DOCUMENT_KEY_BACKUP_DIR": str(instance / "private_keys" / "backup"),
            "DOCUMENT_ENCRYPTION_KEY": env.get("DOCUMENT_ENCRYPTION_KEY"),
        })
        with restored.app_context():
            try:
                upgrade(directory=str(migrations))
                for document in db.session.scalars(db.select(StaffDocument).where(StaffDocument.storage_key.is_not(None))):
                    read_document(document)
                cipher = _cipher()
                settings = db.session.get(WorkLogMailMicrosoftSettings, 1)
                if settings:
                    cipher.decrypt(settings.encrypted_secret.encode())
                for authorization in db.session.scalars(db.select(WorkLogMailAuthorization)):
                    cipher.decrypt(authorization.encrypted_token.encode())
                username, password = "drill-" + token_urlsafe(12), token_urlsafe(24)
                admin = User(username=username, role=Role.ADMIN)
                admin.set_password(password)
                db.session.add(admin)
                db.session.commit()
                client = restored.test_client()
                if client.get("/healthz").status_code != 200 or client.post(
                    "/auth/login", data={"username": username, "password": password}
                ).status_code != 302:
                    raise RuntimeError("Restored application health or sign-in failed.")
                if client.get("/admin/work-logs/export.csv").status_code != 200:
                    raise RuntimeError("Restored application could not export a protected report.")
            finally:
                db.session.remove()
                db.engine.dispose()


@document_storage_serialized
def run_restore_drill(run: BackupRun, *, actor_user_id: int | None) -> bool:
    run.last_drill_at = utc_now()
    try:
        if not run.filename:
            raise RuntimeError("Backup file name is missing.")
        root = backup_directory()
        archive = (root / run.filename).resolve()
        if archive.parent != root or not archive.is_file():
            raise RuntimeError("Backup archive is missing or outside the backup directory.")
        if run.sha256 and _file_sha256(archive) != run.sha256:
            raise RuntimeError("Backup archive SHA-256 does not match the original run.")
        manifest = verify_backup(archive)
        _smoke_test_restored_backup(archive, manifest)
        run.last_drill_status = "SUCCESS"
        run.last_drill_message = f"Isolated app passed migration, sign-in, report export and Outlook key checks. Verified documents: {manifest.get('verified_document_count', 0)}."
        add_audit(actor_user_id, "BACKUP_RESTORE_DRILL_SUCCEEDED", "BackupRun", run.id, f"備份復原演練成功：{run.filename}")
        result = True
    except Exception as exc:
        run.last_drill_status = "FAILED"
        run.last_drill_message = str(exc)[:500] if isinstance(exc, RuntimeError) else f"Isolated restore check failed ({type(exc).__name__})."
        add_audit(actor_user_id, "BACKUP_RESTORE_DRILL_FAILED", "BackupRun", run.id, "備份復原演練失敗")
        result = False
    db.session.commit()
    return result


def run_restore_drill_if_due() -> None:
    if not backup_policy()["enabled"]:
        return
    now = utc_now()
    recent = db.session.scalar(db.select(BackupRun.id).where(db.or_(
        db.and_(BackupRun.last_drill_status == "FAILED", BackupRun.last_drill_at >= now - timedelta(days=1)),
        db.and_(BackupRun.last_drill_status == "SUCCESS", BackupRun.last_drill_at >= now - timedelta(days=30),
                BackupRun.last_drill_message.startswith("Isolated app passed")),
    )).limit(1))
    if recent:
        return
    run = db.session.scalar(db.select(BackupRun).where(BackupRun.status == "SUCCESS",
                            BackupRun.finished_at >= now - timedelta(days=30))
                            .order_by(BackupRun.started_at.desc()).limit(1))
    if run:
        run_restore_drill(run, actor_user_id=None)


def register_backup_commands(app) -> None:
    import click

    @app.cli.command("backup-run")
    @click.option("--actor-user-id", type=int)
    def backup_run_command(actor_user_id: int | None):
        run = run_backup(actor_user_id=actor_user_id)
        click.echo(f"Backup {run.status}: {run.filename or run.validation_message}")

    @app.cli.command("backup-drill")
    @click.option("--actor-user-id", type=int, required=True)
    def backup_drill_command(actor_user_id: int):
        from ..models import Role, User

        actor = db.session.get(User, actor_user_id)
        if not actor or not actor.is_active or actor.role != Role.ADMIN:
            raise click.ClickException("An active administrator is required.")
        run = db.session.scalar(db.select(BackupRun).where(BackupRun.status == "SUCCESS")
                                .order_by(BackupRun.started_at.desc()).limit(1))
        if run is None:
            raise click.ClickException("No successful backup to restore.")
        if not run_restore_drill(run, actor_user_id=actor_user_id):
            raise click.ClickException(run.last_drill_message)
        click.echo(run.last_drill_message)
