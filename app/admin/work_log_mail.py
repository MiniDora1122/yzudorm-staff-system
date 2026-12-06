from datetime import time
from hmac import compare_digest
from secrets import token_urlsafe
from urllib.parse import quote, urlencode

from flask import abort, flash, make_response, redirect, render_template, request, session, url_for
from flask_login import current_user
from sqlalchemy.exc import IntegrityError

from . import bp
from ..decorators import role_required
from ..extensions import db
from ..models import Role, WorkLogMailAuthorization, WorkLogMailBatch, WorkLogMailOption, WorkLogMailSchedule, utc_now
from ..services.audit import add_audit
from ..services.work_log_mail import (
    DEFAULT_TEMPLATE, RECIPIENT_FIELDS, MailDeliveryError, active_options, sender_allowed,
    delivered_to, dispatch, graph_send, resolve_plan, snapshot_for, update_notice, validate_email,
    work_log_rows, yesterday,
)
from ..services import work_log_oauth


OPTION_LABELS = {"template": "模板", "sender": "寄件信箱", "contact": "收件人", "group": "收件群組"}
STATUS_LABELS = {
    "DRAFT": "待確認", "PENDING": "待審核", "READY": "等待寄送", "SENDING": "寄送中",
    "ACCEPTED": "已交由 Outlook 處理", "FAILED": "寄送失敗", "UNKNOWN": "寄送結果待確認",
    "EXPIRED": "已逾期", "SKIPPED": "無日誌，已略過", "CANCELED": "已取消",
}


def _ids(field):
    values = request.form.getlist(field)
    if any(not value.isascii() or not value.isdigit() or len(value) > 10 for value in values):
        raise ValueError("所選項目無效。")
    return sorted({int(value) for value in values})


def _plan():
    sender = _ids("sender")
    template = _ids("template")
    if len(sender) != 1 or len(template) > 1:
        raise ValueError("請選擇一個寄件信箱及模板。")
    return {
        "sender": sender[0], "template": (template or [0])[0],
        **{field: _ids(field) for field in RECIPIENT_FIELDS},
    }


def _field(name, maximum, *, required=False):
    value = request.form.get(name, "").strip()
    if len(value) > maximum or (required and not value):
        raise ValueError("請填寫必填欄位，並確認內容在字數限制內。")
    return value


def _page(template, **context):
    response = make_response(render_template(template, **context))
    response.cache_control.no_store = True
    return response


@bp.get("/work-logs/mail")
@role_required(Role.ADMIN)
def work_log_mail_page():
    return _mail_page()


def _mail_page(*, plan=None, filtered=False):
    date = yesterday()
    rows = work_log_rows(date)
    shifts = list(dict.fromkeys(row["shift"] for row in rows))
    schedule = db.session.get(WorkLogMailSchedule, 1)
    if plan is None:
        plan = schedule.plan if schedule else {}
    shift = request.form.get("shift", "")
    if shift:
        rows = [row for row in rows if row["shift"] == shift]
    if filtered and plan.get("unsent"):
        _, _, recipients = resolve_plan(plan)
        seen = delivered_to(date, recipients)
        rows = [row for row in rows if row["id"] not in seen]
    options = sorted(active_options().values(), key=lambda item: (item.name, item.id))
    history = db.session.scalars(
        db.select(WorkLogMailBatch).order_by(WorkLogMailBatch.id.desc()).limit(30)
    ).all()
    return _page(
        "admin/work_log_mail.html", rows=rows, shifts=shifts, shift=shift, date=date, plan=plan,
        schedule=schedule, options=options, history=history, statuses=STATUS_LABELS,
        kinds=OPTION_LABELS, graph_configured=work_log_oauth.configured(),
    )


@bp.post("/work-logs/mail")
@role_required(Role.ADMIN)
def create_work_log_mail_batch():
    try:
        if request.form.get("action") == "filter" and not request.form.get("sender") and not request.form.get("unsent"):
            return _mail_page(plan={
                "template": (_ids("template") or [0])[0],
                **{field: _ids(field) for field in RECIPIENT_FIELDS},
            }, filtered=True)
        plan = _plan()
        plan["unsent"] = request.form.get("unsent") == "1"
        if request.form.get("action") == "filter":
            return _mail_page(plan=plan, filtered=True)
        date = yesterday()
        selected = _ids("log")
        if not selected:
            raise ValueError("請至少勾選一筆昨日日誌。")
        if set(selected) != {row["id"] for row in work_log_rows(date)}:
            plan["logs"] = selected
        snapshot = snapshot_for(date, plan)
        batch = WorkLogMailBatch(work_date=date, status="DRAFT", plan=plan, snapshot=snapshot, created_by=current_user.id)
        db.session.add(batch)
        db.session.commit()
        return redirect(url_for("admin.work_log_mail_batch", batch_id=batch.id))
    except ValueError as error:
        flash(str(error), "danger")
        return redirect(url_for("admin.work_log_mail_page"))


@bp.post("/work-logs/mail/schedule")
@role_required(Role.ADMIN)
def save_work_log_mail_schedule():
    schedule = db.session.get(WorkLogMailSchedule, 1)
    enabled = request.form.get("enabled") == "1"
    raw_time = request.form.get("send_time", "")
    try:
        send_time = time.fromisoformat(raw_time)
        if send_time.strftime("%H:%M") != raw_time:
            raise ValueError
    except ValueError:
        flash("請輸入有效的寄送時間。", "danger")
        return redirect(url_for("admin.work_log_mail_page", _anchor="schedule"))
    try:
        plan = _plan() if enabled or request.form.get("sender") else (schedule.plan if schedule else {})
        if enabled:
            resolve_plan(plan)
    except ValueError as error:
        flash(str(error), "danger")
        return redirect(url_for("admin.work_log_mail_page", _anchor="schedule"))
    if schedule is None:
        schedule = WorkLogMailSchedule(id=1)
        db.session.add(schedule)
    schedule.enabled, schedule.needs_approval = enabled, request.form.get("needs_approval") == "1"
    schedule.send_time, schedule.plan = send_time, plan
    add_audit(current_user.id, "WORK_LOG_MAIL_SCHEDULE", "WorkLogMailSchedule", 1, "已更新排程設定")
    try:
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        flash("另一位管理員剛更新了設定，請重新確認。", "warning")
    else:
        flash("排程設定已儲存。", "success")
    return redirect(url_for("admin.work_log_mail_page", _anchor="schedule"))


@bp.route("/work-logs/mail/settings/<kind>", methods=["GET", "POST"], defaults={"option_id": None})
@bp.route("/work-logs/mail/settings/<kind>/<int:option_id>", methods=["GET", "POST"])
@role_required(Role.ADMIN)
def work_log_mail_option(kind, option_id):
    if kind not in OPTION_LABELS:
        abort(404)
    item = db.get_or_404(WorkLogMailOption, option_id) if option_id else None
    if item is not None and item.kind != kind:
        abort(404)
    if request.method == "POST":
        try:
            action = request.form.get("action", "save")
            if action not in {"disable", "save"} or (action == "disable" and item is None):
                raise ValueError("這項設定操作無效。")
            if action == "disable" and item is not None:
                item.active = False
                if kind == "sender":
                    _clear_sender_authorization(item)
            else:
                name = _field("name", 120, required=True)
                if kind in {"sender", "contact"}:
                    address = validate_email(_field("email", 254, required=True))
                    if kind == "sender" and not sender_allowed(address):
                        raise ValueError("請輸入元智寄件信箱（@saturn.yzu.edu.tw）。")
                    data = {"email": address}
                elif kind == "group":
                    members = _ids("members")
                    contacts = {item.id for item in active_options().values() if item.kind == "contact"}
                    if not members or not set(members) <= contacts:
                        raise ValueError("群組需要至少一位啟用中的收件人。")
                    data = {"members": members}
                else:
                    subject = _field("subject", 180, required=True)
                    if "\r" in subject or "\n" in subject:
                        raise ValueError("Email 主旨請保持單行。")
                    data = {"subject": subject, "intro": _field("intro", 1500), "closing": _field("closing", 1000)}
                if item is None:
                    item = WorkLogMailOption(kind=kind)
                    db.session.add(item)
                elif kind == "sender" and item.data["email"] != data["email"]:
                    _clear_sender_authorization(item)
                item.name, item.data, item.active = name, data, True
            db.session.flush()
            add_audit(current_user.id, "WORK_LOG_MAIL_OPTION", "WorkLogMailOption", item.id, f"{kind} {action}")
            db.session.commit()
        except (ValueError, IntegrityError) as error:
            db.session.rollback()
            flash(str(error) if isinstance(error, ValueError) else "此類別已有同名項目。", "danger")
        else:
            flash("已停用。" if action == "disable" else "已儲存。", "success")
            if kind == "sender" and action == "save":
                return redirect(url_for("admin.work_log_mail_option", kind=kind, option_id=item.id))
            return redirect(url_for("admin.work_log_mail_option", kind=kind))
    items = db.session.scalars(db.select(WorkLogMailOption).where(
        WorkLogMailOption.kind == kind
    ).order_by(WorkLogMailOption.name)).all()
    contacts = sorted(
        (item for item in active_options().values() if item.kind == "contact"), key=lambda item: item.name,
    )
    sender_context = {}
    if kind == "sender":
        sender_context = {
            "linked": dict(db.session.execute(db.select(WorkLogMailAuthorization.sender_id, WorkLogMailAuthorization.email)).all()),
            "graph_configured": work_log_oauth.configured(),
            "microsoft": work_log_oauth.settings_summary(),
            "callback_url": url_for("admin.work_log_mail_microsoft_callback", _external=True),
        }
    return _page(
        "admin/work_log_mail_option.html", kind=kind, label=OPTION_LABELS[kind], item=item,
        items=items, contacts=contacts, default_template=DEFAULT_TEMPLATE, **sender_context,
    )


def _clear_sender_authorization(sender):
    db.session.execute(db.delete(WorkLogMailAuthorization).where(WorkLogMailAuthorization.sender_id == sender.id))


@bp.post("/work-logs/mail/settings/microsoft")
@role_required(Role.ADMIN)
def save_work_log_mail_microsoft_settings():
    sender_id = request.form.get("sender_id", type=int)
    target = url_for("admin.work_log_mail_option", kind="sender", option_id=sender_id, _anchor="microsoft-setup")
    try:
        needs_reconnect = work_log_oauth.save_settings(
            _field("tenant_id", 36, required=True), _field("client_id", 36, required=True), _field("client_secret", 1024),
            url_for("admin.work_log_mail_microsoft_callback", _external=True),
        )
        add_audit(current_user.id, "WORK_LOG_MAIL_MICROSOFT_SETTINGS", "WorkLogMailMicrosoftSettings", 1, "已更新 Microsoft 設定")
        db.session.commit()
    except (ValueError, IntegrityError) as error:
        db.session.rollback()
        flash(str(error) if isinstance(error, ValueError) else "Microsoft 設定有變更，請重新確認。", "warning")
    else:
        flash("Microsoft 應用程式已變更，請為各寄件信箱重新登入。" if needs_reconnect else "Microsoft 授權設定已儲存。", "success")
    return redirect(target)


@bp.post("/work-logs/mail/senders/<int:sender_id>/microsoft")
@role_required(Role.ADMIN)
def work_log_mail_microsoft(sender_id):
    sender = db.get_or_404(WorkLogMailOption, sender_id)
    if sender.kind != "sender":
        abort(404)
    target = url_for("admin.work_log_mail_option", kind="sender", option_id=sender.id)
    action = request.form.get("action")
    if action == "disconnect":
        flow = session.get("work_log_mail_oauth")
        if flow and flow["sender_id"] == sender.id:
            session.pop("work_log_mail_oauth", None)
        _clear_sender_authorization(sender)
        add_audit(current_user.id, "WORK_LOG_MAIL_DISCONNECT", "WorkLogMailOption", sender.id, "已解除 Microsoft 連結")
        db.session.commit()
        flash("已解除 Microsoft 連結。此信箱需重新登入才能寄送。", "success")
        return redirect(target)
    if action == "test":
        if not sender.active:
            abort(400)
        try:
            _send_connection_test(sender, sender.data["email"])
        except MailDeliveryError as error:
            flash(str(error), "warning")
        else:
            flash("已交由 Outlook 寄送測試信到這個信箱。", "success")
        return redirect(target)
    if action != "connect":
        abort(400)
    email = sender.data["email"]
    registration = work_log_oauth.registration()
    if (not sender.active or not sender_allowed(email) or not work_log_oauth.configured()
            or registration[2] != url_for("admin.work_log_mail_microsoft_callback", _external=True)):
        flash("請啟用信箱，並從回呼網址所使用的站台開啟寄件信箱管理。", "warning")
        return redirect(target)
    state, verifier = token_urlsafe(32), token_urlsafe(48)
    session["work_log_mail_oauth"] = {
        "state": state, "verifier": verifier, "actor": current_user.id, "sender_id": sender.id,
        "email": email, "expires": utc_now().timestamp() + 600, "registration": registration,
    }
    return _oauth_redirect(work_log_oauth.authorization_url(email, state, verifier))


def _oauth_redirect(location):
    response = redirect(location)
    response.cache_control.no_store = True
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


@bp.get("/work-logs/mail/microsoft/callback")
@role_required(Role.ADMIN)
def work_log_mail_microsoft_callback():
    flow = session.get("work_log_mail_oauth")
    state = request.args.get("state", "")
    if (not flow or flow["actor"] != current_user.id or flow["expires"] < utc_now().timestamp()
            or not state.isascii() or not compare_digest(state, flow["state"])):
        flash("Microsoft 授權流程已失效，請重新開始。", "warning")
        return _oauth_redirect(url_for("admin.work_log_mail_option", kind="sender"))
    session.pop("work_log_mail_oauth")
    sender = db.session.get(WorkLogMailOption, flow["sender_id"])
    target = url_for("admin.work_log_mail_option", kind="sender", option_id=flow["sender_id"])
    code = request.args.get("code")
    if request.args.get("error") or not code or len(code) > 8192:
        flash("Microsoft 授權未完成。請重新登入，或向資服處確認應用程式權限。", "warning")
    elif flow.get("registration") != work_log_oauth.registration():
        flash("Microsoft 應用程式設定已更新，請重新開始授權。", "warning")
    elif (not sender or sender.kind != "sender" or not sender.active
          or sender.data["email"] != flow["email"] or not sender_allowed(flow["email"])):
        flash("寄件信箱已變更或停用，請重新開始授權。", "warning")
    else:
        try:
            work_log_oauth.connect_sender(sender, code, flow["verifier"])
            add_audit(current_user.id, "WORK_LOG_MAIL_CONNECT", "WorkLogMailOption", sender.id, "已連結 Microsoft")
            db.session.commit()
        except (MailDeliveryError, IntegrityError) as error:
            db.session.rollback()
            flash(str(error) if isinstance(error, MailDeliveryError) else "此信箱的授權有變更，請重新確認。", "warning")
        else:
            flash("Microsoft 信箱已連結，可寄送測試信。", "success")
    return _oauth_redirect(target)


@bp.route("/work-logs/mail/<int:batch_id>", methods=["GET", "POST"])
@role_required(Role.ADMIN)
def work_log_mail_batch(batch_id):
    batch = db.get_or_404(WorkLogMailBatch, batch_id)
    if request.method == "POST":
        action = request.form.get("action")
        try:
            if action == "send" and request.form.get("revision") != str(batch.revision):
                raise ValueError("預覽已被更新，請重新確認目前的郵件內容。")
            if action == "send":
                dispatch(batch, current_user.id)
                flash(batch.result, "success" if batch.status == "ACCEPTED" else "warning")
            else:
                _update_batch(batch, action)
                flash("批次已更新。", "success")
        except ValueError as error:
            db.session.rollback()
            flash(str(error), "danger")
        return redirect(url_for("admin.work_log_mail_batch", batch_id=batch.id))
    live = batch.work_date == yesterday()
    outlook_url = ""
    if live and batch.snapshot and not batch.scheduled_date and batch.status in {"DRAFT", "FAILED"}:
        try:
            current_snapshot = snapshot_for(batch.work_date, batch.plan)
        except ValueError:
            current_snapshot = None
        if current_snapshot == batch.snapshot:
            recipients = batch.snapshot["recipients"]
            query = {"subject": batch.snapshot["subject"]}
            query.update({field: ";".join(recipients[field]) for field in ("to", "cc") if recipients[field]})
            # Outlook's compose link decodes %20 as a space and preserves literal +.
            outlook_url = "https://outlook.office.com/mail/deeplink/compose?" + urlencode(query, quote_via=quote)
    return _page(
        "admin/work_log_mail_batch.html", batch=batch, live=live,
        statuses=STATUS_LABELS, outlook_url=outlook_url,
    )


def _update_batch(batch, action):
    old_status = batch.status
    if action == "cancel" and old_status in {"DRAFT", "PENDING", "FAILED", "READY"}:
        changes = {"status": "CANCELED"}
    elif action == "confirmed" and old_status == "UNKNOWN":
        changes = {"status": "ACCEPTED", "accepted_at": utc_now(), "result": "管理員已核對寄件備份。"}
    elif action == "confirmed_failure" and old_status == "UNKNOWN" and batch.work_date == yesterday():
        changes = {"status": "FAILED", "delivery_key": None, "result": "管理員已確認郵件未寄出，可重新寄送。"}
    elif action == "refresh" and batch.scheduled_date and batch.work_date == yesterday() and old_status in {
        "PENDING", "FAILED", "SKIPPED", "CANCELED",
    }:
        schedule = db.session.get(WorkLogMailSchedule, 1)
        if schedule is None:
            raise ValueError("請先儲存排程設定。")
        snapshot = snapshot_for(batch.work_date, schedule.plan)
        changes = {"snapshot": snapshot, "plan": schedule.plan, "status": "PENDING", "result": None}
    else:
        raise ValueError("此批次目前無法執行這項操作。")
    result = db.session.execute(db.update(WorkLogMailBatch).where(
        WorkLogMailBatch.id == batch.id, WorkLogMailBatch.status == old_status, WorkLogMailBatch.revision == batch.revision,
    ).values(**changes, revision=WorkLogMailBatch.revision + 1))
    if not result.rowcount:
        raise ValueError("此批次已由其他管理員處理。")
    add_audit(current_user.id, "WORK_LOG_MAIL_UPDATE", "WorkLogMailBatch", batch.id, changes["status"])
    update_notice(batch)
    db.session.commit()


@bp.post("/work-logs/mail/test")
@role_required(Role.ADMIN)
def test_work_log_mail_connection():
    try:
        options = active_options()
        senders, recipients = _ids("sender"), _ids("contact")
        sender = options.get(senders[0]) if len(senders) == 1 else None
        recipient = options.get(recipients[0]) if len(recipients) == 1 else None
        if not sender or sender.kind != "sender" or not recipient or recipient.kind != "contact":
            raise ValueError("請選擇已啟用的寄件信箱及測試收件人。")
        _send_connection_test(sender, recipient.data["email"])
    except (ValueError, MailDeliveryError) as error:
        flash(str(error), "warning")
    else:
        flash("測試信已交由 Outlook 處理。", "success")
    return redirect(url_for("admin.work_log_mail_page", _anchor="test-mail"))


def _send_connection_test(sender, email):
    graph_send(
        sender.data["email"], {"to": [email], "cc": [], "bcc": []},
        "【測試】宿舍工作日誌寄送", "<p>這是一封寄送連線測試信。</p>", sender.id,
    )
