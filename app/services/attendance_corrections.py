"""Administrative attendance corrections and one-off published assignments."""
from datetime import date, datetime, time, timedelta
from decimal import Decimal, ROUND_HALF_UP
from uuid import uuid4
from zoneinfo import ZoneInfo

from flask import current_app

from ..extensions import db
from ..models import (
    AttendanceDirection, AttendanceEvent, AttendanceMethod, AttendanceReviewHistory,
    AttendanceStatus, PunchStep, Shift, ShiftPublicationStatus, ShiftStatus,
    ShiftType, StaffProfile, StaffType, WorkLocation, WorkLogStatus, utc_now,
)
from .attendance import AttendanceError, _aware, bind_punch_log, punch_log
from .audit import add_audit
from .notifications import complete_notification, notify_user
from .periods import ensure_month_open
from .scheduling import create_shift


def local_date(value: datetime) -> date:
    return _aware(value).astimezone(ZoneInfo(current_app.config["APP_TIMEZONE"])).date()


def correction_time(value: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(value)
        if "T" not in value or parsed.tzinfo is not None:
            raise ValueError
        result = parsed.replace(tzinfo=ZoneInfo(current_app.config["APP_TIMEZONE"]))
        if result > utc_now() + timedelta(minutes=5):
            raise ValueError
    except (TypeError, ValueError) as exc:
        raise AttendanceError("INVALID_TIME", "請輸入有效的台北日期與時間，打卡時間不得在未來。") from exc
    return _aware(result)


def check_correction_period(event: AttendanceEvent) -> None:
    ensure_month_open(local_date(event.occurred_at))
    ensure_month_open(local_date(event.effective_time))
    if event.shift:
        ensure_month_open(event.shift.shift_date)


def mark_reconciliation_for_review(shift: Shift | None) -> None:
    if shift and shift.reconciliation:
        shift.reconciliation.needs_review = True


def create_one_off_shift(*, staff: StaffProfile, location: WorkLocation, day: date,
                         start: time, end: time, actor_id: int, reason: str,
                         allow_location_overlap: bool = False) -> Shift:
    starts_at = datetime.combine(day, start)
    ends_at = datetime.combine(day, end)
    minutes = (ends_at - starts_at).total_seconds() / 60
    if (not location.is_active or start.tzinfo or end.tzinfo or not 0 < minutes <= 480
            or start.second or end.second or start.microsecond or end.microsecond):
        raise AttendanceError("INVALID_ONE_OFF", "單次排班須使用有效地點、同一天起訖時間，且至多 8 小時。")
    shift_type = ShiftType(
        code=f"ONE-{uuid4().hex}", name="單次排班", name_en="One-off shift",
        work_location=location, start_time=start, end_time=end,
        default_hours=(Decimal(str(minutes)) / 60).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP),
        is_active=False, is_one_off=True,
    )
    db.session.add(shift_type)
    db.session.flush()
    shift = create_shift(
        shift_date=day, shift_type=shift_type, staff=staff, actor_id=actor_id,
        allow_location_overlap=allow_location_overlap, allow_availability_conflict=True, commit=False,
    )
    add_audit(actor_id, "ATTENDANCE_ONE_OFF_SHIFT_CREATED", "Shift", shift.id, reason)
    return shift


def correct_punch(*, event: AttendanceEvent | None, shift: Shift, direction: AttendanceDirection,
                  timestamp: datetime, reason: str, actor_id: int) -> AttendanceEvent:
    if (shift.status != ShiftStatus.SCHEDULED or shift.publication_status != ShiftPublicationStatus.PUBLISHED
            or shift.staff.staff_type != StaffType.STUDENT or direction == AttendanceDirection.UNKNOWN
            or (event and (event.staff_id != shift.staff_id or event.location.id != shift.shift_type.location_id))):
        raise AttendanceError("INVALID_SHIFT", "請選擇同一學生、同一地點的有效正式排班。")
    if not 1 <= len(reason) <= 1000:
        raise AttendanceError("CORRECTION_REASON_REQUIRED", "請填寫 1 至 1000 字的補正原因。")
    ensure_month_open(shift.shift_date)
    day = local_date(timestamp)
    ensure_month_open(day)
    overnight = shift.shift_type.end_time <= shift.shift_type.start_time
    if day != shift.shift_date and not (overnight and day == shift.shift_date + timedelta(days=1)):
        raise AttendanceError("CORRECTION_DATE_MISMATCH", "打卡日期須與正式排班日期相符。")
    if event:
        check_correction_period(event)
    log = punch_log(event) if event else None
    pair = None
    if log and event.direction == direction:
        pair = log.clock_in_event if direction == AttendanceDirection.OUT else log.attendance_event
    if pair and pair.shift_id != shift.id:
        check_correction_period(pair)
        if local_date(pair.effective_time) not in {shift.shift_date, shift.shift_date + timedelta(days=int(overnight))}:
            raise AttendanceError("CORRECTION_DATE_MISMATCH", "成對卡片的日期與新排班不符。")
    other = db.session.scalars(db.select(AttendanceEvent).where(
        AttendanceEvent.shift_id == shift.id,
        AttendanceEvent.staff_id == shift.staff_id,
        AttendanceEvent.id.not_in([item.id for item in (event, pair) if item]),
        AttendanceEvent.status.notin_({AttendanceStatus.DUPLICATE, AttendanceStatus.REJECTED}),
    )).all()
    if any(item.direction == direction for item in other):
        raise AttendanceError("DUPLICATE_DIRECTION", "這個班已經有同卡別的紀錄，請更正原紀錄。", 409)
    if pair and any(item.direction == pair.direction for item in other):
        raise AttendanceError("DUPLICATE_DIRECTION", "新排班已有成對打卡，請先確認兩筆出勤。", 409)
    for item in ([pair] if pair else []) + other:
        if ((direction == AttendanceDirection.IN and item.direction == AttendanceDirection.OUT and timestamp >= _aware(item.effective_time))
                or (direction == AttendanceDirection.OUT and item.direction == AttendanceDirection.IN and timestamp <= _aware(item.effective_time))):
            raise AttendanceError("INVALID_ORDER", "下班時間必須晚於上班時間。")

    created = event is None
    before = None
    if created:
        event = AttendanceEvent(event_uuid=str(uuid4()), staff=shift.staff, method=AttendanceMethod.ADMIN,
                                occurred_at=timestamp, status=AttendanceStatus.REVIEWED)
        db.session.add(event)
    else:
        before = {"direction": event.direction.value, "shift_id": event.shift_id, "time": event.effective_time.isoformat(),
                  "status": event.status.value, "work_log_id": log.id if log else None}
        mark_reconciliation_for_review(event.shift)
        event.corrected_at = timestamp if _aware(event.occurred_at) != timestamp else None
        if log and event.direction != direction:
            if log.attendance_event_id == event.id:
                log.attendance_event = None
            if log.clock_in_event_id == event.id:
                log.clock_in_event = None
            db.session.flush()
    previous_status = event.status.value
    if pair and pair.shift_id != shift.id:
        mark_reconciliation_for_review(pair.shift)
        add_audit(actor_id, "ATTENDANCE_SHIFT_CORRECTED", "AttendanceEvent", pair.id, reason,
                  changes={"before": {"shift_id": pair.shift_id}, "after": {"shift_id": shift.id}})
        pair.shift = shift
    event.shift = shift
    event.direction = direction
    event.status = AttendanceStatus.REVIEWED
    event.reviewed_by = actor_id
    event.reviewed_at = utc_now()
    event.review_note = reason
    event.late_minutes = 0
    if direction == AttendanceDirection.OUT:
        if not log or log.status == WorkLogStatus.DRAFT or (before and before["direction"] != direction.value):
            event.punch_step = PunchStep.WORK_LOG
    else:
        event.punch_step = PunchStep.COMPLETE
    db.session.flush()

    same_log = log and log.status == WorkLogStatus.DRAFT and log.clock_in_event_id is None and log.attendance_event_id is None
    if same_log:
        if direction == AttendanceDirection.IN:
            log.clock_in_event = event
        else:
            log.attendance_event = event
    elif created or (not log and direction == AttendanceDirection.IN):
        opposite_direction = AttendanceDirection.OUT if direction == AttendanceDirection.IN else AttendanceDirection.IN
        counterpart = next((item for item in other if item.direction == opposite_direction), None)
        if counterpart:
            counterpart_log = punch_log(counterpart) or bind_punch_log(counterpart)
            if direction == AttendanceDirection.IN:
                if counterpart_log.clock_in_event_id is None:
                    counterpart_log.clock_in_event = event
                if counterpart.status in {AttendanceStatus.MISSING_CLOCK_IN, AttendanceStatus.RETURNED}:
                    check_correction_period(counterpart)
                    db.session.add(AttendanceReviewHistory(
                        event=counterpart, previous_status=counterpart.status.value,
                        new_status=AttendanceStatus.REVIEWED.value, decision="MANUAL_CLOCK_IN",
                        note=reason, reviewed_by=actor_id,
                    ))
                    counterpart.status = AttendanceStatus.REVIEWED
                    counterpart.reviewed_by = actor_id
                    counterpart.reviewed_at = utc_now()
                    counterpart.review_note = reason
                    for key in ("ATTENDANCE_REVIEW", "ATTENDANCE_REASON", "ATTENDANCE_RESULT"):
                        complete_notification(f"{key}:{counterpart.id}")
                    add_audit(actor_id, "ATTENDANCE_MISSING_CLOCK_IN_RESOLVED", "AttendanceEvent", counterpart.id,
                              reason, changes={"clock_in_event_id": event.id})
            elif counterpart_log.attendance_event_id is None:
                counterpart_log.attendance_event = event
    new_log = bind_punch_log(event)
    mark_reconciliation_for_review(shift)
    decision = "MANUAL_PUNCH" if created else "CORRECTED"
    db.session.add(AttendanceReviewHistory(
        event=event, previous_status=previous_status, new_status=event.status.value,
        decision=decision, note=reason, reviewed_by=actor_id,
    ))
    add_audit(actor_id, f"ATTENDANCE_{decision}", "AttendanceEvent", event.id, reason,
              changes={"before": before, "after": {"direction": direction.value, "shift_id": shift.id,
                                                   "time": timestamp.isoformat(), "work_log_id": new_log.id if new_log else None}})
    for key in ("ATTENDANCE_REVIEW", "ATTENDANCE_REASON"):
        complete_notification(f"{key}:{event.id}")
    notify_user(shift.staff.user_id, key=f"ATTENDANCE_CORRECTION:{event.id}", category="ATTENDANCE_RESULT",
                severity="SUCCESS", title_zh="管理員已更新打卡", title_en="Attendance record updated",
                message_zh="請查看出勤紀錄及待處理的工作日誌。", message_en="Check attendance and any pending work log.",
                target_url="/student/attendance")
    return event
