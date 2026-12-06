from datetime import date, time, timedelta
from decimal import Decimal
from uuid import uuid4

import pytest

from app.extensions import db
from app.models import AttendanceDevice, AttendanceDirection, AttendanceEvent, AttendanceMethod, AttendanceStatus, MonthlySettlement, Shift, ShiftType, StaffProfile, User, WorkLocation, WorkLog
from app.services.attendance_records import attendance_records
from app.services import attendance, attendance_corrections

from .conftest import login
from .test_attendance import FIXED_NOW, setup_attendance, signed_post


def punch(client, sequence, timestamp, *, offline=False):
    payload = {
        "event_id": str(uuid4()), "sequence": sequence, "occurred_at": timestamp, "offline": offline,
        "method": "CARD" if offline else "ACCOUNT",
        "card_uid": "CARD0001", "username": "student-test", "password": "StudentTest!2026",
    }
    response = signed_post(client, "/attendance-api/punch", payload)
    assert response.status_code == 200, response.json
    return response.json


def step(client, result, **data):
    return signed_post(client, f"/attendance-api/events/{result['event_id']}/step",
                       {"step_token": result["step_token"], **data})


def test_checkout_reuses_home_draft_and_keeps_initial_timestamp(client, app, monkeypatch):
    setup_attendance(app)
    monkeypatch.setattr(attendance, "utc_now", lambda: FIXED_NOW)
    opening = punch(client, 1, "2026-08-19T09:00:00+08:00")
    assert (opening["direction"], opening["punch_step"]) == ("IN", "COMPLETE")
    login(client, "student-test", "StudentTest!2026")
    homepage = client.get("/student/")
    assert "本次工作日誌".encode() in homepage.data
    assert "本次工作日誌".encode() in client.get("/student/work-logs").data
    with app.app_context():
        log_id = db.session.scalar(db.select(WorkLog.id))
        version = db.session.get(WorkLog, log_id).updated_at.isoformat()
    client.post("/student/work-logs", data={
        "log_id": log_id, "draft_version": version, "content": "已完成巡查", "action": "draft",
        "work_date": "2026-08-30", "return_to": "home",
    })
    closing = punch(client, 2, "2026-08-19T13:00:00+08:00")
    assert closing["punch_step"] == "WORK_LOG"
    assert closing["draft"] == "已完成巡查"
    page = client.get("/student/attendance")
    assert page.data.count(b'class="attendance-record ') == 1
    assert b"09:00:00" in page.data and b"13:00:00" in page.data
    assert "下班待完成".encode() in page.data
    retry = punch(client, 3, "2026-08-19T13:04:00+08:00")
    assert retry["event_id"] == closing["event_id"]
    assert retry["occurred_at"] == closing["occurred_at"]
    assert "下班待完成".encode() in client.get("/student/").data
    with app.app_context():
        log = db.session.get(WorkLog, log_id)
        assert log.work_date == date(2026, 8, 19)
        assert attendance.calculated_hours_for_shift(log.shift) is None
    assert step(client, closing, content="  ", draft_version=closing["draft_version"]).status_code == 400
    completed = step(client, closing, content="已完成巡查和交接", draft_version=closing["draft_version"])
    assert completed.status_code == 200, completed.json
    assert completed.json["punch_step"] == "COMPLETE"
    assert completed.json["occurred_at"] == "2026-08-19T05:00:00+00:00"
    assert step(client, closing, content="重試", draft_version=closing["draft_version"]).status_code == 200
    with app.app_context():
        log = db.session.scalars(db.select(WorkLog)).one()
        assert log.id == log_id and log.content == "已完成巡查和交接"
        assert attendance.calculated_hours_for_shift(log.shift) == Decimal("4.00")


def test_unscheduled_choice_and_checkout_require_student_log(client, app, monkeypatch):
    setup_attendance(app)
    monkeypatch.setattr(attendance, "utc_now", lambda: FIXED_NOW)
    opening = punch(client, 1, "2026-08-18T09:00:00+08:00")
    assert opening["punch_step"] == "DIRECTION"
    assert step(client, opening, direction="IN").json["punch_step"] == "COMPLETE"
    closing = punch(client, 2, "2026-08-18T13:00:00+08:00")
    assert step(client, closing | {"step_token": opening["step_token"]}, direction="OUT").status_code == 403
    pending = step(client, closing, direction="OUT").json
    assert pending["punch_step"] == "WORK_LOG"
    assert pending["occurred_at"] == closing["occurred_at"]
    retry = punch(client, 3, "2026-08-18T13:04:00+08:00")
    assert step(client, retry, direction="OUT").json["event_id"] == closing["event_id"]
    result = step(client, pending, content="臨時值班已交接", draft_version=pending["draft_version"])
    assert result.json["punch_step"] == "COMPLETE"
    with app.app_context():
        log = db.session.scalars(db.select(WorkLog)).one()
        assert log.shift_id is None and log.clock_in_event_id and log.attendance_event_id
    login(client, "student-test", "StudentTest!2026")
    page = client.get("/student/attendance")
    assert page.data.count(b'class="attendance-record ') == 1
    assert b"09:00:00" in page.data and b"13:00:00" in page.data


def test_attendance_range_keeps_matching_cards_and_student_scope(client, app, monkeypatch):
    setup_attendance(app)
    monkeypatch.setattr(attendance, "utc_now", lambda: FIXED_NOW)
    opening = punch(client, 1, "2026-08-19T09:00:00+08:00")
    punch(client, 2, "2026-08-19T13:00:00+08:00")
    # The same person and date alone do not identify a pair.
    with app.app_context():
        first_punch = db.session.scalar(db.select(AttendanceEvent).where(AttendanceEvent.event_uuid == opening["event_id"]))
        db.session.add(AttendanceEvent(
            event_uuid=str(uuid4()), staff_id=first_punch.staff_id, device_id=first_punch.device_id,
            device_sequence=3, occurred_at=FIXED_NOW + timedelta(hours=3),
            method=AttendanceMethod.CARD, direction=AttendanceDirection.UNKNOWN, status=AttendanceStatus.UNMATCHED,
        ))
        db.session.commit()
    login(client)
    page = client.get("/admin/attendance", query_string={
        "mode": "range", "start": "2026-08-19T12:00", "end": "2026-08-19T17:01",
    })
    assert page.status_code == 200
    first, second = page.data.split(b'class="attendance-record ')[1:]
    assert b"17:00:00" in first and "待配對".encode() in first
    assert b"09:00:00" in second and b"13:00:00" in second
    client.post("/auth/logout")
    login(client, "student-two", "StudentTwo!2026")
    assert b'class="attendance-record ' not in client.get("/student/attendance").data


def test_attendance_paginates_records_instead_of_split_punches(client, app, monkeypatch):
    setup_attendance(app)
    monkeypatch.setattr(attendance, "utc_now", lambda: FIXED_NOW)
    opening = punch(client, 1, "2026-08-19T09:00:00+08:00")
    closing = punch(client, 2, "2026-08-19T13:00:00+08:00")
    with app.app_context():
        staff_id = db.session.scalar(db.select(StaffProfile.id).where(StaffProfile.student_number == "TEST001"))
        device_id = db.session.scalar(db.select(AttendanceDevice.id))
        db.session.add_all([
            AttendanceEvent(event_uuid=str(uuid4()), staff_id=staff_id, device_id=device_id,
                            device_sequence=index + 3, occurred_at=FIXED_NOW + timedelta(minutes=index),
                            method=AttendanceMethod.CARD, direction=AttendanceDirection.UNKNOWN,
                            status=AttendanceStatus.UNMATCHED)
            for index in range(99)
        ])
        db.session.commit()
        records, pagination = attendance_records(page=1, staff_id=staff_id)
        assert pagination.total == len(records) == 100
        assert [event.event_uuid for event in records[-1]["events"]] == [opening["event_id"], closing["event_id"]]


def test_offline_card_direction_can_be_completed_only_by_owner(client, app, monkeypatch):
    setup_attendance(app)
    monkeypatch.setattr(attendance, "utc_now", lambda: FIXED_NOW)
    offline = punch(client, 1, "2026-08-18T13:00:00+08:00", offline=True)
    assert offline["punch_step"] == "DIRECTION" and "step_token" not in offline
    with app.app_context():
        event_id = db.session.scalar(db.select(AttendanceEvent.id))
    login(client, "student-two", "StudentTwo!2026")
    assert client.post(f"/student/attendance/{event_id}/direction", data={"direction": "OUT"}).status_code == 404
    client.post("/auth/logout")
    login(client, "student-test", "StudentTest!2026")
    assert "請確認卡別".encode() in client.get("/student/work-logs").data
    response = client.post(f"/student/attendance/{event_id}/direction", data={"direction": "OUT"}, follow_redirects=True)
    assert "下班待完成".encode() in response.data


def test_admin_one_off_correction_lock_and_effective_hours(client, app, monkeypatch):
    setup_attendance(app)
    monkeypatch.setattr(attendance_corrections, "utc_now", lambda: FIXED_NOW)
    login(client)
    with app.app_context():
        staff_id = db.session.scalar(db.select(StaffProfile.id).where(StaffProfile.student_number == "TEST001"))
        location_id = db.session.scalar(db.select(WorkLocation.id).where(WorkLocation.code == "OFFICE"))
        db.session.add(MonthlySettlement(month_start=date(2026, 8, 1), is_locked=True))
        db.session.commit()
    form = {
        "date": "2026-08-18", "staff_id": staff_id, "location_id": location_id, "create_one_off": "yes",
        "one_off_date": "2026-08-18", "one_off_start": "09:00", "one_off_end": "13:00",
        "clock_in": "2026-08-18T09:00", "clock_out": "2026-08-18T13:00", "reason": "確認學生臨時到班",
    }
    result = client.post("/admin/attendance/corrections", data=form, follow_redirects=True)
    assert "請先由管理員解鎖".encode() in result.data
    with app.app_context():
        assert db.session.scalar(db.select(ShiftType.id).where(ShiftType.is_one_off.is_(True))) is None
    client.post("/admin/operations/unlock", data={"month": "2026-08", "reason": "核對臨時出勤"})

    # Failure on the second punch rolls back the new schedule and the first punch as well.
    bad = client.post("/admin/attendance/corrections", data=form | {"clock_out": "2026-08-18T08:59"}, follow_redirects=True)
    assert "下班時間必須晚於上班時間".encode() in bad.data
    with app.app_context():
        assert db.session.scalar(db.select(AttendanceEvent.id)) is None
        assert db.session.scalar(db.select(ShiftType.id).where(ShiftType.is_one_off.is_(True))) is None

    result = client.post("/admin/attendance/corrections", data=form, follow_redirects=True)
    assert "打卡已補正".encode() in result.data
    with app.app_context():
        shift = db.session.scalars(db.select(Shift).join(ShiftType).where(ShiftType.is_one_off.is_(True))).one()
        assert shift.staff_id == staff_id and not shift.shift_type.is_active
        shift_id, type_id = shift.id, shift.shift_type_id
        log = db.session.scalars(db.select(WorkLog)).one()
        log_id, opening_id = log.id, log.clock_in_event_id
        assert log.attendance_event.device_id is None
        assert attendance.calculated_hours_for_shift(shift) is None
    schedule = client.get("/admin/schedule")
    assert f'<option value="{type_id}">單次排班'.encode() not in schedule.data
    assert client.post("/admin/api/shifts", json={
        "shift_date": "2026-08-17", "shift_type_id": type_id, "staff_id": staff_id,
    }).status_code == 400
    client.post("/auth/logout")
    login(client, "student-test", "StudentTest!2026")
    assert client.post("/admin/attendance/corrections", data=form).status_code == 403
    client.post("/student/work-logs", data={"log_id": log_id, "content": "臨時工作已完成", "action": "submit"})
    client.post("/auth/logout")
    login(client)
    client.post(f"/admin/attendance/shifts/{shift_id}/reconcile", data={"payable_hours": "4", "note": "原始核對"})
    result = client.post(f"/admin/attendance/corrections/{opening_id}", data={
        "direction": "IN", "punch_at": "2026-08-18T09:15", "reason": "更正上班時間", "date": "2026-08-18",
    }, follow_redirects=True)
    assert "需重新核對".encode() in result.data
    with app.app_context():
        shift = db.session.get(Shift, shift_id)
        event = db.session.get(AttendanceEvent, opening_id)
        assert event.occurred_at.minute == 0 and event.effective_time.minute == 15
        assert attendance.calculated_hours_for_shift(shift) == Decimal("3.75")
        assert shift.reconciliation.needs_review and shift.reconciliation.payable_hours == Decimal("4")


@pytest.mark.parametrize(("existing_direction", "missing_field", "missing_time"), [
    ("IN", "clock_out", "13:00"),
    ("OUT", "clock_in", "09:00"),
])
def test_admin_fills_only_missing_one_off_punch(client, app, monkeypatch, existing_direction, missing_field, missing_time):
    setup_attendance(app)
    monkeypatch.setattr(attendance, "utc_now", lambda: FIXED_NOW)
    monkeypatch.setattr(attendance_corrections, "utc_now", lambda: FIXED_NOW)
    day = date(2026, 8, 18)
    with app.app_context():
        staff = db.session.scalar(db.select(StaffProfile).where(StaffProfile.student_number == "TEST001"))
        office = db.session.scalar(db.select(WorkLocation).where(WorkLocation.code == "OFFICE"))
        admin = db.session.scalar(db.select(User).where(User.username == "admin-test"))
        shift = attendance_corrections.create_one_off_shift(
            staff=staff, location=office, day=day, start=time(9), end=time(13), actor_id=admin.id, reason="臨時值班",
        )
        shift_id = shift.id
        db.session.commit()

    existing_time = "09:00" if existing_direction == "IN" else "13:00"
    existing = punch(client, 1, f"{day}T{existing_time}:00+08:00")
    assert existing["direction"] == existing_direction
    if existing_direction == "OUT":
        assert existing["status"] == "MISSING_CLOCK_IN"
        assert step(client, existing, content="已完成交接", draft_version=existing["draft_version"]).status_code == 200
    else:
        login(client, "student-test", "StudentTest!2026")
        with app.app_context():
            active_log = db.session.scalars(db.select(WorkLog)).one()
            log_id = active_log.id
        client.post("/student/work-logs", data={"log_id": log_id, "action": "draft", "content": "已完成交接"})
        client.post("/auth/logout")

    login(client)
    page_url = f"/admin/attendance?date={day}"
    page = client.get(page_url)
    assert page.status_code == 200
    assert b'id="one-off-missing-punches"' in page.data
    assert f'name="{missing_field}" min="{day}T00:00"'.encode() in page.data
    period_page = client.get("/admin/attendance", query_string={
        "mode": "range", "date": "2026-08-19", "start": f"{day}T00:00", "end": f"{day}T23:59",
    })
    assert f'name="{missing_field}" min="{day}T00:00"'.encode() in period_page.data
    response = client.post("/admin/attendance/corrections", data={
        "date": str(day), "shift_id": shift_id, missing_field: f"{day}T{missing_time}", "reason": "確認漏刷時間",
    }, follow_redirects=True)
    assert "打卡已補正".encode() in response.data
    assert b'id="one-off-missing-punches"' not in response.data

    with app.app_context():
        log = db.session.scalars(db.select(WorkLog)).one()
        assert log.shift_id == shift_id and log.content == "已完成交接"
        manual, original = ((log.attendance_event, log.clock_in_event) if existing_direction == "IN"
                            else (log.clock_in_event, log.attendance_event))
        assert manual.method == AttendanceMethod.ADMIN and manual.shift_id == original.shift_id == shift_id
        assert original.event_uuid == existing["event_id"]
        if existing_direction == "OUT":
            assert original.status == AttendanceStatus.REVIEWED
            assert original.review_history[-1].decision == "MANUAL_CLOCK_IN"
            assert attendance.calculated_hours_for_shift(log.shift) == Decimal("4.00")
        else:
            assert manual.punch_step.value == "WORK_LOG"
            assert attendance.calculated_hours_for_shift(log.shift) is None
