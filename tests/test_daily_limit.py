from datetime import date, time
from decimal import Decimal

import pytest

from app.extensions import db
from app.models import SchedulingPolicy, Shift, ShiftType, StaffProfile, WorkLocation
from app.services.attendance_corrections import create_one_off_shift
from app.services.scheduling import SchedulingConflict
from app.services.periods import period_summary
from .conftest import login
from .test_scheduling import create_api_shift, ids

URL = "/admin/settings/scheduling/daily"


def save(client, limit, enabled=True):
    data = {"daily_hour_limit": limit}
    if enabled:
        data["daily_limit_enabled"] = "yes"
    return client.post(URL, data=data, follow_redirects=True)


def test_daily_limit_toggle_and_existing_shifts(client, app):
    values = ids(app)
    login(client)
    with app.app_context():
        location_id = db.session.get(ShiftType, values["TEST_AM"]).location_id
    payload = dict(code="LONG_DAY", name="長班", name_en="Long", location_id=location_id,
                   start_time="05:00", end_time="14:00", default_hours="9")
    assert client.post("/admin/api/shift-types", json=payload).status_code == 400
    assert "每日時數限制" in save(client, "8", False).text
    assert client.post("/admin/api/shift-types", json=payload).status_code == 201
    long_id = ids(app)["LONG_DAY"]
    day = "2027-01-04"

    def assign(type_id, student="student_one"):
        return create_api_shift(client, shift_date=day, staff_id=values[student],
                                shift_type_id=type_id, allow_location_overlap=True)

    assert assign(long_id).status_code == 201
    assert assign(values["TEST_AM"]).json["error"]["code"] == "STAFF_TIME_OVERLAP"
    save(client, "8")
    assert assign(long_id, "student_two").json["error"]["code"] == "SHIFT_EXCEEDS_DAILY_LIMIT"
    assert assign(values["TEST_PM"]).json["error"]["code"] == "DAILY_HOURS_LIMIT"
    with app.app_context():
        assert db.session.scalars(db.select(Shift)).one().shift_type_id == long_id
        assert period_summary(date.fromisoformat(day))["checklist"]["overtime_shifts"] == 1
    save(client, "13")
    assert assign(values["TEST_PM"]).status_code == 201
    save(client, "7.5")
    assert assign(values["TEST_AM"], "student_two").status_code == 201
    assert assign(values["TEST_PM"], "student_two").json["error"]["code"] == "DAILY_HOURS_LIMIT"
    save(client, "7.5", False)
    assert assign(values["TEST_PM"], "student_two").status_code == 201
    with app.app_context():
        assert period_summary(date.fromisoformat(day))["checklist"]["overtime_shifts"] == 0
        assert db.session.get(SchedulingPolicy, 1).foreign_weekly_limit_enabled


def test_daily_limit_validation_and_weekly_independence(client, app):
    login(client)
    save(client, "9.5", False)
    for invalid in ("0", "24.5", "1.25", "NaN", "Infinity", ""):
        assert "Invalid daily limit" in save(client, invalid).text
    client.post("/admin/settings/scheduling", data={"weekly_hour_limit": "25", "week_starts_on": "6"})
    with app.app_context():
        policy = db.session.get(SchedulingPolicy, 1)
        assert not policy.daily_limit_enabled and policy.daily_hour_limit == Decimal("9.5")
        assert policy.weekly_hour_limit == 25 and policy.week_starts_on == 6


def test_student_cannot_disable_daily_limit(client, app):
    login(client, "student-test", "StudentTest!2026")
    assert client.post(URL, data={"daily_hour_limit": "24"}).status_code == 403
    with app.app_context():
        assert db.session.get(SchedulingPolicy, 1).daily_limit_enabled


def test_one_off_shift_obeys_daily_limit(client, app):
    login(client)
    values = ids(app)

    def assign():
        staff = db.session.get(StaffProfile, values["student_one"])
        return create_one_off_shift(
            staff=staff, location=db.session.get(WorkLocation, db.session.get(ShiftType, values["TEST_AM"]).location_id),
            day=date(2027, 1, 4), start=time(8), end=time(17), actor_id=1, reason="test",
        )

    with app.app_context(), pytest.raises(SchedulingConflict) as conflict:
        assign()
    assert conflict.value.code == "SHIFT_EXCEEDS_DAILY_LIMIT"
    save(client, "8", False)
    with app.app_context():
        assert assign().shift_type.default_hours == 9
