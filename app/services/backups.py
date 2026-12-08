# Copyright (c) 2026 Tay Yang Long. All Rights Reserved. Designed & Developed by Tay Yang Long.
from __future__ import annotations

import hashlib
import os
import shutil
import sys
from contextlib import suppress
from tempfile import TemporaryDirectory, TemporaryFile
from datetime import timedelta, timezone
from pathlib import Path
from uuid import uuid4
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


def _configured_path(value: str) -> Path:
    path = Path(value)
    if not path.is_absolute():
        path = Path(current_app.root_path).parent / path
    return Path(os.path.abspath(path))


def backup_directories() -> tuple[Path, ...]:
    default = _configured_path(current_app.config["AUTOMATIC_BACKUP_DIR"])
    extra = current_app.config["AUTOMATIC_BACKUP_ALLOWED_DIRS"].split(";")
    policy = db.session.get(BackupPolicy, 1)
    configured = [_configured_path(item.strip()) for item in extra if item.strip()]
    added = [Path(item) for item in (policy.added_directories or [])] if policy else []
    return tuple(dict.fromkeys([default, *configured, *added]))


def _approved_directory(directory: Path) -> Path:
    if directory not in backup_directories():
        raise RuntimeError("請選擇已登記的備份目錄。")
    _validate_directory(directory)
    return directory


def _validate_directory(directory: Path) -> None:
    if not directory.is_absolute() or str(directory).startswith(("\\\\", "//")):
        raise RuntimeError("請輸入備份主機上的本機絕對路徑。")
    if os.name == "nt":
        from ctypes import windll

        if windll.kernel32.GetDriveTypeW(directory.anchor) not in {2, 3}:
            raise RuntimeError("請選擇本機磁碟上的備份目錄。")
    protected = [
        Path(current_app.root_path).resolve(),
        *(_configured_path(current_app.config[key]).resolve() for key in (
            "DOCUMENT_STORAGE_DIR", "DOCUMENT_KEY_DIR", "DOCUMENT_KEY_BACKUP_DIR",
        )),
    ]
    if directory.resolve() != directory or any(
        directory.is_relative_to(path) or path.is_relative_to(directory) for path in protected
    ):
        raise RuntimeError("備份目錄不得使用重新導向，或與應用程式、證件及金鑰目錄重疊。")


def _new_backup_directory(value: str) -> Path:
    directory = Path(value)
    parts = directory.parts[1:]
    if (not directory.is_absolute() or not parts or len(value) > 1024
            or any(ord(character) < 32 for character in value)
            or any(part in {".", ".."} or part.endswith((" ", ".")) for part in parts)
            or any(part.lower() in {"htdocs", "wwwroot", "public_html"} for part in parts)):
        raise RuntimeError("請輸入本機專用資料夾的完整路徑，避開網站公開目錄。")
    if os.name == "nt":
        if any(Path(part).is_reserved() or ":" in part for part in parts):
            raise RuntimeError("備份路徑含有 Windows 保留名稱或無效字元。")
    _validate_directory(directory)
    if os.name == "nt":
        from ctypes import byref, windll
        from ctypes.wintypes import DWORD

        flags = DWORD()
        filesystem_supports_acl = 0x00000008  # FILE_PERSISTENT_ACLS
        if (not windll.kernel32.GetVolumeInformationW(directory.anchor, None, 0, None, None, byref(flags), None, 0)
                or not flags.value & filesystem_supports_acl):
            raise RuntimeError("請選擇支援檔案存取權限的本機磁碟，例如 NTFS。")
    return directory


def _archive_path(directory: Path, filename: str) -> Path:
    if Path(filename).name != filename or ":" in filename or "\\" in filename:
        raise RuntimeError("備份檔名無效。")
    archive = directory / filename
    if archive.resolve() != archive:
        raise RuntimeError("備份檔案不得使用重新導向。")
    return archive


def _runs_for_policy(policy: dict):
    directory = policy["directory"]
    location = BackupRun.directory == str(directory)
    if directory == backup_directories()[0]:
        location = db.or_(location, BackupRun.directory.is_(None))
    runs = db.select(BackupRun).where(location)
    if policy["directory_changed_at"]:
        runs = runs.where(BackupRun.started_at >= policy["directory_changed_at"])
    return runs


def latest_restore_drill(policy: dict) -> BackupRun | None:
    return db.session.scalar(_runs_for_policy(policy).where(BackupRun.last_drill_at.is_not(None))
                             .order_by(BackupRun.last_drill_at.desc(), BackupRun.id.desc()).limit(1))


def backup_policy() -> dict:
    policy = db.session.get(BackupPolicy, 1)
    if policy:
        return {
            "enabled": policy.enabled,
            "mode": policy.mode,
            "interval_hours": policy.interval_hours,
            "daily_hour": policy.daily_hour,
            "daily_minute": policy.daily_minute,
            "directory": Path(policy.directory) if policy.directory else backup_directories()[0],
            "directory_changed_at": policy.directory_changed_at,
        }
    return {
        "enabled": bool(current_app.config.get("AUTOMATIC_BACKUP_ENABLED")),
        "mode": BackupScheduleMode.DAILY,
        "interval_hours": 24,
        "daily_hour": int(current_app.config["AUTOMATIC_BACKUP_HOUR"]),
        "daily_minute": int(current_app.config["AUTOMATIC_BACKUP_MINUTE"]),
        "directory": backup_directories()[0],
        "directory_changed_at": None,
    }


@document_storage_serialized
def save_backup_policy(
    *,
    enabled: bool,
    mode: BackupScheduleMode,
    interval_hours: int,
    daily_hour: int,
    daily_minute: int,
    actor_user_id: int,
    directory: str | None = None,
    new_directory: str = "",
) -> BackupPolicy:
    policy = db.session.get(BackupPolicy, 1)
    directories = backup_directories()
    default_directory = directories[0]
    previous_directory = Path(policy.directory) if policy and policy.directory else default_directory
    selected = next((path for path in directories if str(path) == directory), None)
    new_directory = new_directory.strip()
    if directory is not None and selected is None and not new_directory:
        raise RuntimeError("請選擇下拉清單中的備份目錄，或輸入新目錄。")
    created = False
    if new_directory:
        try:
            requested = _new_backup_directory(new_directory)
            selected = next((path for path in directories if path == requested), requested)
        except (OSError, ValueError) as exc:
            raise RuntimeError("備份目錄無法使用，請確認路徑與磁碟狀態。") from exc
        if selected not in directories:
            try:
                if os.name == "nt" and sys.version_info < (3, 12, 4):
                    raise RuntimeError("請升級 Python 至 3.12.4 以上，以建立具有私人存取權限的目錄。")
                selected.mkdir(mode=0o700)
                created = True
            except FileExistsError as exc:
                raise RuntimeError("該路徑已存在，請輸入尚未建立的專用備份資料夾。") from exc
            except OSError as exc:
                raise RuntimeError("無法建立備份目錄，請確認上層目錄存在且服務帳號可寫入。") from exc
    directory_changed = selected is not None and selected != previous_directory
    if directory_changed or created:
        try:
            _validate_directory(selected)
            if selected == default_directory:
                selected.mkdir(parents=True, exist_ok=True)
            with TemporaryFile(dir=selected) as probe:
                probe.write(b"backup")
                probe.seek(0)
                if probe.read() != b"backup":
                    raise OSError
        except (OSError, RuntimeError) as exc:
            if created:
                with suppress(OSError):
                    selected.rmdir()
            raise RuntimeError("備份目錄無法讀寫，請確認磁碟與服務帳號權限。") from exc
        _record_legacy_locations(default_directory)
    before = None if policy is None else {
        "enabled": policy.enabled,
        "mode": policy.mode.value,
        "interval_hours": policy.interval_hours,
        "daily_time": f"{policy.daily_hour:02d}:{policy.daily_minute:02d}",
        "directory": str(previous_directory),
    }
    if policy is None:
        policy = BackupPolicy(id=1, updated_by=actor_user_id)
        db.session.add(policy)
    policy.enabled = enabled
    policy.mode = mode
    policy.interval_hours = interval_hours
    policy.daily_hour = daily_hour
    policy.daily_minute = daily_minute
    if created:
        policy.added_directories = [*(policy.added_directories or []), str(selected)]
    if directory_changed:
        policy.directory = None if selected == default_directory else str(selected)
        policy.directory_changed_at = utc_now()
    policy.updated_by = actor_user_id
    schedule = (
        f"每隔 {interval_hours} 小時" if mode == BackupScheduleMode.INTERVAL
        else f"每日 {daily_hour:02d}:{daily_minute:02d}"
    )
    try:
        db.session.flush()
        add_audit(
            actor_user_id,
            "BACKUP_POLICY_UPDATED",
            "BackupPolicy",
            policy.id,
            f"自動備份{'啟用' if enabled else '停用'}，排程：{schedule}",
            changes={"before": before, "after": {"enabled": enabled, "mode": mode.value, "interval_hours": interval_hours, "daily_time": f"{daily_hour:02d}:{daily_minute:02d}", "directory": str(selected or previous_directory)}},
        )
        db.session.commit()
    except Exception:
        if created:
            with suppress(OSError):
                selected.rmdir()
        raise
    return policy


def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _record_legacy_locations(directory: Path) -> None:
    try:
        _approved_directory(directory)
    except (OSError, RuntimeError):
        return
    runs = db.session.scalars(db.select(BackupRun).where(
        BackupRun.directory.is_(None), BackupRun.status == "SUCCESS", BackupRun.sha256.is_not(None),
    ))
    for run in runs:
        if run.filename:
            with suppress(OSError, RuntimeError):
                if _file_sha256(_archive_path(directory, run.filename)) == run.sha256:
                    run.directory = str(directory)


def prune_old_backups() -> None:
    days = max(1, int(current_app.config["AUTOMATIC_BACKUP_RETENTION_DAYS"]))
    cutoff = utc_now() - timedelta(days=days)
    runs = db.session.scalars(db.select(BackupRun).where(
        BackupRun.status == "SUCCESS", BackupRun.finished_at < cutoff,
    ))
    for run in runs:
        if not run.filename or not run.filename.startswith("automatic-") or not run.filename.endswith(".zip"):
            continue
        try:
            directory = _approved_directory(Path(run.directory) if run.directory else backup_directories()[0])
            archive = _archive_path(directory, run.filename)
            if run.directory or (run.sha256 and archive.is_file() and _file_sha256(archive) == run.sha256):
                archive.unlink(missing_ok=True)
        except (OSError, RuntimeError):
            current_app.logger.warning("Could not prune backup run %s", run.id)


@document_storage_serialized
def run_backup(*, actor_user_id: int | None = None) -> BackupRun:
    started = utc_now()
    directory = backup_policy()["directory"]
    run = BackupRun(status="RUNNING", started_at=started, directory=str(directory))
    db.session.add(run)
    db.session.commit()
    destination = None
    try:
        _approved_directory(directory)
        if directory == backup_directories()[0]:
            directory.mkdir(parents=True, exist_ok=True)
        elif not directory.is_dir():
            raise RuntimeError("備份目錄無法使用，請確認磁碟已掛載。")
        destination = directory / f"automatic-{local_now():%Y%m%d-%H%M%S}-{uuid4().hex}.zip"
        manifest = create_backup(destination, allow_running=True)
        run.status = "SUCCESS"
        run.filename = destination.name
        run.size_bytes = destination.stat().st_size
        run.sha256 = _file_sha256(destination)
        run.validation_message = (
            f"Validated {manifest['file_count']} files and SQLite integrity_check returned ok."
        )
        add_audit(
            actor_user_id,
            "SYSTEM_BACKUP_SUCCEEDED",
            "BackupRun",
            run.id,
            f"完整備份建立並驗證成功：{destination.name}",
        )
    except Exception as exc:
        if destination is not None:
            with suppress(OSError):
                destination.unlink(missing_ok=True)
        run.status = "FAILED"
        run.validation_message = (
            "備份資料或目錄無法讀寫，請檢查磁碟空間與服務帳號權限。"
            if isinstance(exc, OSError) else str(exc)[:500]
        )
        add_audit(
            actor_user_id,
            "SYSTEM_BACKUP_FAILED",
            "BackupRun",
            run.id,
            "完整備份建立或驗證失敗",
        )
    run.finished_at = utc_now()
    db.session.commit()
    if run.status == "SUCCESS":
        try:
            prune_old_backups()
        except Exception:
            db.session.rollback()
            current_app.logger.warning("Backup retention check failed")
    return run


def run_backup_if_due() -> BackupRun | None:
    policy = backup_policy()
    if not policy["enabled"]:
        return None
    now = local_now()
    latest = db.session.scalar(_runs_for_policy(policy).order_by(BackupRun.started_at.desc()).limit(1))
    last_attempt = latest.started_at if latest else None
    if last_attempt and last_attempt.tzinfo is None:
        last_attempt = last_attempt.replace(tzinfo=timezone.utc)
    if last_attempt:
        last_attempt = last_attempt.astimezone(now.tzinfo)
    if latest is None and policy["directory_changed_at"]:
        return run_backup()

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
        root = _approved_directory(Path(run.directory) if run.directory else backup_directories()[0])
        archive = _archive_path(root, run.filename)
        if not archive.is_file():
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
    policy = backup_policy()
    if not policy["enabled"]:
        return
    now = utc_now()
    runs = _runs_for_policy(policy)
    last_drill = latest_restore_drill(policy)
    if last_drill:
        attempted_at = last_drill.last_drill_at
        if attempted_at.tzinfo is None:
            attempted_at = attempted_at.replace(tzinfo=timezone.utc)
        if last_drill.last_drill_status == "FAILED" and now - attempted_at < timedelta(days=1):
            return
        if (last_drill.last_drill_status == "SUCCESS"
                and (last_drill.last_drill_message or "").startswith("Isolated app passed")
                and now - attempted_at < timedelta(days=30)):
            return
    run = db.session.scalar(runs.where(BackupRun.status == "SUCCESS",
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
        run = db.session.scalar(_runs_for_policy(backup_policy()).where(BackupRun.status == "SUCCESS")
                                .order_by(BackupRun.started_at.desc()).limit(1))
        if run is None:
            raise click.ClickException("No successful backup to restore.")
        if not run_restore_drill(run, actor_user_id=actor_user_id):
            raise click.ClickException(run.last_drill_message)
        click.echo(run.last_drill_message)
