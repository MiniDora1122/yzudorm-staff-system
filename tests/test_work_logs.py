from datetime import date
import re

import pytest

from app.extensions import db
from app.models import AuditLog, Notification, NotificationStatus, Role, User, WorkLog, WorkLogStatus, WorkLogType
from app.services.accounts import create_duty_staff_account
from app.services.notifications import notifications_for_user, refresh_notifications_for_user
from app.services.work_logs import add_comment, create_log, delete_unreviewed_log, review_log, submit_log, void_log
from app.time_utils import local_today

from .conftest import login


def test_close_requires_approved_log(app):
    with app.app_context():
        item = create_log(actor_user_id=2, work_date=date(2026, 12, 2), title="", content="完成交班。", log_type=WorkLogType.DUTY, status=WorkLogStatus.SUBMITTED)
        with pytest.raises(ValueError):
            review_log(item, actor_user_id=1, decision="CLOSE")


def test_approve_and_close_records_both_steps(app):
    with app.app_context():
        item = create_log(
            actor_user_id=2, work_date=date(2026, 12, 2), content="完成巡查。",
            log_type=WorkLogType.DUTY, status=WorkLogStatus.SUBMITTED,
        )
        review_log(item, actor_user_id=1, decision="APPROVE_AND_CLOSE")
        db.session.commit()
        actions = db.session.scalars(db.select(AuditLog.action).where(
            AuditLog.entity_type == "WorkLog", AuditLog.entity_id == item.id
        )).all()
        assert item.status == WorkLogStatus.CLOSED
        assert {"WORK_LOG_APPROVE", "WORK_LOG_CLOSE"}.issubset(actions)


def test_duty_staff_account_and_personal_page(app, client):
    with app.app_context():
        profile = create_duty_staff_account(
            username="guard-test", temporary_password="GuardTest!2026", password_confirmation="GuardTest!2026",
            name="值班保全", employee_number="G001", email="", phone="", actor_user_id=1,
        )
        assert profile.user.role == Role.DUTY_STAFF
        assert profile.student_number is None
        profile.user.must_change_password = False
        db.session.commit()
    response = login(client, "guard-test", "GuardTest!2026")
    assert response.status_code in {302, 303}
    response = client.get("/duty/")
    assert response.status_code == 200


def test_admin_can_review_and_void_log_with_history(app, client):
    with app.app_context():
        item = create_log(actor_user_id=2, work_date=date(2026, 12, 2), title="巡查", content="完成巡查並交班。", log_type=WorkLogType.DUTY, status=WorkLogStatus.SUBMITTED)
        author_name = db.session.get(User, 2).staff_profile.name
        db.session.commit()
        review_log(item, actor_user_id=1, decision="APPROVE", note="已確認")
        db.session.commit()
        void_log(item, actor_user_id=1, reason="誤送，改由另一位管理員重新審核")
        db.session.commit()
        assert item.status == WorkLogStatus.VOIDED
        assert len(item.revisions) == 1
    login(client)
    page = client.get("/admin/work-logs")
    assert page.status_code == 200
    assert author_name.encode() in page.data
    response = client.get("/admin/work-logs/export.csv")
    assert response.status_code == 200
    assert "精簡版" not in response.get_data(as_text=True)


def test_student_cannot_access_admin_work_logs(app, client):
    response = login(client, "student-test", "StudentTest!2026")
    assert response.status_code in {302, 303}
    assert client.get("/admin/work-logs").status_code == 403


def test_admin_work_log_filters_do_not_raise_server_error(client):
    login(client)
    response = client.get("/admin/work-logs?author_id=28&start=2026-12-01&end=2026-12-03")
    assert response.status_code == 200


def test_admin_work_log_filters_period_status_and_keyword(app, client):
    with app.app_context():
        item = create_log(
            actor_user_id=2, work_date=local_today(), content="FILTER_UNIQUE巡查完成。",
            log_type=WorkLogType.STUDENT_SHIFT, status=WorkLogStatus.SUBMITTED,
        )
        db.session.commit()
    login(client)
    response = client.get("/admin/work-logs?period=day&status=SUBMITTED&q=FILTER_UNIQUE")
    assert response.status_code == 200
    assert b"FILTER_UNIQUE" in response.data


def test_work_log_review_and_mention_notifications_complete(app):
    with app.app_context():
        item = create_log(
            actor_user_id=2, work_date=local_today(), content="通知生命週期測試。",
            log_type=WorkLogType.STUDENT_SHIFT,
        )
        submit_log(item, actor_user_id=2)
        db.session.commit()
        admin = db.session.get(User, 1)
        refresh_notifications_for_user(admin)
        review_notification = db.session.scalar(db.select(Notification).where(
            Notification.notification_key == f"ADMIN:WORK_LOG_REVIEW:{item.id}"
        ))
        assert review_notification.status == NotificationStatus.OPEN
        add_comment(item, actor_user_id=2, body="@admin-test 請確認")
        db.session.commit()
        mention = db.session.scalar(db.select(Notification).where(
            Notification.notification_key == f"WORK_LOG_MENTION:{item.id}:1"
        ))
        assert mention.status == NotificationStatus.OPEN
        assert mention in notifications_for_user(admin)[0]
        add_comment(item, actor_user_id=1, body="已回覆")
        db.session.commit()
        assert mention.status == NotificationStatus.COMPLETED
        review_log(item, actor_user_id=1, decision="APPROVE")
        db.session.commit()
        assert review_notification.status == NotificationStatus.COMPLETED


def test_all_work_log_pages_render_for_each_role(app, client):
    with app.app_context():
        profile = create_duty_staff_account(
            username="guard-pages", temporary_password="GuardPages!2026", password_confirmation="GuardPages!2026",
            name="頁面保全", employee_number="GP001", email="", phone="", actor_user_id=1,
        )
        profile.user.must_change_password = False
        duty_user_id = profile.user.id
        db.session.commit()
    login(client)
    assert client.get("/admin/work-logs").status_code == 200
    assert client.get("/admin/work-logs?log_type=DUTY&start=2026-12-01&end=2026-12-31").status_code == 200
    client.post("/auth/logout", data={"csrf_token": ""})
    login(client, "student-test", "StudentTest!2026")
    assert client.get("/student/work-logs").status_code == 200
    assert client.get("/student/work-logs?month=2026-12&order=asc").status_code == 200
    client.post("/auth/logout", data={"csrf_token": ""})
    login(client, "guard-pages", "GuardPages!2026")
    assert client.get("/duty/history").status_code == 200
    assert client.get("/duty/history?month=2026-12&order=asc").status_code == 200


def test_duty_staff_can_save_draft_and_submit_log(app, client):
    with app.app_context():
        profile = create_duty_staff_account(
            username="guard-submit", temporary_password="GuardSubmit!2026", password_confirmation="GuardSubmit!2026",
            name="送出測試保全", employee_number="GS001", email="", phone="", actor_user_id=1,
        )
        profile.user.must_change_password = False
        duty_user_id = profile.user.id
        db.session.commit()
    login(client, "guard-submit", "GuardSubmit!2026")
    response = client.post("/duty/work-logs", data={
        "work_date": "2026-12-03", "duty_shift": "早班", "title": "夜間巡查",
        "content": "完成巡查並交班。", "action": "draft",
    })
    assert response.status_code in {302, 303}
    with app.app_context():
        item = db.session.scalar(db.select(WorkLog).where(WorkLog.author_user_id == duty_user_id))
        assert item.status == WorkLogStatus.DRAFT
        log_id = item.id
        add_comment(item, actor_user_id=1, body="INTERNAL_ADMIN_NOTE", internal=True)
        add_comment(item, actor_user_id=duty_user_id, body="PUBLIC_AUTHOR_NOTE", internal=False)
        db.session.commit()
    dashboard = client.get("/duty/")
    assert "完成巡查並交班".encode() in dashboard.data
    assert b"INTERNAL_ADMIN_NOTE" not in dashboard.data
    assert b"PUBLIC_AUTHOR_NOTE" in dashboard.data
    assert "完成巡查並交班".encode() not in client.get("/duty/history").data
    response = client.post(f"/duty/work-logs/{log_id}/submit")
    assert response.status_code in {302, 303}
    with app.app_context():
        assert db.session.get(WorkLog, log_id).status == WorkLogStatus.SUBMITTED
    assert "完成巡查並交班".encode() in client.get("/duty/history").data
    response = client.post(f"/duty/work-logs/{log_id}/delete")
    assert response.status_code in {302, 303}
    assert "完成巡查並交班".encode() not in client.get("/duty/history").data


@pytest.fixture()
def mention_logs(app):
    with app.app_context():
        other = User(username="other-admin", display_name="第二管理員", role=Role.ADMIN)
        other.set_password("OtherAdmin!2026")
        disabled = User(username="disabled-admin", display_name="停用管理員", role=Role.ADMIN, is_active=False)
        disabled.set_password("Disabled!2026")
        db.session.add_all([other, disabled])
        db.session.flush()
        logs = [create_log(actor_user_id=2, work_date=local_today(), content=content,
                           log_type=WorkLogType.STUDENT_SHIFT, status=WorkLogStatus.SUBMITTED)
                for content in ["MENTION_TARGET_CONTENT", "UNRELATED_CONTENT"]]
        add_comment(logs[0], actor_user_id=other.id, body="@admin-test 請確認巡查結果")
        db.session.commit()
        notification = db.session.scalar(db.select(Notification).where(
            Notification.notification_key == f"WORK_LOG_MENTION:{logs[0].id}:1"))
        return logs[0].id, logs[1].id, notification.id, other.id


def test_mentions_filter_card_acknowledgement_and_export(app, client, mention_logs):
    log_id, unrelated_id, notification_id, _ = mention_logs
    login(client)
    page = client.get("/admin/work-logs").get_data(as_text=True)
    card = page.split(f'id="work-log-{log_id}"', 1)[1].split("</article>", 1)[0]
    assert "work-log-mentioned" in card
    assert f'/admin/notifications/{notification_id}/complete' in card
    assert "請確認巡查結果" in card
    assert '<option value="@admin-test">' not in page
    assert '<option value="@other-admin">' in page
    assert '<option value="@disabled-admin">' not in page
    filtered = client.get("/admin/work-logs?mentioned=1").get_data(as_text=True)
    assert f'id="work-log-{log_id}"' in filtered
    assert f'id="work-log-{unrelated_id}"' not in filtered
    assert "mentioned=1" in filtered
    exported = client.get("/admin/work-logs/export.csv?mentioned=1").get_data(as_text=True)
    assert "MENTION_TARGET_CONTENT" in exported and "UNRELATED_CONTENT" not in exported
    assert "精簡" not in exported
    result = client.post(f"/admin/notifications/{notification_id}/complete", data={"source": "work_logs"})
    assert result.location.endswith(f"/admin/work-logs?log_id={log_id}#work-log-{log_id}")
    assert client.post(f"/admin/notifications/{notification_id}/complete").status_code == 302
    filtered = client.get("/admin/work-logs?mentioned=1").get_data(as_text=True)
    assert f'id="work-log-{log_id}"' not in filtered
    with app.app_context():
        assert db.session.get(WorkLog, log_id).status == WorkLogStatus.SUBMITTED
        assert db.session.get(Notification, notification_id).status == NotificationStatus.COMPLETED


def test_acknowledge_cannot_complete_another_admin_or_shared_review(client, app, mention_logs):
    _, _, notification_id, _ = mention_logs
    login(client, "other-admin", "OtherAdmin!2026")
    assert client.post(f"/admin/notifications/{notification_id}/complete").status_code == 404
    page = client.get("/admin/work-logs").get_data(as_text=True)
    assert "work-log-mentioned" not in page
    with app.app_context():
        shared = db.session.scalar(db.select(Notification).where(Notification.category == "WORK_LOG_REVIEW"))
        shared_id = shared.id
    assert client.post(f"/admin/notifications/{shared_id}/complete").status_code == 404
    with app.app_context():
        assert db.session.get(Notification, notification_id).status == NotificationStatus.OPEN


@pytest.mark.parametrize("target", ["admin-test", "student-test", "disabled-admin", "missing-admin"])
def test_reject_invalid_mentions_without_saving_comment(app, client, mention_logs, target):
    log_id, _, notification_id, _ = mention_logs
    login(client)
    response = client.post(f"/admin/work-logs/{log_id}/comments",
                           data={"mention": "@" + target, "body": "非法提及測試"}, follow_redirects=True)
    assert response.status_code == 200
    with app.app_context():
        log = db.session.get(WorkLog, log_id)
        assert not any("非法提及測試" in c.body for c in log.comments)
        assert db.session.get(Notification, notification_id).status == NotificationStatus.OPEN


def test_reply_resolves_only_current_log_and_new_mention_reopens(app, client, mention_logs):
    log_id, other_log_id, notification_id, other_admin = mention_logs
    with app.app_context():
        add_comment(db.session.get(WorkLog, other_log_id), actor_user_id=other_admin, body="@admin-test 另一篇待辦")
        db.session.commit()
    login(client)
    client.post(f"/admin/work-logs/{log_id}/comments", data={"body": "已確認"})
    with app.app_context():
        assert db.session.get(Notification, notification_id).status == NotificationStatus.COMPLETED
        another = db.session.scalar(db.select(Notification).where(
            Notification.notification_key == f"WORK_LOG_MENTION:{other_log_id}:1"))
        assert another.status == NotificationStatus.OPEN
        add_comment(db.session.get(WorkLog, log_id), actor_user_id=other_admin, body="@admin-test 請再確認")
        db.session.commit()
        assert db.session.get(Notification, notification_id).status == NotificationStatus.OPEN
        assert db.session.scalar(db.select(db.func.count()).select_from(Notification).where(
            Notification.notification_key == f"WORK_LOG_MENTION:{log_id}:1")) == 1
        review_log(db.session.get(WorkLog, log_id), actor_user_id=1, decision="APPROVE_AND_CLOSE")
        db.session.commit()
        assert db.session.get(Notification, notification_id).status == NotificationStatus.COMPLETED


def test_summary_feature_removed(app, client):
    assert not any("summarize" in rule.rule for rule in app.url_map.iter_rules())
    with app.app_context():
        item = create_log(actor_user_id=2, work_date=local_today(), content="保留原始工作內容",
                          log_type=WorkLogType.STUDENT_SHIFT, status=WorkLogStatus.SUBMITTED)
        item.concise_content = "歷史摘要不再顯示"
        db.session.commit()
    login(client)
    assert "歷史摘要不再顯示" not in client.get("/admin/work-logs").get_data(as_text=True)
    client.post("/auth/logout")
    login(client, "student-test", "StudentTest!2026")
    page = client.get("/student/work-logs").get_data(as_text=True)
    assert "產生精簡版" not in page and "歷史摘要不再顯示" not in page
    assert "保留原始工作內容" in page


def test_acknowledge_requires_csrf(app, client, mention_logs):
    _, _, notification_id, _ = mention_logs
    login(client)
    app.config["WTF_CSRF_ENABLED"] = True
    page = client.get("/admin/work-logs").get_data(as_text=True)
    token = re.search(r'name="csrf_token" value="([^"]+)"', page).group(1)
    assert client.post(f"/admin/notifications/{notification_id}/complete").status_code == 400
    with app.app_context():
        assert db.session.get(Notification, notification_id).status == NotificationStatus.OPEN
    assert client.post(f"/admin/notifications/{notification_id}/complete",
                       data={"csrf_token": token, "source": "work_logs"}).status_code == 302
    with app.app_context():
        assert db.session.get(Notification, notification_id).status == NotificationStatus.COMPLETED


@pytest.mark.parametrize("action", ["delete", "void"])
def test_removing_log_resolves_pending_mentions(app, mention_logs, action):
    log_id, _, notification_id, _ = mention_logs
    with app.app_context():
        item = db.session.get(WorkLog, log_id)
        if action == "delete":
            delete_unreviewed_log(item, actor_user_id=2)
        else:
            void_log(item, actor_user_id=1, reason="誤送，保留歷程")
        db.session.commit()
        assert db.session.get(Notification, notification_id).status == NotificationStatus.COMPLETED


def test_mention_notification_uses_log_date_and_author(app, client, mention_logs):
    log_id, _, notification_id, _ = mention_logs
    login(client)
    with app.app_context():
        notification = db.session.get(Notification, notification_id)
        assert "測試學生" in notification.message_zh
        assert local_today().strftime("%Y年%m月%d日") in notification.message_zh
        assert f"日誌 #{log_id}" not in notification.message_zh
        notification.message_zh = f"日誌 #{log_id} 提及內容：請確認舊通知"
        db.session.commit()
    page = client.get('/admin/').get_data(as_text=True)
    assert "測試學生" in page and "請確認舊通知" in page
    assert f"日誌 #{log_id} 提及內容" not in page


@pytest.mark.parametrize('role', ['student', 'duty'])
def test_return_reason_visible_to_author_and_other_admin(app, client, role):
    with app.app_context():
        author_id = 2
        if role == 'duty':
            profile = create_duty_staff_account(
                username='guard-return', temporary_password='GuardReturn!2026',
                password_confirmation='GuardReturn!2026', name='退回測試保全',
                employee_number='GR001', email='', phone='', actor_user_id=1)
            profile.user.must_change_password = False
            author_id = profile.user.id
        item = create_log(actor_user_id=author_id, work_date=local_today(), content='巡查內容',
                          log_type=WorkLogType.DUTY if role == 'duty' else WorkLogType.STUDENT_SHIFT,
                          status=WorkLogStatus.SUBMITTED)
        review_log(item, actor_user_id=1, decision='RETURN', note='請補充故障位置\n以及處理結果<script>unsafe</script>')
        other = User(username='review-reader', display_name='其他審核人', role=Role.ADMIN)
        other.set_password('Reader!2026')
        db.session.add(other)
        db.session.commit()
    login(client, 'review-reader', 'Reader!2026')
    page = client.get('/admin/work-logs').get_data(as_text=True)
    assert '退回補充原因' in page and '請補充故障位置' in page and '測試管理員' in page
    assert '<script>unsafe</script>' not in page
    client.post('/auth/logout')
    login(client, 'guard-return' if role == 'duty' else 'student-test',
          'GuardReturn!2026' if role == 'duty' else 'StudentTest!2026')
    paths = ['/duty/', '/duty/history'] if role == 'duty' else ['/student/work-logs']
    for path in paths:
        page = client.get(path).get_data(as_text=True)
        assert '退回補充原因' in page and '請補充故障位置' in page
        assert '測試管理員' in page and '&lt;script&gt;unsafe&lt;/script&gt;' in page


def test_admin_list_pages_and_rejects_a_stale_review(app, client):
    with app.app_context():
        for number in range(26):
            item = create_log(actor_user_id=2, work_date=local_today(), content=f"PAGE_LOG_{number:02}",
                              log_type=WorkLogType.STUDENT_SHIFT, status=WorkLogStatus.SUBMITTED)
        db.session.commit()
        log_id, version = item.id, item.updated_at.isoformat()
    login(client)
    page = client.get("/admin/work-logs?q=PAGE_LOG")
    assert b"PAGE_LOG_25" in page.data and b"PAGE_LOG_00" not in page.data
    assert b"PAGE_LOG_00" in client.get("/admin/work-logs?q=PAGE_LOG&page=2").data
    endpoint = f"/admin/work-logs/{log_id}/review"
    client.post(endpoint, data={"decision": "RETURN", "note": "first", "version": version})
    client.post(endpoint, data={"decision": "APPROVE", "version": version})
    with app.app_context():
        assert db.session.get(WorkLog, log_id).status == WorkLogStatus.NEEDS_REVISION


def test_exported_work_log_content_cannot_be_a_formula(app, client):
    import csv
    from io import StringIO

    with app.app_context():
        create_log(actor_user_id=2, work_date=local_today(), content="=1+1",
                   log_type=WorkLogType.STUDENT_SHIFT, status=WorkLogStatus.SUBMITTED)
        db.session.commit()
    login(client)
    response = client.get("/admin/work-logs/export.csv")
    row = next(csv.DictReader(StringIO(response.data.decode("utf-8-sig"))))
    assert row["原始內容"] == "'=1+1"


def test_history_preserves_review_notes_and_hides_internal_discussion(app, client):
    from app.services.work_logs import work_log_history
    with app.app_context():
        profile = create_duty_staff_account(
            username='history-guard', temporary_password='HistoryGuard!2026',
            password_confirmation='HistoryGuard!2026', name='歷程保全',
            employee_number='HG001', email='', phone='', actor_user_id=1)
        profile.user.must_change_password = False
        admin = User(username='history-admin', display_name='跟進管理員', role=Role.ADMIN)
        admin.set_password('HistoryAdmin!2026')
        db.session.add(admin)
        db.session.flush()
        item = create_log(actor_user_id=profile.user.id, work_date=local_today(), content='歷程測試',
                          log_type=WorkLogType.DUTY, status=WorkLogStatus.SUBMITTED)
        review_log(item, actor_user_id=1, decision='RETURN', note='FIRST_RETURN_DETAIL')
        add_comment(item, actor_user_id=1, body='@history-admin INTERNAL_FOLLOW_UP', internal=True)
        add_comment(item, actor_user_id=profile.user.id, body='PUBLIC_AUTHOR_REPLY', internal=False)
        submit_log(item, actor_user_id=profile.user.id)
        review_log(item, actor_user_id=admin.id, decision='RETURN', note='SECOND_RETURN_DETAIL<script>bad</script>')
        db.session.commit()
        log_id = item.id
        public = work_log_history([item])[log_id]
        assert all(not event['internal'] for event in public)
        assert not any('INTERNAL_FOLLOW_UP' in event['detail'] for event in public)
        assert any(event['detail'] == 'FIRST_RETURN_DETAIL' for event in public)
        private = work_log_history([item], include_internal=True)[log_id]
        assert any('@history-admin INTERNAL_FOLLOW_UP' in event['detail'] for event in private)
    login(client)
    page = client.get('/admin/work-logs').get_data(as_text=True)
    assert 'FIRST_RETURN_DETAIL' not in page
    assert f'/admin/work-logs/{log_id}/history' in page
    history = client.get(f'/admin/work-logs/{log_id}/history').get_data(as_text=True)
    for text in ['FIRST_RETURN_DETAIL', 'SECOND_RETURN_DETAIL', '@history-admin', 'INTERNAL_FOLLOW_UP', 'PUBLIC_AUTHOR_REPLY']:
        assert text in history
    client.post('/auth/logout')
    login(client, 'history-guard', 'HistoryGuard!2026')
    for path in ['/duty/', '/duty/history']:
        page = client.get(path).get_data(as_text=True)
        history = page.split('work-log-history', 1)[1].split('</details>', 1)[0]
        assert 'FIRST_RETURN_DETAIL' in history and 'SECOND_RETURN_DETAIL' in history
        assert 'PUBLIC_AUTHOR_REPLY' in history
        assert 'INTERNAL_FOLLOW_UP' not in page and '@history-admin' not in page
        assert '<script>bad</script>' not in page


@pytest.mark.parametrize('query', ['', 'status=SUBMITTED&q=KEEP_QUEUE&page=2', 'status=SUBMITTED&mentioned=1'])
def test_review_returns_to_original_work_log_list(app, client, query):
    from urllib.parse import parse_qs, urlsplit
    from html import unescape
    with app.app_context():
        logs = [create_log(actor_user_id=2, work_date=local_today(), content=f'KEEP_QUEUE {i}',
                           log_type=WorkLogType.STUDENT_SHIFT, status=WorkLogStatus.SUBMITTED)
                for i in range(27)]
        other = User(username='queue-admin', display_name='Queue admin', role=Role.ADMIN)
        other.set_password('QueueAdmin!2026')
        db.session.add(other)
        db.session.flush()
        if 'mentioned' in query:
            for item in logs:
                add_comment(item, actor_user_id=other.id, body='@admin-test 請確認')
        db.session.commit()
    login(client)
    source = '/admin/work-logs' + ('?' + query if query else '')
    page = client.get(source).get_data(as_text=True)
    action = unescape(re.search(r'action="([^"]+/review[^"]*)"', page).group(1))
    assert parse_qs(urlsplit(action).query) == parse_qs(query)
    result = client.post(action, data={'decision': 'APPROVE_AND_CLOSE'})
    target = urlsplit(result.location)
    assert target.path == '/admin/work-logs'
    assert parse_qs(target.query) == parse_qs(query)
    assert 'log_id' not in parse_qs(target.query)
    page = client.get(result.location).get_data(as_text=True)
    assert 'KEEP_QUEUE' in page
    reviewed_id = int(urlsplit(action).path.split('/')[-2])
    with app.app_context():
        assert db.session.get(WorkLog, reviewed_id).status == WorkLogStatus.CLOSED


def test_failed_review_keeps_filters_and_does_not_close_log(app, client, mention_logs):
    log_id = mention_logs[0]
    login(client)
    response = client.post(f'/admin/work-logs/{log_id}/review?status=SUBMITTED&q=MENTION',
                           data={'decision':'APPROVE_AND_CLOSE', 'version':'stale'})
    assert '?status=SUBMITTED&q=MENTION' in response.location
    assert 'log_id=' not in response.location
    with app.app_context():
        assert db.session.get(WorkLog, log_id).status == WorkLogStatus.SUBMITTED
