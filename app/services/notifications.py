# Copyright (c) 2026 Tay Yang Long. All Rights Reserved. Designed & Developed by Tay Yang Long.
from __future__ import annotations

from dataclasses import dataclass

from flask import current_app, has_request_context, url_for
from sqlalchemy import or_
from sqlalchemy.orm import joinedload

from ..extensions import db
from ..models import (
    AttendanceDevice,
    DocumentStatus,
    DocumentType,
    LeaveRequest,
    LeaveStatus,
    Notification,
    NotificationStatus,
    Role,
    StaffDocument,
    StaffProfile,
    SwapAdminStatus,
    SwapPeerStatus,
    SwapRequest,
    User,
    utc_now,
)
from .documents import expiry_state, group_document_sets
from .compliance import missing_required_document_types
from ..time_utils import format_local_datetime


MANAGED_CATEGORIES = {
    "DOCUMENT_REVIEW",
    "DOCUMENT_REJECTED",
    "DOCUMENT_REQUIRED",
    "DOCUMENT_EXPIRY",
    "LEAVE_REVIEW",
    "SWAP_REVIEW",
    "SWAP_RESPONSE",
    "ATTENDANCE_DEVICE",
    "WORK_LOG_REVIEW",
}
SEVERITY_ORDER = {"DANGER": 0, "WARNING": 1, "INFO": 2, "SUCCESS": 3}


@dataclass(frozen=True)
class NotificationSpec:
    key: str
    category: str
    severity: str
    title_zh: str
    title_en: str
    message_zh: str
    message_en: str
    target_url: str


def _target_url(endpoint: str, fragment: str = "") -> str:
    """Build notification links during requests and background refreshes."""
    if has_request_context():
        return url_for(endpoint) + fragment
    fallback = {
        "admin.attendance_settings": "/admin/settings/attendance",
        "admin.documents_page": "/admin/documents",
        "admin.staff": "/admin/staff",
        "admin.requests_page": "/admin/requests",
        "student.profile": "/student/profile",
        "student.requests_page": "/student/requests",
    }
    return fallback[endpoint] + fragment


def _document_label(document_type: DocumentType) -> tuple[str, str]:
    if document_type == DocumentType.RESIDENCE_PERMIT:
        return "居留證", "residence permit"
    return "工作證", "work permit"


def _scope_statement(*, role: Role | None = None, user_id: int | None = None):
    statement = db.select(Notification).where(Notification.category.in_(MANAGED_CATEGORIES))
    if role is not None:
        return statement.where(
            Notification.recipient_role == role,
            Notification.recipient_user_id.is_(None),
        )
    return statement.where(
        Notification.recipient_user_id == user_id,
        Notification.recipient_role.is_(None),
    )


def _sync_specs(
    specs: list[NotificationSpec], *, role: Role | None = None, user_id: int | None = None
) -> None:
    existing = {
        item.notification_key: item
        for item in db.session.scalars(_scope_statement(role=role, user_id=user_id)).all()
    }
    active_keys = {spec.key for spec in specs}
    now = utc_now()
    for spec in specs:
        notification = existing.get(spec.key)
        if notification is None:
            notification = Notification(
                notification_key=spec.key,
                recipient_role=role,
                recipient_user_id=user_id,
                category=spec.category,
                severity=spec.severity,
                title_zh=spec.title_zh,
                title_en=spec.title_en,
                message_zh=spec.message_zh,
                message_en=spec.message_en,
                target_url=spec.target_url,
            )
            db.session.add(notification)
            continue
        notification.category = spec.category
        notification.severity = spec.severity
        notification.title_zh = spec.title_zh
        notification.title_en = spec.title_en
        notification.message_zh = spec.message_zh
        notification.message_en = spec.message_en
        notification.target_url = spec.target_url
        notification.status = NotificationStatus.OPEN
        notification.completed_at = None

    for key, notification in existing.items():
        if key not in active_keys and notification.status == NotificationStatus.OPEN:
            notification.status = NotificationStatus.COMPLETED
            notification.completed_at = now
    if db.session.new or any(
        db.session.is_modified(item, include_collections=False) for item in existing.values()
    ):
        db.session.commit()


def sync_admin_notifications() -> None:
    specs: list[NotificationSpec] = []
    from .health import offline_attendance_devices
    from ..models import WorkLog, WorkLogStatus
    for device in offline_attendance_devices():
        specs.append(NotificationSpec(
            key=f"ADMIN:ATTENDANCE_DEVICE:OFFLINE:{device.id}", category="ATTENDANCE_DEVICE",
            severity="DANGER", title_zh=f"打卡裝置離線：{device.name}",
            title_en=f"Attendance device offline: {device.name}",
            message_zh=f"最後連線：{format_local_datetime(device.last_seen_at or device.enrolled_at, '%Y-%m-%d %H:%M:%S')}。請檢查終端、網路與同步程式。",
            message_en="Check the terminal, network and synchronization service.",
            target_url=_target_url("admin.attendance_settings", "#devices"),
        ))
    changed_devices = db.session.scalars(
        db.select(AttendanceDevice).where(AttendanceDevice.identity_changed_at.is_not(None))
    ).all()
    for device in changed_devices:
        specs.append(NotificationSpec(
            key=f"ADMIN:ATTENDANCE_DEVICE:IDENTITY:{device.id}", category="ATTENDANCE_DEVICE",
            severity="WARNING", title_zh=f"打卡裝置資訊異動：{device.name}",
            title_en=f"Attendance device identity changed: {device.name}",
            message_zh="請確認電腦名稱與實體網路卡 MAC 是否為預期變更。",
            message_en="Confirm the computer name and physical adapter MAC change.",
            target_url=_target_url("admin.attendance_settings", "#devices"),
        ))
    pending_documents = db.session.scalars(
        db.select(StaffDocument)
        .options(joinedload(StaffDocument.staff))
        .where(StaffDocument.status == DocumentStatus.PENDING_ADMIN)
        .order_by(StaffDocument.uploaded_at.desc())
    ).all()
    for group in group_document_sets(pending_documents):
        label_zh, label_en = _document_label(group["document_type"])
        profile = group["primary"].staff
        specs.append(
            NotificationSpec(
                key=f"ADMIN:DOCUMENT_REVIEW:{group['set_id']}",
                category="DOCUMENT_REVIEW",
                severity="INFO",
                title_zh=f"{profile.name}的{label_zh}等待審核",
                title_en=f"{profile.name}'s {label_en} awaits review",
                message_zh="請核對所有影像、證號與有效日期後再核准。",
                message_en="Verify all images, identification fields and validity dates before approval.",
                target_url=_target_url("admin.documents_page"),
            )
        )

    active_profiles = db.session.scalars(
        db.select(StaffProfile)
        .join(StaffProfile.user)
        .where(User.is_active.is_(True))
        .order_by(StaffProfile.name)
    ).all()
    for profile in active_profiles:
        for kind, label_zh, label_en, expiry in (
            ("RESIDENCE", "居留證", "Residence permit", profile.residence_expiry),
            ("WORK", "工作證", "Work permit", profile.work_permit_expiry),
        ):
            state = expiry_state(expiry)
            if state["code"] not in {"EXPIRED", "CRITICAL", "WARNING"}:
                continue
            severity = "DANGER" if state["code"] in {"EXPIRED", "CRITICAL"} else "WARNING"
            specs.append(
                NotificationSpec(
                    key=f"ADMIN:DOCUMENT_EXPIRY:{profile.id}:{kind}:{expiry.isoformat()}",
                    category="DOCUMENT_EXPIRY",
                    severity=severity,
                    title_zh=f"{profile.name}的{label_zh}{state['label']}",
                    title_en=f"{profile.name}'s {label_en.lower()} requires attention",
                    message_zh=f"截止日：{expiry.isoformat()}。更新並核准新證件後才會完成此待辦。",
                    message_en=f"Expiry: {expiry.isoformat()}. This completes after an updated document is approved.",
                    target_url=_target_url("admin.staff"),
                )
            )

    pending_leaves = db.session.scalars(
        db.select(LeaveRequest)
        .options(joinedload(LeaveRequest.staff), joinedload(LeaveRequest.shift))
        .where(LeaveRequest.status == LeaveStatus.PENDING)
        .order_by(LeaveRequest.created_at)
    ).all()
    for item in pending_leaves:
        specs.append(
            NotificationSpec(
                key=f"ADMIN:LEAVE_REVIEW:{item.id}",
                category="LEAVE_REVIEW",
                severity="WARNING",
                title_zh=f"{item.staff.name}的請假申請等待審核",
                title_en=f"Leave request from {item.staff.name} awaits review",
                message_zh=f"排班日期：{item.shift.shift_date.isoformat()}。",
                message_en=f"Shift date: {item.shift.shift_date.isoformat()}.",
                target_url=_target_url("admin.requests_page", "#leaveReview"),
            )
        )

    pending_swaps = db.session.scalars(
        db.select(SwapRequest)
        .options(joinedload(SwapRequest.requester), joinedload(SwapRequest.requester_shift))
        .where(SwapRequest.admin_status == SwapAdminStatus.PENDING)
        .order_by(SwapRequest.created_at)
    ).all()
    for item in pending_swaps:
        specs.append(
            NotificationSpec(
                key=f"ADMIN:SWAP_REVIEW:{item.id}",
                category="SWAP_REVIEW",
                severity="INFO",
                title_zh=f"{item.requester.name}的換班申請等待審核",
                title_en=f"Swap request from {item.requester.name} awaits review",
                message_zh=f"原排班日期：{item.requester_shift.shift_date.isoformat()}。",
                message_en=f"Original shift date: {item.requester_shift.shift_date.isoformat()}.",
                target_url=_target_url("admin.requests_page", "#swapReview"),
            )
        )
    pending_logs = db.session.scalars(
        db.select(WorkLog)
        .options(joinedload(WorkLog.author))
        .where(WorkLog.status.in_([
            WorkLogStatus.SUBMITTED,
            WorkLogStatus.IN_REVIEW,
            WorkLogStatus.NEEDS_REVISION,
        ]))
        .order_by(WorkLog.submitted_at, WorkLog.id)
    ).all()
    for item in pending_logs:
        author = item.author.staff_profile.name if item.author.staff_profile else (item.author.display_name or item.author.username)
        specs.append(
            NotificationSpec(
                key=f"ADMIN:WORK_LOG_REVIEW:{item.id}",
                category="WORK_LOG_REVIEW",
                severity="WARNING",
                title_zh=f"{author}的工作日誌等待審核",
                title_en=f"Work log from {author} awaits review",
                message_zh=f"日期：{item.work_date.isoformat()}，請完成審核。",
                message_en=f"Date: {item.work_date.isoformat()}. Please complete the review.",
                target_url="/admin/work-logs",
            )
        )
    _sync_specs(specs, role=Role.ADMIN)


def sync_student_notifications(user: User) -> None:
    profile = user.staff_profile
    specs: list[NotificationSpec] = []
    if profile is not None:
        for document_type in sorted(missing_required_document_types(profile), key=lambda item: item.value):
            label_zh, label_en = _document_label(document_type)
            specs.append(
                NotificationSpec(
                    key=f"STUDENT:{user.id}:DOCUMENT_REQUIRED:{document_type.value}",
                    category="DOCUMENT_REQUIRED",
                    severity="DANGER",
                    title_zh=f"必須完成{label_zh}",
                    title_en=f"Your {label_en} is required",
                    message_zh="請先上傳完整文件；上傳完成後即可使用系統，不必等待管理員審核。",
                    message_en="Upload the complete document to continue; administrator approval is not required for access.",
                    target_url=_target_url("student.profile", "#documentUploadSection"),
                )
            )
        rejected = db.session.scalars(
            db.select(StaffDocument)
            .where(
                StaffDocument.staff_id == profile.id,
                StaffDocument.status == DocumentStatus.REJECTED,
            )
            .order_by(StaffDocument.reviewed_at.desc(), StaffDocument.uploaded_at.desc())
        ).all()
        for group in group_document_sets(rejected):
            label_zh, label_en = _document_label(group["document_type"])
            specs.append(
                NotificationSpec(
                    key=f"STUDENT:{user.id}:DOCUMENT_REJECTED:{group['set_id']}",
                    category="DOCUMENT_REJECTED",
                    severity="DANGER",
                    title_zh=f"{label_zh}已被退回，請修正",
                    title_en=f"Your {label_en} was returned for correction",
                    message_zh=group["primary"].rejection_reason or "請依管理員說明修正後重新送審。",
                    message_en="Correct the submitted document according to the administrator's reason and resubmit it.",
                    target_url=_target_url("student.profile", "#documentReviewSection"),
                )
            )

        for kind, label_zh, label_en, expiry in (
            ("RESIDENCE", "居留證", "Residence permit", profile.residence_expiry),
            ("WORK", "工作證", "Work permit", profile.work_permit_expiry),
        ):
            state = expiry_state(expiry)
            if state["code"] not in {"EXPIRED", "CRITICAL", "WARNING"}:
                continue
            severity = "DANGER" if state["code"] in {"EXPIRED", "CRITICAL"} else "WARNING"
            specs.append(
                NotificationSpec(
                    key=f"STUDENT:{user.id}:DOCUMENT_EXPIRY:{kind}:{expiry.isoformat()}",
                    category="DOCUMENT_EXPIRY",
                    severity=severity,
                    title_zh=f"你的{label_zh}{state['label']}",
                    title_en=f"Your {label_en.lower()} requires attention",
                    message_zh=f"截止日：{expiry.isoformat()}。請上傳更新文件並完成管理員審核。",
                    message_en=f"Expiry: {expiry.isoformat()}. Upload an update and complete administrator review.",
                    target_url=_target_url("student.profile", "#documentReviewSection"),
                )
            )

        invitations = db.session.scalars(
            db.select(SwapRequest)
            .options(joinedload(SwapRequest.requester), joinedload(SwapRequest.requester_shift))
            .where(
                SwapRequest.target_staff_id == profile.id,
                SwapRequest.peer_status == SwapPeerStatus.PENDING,
                SwapRequest.admin_status == SwapAdminStatus.NOT_READY,
            )
            .order_by(SwapRequest.created_at)
        ).all()
        for item in invitations:
            specs.append(
                NotificationSpec(
                    key=f"STUDENT:{user.id}:SWAP_RESPONSE:{item.id}",
                    category="SWAP_RESPONSE",
                    severity="INFO",
                    title_zh=f"{item.requester.name}邀請你換班",
                    title_en=f"Swap invitation from {item.requester.name}",
                    message_zh=f"原排班日期：{item.requester_shift.shift_date.isoformat()}，請接受或拒絕。",
                    message_en=f"Original shift date: {item.requester_shift.shift_date.isoformat()}. Accept or reject the invitation.",
                    target_url=_target_url("student.requests_page"),
                )
            )
    _sync_specs(specs, user_id=user.id)


def refresh_notifications_for_user(user: User) -> bool:
    try:
        if user.role == Role.ADMIN:
            sync_admin_notifications()
            # Refresh old mention text without reopening acknowledged notifications.
            from ..models import WorkLog
            mentions = db.session.scalars(db.select(Notification).where(
                Notification.recipient_user_id == user.id,
                Notification.category == "WORK_LOG_MENTION",
                Notification.message_zh.like("日誌 #%"),
            )).all()
            for mention in mentions:
                parts = mention.notification_key.split(":")
                log = db.session.get(WorkLog, int(parts[1])) if len(parts) == 3 and parts[1].isdigit() else None
                if log is None:
                    continue
                name = (log.author.staff_profile.name if log.author.staff_profile else None) or log.author.display_name or log.author.username
                body = mention.message_zh.partition("提及內容：")[2]
                mention.message_zh = f"您在 {log.work_date:%Y年%m月%d日} {name} 的工作日誌中被提及：{body}"
                mention.message_en = f"You were mentioned in {name}'s work log dated {log.work_date.isoformat()}: {body}"
            if mentions:
                db.session.commit()
        elif user.role == Role.STUDENT:
            sync_student_notifications(user)
        return True
    except Exception:
        db.session.rollback()
        current_app.logger.exception("Notification refresh failed for user %s", user.id)
        return False


def notifications_for_user(user: User) -> tuple[list[Notification], list[Notification]]:
    statement = db.select(Notification)
    if user.role == Role.ADMIN:
        statement = statement.where(or_(
            Notification.recipient_role == Role.ADMIN,
            Notification.recipient_user_id == user.id,
        ))
    else:
        statement = statement.where(Notification.recipient_user_id == user.id)
    items = db.session.scalars(
        statement.where(Notification.status == NotificationStatus.OPEN).order_by(Notification.updated_at.desc())
    ).all()
    open_items = sorted(
        items,
        key=lambda item: (SEVERITY_ORDER.get(item.severity, 9), -item.id),
    )
    return open_items, []


def notification_page_for_user(user: User, *, page: int, per_page: int = 30):
    open_items = notifications_for_user(user)[0]
    statement = db.select(Notification).where(Notification.status == NotificationStatus.COMPLETED)
    if user.role == Role.ADMIN:
        statement = statement.where(or_(
            Notification.recipient_role == Role.ADMIN,
            Notification.recipient_user_id == user.id,
        ))
    else:
        statement = statement.where(Notification.recipient_user_id == user.id)
    pagination = db.paginate(
        statement.order_by(Notification.completed_at.desc(), Notification.id.desc()),
        page=max(1, page),
        per_page=per_page,
        error_out=False,
    )
    return open_items, pagination.items, pagination


def open_notification_count(user: User) -> int:
    statement = db.select(db.func.count()).select_from(Notification).where(
        Notification.status == NotificationStatus.OPEN
    )
    if user.role == Role.ADMIN:
        statement = statement.where(or_(
            Notification.recipient_role == Role.ADMIN,
            Notification.recipient_user_id == user.id,
        ))
    else:
        statement = statement.where(Notification.recipient_user_id == user.id)
    return db.session.scalar(statement) or 0


def notify_user(
    user_id: int,
    *,
    key: str,
    category: str,
    severity: str,
    title_zh: str,
    title_en: str,
    message_zh: str,
    message_en: str,
    target_url: str,
) -> Notification:
    item = db.session.scalar(db.select(Notification).where(Notification.notification_key == key))
    if item is None:
        item = Notification(notification_key=key, recipient_user_id=user_id)
        db.session.add(item)
    item.category = category
    item.severity = severity
    item.title_zh = title_zh
    item.title_en = title_en
    item.message_zh = message_zh
    item.message_en = message_en
    item.target_url = target_url
    item.status = NotificationStatus.OPEN
    item.completed_at = None
    return item


def notify_admins(
    *,
    key: str,
    category: str,
    severity: str,
    title_zh: str,
    title_en: str,
    message_zh: str,
    message_en: str,
    target_url: str,
) -> Notification:
    item = db.session.scalar(db.select(Notification).where(Notification.notification_key == key))
    if item is None:
        item = Notification(notification_key=key, recipient_role=Role.ADMIN)
        db.session.add(item)
    item.category = category
    item.severity = severity
    item.title_zh = title_zh
    item.title_en = title_en
    item.message_zh = message_zh
    item.message_en = message_en
    item.target_url = target_url
    item.status = NotificationStatus.OPEN
    item.completed_at = None
    return item


def complete_notification(key: str) -> None:
    item = db.session.scalar(db.select(Notification).where(Notification.notification_key == key))
    if item and item.status == NotificationStatus.OPEN:
        item.status = NotificationStatus.COMPLETED
        item.completed_at = utc_now()
