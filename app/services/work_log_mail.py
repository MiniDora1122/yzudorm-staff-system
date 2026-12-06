from datetime import timedelta
from hashlib import sha256
import json
import re
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from flask import current_app
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import joinedload

from ..extensions import db
from ..models import Shift, User, WorkLog, WorkLogMailBatch, WorkLogMailOption, WorkLogMailSchedule, WorkLogStatus, utc_now
from ..time_utils import local_now, local_today
from .audit import add_audit
from .notifications import complete_notification, notify_admins
from .work_log_oauth import MailDeliveryError, access_token


RECIPIENT_FIELDS = ("to", "cc", "bcc")
DEFAULT_TEMPLATE = {
    "subject": "【宿舍工作日誌】{date}（{count} 筆）",
    "intro": "主管您好，以下為 {date} 的宿舍工作日誌。",
    "closing": "敬請查閱。",
}
MAIL_COVERAGE = ("ACCEPTED", "SENDING", "UNKNOWN")


def yesterday():
    return local_today() - timedelta(days=1)


def sender_allowed(email):
    return email.endswith("@saturn.yzu.edu.tw") or email in {
        value.strip().lower()
        for value in current_app.config["WORK_LOG_MAIL_ALLOWED_SENDERS"].split(",") if value.strip()
    }


def validate_email(address):
    address = address.strip().lower()
    local, _, domain = address.partition("@")
    if (len(address) > 254 or len(local) > 64 or ".." in local
            or not re.fullmatch(r"[a-z0-9_+%-](?:[a-z0-9._+%-]*[a-z0-9_+%-])?", local)
            or not re.fullmatch(r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}", domain)):
        raise ValueError("請輸入有效的電子郵件地址。")
    return address


def work_log_rows(work_date):
    logs = db.session.scalars(
        db.select(WorkLog).where(
            WorkLog.work_date == work_date, WorkLog.submitted_at.is_not(None),
            WorkLog.status.not_in((WorkLogStatus.DRAFT, WorkLogStatus.VOIDED)),
        ).options(
            joinedload(WorkLog.author).joinedload(User.staff_profile),
            joinedload(WorkLog.shift).joinedload(Shift.shift_type),
        )
    ).all()
    rows = []
    duty_order = {"早班": "08:00", "中班": "13:00", "晚班": "18:00"}
    for log in logs:
        shift_type = log.shift.shift_type if log.shift else None
        shift = log.duty_shift or "未登記班別"
        sort_time = duty_order.get(shift.split(" / ")[0], "99:99")
        if shift_type:
            sort_time = shift_type.start_time.strftime("%H:%M")
            shift = f"{shift_type.name} {sort_time}–{shift_type.end_time:%H:%M}"
        author = log.author
        name = (author.staff_profile.name if author.staff_profile else author.display_name) or "未登記姓名"
        rows.append((sort_time, {
            "id": log.id, "shift": shift, "author": name, "content": log.content, "kind": log.log_type.value,
        }))
    return [row for _, row in sorted(rows, key=lambda item: (item[0], item[1]["shift"], item[1]["id"]))]


def active_options():
    return {item.id: item for item in db.session.scalars(
        db.select(WorkLogMailOption).where(WorkLogMailOption.active.is_(True))
    )}


def resolve_plan(plan):
    options = active_options()

    def find(option_id, kind):
        item = options.get(option_id)
        if item is None or item.kind != kind:
            raise ValueError("所選寄件人、模板或收件名單已停用或變更，請重新設定。")
        return item

    sender = find(plan["sender"], "sender").data["email"]
    if not sender_allowed(sender):
        raise ValueError("請使用元智的寄件信箱（@saturn.yzu.edu.tw）。")
    template = find(plan["template"], "template").data if plan["template"] else DEFAULT_TEMPLATE
    recipients = {}
    seen = set()
    for field in RECIPIENT_FIELDS:
        addresses = set()
        for option_id in plan[field]:
            item = options.get(option_id)
            if item is not None and item.kind == "group":
                addresses.update(find(member, "contact").data["email"] for member in item.data["members"])
            else:
                addresses.add(find(option_id, "contact").data["email"])
        if addresses & seen:
            raise ValueError("同一個 Email 出現在多個 To／Cc／Bcc 欄位，請調整名單。")
        recipients[field] = sorted(addresses)
        seen.update(addresses)
    if not seen:
        raise ValueError("請至少選擇一位收件人。")
    return sender, template, recipients


def delivered_to(work_date, recipients):
    coverage = {}
    batches = db.session.scalars(db.select(WorkLogMailBatch).where(
        WorkLogMailBatch.work_date == work_date, WorkLogMailBatch.status.in_(MAIL_COVERAGE),
    ))
    for batch in batches:
        addresses = {address for field in RECIPIENT_FIELDS for address in batch.snapshot["recipients"][field]}
        for row in batch.snapshot["rows"]:
            coverage.setdefault((row["id"], row["content"]), set()).update(addresses)
    target = {address for field in RECIPIENT_FIELDS for address in recipients[field]}
    return {key[0] for key, seen in coverage.items() if target <= seen}


def snapshot_for(work_date, plan, *, scheduled=False):
    sender, template, recipients = resolve_plan(plan)
    rows = work_log_rows(work_date)
    selected = plan.get("logs")
    if plan.get("unsent"):
        seen = delivered_to(work_date, recipients)
        if selected is not None and seen.intersection(selected):
            raise ValueError("已選的日誌已有新的寄送紀錄，請重新篩選。")
        rows = [row for row in rows if row["id"] not in seen]
    if selected is not None:
        rows = [row for row in rows if row["id"] in selected]
        if set(selected) != {row["id"] for row in rows}:
            raise ValueError("已選的日誌有變更，請重新選擇昨日日誌。")
    if not rows and not scheduled:
        raise ValueError("沒有可寄送的昨日日誌。")
    values = {"date": work_date.strftime("%Y/%m/%d"), "count": str(len(rows))}
    fields = {key: re.sub(r"\{(date|count)\}", lambda match: values[match[1]], value)
              for key, value in template.items()}
    if selected is not None or plan.get("unsent"):
        fields["subject"] = ("【補充日誌】" if plan.get("unsent") else "【部分日誌】") + fields["subject"]
    return dict(fields, sender=sender, recipients=recipients, rows=rows, **values)


def graph_send(sender, recipients, subject, body, sender_id):
    if not sender_allowed(sender):
        raise MailDeliveryError("請使用元智的寄件信箱（@saturn.yzu.edu.tw）。")
    token = access_token(sender_id, sender)
    message = {
        "subject": subject,
        "body": {"contentType": "HTML", "content": body},
        **{f"{field}Recipients": [{"emailAddress": {"address": address}} for address in addresses]
           for field, addresses in recipients.items()},
    }
    mail_request = Request(
        "https://graph.microsoft.com/v1.0/me/sendMail",
        data=json.dumps({"message": message, "saveToSentItems": True}, ensure_ascii=False).encode(),
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {token}"},
    )
    try:
        with urlopen(mail_request, timeout=20) as response:
            if response.status != 202:
                raise MailDeliveryError("Outlook 回傳非預期結果，請查核寄件備份。", unknown=True)
    except HTTPError as error:
        raise MailDeliveryError(f"Outlook 寄送回應 HTTP {error.code}。", unknown=error.code >= 500 or error.code == 408) from None
    except (URLError, OSError):
        raise MailDeliveryError("Outlook 寄送結果不明，請查核寄件備份。", unknown=True) from None


def update_notice(batch):
    key = f"work-log-mail:{batch.id}"
    title = {
        "PENDING": "昨日日誌待審核", "FAILED": "昨日日誌寄送失敗",
        "UNKNOWN": "昨日日誌寄送結果待確認", "EXPIRED": "昨日日誌已逾寄送期限",
    }.get(batch.status)
    if not title:
        complete_notification(key)
        return
    notify_admins(
        key=key, category="WORK_LOG_MAIL", severity="WARNING", title_zh=title, title_en="Work-log email",
        message_zh=f"{batch.work_date} · 批次 #{batch.id}", message_en=f"{batch.work_date} · Batch #{batch.id}",
        target_url=f"/admin/work-logs/mail/{batch.id}",
    )


def dispatch(batch, actor_id=None):
    start_status = batch.status
    if batch.work_date != yesterday():
        raise ValueError("僅可寄送前一天的日誌，此批次已逾期。")
    if start_status not in {"DRAFT", "PENDING", "FAILED", "READY"}:
        raise ValueError("此批次已處理或正在寄送。")
    if actor_id is None and start_status != "READY":
        raise ValueError("此批次需要管理員確認。")
    if batch.scheduled_date:
        schedule = db.session.get(WorkLogMailSchedule, 1)
        if schedule is None or schedule.plan != batch.plan:
            raise ValueError("排程的寄送設定已變更，請更新待審預覽。")
    if snapshot_for(batch.work_date, batch.plan) != batch.snapshot:
        raise ValueError("日誌或寄送設定已變更，請重新建立預覽。")
    snapshot = batch.snapshot
    body = current_app.jinja_env.get_template("emails/work_log_digest.html").render(digest=snapshot)
    addresses = sorted({address for field in RECIPIENT_FIELDS for address in snapshot["recipients"][field]})
    fingerprint = sha256(json.dumps([
        batch.work_date.isoformat(), addresses, snapshot["rows"],
    ], sort_keys=True).encode()).hexdigest()
    try:
        claimed = db.session.execute(db.update(WorkLogMailBatch).where(
            WorkLogMailBatch.id == batch.id, WorkLogMailBatch.status == start_status,
            WorkLogMailBatch.revision == batch.revision,
        ).values(status="SENDING", delivery_key=fingerprint, attempted_at=utc_now(), approved_by=actor_id,
                 revision=WorkLogMailBatch.revision + 1))
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        raise ValueError("相同日誌與收件名單已有寄送紀錄，請改用補充日誌或查閱歷史。") from None
    if not claimed.rowcount:
        raise ValueError("此批次已由其他管理員處理。")
    try:
        graph_send(snapshot["sender"], snapshot["recipients"], snapshot["subject"], body, batch.plan["sender"])
    except MailDeliveryError as error:
        batch.status = "UNKNOWN" if error.unknown else "FAILED"
        batch.result = str(error)
        if not error.unknown:
            batch.delivery_key = None
    else:
        batch.status, batch.accepted_at = "ACCEPTED", utc_now()
        batch.result = "已交由 Outlook 處理。"
    add_audit(actor_id, "WORK_LOG_MAIL_SEND", "WorkLogMailBatch", batch.id, batch.status)
    update_notice(batch)
    db.session.commit()


def run_work_log_mail_if_due():
    now = local_now()
    date = now.date() - timedelta(days=1)
    for batch in db.session.scalars(db.select(WorkLogMailBatch).where(
        WorkLogMailBatch.status == "SENDING",
        WorkLogMailBatch.attempted_at < utc_now() - timedelta(minutes=5),
    ).with_for_update(skip_locked=True)):
        batch.status, batch.result = "UNKNOWN", "處理程序中斷，請查核寄件備份。"
        update_notice(batch)
    for batch in db.session.scalars(db.select(WorkLogMailBatch).where(
        WorkLogMailBatch.work_date < date, WorkLogMailBatch.status.in_(("DRAFT", "PENDING", "READY", "FAILED")),
    ).with_for_update(skip_locked=True)):
        if batch.status != "DRAFT":
            batch.status = "EXPIRED"
            update_notice(batch)
        else:
            batch.status = "EXPIRED"
    db.session.commit()
    schedule = db.session.get(WorkLogMailSchedule, 1)
    if not schedule or not schedule.enabled or now.time() < schedule.send_time:
        return
    batch = db.session.scalar(db.select(WorkLogMailBatch).where(WorkLogMailBatch.scheduled_date == date))
    if batch is None:
        try:
            snapshot = snapshot_for(date, schedule.plan, scheduled=True)
        except ValueError as error:
            batch = WorkLogMailBatch(work_date=date, scheduled_date=date, status="FAILED",
                                    plan=schedule.plan, snapshot={}, result=str(error))
        else:
            status = "PENDING" if schedule.needs_approval else "READY"
            if not snapshot["rows"]:
                status = "SKIPPED"
            batch = WorkLogMailBatch(work_date=date, scheduled_date=date, status=status, plan=schedule.plan, snapshot=snapshot)
        try:
            db.session.add(batch)
            db.session.flush()
            update_notice(batch)
            db.session.commit()
        except IntegrityError:
            db.session.rollback()
            return
    if batch.status == "READY":
        try:
            if schedule.needs_approval or schedule.plan != batch.plan:
                raise ValueError("排程設定有變更，請重新產生並審核日報。")
            dispatch(batch)
        except ValueError as error:
            if db.session.execute(db.update(WorkLogMailBatch).where(
                WorkLogMailBatch.id == batch.id, WorkLogMailBatch.status == "READY",
            ).values(status="FAILED", result=str(error))).rowcount:
                update_notice(batch)
            db.session.commit()
