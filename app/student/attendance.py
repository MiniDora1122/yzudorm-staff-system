# Copyright (c) 2026 Tay Yang Long. All Rights Reserved. Designed & Developed by Tay Yang Long.
from __future__ import annotations

from flask import flash, redirect, render_template, request, url_for
from flask_login import current_user

from . import bp
from ..decorators import role_required
from ..extensions import db
from ..models import AttendanceDirection, AttendanceEvent, AttendanceStatus, CardStatus, Role, StaffCard
from ..services.attendance import AttendanceError, select_punch_direction, submit_reason
from ..services.attendance_records import attendance_records
from ..services.scheduling import schedule_serialized


@bp.get("/attendance")
@role_required(Role.STUDENT)
def attendance_page():
    profile = current_user.staff_profile
    records, pagination = [], None
    cards = []
    if profile:
        records, pagination = attendance_records(
            staff_id=profile.id, page=max(1, request.args.get("page", 1, type=int)),
        )
        cards = db.session.scalars(
            db.select(StaffCard).where(StaffCard.staff_id == profile.id).order_by(StaffCard.registered_at.desc())
        ).all()
    return render_template(
        "student/attendance.html", records=records, pagination=pagination, cards=cards,
        reason_required={AttendanceStatus.LATE_REASON_REQUIRED, AttendanceStatus.MISSING_CLOCK_IN, AttendanceStatus.RETURNED},
        card_status=CardStatus,
    )


@bp.post("/attendance/<int:event_id>/direction")
@role_required(Role.STUDENT)
@schedule_serialized
def select_attendance_direction(event_id: int):
    event = db.get_or_404(AttendanceEvent, event_id)
    if not current_user.staff_profile or event.staff_id != current_user.staff_profile.id:
        return ("Not found", 404)
    try:
        direction = AttendanceDirection(request.form.get("direction", ""))
        select_punch_direction(event, direction)
        db.session.commit()
        flash("已確認上班卡。" if direction == AttendanceDirection.IN else "已記錄時間，請送出工作日誌完成下班打卡。", "success")
    except ValueError as exc:
        db.session.rollback()
        flash(str(exc), "danger")
    return redirect(url_for("student.work_logs_page", _anchor="punch-logs"))


@bp.post("/attendance/<int:event_id>/reason")
@role_required(Role.STUDENT)
def submit_attendance_reason(event_id: int):
    event = db.session.get(AttendanceEvent, event_id)
    if not event or not current_user.staff_profile or event.staff_id != current_user.staff_profile.id:
        flash("找不到可填寫的打卡紀錄。", "danger")
        return redirect(url_for("student.attendance_page"))
    try:
        submit_reason(
            event,
            category=request.form.get("reason_category", "其他"),
            reason=request.form.get("reason_text", ""),
            claimed_arrival=request.form.get("claimed_arrival_at") or None,
        )
        flash("出勤事由已送交管理員確認。 / Explanation submitted.", "success")
    except (AttendanceError, ValueError) as exc:
        db.session.rollback()
        flash(str(exc), "danger")
    return redirect(url_for("student.attendance_page"))
