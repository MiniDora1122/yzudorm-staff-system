from datetime import date, timedelta

from flask import flash, redirect, render_template, request, url_for
from flask_login import current_user

from . import bp
from ..decorators import role_required
from ..extensions import db
from ..models import Role, WorkLog, WorkLogStatus, WorkLogType
from ..services.work_logs import add_comment, create_log, delete_unreviewed_log, list_logs, submit_log, work_log_history
from ..services.scheduling import schedule_serialized
from ..time_utils import local_today


@bp.get("/")
@role_required(Role.DUTY_STAFF)
def dashboard():
    logs = list_logs(user_id=current_user.id)
    logs = [item for item in logs if item.status in {WorkLogStatus.DRAFT, WorkLogStatus.NEEDS_REVISION}]
    return render_template("duty/dashboard.html", logs=logs, today=local_today(), history_by_log=work_log_history(logs))


@bp.get("/history")
@role_required(Role.DUTY_STAFF)
def history():
    query = request.args.get("q", "").strip().lower()
    start = end = None
    try:
        start = date.fromisoformat(request.args.get("start", "")) if request.args.get("start") else None
        end = date.fromisoformat(request.args.get("end", "")) if request.args.get("end") else None
        month = request.args.get("month", "")
        if month:
            start = date.fromisoformat(f"{month}-01")
            end = (start.replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(days=1)
    except ValueError:
        start = end = None
    logs = [item for item in list_logs(user_id=current_user.id, start=start, end=end)
            if item.status != WorkLogStatus.DRAFT]
    if query:
        logs = [item for item in logs if query in (item.content + (item.title or "") + (item.duty_shift or "")).lower()]
    order = request.args.get("order", "desc")
    logs.sort(key=lambda item: (item.work_date, item.created_at), reverse=order != "asc")
    return render_template("duty/history.html", logs=logs, query=query, order=order,
                           start=start, end=end, month=request.args.get("month", ""),
                           history_by_log=work_log_history(logs))


@bp.post("/work-logs")
@role_required(Role.DUTY_STAFF)
@schedule_serialized
def create_work_log():
    try:
        work_date = date.fromisoformat(request.form.get("work_date", ""))
        item = db.session.get(WorkLog, request.form.get("log_id", type=int)) if request.form.get("log_id") else None
        if item is not None and item.author_user_id != current_user.id:
            raise PermissionError("不能修改其他使用者的工作日誌。")
        if item is not None and item.author_user_id == current_user.id:
            if item.status not in {WorkLogStatus.DRAFT, WorkLogStatus.NEEDS_REVISION}:
                raise ValueError("此日誌已送出，不能直接修改。")
            item.work_date, item.duty_shift, item.content = work_date, request.form.get("duty_shift", ""), request.form.get("content", "").strip()
            if request.form.get("action") == "submit":
                submit_log(item, actor_user_id=current_user.id)
        else:
            item = create_log(actor_user_id=current_user.id, work_date=work_date,
                              content=request.form.get("content", ""),
                              duty_shift=request.form.get("duty_shift", ""), log_type=WorkLogType.DUTY,
                              status=WorkLogStatus.SUBMITTED if request.form.get("action") == "submit" else WorkLogStatus.DRAFT)
        db.session.commit()
        flash("日誌已送出。" if item.status == WorkLogStatus.SUBMITTED else "日誌草稿已儲存。", "success")
    except (ValueError, TypeError) as exc:
        db.session.rollback(); flash(str(exc) or "日期格式錯誤。", "danger")
    return redirect(url_for("duty.dashboard"))


@bp.post("/work-logs/<int:log_id>/submit")
@role_required(Role.DUTY_STAFF)
@schedule_serialized
def submit_work_log(log_id: int):
    item = db.session.get(WorkLog, log_id)
    if item is None or item.author_user_id != current_user.id:
        return ("Not found", 404)
    try:
        submit_log(item, actor_user_id=current_user.id); db.session.commit(); flash("日誌已送出。", "success")
    except (ValueError, PermissionError) as exc:
        db.session.rollback(); flash(str(exc), "danger")
    return redirect(url_for("duty.dashboard"))


@bp.post("/work-logs/<int:log_id>/delete")
@role_required(Role.DUTY_STAFF)
@schedule_serialized
def delete_work_log(log_id: int):
    item = db.session.get(WorkLog, log_id)
    if item is None or item.author_user_id != current_user.id:
        return ("Not found", 404)
    try:
        delete_unreviewed_log(item, actor_user_id=current_user.id)
        db.session.commit(); flash("日誌已刪除。 / Log deleted.", "success")
    except (ValueError, PermissionError) as exc:
        db.session.rollback(); flash(str(exc), "danger")
    return redirect(url_for("duty.dashboard"))


@bp.post("/work-logs/<int:log_id>/comments")
@role_required(Role.DUTY_STAFF)
def comment_work_log(log_id: int):
    item = db.session.get(WorkLog, log_id)
    if item is None or item.author_user_id != current_user.id:
        return ("Not found", 404)
    try:
        add_comment(item, actor_user_id=current_user.id, body=request.form.get("body", ""), internal=False)
        db.session.commit(); flash("備註已新增。", "success")
    except ValueError as exc:
        db.session.rollback(); flash(str(exc), "danger")
    return redirect(url_for("duty.dashboard"))
