# Copyright (c) 2026 Tay Yang Long. All Rights Reserved. Designed & Developed by Tay Yang Long.
from __future__ import annotations

import atexit
import os
from pathlib import Path

from apscheduler.schedulers.background import BackgroundScheduler

from ..extensions import db
from .backups import run_backup_if_due, run_restore_drill_if_due
from .retention import run_cleanup_if_due
from .notifications import refresh_notifications_for_user
from .work_log_mail import run_work_log_mail_if_due
from ..models import Role, User


_scheduler: BackgroundScheduler | None = None
_lock_handle = None


def _try_process_lock(path: Path):
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = path.open("a+b")
    handle.seek(0, os.SEEK_END)
    if handle.tell() == 0:
        handle.write(b"0")
        handle.flush()
    handle.seek(0)
    try:
        if os.name == "nt":
            import msvcrt

            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        handle.close()
        return None
    return handle


def _maintenance_tick(app) -> None:
    with app.app_context():
        from .licensing import check_license

        if not check_license().active:
            for task in (run_backup_if_due, run_restore_drill_if_due):
                try:
                    task()
                except Exception:
                    db.session.rollback()
                    app.logger.exception("Scheduled backup maintenance failed")
            return
        try:
            if app.config.get("DOCUMENT_CLEANUP_SCHEDULER_ENABLED"):
                run_cleanup_if_due()
            run_backup_if_due()
            admin_refreshed = False
            for user in db.session.scalars(db.select(User).where(User.is_active.is_(True))).all():
                # Administrator notifications are role-wide, so one refresh covers all admins.
                if user.role == Role.ADMIN and admin_refreshed:
                    continue
                refresh_notifications_for_user(user)
                admin_refreshed = admin_refreshed or user.role == Role.ADMIN
        except Exception:
            # Individual backup failures are recorded by run_backup; this guard keeps
            # an unexpected maintenance error from terminating the scheduler thread.
            db.session.rollback()
            app.logger.exception("Scheduled maintenance tick failed")
        try:
            run_work_log_mail_if_due()
        except Exception:
            db.session.rollback()
            app.logger.error("Scheduled work-log mail check failed")
        try:
            run_restore_drill_if_due()
        except Exception:
            db.session.rollback()
            app.logger.exception("Scheduled restore drill check failed")


def init_maintenance_scheduler(app) -> None:
    global _lock_handle, _scheduler
    if app.config.get("TESTING") or not app.config.get("MAINTENANCE_SCHEDULER_ENABLED"):
        return
    if _scheduler is not None and _scheduler.running:
        return
    lock_path = Path(app.instance_path) / "maintenance-scheduler.lock"
    _lock_handle = _try_process_lock(lock_path)
    if _lock_handle is None:
        app.logger.info("Maintenance scheduler is already owned by another process")
        return
    _scheduler = BackgroundScheduler(timezone=app.config["APP_TIMEZONE"], daemon=True)
    _scheduler.add_job(
        _maintenance_tick,
        "interval",
        seconds=max(60, int(app.config["MAINTENANCE_CHECK_SECONDS"])),
        args=[app],
        id="application-maintenance",
        replace_existing=True,
        max_instances=1,
        coalesce=True,
    )
    _scheduler.start()
    atexit.register(lambda: _scheduler.shutdown(wait=False) if _scheduler and _scheduler.running else None)
