from __future__ import annotations

import re
import json
from datetime import date

from sqlalchemy.orm import joinedload

from ..extensions import db
from ..models import AuditLog, Notification, NotificationStatus, Role, User, WorkLog, WorkLogComment, WorkLogRevision, WorkLogStatus, WorkLogType, utc_now
from .audit import add_audit
from .notifications import complete_notification, notify_admins, notify_user


def create_log(*, actor_user_id: int, work_date: date, content: str, title: str | None = None,
               log_type: WorkLogType, location: str = "", shift_id: int | None = None,
               attendance_event_id: int | None = None, duty_shift: str | None = None,
               status: WorkLogStatus = WorkLogStatus.DRAFT) -> WorkLog:
    title, content, location = title or "工作日誌", content.strip(), (location or "").strip()
    if not content or len(content) > 10000:
        raise ValueError("日誌內容需為 1–10000 字。")
    item = WorkLog(
        author_user_id=actor_user_id, work_date=work_date, title=title, content=content,
        location=location or None,
        log_type=log_type, shift_id=shift_id, attendance_event_id=attendance_event_id, duty_shift=duty_shift,
        status=status, submitted_at=utc_now() if status == WorkLogStatus.SUBMITTED else None,
    )
    db.session.add(item)
    db.session.flush()
    add_audit(actor_user_id, "WORK_LOG_CREATED", "WorkLog", item.id, f"建立工作日誌 {item.id}")
    if status == WorkLogStatus.SUBMITTED:
        _notify_review(item)
    return item


def submit_log(item: WorkLog, *, actor_user_id: int) -> None:
    if item.author_user_id != actor_user_id:
        raise PermissionError("只能送出自己的日誌。")
    if item.status not in {WorkLogStatus.DRAFT, WorkLogStatus.NEEDS_REVISION}:
        raise ValueError("此日誌目前不能送出。")
    item.status = WorkLogStatus.SUBMITTED
    item.submitted_at = utc_now()
    add_audit(actor_user_id, "WORK_LOG_SUBMITTED", "WorkLog", item.id, f"送出工作日誌 {item.id}")
    _notify_review(item)


def _notify_review(item: WorkLog) -> None:
    notify_admins(key=f"ADMIN:WORK_LOG_REVIEW:{item.id}", category="WORK_LOG_REVIEW", severity="WARNING",
                  title_zh="有新的工作日誌待審核", title_en="New work log to review",
                  message_zh=f"日誌 #{item.id} 已送出，請查看並處理。", message_en=f"Work log #{item.id} is ready for review.",
                  target_url="/admin/work-logs")


def review_log(item: WorkLog, *, actor_user_id: int, decision: str, note: str = "") -> None:
    if decision not in {"APPROVE", "RETURN", "CLOSE", "APPROVE_AND_CLOSE"}:
        raise ValueError("無效的審核決定。")
    if item.status not in {WorkLogStatus.SUBMITTED, WorkLogStatus.IN_REVIEW, WorkLogStatus.NEEDS_REVISION, WorkLogStatus.APPROVED}:
        raise ValueError("此日誌目前不能審核。")
    note = note.strip()[:1000]
    if decision == "RETURN" and not note:
        raise ValueError("退回時必須填寫原因。")
    if decision == "CLOSE" and item.status != WorkLogStatus.APPROVED:
        raise ValueError("只有已核准的日誌可以結案。")
    if decision == "APPROVE_AND_CLOSE" and item.status == WorkLogStatus.APPROVED:
        raise ValueError("已核准的日誌請使用結案。")
    if decision in {"APPROVE", "RETURN"} and item.status == WorkLogStatus.APPROVED:
        raise ValueError("已核准的日誌不能再次核准或退回。")
    item.status = {
        "APPROVE": WorkLogStatus.APPROVED,
        "RETURN": WorkLogStatus.NEEDS_REVISION,
        "CLOSE": WorkLogStatus.CLOSED,
        "APPROVE_AND_CLOSE": WorkLogStatus.CLOSED,
    }[decision]
    item.reviewed_by, item.reviewed_at, item.review_note = actor_user_id, utc_now(), note or None
    if decision == "APPROVE_AND_CLOSE":
        add_audit(actor_user_id, "WORK_LOG_APPROVE", "WorkLog", item.id, f"工作日誌 {item.id} 核准", changes={"note": note})
        add_audit(actor_user_id, "WORK_LOG_CLOSE", "WorkLog", item.id, f"工作日誌 {item.id} 結案", changes={"note": note})
    else:
        add_audit(actor_user_id, f"WORK_LOG_{decision}", "WorkLog", item.id, f"工作日誌 {item.id} 審核 {decision}", changes={"note": note})
    if decision in {"APPROVE", "CLOSE", "APPROVE_AND_CLOSE"}:
        complete_notification(f"ADMIN:WORK_LOG_REVIEW:{item.id}")
    if decision in {"CLOSE", "APPROVE_AND_CLOSE"}:
        _complete_work_log_mentions(item.id)


def add_comment(item: WorkLog, *, actor_user_id: int, body: str, internal: bool = True) -> WorkLogComment:
    body = body.strip()
    if not body or len(body) > 2000:
        raise ValueError("留言需為 1–2000 字。")
    usernames = {name.lower() for name in re.findall(r"(?<![\w@])@([A-Za-z0-9._-]+)", body)}
    mentioned_users = []
    if usernames:
        actor = db.session.get(User, actor_user_id)
        if actor.username.lower() in usernames:
            raise ValueError("不能提及自己，只能提及其他管理員。 / You cannot mention yourself.")
        if item.status in {WorkLogStatus.DRAFT, WorkLogStatus.CLOSED, WorkLogStatus.VOIDED}:
            raise ValueError("草稿、已結案或已作廢日誌不能新增提及。 / Mentions require an active submitted log.")
        mentioned_users = db.session.scalars(db.select(User).where(
            db.func.lower(User.username).in_(usernames), User.role == Role.ADMIN,
            User.is_active.is_(True), User.id != actor_user_id,
        )).all()
        if {user.username.lower() for user in mentioned_users} != usernames:
            raise ValueError("只能提及其他啟用中的管理員，請從清單選擇。 / Select another active administrator.")
    complete_notification(f"WORK_LOG_MENTION:{item.id}:{actor_user_id}")
    comment = WorkLogComment(work_log=item, author_user_id=actor_user_id, body=body, internal=internal)
    db.session.add(comment)
    db.session.flush()
    add_audit(actor_user_id, "WORK_LOG_COMMENTED", "WorkLog", item.id, f"新增工作日誌備註 {item.id}")
    author_name = (item.author.staff_profile.name if item.author.staff_profile else None) or item.author.display_name or item.author.username
    for mentioned in mentioned_users:
        notify_user(mentioned.id, key=f"WORK_LOG_MENTION:{item.id}:{mentioned.id}", category="WORK_LOG_MENTION", severity="INFO",
                    title_zh="您被工作日誌提及", title_en="You were mentioned in a work log",
                    message_zh=f"您在 {item.work_date:%Y年%m月%d日} {author_name} 的工作日誌中被提及：{body[:220]}",
                    message_en=f"You were mentioned in {author_name}'s work log dated {item.work_date.isoformat()}: {body[:220]}",
                    target_url=f"/admin/work-logs?log_id={item.id}#work-log-{item.id}")
    return comment


def void_log(item: WorkLog, *, actor_user_id: int, reason: str) -> None:
    reason = reason.strip()[:500]
    if item.status == WorkLogStatus.VOIDED:
        raise ValueError("此日誌已作廢。")
    if not reason:
        raise ValueError("作廢時必須填寫原因。")
    item.status, item.deleted_by, item.deleted_at, item.delete_reason = WorkLogStatus.VOIDED, actor_user_id, utc_now(), reason
    version = len(item.revisions) + 1
    db.session.add(WorkLogRevision(work_log=item, version=version, content=item.content,
                                   concise_content=item.concise_content, status="VOIDED",
                                   changed_by=actor_user_id, reason=reason))
    add_audit(actor_user_id, "WORK_LOG_VOIDED", "WorkLog", item.id, f"工作日誌 {item.id} 作廢：{reason}")
    complete_notification(f"ADMIN:WORK_LOG_REVIEW:{item.id}")
    _complete_work_log_mentions(item.id)


def _complete_work_log_mentions(log_id: int) -> None:
    notifications = db.session.scalars(
        db.select(Notification).where(
            Notification.notification_key.like(f"WORK_LOG_MENTION:{log_id}:%"),
            Notification.status == NotificationStatus.OPEN,
        )
    ).all()
    for item in notifications:
        complete_notification(item.notification_key)


def list_logs(*, user_id: int | None = None, status: str | None = None,
              start: date | None = None, end: date | None = None):
    statement = db.select(WorkLog).order_by(WorkLog.work_date.desc(), WorkLog.created_at.desc())
    if user_id is not None:
        statement = statement.where(WorkLog.author_user_id == user_id)
    if status:
        statement = statement.where(WorkLog.status == status)
    if start:
        statement = statement.where(WorkLog.work_date >= start)
    if end:
        statement = statement.where(WorkLog.work_date <= end)
    return db.session.scalars(statement).all()


def work_log_history(logs: list[WorkLog], *, include_internal: bool = False) -> dict[int, list[dict]]:
    ids = [item.id for item in logs]
    if not ids:
        return {}
    events = db.session.scalars(
        db.select(AuditLog)
        .options(joinedload(AuditLog.actor))
        .where(AuditLog.entity_type == "WorkLog", AuditLog.entity_id.in_(ids))
        .order_by(AuditLog.created_at, AuditLog.id)
    ).all()
    result = {item.id: [] for item in logs}
    for event in events:
        # Comment rows preserve the full text and its visibility; generic audit entries do not.
        if event.action == "WORK_LOG_COMMENTED":
            continue
        try:
            changes = json.loads(event.changes_json or "{}")
        except (ValueError, TypeError):
            changes = {}
        detail = changes.get("note", "") if isinstance(changes, dict) else ""
        if event.action == "WORK_LOG_VOIDED":
            detail = event.safe_summary
        result[event.entity_id].append(dict(
            created_at=event.created_at, actor=event.actor, action=event.action,
            detail=detail, internal=False,
        ))
    for log in logs:
        # Older audits did not save notes; only the latest surviving note can be recovered.
        reviews = [e for e in result[log.id] if e["action"] in {
            "WORK_LOG_RETURN", "WORK_LOG_APPROVE", "WORK_LOG_CLOSE"}]
        if reviews and not reviews[-1]["detail"] and log.review_note:
            reviews[-1]["detail"] = log.review_note
        for comment in log.comments:
            if comment.internal and not include_internal:
                continue
            result[log.id].append(dict(created_at=comment.created_at, actor=comment.author,
                action="WORK_LOG_COMMENTED", detail=comment.body, internal=comment.internal))
        result[log.id].sort(key=lambda event: event["created_at"].isoformat())
    return result


def delete_unreviewed_log(item: WorkLog, *, actor_user_id: int) -> None:
    if item.clock_in_event_id or item.attendance_event_id:
        raise ValueError("與出勤連結的工作日誌須保留。")
    if item.author_user_id != actor_user_id:
        raise PermissionError("只能刪除自己的工作日誌。")
    if item.status not in {
        WorkLogStatus.DRAFT, WorkLogStatus.SUBMITTED,
        WorkLogStatus.IN_REVIEW, WorkLogStatus.NEEDS_REVISION,
    }:
        raise ValueError("已完成審核的日誌不能刪除。")
    add_audit(actor_user_id, "WORK_LOG_DELETED", "WorkLog", item.id, f"刪除未完成審核的工作日誌 {item.id}")
    complete_notification(f"ADMIN:WORK_LOG_REVIEW:{item.id}")
    _complete_work_log_mentions(item.id)
    db.session.delete(item)
