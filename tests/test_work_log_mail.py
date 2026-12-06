from datetime import datetime, time, timedelta
from html import unescape
from io import BytesIO
import json
import re
from urllib.error import HTTPError
from urllib.parse import parse_qs, unquote, urlsplit
from zoneinfo import ZoneInfo

import pytest
from werkzeug.datastructures import MultiDict

from app.extensions import db
from app.models import Notification, User, WorkLog, WorkLogMailAuthorization, WorkLogMailBatch, WorkLogMailMicrosoftSettings, WorkLogMailOption, WorkLogMailSchedule, WorkLogStatus, WorkLogType, utc_now
from app.services import work_log_mail as mail, work_log_oauth as oauth
from tests.conftest import login


ROOT = "/admin/work-logs/mail"


def add_log(date, content="完成巡查\n<img src=x>", *, status=WorkLogStatus.SUBMITTED, shift="早班 / Morning"):
    user_id = db.session.scalar(db.select(User.id).where(User.username == "student-test"))
    row = WorkLog(author_user_id=user_id, title="日誌", work_date=date, content=content,
                  duty_shift=shift, status=status, log_type=WorkLogType.DUTY,
                  submitted_at=utc_now() if status != WorkLogStatus.DRAFT else None)
    db.session.add(row)
    db.session.flush()
    return row


def options(app):
    app.config["WORK_LOG_MAIL_ALLOWED_SENDERS"] = "dorm@saturn.yzu.edu.tw"
    sender = WorkLogMailOption(kind="sender", name="宿舍", data={"email": "dorm@saturn.yzu.edu.tw"})
    contact = WorkLogMailOption(kind="contact", name="主管", data={"email": "lead@example.test"})
    cc = WorkLogMailOption(kind="contact", name="副本", data={"email": "cc@example.test"})
    bcc = WorkLogMailOption(kind="contact", name="密件", data={"email": "bcc@example.test"})
    db.session.add_all([sender, contact, cc, bcc])
    db.session.flush()
    group = WorkLogMailOption(kind="group", name="主管群組", data={"members": [contact.id]})
    db.session.add(group)
    db.session.flush()
    return {"sender": sender.id, "template": 0, "to": [group.id, contact.id], "cc": [cc.id], "bcc": [bcc.id]}


def approve(client, batch):
    return client.post(f"{ROOT}/{batch.id}", data={"action": "send", "revision": batch.revision}, follow_redirects=True)


def test_manual_preview_send_and_duplicate_guard(app, client, monkeypatch):
    sent = []
    monkeypatch.setattr(mail, "graph_send", lambda *args: sent.append(args))
    plan = options(app)
    date = mail.yesterday()
    row = add_log(date)
    add_log(date, "其他班", shift="晚班 / Night")
    add_log(date, "未送出草稿", status=WorkLogStatus.DRAFT)
    add_log(date, "不寄作廢日誌", status=WorkLogStatus.VOIDED)
    add_log(date + timedelta(days=1), "不寄今天")
    add_log(date - timedelta(days=1), "不寄更早日期")
    db.session.commit()
    login(client)
    assert client.get(ROOT).status_code == 200
    filtered = client.post(ROOT, data=MultiDict({"action": "filter", "shift": row.duty_shift}))
    assert "其他班" not in filtered.get_data(as_text=True)
    form = MultiDict({**plan, "log": [row.id], "action": "preview"})
    draft = client.post(ROOT, data=form, follow_redirects=True)
    body = draft.get_data(as_text=True)
    assert draft.status_code == 200
    assert re.findall(r"<th\b[^>]*>(.*?)</th>", body) == ["班別", "填寫人", "工作內容"]
    assert "完成巡查<br>&lt;img src=x&gt;" in body
    assert "不寄今天" not in body
    link = urlsplit(unescape(re.search(r'id="work-log-open-outlook"[^>]+href="([^"]+)"', body)[1]))
    query = parse_qs(link.query)
    assert link.netloc == "outlook.office.com" and link.path == "/mail/deeplink/compose"
    assert query["subject"][0].startswith("【部分日誌】")
    subject_parameter = next(part for part in link.query.split("&") if part.startswith("subject="))
    assert unquote(subject_parameter.removeprefix("subject=")).endswith("（1 筆）")
    assert query["to"] == ["lead@example.test"] and query["cc"] == ["cc@example.test"]
    assert "body" not in query and "bcc" not in query
    assert not sent
    batch = db.session.scalar(db.select(WorkLogMailBatch))
    stale = client.post(f"{ROOT}/{batch.id}", data={"action": "send", "revision": 0}, follow_redirects=True)
    assert "預覽已被更新" in stale.get_data(as_text=True)
    assert not sent
    assert "已交由 Outlook 處理" in approve(client, batch).get_data(as_text=True)
    assert sent[0][1] == {"to": ["lead@example.test"], "cc": ["cc@example.test"], "bcc": ["bcc@example.test"]}
    assert "【部分日誌】" in sent[0][2]
    response = client.post(ROOT, data=MultiDict({**plan, "action": "filter", "unsent": 1}))
    assert "完成巡查" not in response.get_data(as_text=True)
    assert "其他班" in response.get_data(as_text=True)
    draft = client.post(ROOT, data=form)
    duplicate = db.session.get(WorkLogMailBatch, int(draft.location.rsplit("/", 1)[-1]))
    assert "已有寄送紀錄" in approve(client, duplicate).get_data(as_text=True)
    assert len(sent) == 1


def test_schedule_approval_refresh_and_expiry(app, client, monkeypatch):
    sent = []
    monkeypatch.setattr(mail, "graph_send", lambda *args: sent.append(args))
    now = datetime(2026, 12, 6, 9, tzinfo=ZoneInfo("Asia/Taipei"))
    monkeypatch.setattr(mail, "local_now", lambda: now)
    monkeypatch.setattr(mail, "local_today", lambda: now.date())
    date = mail.yesterday()
    plan = options(app)
    add_log(date)
    db.session.commit()
    login(client)
    response = client.post(f"{ROOT}/schedule", data=MultiDict({
        **plan, "enabled": 1, "needs_approval": 1, "send_time": "08:30",
    }))
    assert response.status_code == 302
    mail.run_work_log_mail_if_due()
    mail.run_work_log_mail_if_due()
    batch = db.session.scalar(db.select(WorkLogMailBatch))
    assert batch.status == "PENDING"
    assert db.session.scalar(db.select(db.func.count()).select_from(WorkLogMailBatch)) == 1
    assert db.session.scalar(db.select(Notification).where(Notification.category == "WORK_LOG_MAIL"))
    assert not sent
    add_log(date, "補登日誌")
    db.session.commit()
    assert "請重新建立預覽" in approve(client, batch).get_data(as_text=True)
    client.post(f"{ROOT}/{batch.id}", data={"action": "refresh"})
    assert approve(client, batch).status_code == 200
    assert batch.status == "ACCEPTED"
    assert "補登日誌" in sent[0][3]
    now += timedelta(days=1)
    add_log(mail.yesterday())
    db.session.commit()
    mail.run_work_log_mail_if_due()
    pending = db.session.scalar(db.select(WorkLogMailBatch).where(WorkLogMailBatch.work_date == mail.yesterday()))
    now += timedelta(days=1)
    mail.run_work_log_mail_if_due()
    assert pending.status == "EXPIRED"
    assert "已逾期" in approve(client, pending).get_data(as_text=True)
    assert len(sent) == 1


def test_outlook_shortcut_hidden_for_stale_or_expired_preview(app, client, monkeypatch):
    login(client)
    plan = options(app)
    row = add_log(mail.yesterday())
    db.session.commit()
    response = client.post(ROOT, data=MultiDict({**plan, "log": [row.id]}))
    preview = response.location
    assert 'id="work-log-open-outlook"' in client.get(preview).get_data(as_text=True)
    original = row.content
    row.content = "日誌已變更"
    db.session.commit()
    assert 'id="work-log-open-outlook"' not in client.get(preview).get_data(as_text=True)
    row.content = original
    db.session.commit()
    next_day = mail.local_today() + timedelta(days=1)
    monkeypatch.setattr(mail, "local_today", lambda: next_day)
    assert 'id="work-log-open-outlook"' not in client.get(preview).get_data(as_text=True)


def test_auto_send_marks_network_ambiguity_without_retry(app, monkeypatch):
    calls = []

    def fail(*args):
        calls.append(args)
        raise mail.MailDeliveryError("請核對寄件備份。", unknown=True)

    monkeypatch.setattr(mail, "graph_send", fail)
    date = mail.yesterday()
    plan = options(app)
    add_log(date)
    db.session.add(WorkLogMailSchedule(id=1, enabled=True, needs_approval=False, send_time=time.min, plan=plan))
    db.session.commit()
    mail.run_work_log_mail_if_due()
    mail.run_work_log_mail_if_due()
    batch = db.session.scalar(db.select(WorkLogMailBatch))
    assert batch.status == "UNKNOWN"
    assert batch.delivery_key
    assert len(calls) == 1


def test_auto_action_only_sends_complete_yesterday_and_skips_empty_day(app, monkeypatch):
    now = datetime(2026, 12, 6, 9, tzinfo=ZoneInfo("Asia/Taipei"))
    monkeypatch.setattr(mail, "local_now", lambda: now)
    monkeypatch.setattr(mail, "local_today", lambda: now.date())
    sent = []
    monkeypatch.setattr(mail, "graph_send", lambda *args: sent.append(args))
    plan = options(app)
    db.session.add(WorkLogMailSchedule(id=1, enabled=True, needs_approval=False, send_time=time(8, 30), plan=plan))
    db.session.commit()
    mail.run_work_log_mail_if_due()
    assert db.session.scalar(db.select(WorkLogMailBatch)).status == "SKIPPED"
    assert not sent
    now += timedelta(days=1)
    add_log(mail.yesterday(), "早班內容")
    add_log(mail.yesterday(), "晚班內容", shift="晚班 / Night")
    add_log(now.date(), "今天不寄")
    db.session.commit()
    mail.run_work_log_mail_if_due()
    mail.run_work_log_mail_if_due()
    assert len(sent) == 1
    assert "早班內容" in sent[0][3] and "晚班內容" in sent[0][3]
    assert "今天不寄" not in sent[0][3]


def test_options_roles_recipient_privacy_and_csrf(app, client):
    assert client.get(ROOT).status_code == 302
    login(client, "student-test", "StudentTest!2026")
    assert client.get(ROOT).status_code == 403
    assert client.post(f"{ROOT}/test").status_code == 403
    client.post("/auth/logout")
    admin = app.test_client()
    assert login(admin).status_code == 302
    plan = options(app)
    contact_id = plan["to"][1]
    assert admin.get(f"{ROOT}/settings/contact/{contact_id}").status_code == 200
    assert admin.post(f"{ROOT}/settings/template", data={
        "name": "測試模板", "subject": "工作日期 {date}", "intro": "您好", "closing": "敬請查閱",
    }).status_code == 302
    assert admin.get(f"{ROOT}/settings/template").status_code == 200
    conflict = admin.post(ROOT, data=MultiDict({
        **plan, "bcc": [contact_id], "action": "filter", "unsent": 1,
    }), follow_redirects=True)
    assert "同一個 Email 出現在多個" in conflict.get_data(as_text=True)
    app.config["WTF_CSRF_ENABLED"] = True
    assert admin.post(f"{ROOT}/test").status_code == 400


def test_graph_uses_html_to_cc_bcc_and_saves_sent_copy(app, monkeypatch):
    requests = []

    def open_fake(request, *, timeout):
        requests.append(request)
        response = BytesIO()
        response.status = 202
        return response

    app.config["WORK_LOG_MAIL_ALLOWED_SENDERS"] = "dorm@saturn.yzu.edu.tw"
    monkeypatch.setattr(mail, "access_token", lambda sender_id, email: "mock-token")
    monkeypatch.setattr(mail, "urlopen", open_fake)
    mail.graph_send("dorm@saturn.yzu.edu.tw", {
        "to": ["to@example.test"], "cc": ["cc@example.test"], "bcc": ["bcc@example.test"],
    }, "日誌", "<table></table>", 1)
    payload = json.loads(requests[0].data)
    assert requests[0].full_url == "https://graph.microsoft.com/v1.0/me/sendMail"
    assert requests[0].headers["Authorization"] == "Bearer mock-token"
    assert payload["saveToSentItems"] is True
    assert payload["message"]["body"] == {"contentType": "HTML", "content": "<table></table>"}
    for field in mail.RECIPIENT_FIELDS:
        assert payload["message"][f"{field}Recipients"] == [{"emailAddress": {"address": f"{field}@example.test"}}]


@pytest.fixture
def microsoft_sender(app):
    app.config.update(
        WORK_LOG_MAIL_TENANT_ID="914fbbe3-68fc-4531-8761-75b2dab87e52",
        WORK_LOG_MAIL_CLIENT_ID="614fbbe3-68fc-4531-8761-75b2dab87e52",
        WORK_LOG_MAIL_CLIENT_SECRET="synthetic-test-secret",
        WORK_LOG_MAIL_REDIRECT_URI=f"http://localhost{ROOT}/microsoft/callback",
    )
    sender_id = options(app)["sender"]
    db.session.commit()
    return sender_id


def test_microsoft_login_binds_mailbox_and_refreshes_for_background_send(app, client, monkeypatch, microsoft_sender):
    login(client)
    requests = []
    sender_id = microsoft_sender
    connect = f"{ROOT}/senders/{sender_id}/microsoft"
    callback = f"{ROOT}/microsoft/callback"
    email = "dorm@saturn.yzu.edu.tw"
    address = "wrong@saturn.yzu.edu.tw"
    reject_refresh = False

    def open_fake(request, *, timeout):
        requests.append(request)
        if "/me?" in request.full_url:
            assert request.headers["Authorization"] == "Bearer linked-access"
            return BytesIO(json.dumps({"mail": address}).encode())
        form = parse_qs(request.data.decode())
        if form["grant_type"] == ["authorization_code"]:
            assert form["code_verifier"]
            return BytesIO(b'{"access_token":"linked-access","refresh_token":"synthetic-refresh"}')
        if reject_refresh:
            raise HTTPError(request.full_url, 400, "Bad Request", {}, BytesIO(b'{"error":"invalid_grant"}'))
        assert form["grant_type"] == ["refresh_token"]
        assert form["refresh_token"] == ["synthetic-refresh"]
        return BytesIO(b'{"access_token":"scheduled-access","refresh_token":"rotated-refresh"}')

    monkeypatch.setattr(oauth, "urlopen", open_fake)

    def start():
        response = client.post(connect, data={"action": "connect"})
        url = urlsplit(response.location)
        assert url.hostname == "login.microsoftonline.com"
        flow = parse_qs(url.query)
        assert flow["code_challenge_method"] == ["S256"]
        assert flow["login_hint"] == [email]
        assert "offline_access" in flow["scope"][0]
        return flow["state"][0]

    state = start()
    client.get(callback, query_string={"state": "wrong-state", "code": "code"})
    assert not requests
    wrong = client.get(callback, query_string={"state": state, "code": "code"}, follow_redirects=True)
    assert "信箱與目前設定不符" in wrong.get_data(as_text=True)
    assert db.session.get(WorkLogMailAuthorization, sender_id) is None

    address = email
    state = start()
    linked = client.get(callback, query_string={"state": state, "code": "code"}, follow_redirects=True)
    assert "已連結" in linked.get_data(as_text=True)
    auth = db.session.get(WorkLogMailAuthorization, sender_id)
    assert auth.email == email and "synthetic-refresh" not in auth.encrypted_token
    assert oauth.access_token(sender_id, email) == "scheduled-access"
    assert oauth._cipher().decrypt(auth.encrypted_token.encode()) == b"rotated-refresh"
    previous_count = len(requests)
    client.get(callback, query_string={"state": state, "code": "code"})
    assert len(requests) == previous_count

    reject_refresh = True
    with pytest.raises(oauth.MicrosoftReconnectRequired, match="重新登入"):
        oauth.access_token(sender_id, email)
    assert db.session.get(WorkLogMailAuthorization, sender_id) is None


def test_microsoft_disconnect_removes_local_authorization(app, client, microsoft_sender):
    login(client)
    sender = db.session.get(WorkLogMailOption, microsoft_sender)
    db.session.add(WorkLogMailAuthorization(sender_id=sender.id, email=sender.data["email"], encrypted_token="synthetic"))
    db.session.commit()
    route = f"{ROOT}/senders/{sender.id}/microsoft"
    app.config["WTF_CSRF_ENABLED"] = True
    assert client.post(route, data={"action": "disconnect"}).status_code == 400
    app.config["WTF_CSRF_ENABLED"] = False
    result = client.post(route, data={"action": "disconnect"}, follow_redirects=True)
    assert "待授權" in result.get_data(as_text=True)
    assert db.session.get(WorkLogMailAuthorization, sender.id) is None


def test_setup_and_sender_can_be_added_entirely_from_management_page(app, client, monkeypatch):
    login(client)
    for key in ("TENANT_ID", "CLIENT_ID", "CLIENT_SECRET", "REDIRECT_URI", "ALLOWED_SENDERS"):
        app.config[f"WORK_LOG_MAIL_{key}"] = ""
    sender_page = f"{ROOT}/settings/sender"
    setup = f"{ROOT}/settings/microsoft"
    app.config["WTF_CSRF_ENABLED"] = True
    assert client.post(setup).status_code == 400
    app.config["WTF_CSRF_ENABLED"] = False
    page = client.get(sender_page).get_data(as_text=True)
    assert "設定 Microsoft 應用程式" in page
    assert f"http://localhost{ROOT}/microsoft/callback" in page
    bad = client.post(sender_page, data={"name": "非校方信箱", "email": "office@example.test"})
    assert "請輸入元智寄件信箱" in bad.get_data(as_text=True)
    good = client.post(sender_page, data={"name": "宿舍", "email": "office@saturn.yzu.edu.tw"})
    assert good.status_code == 302
    sender_id = int(good.location.rsplit("/", 1)[-1])
    credentials = {
        "tenant_id": "914fbbe3-68fc-4531-8761-75b2dab87e52",
        "client_id": "614fbbe3-68fc-4531-8761-75b2dab87e52",
        "client_secret": "test-only-connection-secret",
        "sender_id": sender_id,
    }
    saved = client.post(setup, data=credentials, follow_redirects=True)
    assert "使用 Microsoft 登入" in saved.get_data(as_text=True)
    assert "test-only-connection-secret" not in saved.get_data(as_text=True)
    settings = db.session.get(WorkLogMailMicrosoftSettings, 1)
    assert settings.encrypted_secret != credentials["client_secret"]
    assert oauth.configured()
    sender_route = f"{ROOT}/senders/{sender_id}/microsoft"
    started = client.post(sender_route, data={"action": "connect"})
    assert urlsplit(started.location).hostname == "login.microsoftonline.com"
    assert parse_qs(urlsplit(started.location).query)["redirect_uri"] == [settings.redirect_uri]
    db.session.add(WorkLogMailAuthorization(sender_id=sender_id, email="office@saturn.yzu.edu.tw", encrypted_token="synthetic"))
    db.session.commit()
    calls = []
    monkeypatch.setattr("app.admin.work_log_mail.graph_send", lambda *args: calls.append(args))
    client.post(sender_route, data={"action": "test"})
    assert calls[0][1] == {"to": ["office@saturn.yzu.edu.tw"], "cc": [], "bcc": []}
    client.post(setup, data=dict(credentials, client_secret=""))
    assert db.session.get(WorkLogMailAuthorization, sender_id) is not None
    client.post(setup, data=dict(credentials, client_id=credentials["tenant_id"]))
    assert db.session.get(WorkLogMailAuthorization, sender_id) is None
