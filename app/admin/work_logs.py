from datetime import date, timedelta
import re
from urllib.parse import urlencode

from flask import flash, make_response, redirect, render_template, request, url_for
from sqlalchemy.orm import joinedload
from flask_login import current_user

from . import bp
from ..decorators import role_required
from ..extensions import db
from ..models import Notification, NotificationStatus, Role, StaffProfile, User, WorkLog, WorkLogStatus, WorkLogType
from ..services.reports import csv_bytes
from ..services.scheduling import schedule_serialized
from ..services.work_logs import add_comment, review_log, void_log, work_log_history
from ..time_utils import local_today


def _range_from_request():
    start_raw = request.args.get("start", "").strip()
    end_raw = request.args.get("end", "").strip()
    try:
        start = date.fromisoformat(start_raw) if start_raw else None
        end = date.fromisoformat(end_raw) if end_raw else None
    except ValueError:
        start = end = None
    period = request.args.get("period", "")
    if period in {"day", "week", "month"}:
        anchor = start or local_today()
        if period == "day":
            start, end = anchor, anchor
        elif period == "week":
            start, end = anchor - timedelta(days=anchor.weekday()), anchor - timedelta(days=anchor.weekday()) + timedelta(days=6)
        else:
            start = anchor.replace(day=1)
            end = (start.replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(days=1)
    elif start and not end:
        end = start
    return start, end


def _log_filters():
    start, end = _range_from_request()
    author_raw = request.args.get("author_id", "").strip()
    author_id = int(author_raw) if author_raw.isdigit() else None
    log_type = request.args.get("log_type", "")
    if log_type not in {item.value for item in WorkLogType}:
        log_type = ""
    status = request.args.get("status", "")
    if status not in {item.value for item in WorkLogStatus if item != WorkLogStatus.DRAFT}:
        status = ""
    keyword = request.args.get("q", "").strip()[:100]
    return start, end, author_id, log_type, status, keyword


def _filtered_logs(*, start, end, author_id, log_type, status, keyword, ids=None):
    statement = db.select(WorkLog).where(WorkLog.status != WorkLogStatus.DRAFT).options(
        joinedload(WorkLog.author).joinedload(User.staff_profile)
    )
    for condition, clause in (
        (start, WorkLog.work_date >= start if start else None),
        (end, WorkLog.work_date <= end if end else None),
        (author_id, WorkLog.author_user_id == author_id),
        (log_type, WorkLog.log_type == log_type),
        (status, WorkLog.status == status),
        (ids is not None, WorkLog.id.in_(list(ids or ()))),
    ):
        if condition:
            statement = statement.where(clause)
    if keyword:
        statement = statement.join(WorkLog.author).outerjoin(User.staff_profile).where(db.or_(*(
            field.icontains(keyword, autoescape=True) for field in (
                WorkLog.content, WorkLog.location, WorkLog.duty_shift,
                db.func.coalesce(StaffProfile.name, User.display_name, User.username),
            )
        )))
    return statement.order_by(WorkLog.work_date.desc(), WorkLog.created_at.desc(), WorkLog.id.desc())


@bp.get("/work-logs")
@role_required(Role.ADMIN)
def work_logs_page():
    start, end, author_id, log_type, status, keyword = _log_filters()
    mentions = _my_mentions()
    mentioned_only = request.args.get("mentioned") == "1"
    statement = _filtered_logs(start=start, end=end, author_id=author_id, log_type=log_type,
                               status=status, keyword=keyword, ids=mentions if mentioned_only else None)
    if log_id := request.args.get("log_id", type=int):
        statement = statement.where(WorkLog.id == log_id)
    pagination = db.paginate(statement, page=max(1, request.args.get("page", 1, type=int)),
                             per_page=25, error_out=False)
    page_args = request.args.to_dict()
    page_args.pop("page", None)
    authors = db.session.scalars(
        db.select(User).where(User.role.in_([Role.STUDENT, Role.DUTY_STAFF])).order_by(User.display_name, User.username)
    ).all()
    mention_users = db.session.scalars(
        db.select(User).where(User.role == Role.ADMIN, User.is_active.is_(True), User.id != current_user.id).order_by(User.display_name, User.username)
    ).all()
    return render_template("admin/work_logs.html", logs=pagination.items, authors=authors, start=start, end=end,
                           author_id=author_id, log_type=log_type, status=status, keyword=keyword,
                           period=request.args.get("period", ""), mention_users=mention_users,
                           pagination=pagination, page_args=page_args, mentions=mentions, mentioned_only=mentioned_only)


@bp.get("/work-logs/<int:log_id>/history")
@role_required(Role.ADMIN)
def work_log_history_page(log_id):
    log = db.get_or_404(WorkLog, log_id)
    if log.status == WorkLogStatus.DRAFT:
        return ("Not found", 404)
    return render_template("admin/work_log_history.html", log=log,
                           history_by_log=work_log_history([log], include_internal=True))


def _my_mentions():
    notifications = db.session.scalars(db.select(Notification).where(
        Notification.recipient_user_id == current_user.id,
        Notification.category == "WORK_LOG_MENTION",
        Notification.status == NotificationStatus.OPEN,
    )).all()
    result = {}
    for notification in notifications:
        parts = notification.notification_key.split(":")
        if len(parts) == 3 and parts[1].isdigit():
            result[int(parts[1])] = notification
    return result


@bp.post("/work-logs/<int:log_id>/review")
@role_required(Role.ADMIN)
@schedule_serialized
def review_work_log(log_id: int):
    item = db.session.get(WorkLog, log_id)
    if item is None:
        return ("Not found", 404)
    try:
        if request.form.get("version", item.updated_at.isoformat()) != item.updated_at.isoformat():
            raise ValueError("此日誌已更新，請重新核對。 / This log has changed. Review it again.")
        review_log(item, actor_user_id=current_user.id, decision=request.form.get("decision", ""), note=request.form.get("note", ""))
        db.session.commit(); flash("日誌審核結果已儲存。", "success")
    except ValueError as exc:
        db.session.rollback(); flash(str(exc), "danger")
    query = urlencode(list(request.args.items(multi=True)))
    return redirect(url_for("admin.work_logs_page") + (f"?{query}" if query else "") + f"#work-log-{log_id}")


@bp.post("/work-logs/<int:log_id>/comments")
@role_required(Role.ADMIN)
def comment_work_log(log_id: int):
    item = db.session.get(WorkLog, log_id)
    if item is None:
        return ("Not found", 404)
    try:
        body = request.form.get("body", "").strip()
        mention = request.form.get("mention", "").strip()
        if mention:
            if not re.fullmatch(r"@[A-Za-z0-9._-]{3,80}", mention):
                raise ValueError("請選擇有效的管理員。 / Select a valid administrator.")
            body = f"{mention} {body}".strip()
        add_comment(item, actor_user_id=current_user.id, body=body, internal=True)
        db.session.commit(); flash("管理員備註已新增。", "success")
    except ValueError as exc:
        db.session.rollback(); flash(str(exc), "danger")
    return redirect(url_for("admin.work_logs_page", log_id=log_id, _anchor=f"work-log-{log_id}"))


@bp.post("/work-logs/<int:log_id>/void")
@role_required(Role.ADMIN)
@schedule_serialized
def void_work_log(log_id: int):
    item = db.session.get(WorkLog, log_id)
    if item is None:
        return ("Not found", 404)
    try:
        if request.form.get("version", item.updated_at.isoformat()) != item.updated_at.isoformat():
            raise ValueError("此日誌已更新，請重新核對。 / This log has changed. Review it again.")
        void_log(item, actor_user_id=current_user.id, reason=request.form.get("reason", ""))
        db.session.commit(); flash("日誌已作廢，歷程仍保留。", "success")
    except ValueError as exc:
        db.session.rollback(); flash(str(exc), "danger")
    return redirect(url_for("admin.work_logs_page", log_id=log_id, _anchor=f"work-log-{log_id}"))


@bp.get("/work-logs/export.csv")
@role_required(Role.ADMIN)
def export_work_logs():
    start, end, author_id, log_type, status, keyword = _log_filters()
    statement = _filtered_logs(start=start, end=end, author_id=author_id, log_type=log_type, status=status,
                               keyword=keyword, ids=_my_mentions() if request.args.get("mentioned") == "1" else None)
    if log_id := request.args.get("log_id", type=int):
        statement = statement.where(WorkLog.id == log_id)
    rows = []
    for item in db.session.scalars(statement):
        author_name = (item.author.staff_profile.name if item.author.staff_profile else None) or item.author.display_name or item.author.username
        rows.append([item.work_date, author_name, item.log_type.value,
                         item.location or "", item.content,
                         item.status.value, item.created_at.isoformat(), item.submitted_at.isoformat() if item.submitted_at else "", item.review_note or ""])
    response = make_response(csv_bytes(["日期", "作者", "人員類型", "地點", "原始內容", "狀態", "建立時間", "送出時間", "審核備註"], rows))
    response.headers["Content-Type"] = "text/csv; charset=utf-8"
    response.headers["Content-Disposition"] = "attachment; filename=work-logs.csv"
    return response
