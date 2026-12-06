"""Group existing punches for the attendance lists without changing punch data."""
from collections import defaultdict

from sqlalchemy import String, case, cast, func, or_
from sqlalchemy.orm import aliased, joinedload, selectinload

from ..extensions import db
from ..models import AttendanceAdjustment, AttendanceDevice, AttendanceDirection, AttendanceEvent, AttendanceStatus, Shift, ShiftType, WorkLog


def attendance_records(*, page, staff_id=None, start=None, end=None, inclusive_end=False):
    event = AttendanceEvent
    opening, closing = aliased(event), aliased(event)
    excluded = {AttendanceStatus.DUPLICATE, AttendanceStatus.REJECTED}
    links = (
        db.select(opening.id.label("opening_id"), closing.id.label("closing_id"),
                  func.coalesce(opening.shift_id, closing.shift_id).label("shift_id"))
        .select_from(WorkLog)
        .join(opening, WorkLog.clock_in_event_id == opening.id)
        .join(closing, WorkLog.attendance_event_id == closing.id)
        .where(opening.staff_id == closing.staff_id,
               opening.direction == AttendanceDirection.IN, closing.direction == AttendanceDirection.OUT,
               opening.status.notin_(excluded), closing.status.notin_(excluded),
               or_(opening.shift_id.is_(None), closing.shift_id.is_(None)))
    )
    if staff_id is not None:
        links = links.where(opening.staff_id == staff_id)
    links = links.cte("attendance_log_pairs")
    memberships = db.select(links.c.opening_id.label("event_id"), links.c.opening_id, links.c.shift_id).union_all(
        db.select(links.c.closing_id, links.c.opening_id, links.c.shift_id)
    ).subquery()
    pair = (
        db.select(memberships.c.event_id, func.min(memberships.c.opening_id).label("opening_id"),
                  func.min(memberships.c.shift_id).label("shift_id"))
        .group_by(memberships.c.event_id).having(func.count() == 1).subquery()
    )
    original = aliased(event)
    anchor_id = func.coalesce(original.id, event.id)
    shift_id = func.coalesce(original.shift_id, event.shift_id, pair.c.shift_id)
    record_key = case(
        (shift_id.is_not(None), "shift:" + cast(shift_id, String) + ":" + cast(func.coalesce(event.staff_id, 0), String)),
        else_="event:" + cast(func.coalesce(pair.c.opening_id, anchor_id), String),
    )
    effective_time = func.coalesce(event.corrected_at, event.occurred_at)
    members = (
        db.select(event.id.label("event_id"), record_key.label("record_key"), effective_time.label("effective_time"))
        .outerjoin(original, (event.resume_event_uuid == original.event_uuid) & (event.staff_id == original.staff_id))
        .outerjoin(pair, pair.c.event_id == anchor_id)
    )
    if staff_id is not None:
        members = members.where(event.staff_id == staff_id)
    members = members.cte("attendance_members")
    selection = db.select(members.c.record_key)
    if start is not None:
        selection = selection.where(members.c.effective_time >= start,
                                    members.c.effective_time <= end if inclusive_end else members.c.effective_time < end)
    selection = selection.group_by(members.c.record_key).order_by(
        func.max(members.c.effective_time).desc(), func.max(members.c.event_id).desc()
    )
    pagination = db.paginate(selection, page=page, per_page=100, error_out=False)
    events_by_record = defaultdict(list)
    if pagination.items:
        rows = db.session.execute(
            db.select(members.c.record_key, event).join(event, event.id == members.c.event_id)
            .where(members.c.record_key.in_(pagination.items))
            .options(joinedload(event.staff), joinedload(event.device).joinedload(AttendanceDevice.location),
                     joinedload(event.shift).joinedload(Shift.shift_type).joinedload(ShiftType.work_location),
                     joinedload(event.reviewer), selectinload(event.review_history))
            .order_by(members.c.effective_time, event.id)
        )
        for key, punch in rows:
            events_by_record[key].append(punch)
    adjustments_by_event = defaultdict(list)
    event_ids = [punch.id for punches in events_by_record.values() for punch in punches if punch.status not in excluded]
    if event_ids:
        for adjustment in db.session.scalars(db.select(AttendanceAdjustment).where(
            AttendanceAdjustment.event_id.in_(event_ids)
        ).order_by(AttendanceAdjustment.created_at.desc(), AttendanceAdjustment.id.desc())):
            adjustments_by_event[adjustment.event_id].append(adjustment)

    records = []
    for key in pagination.items:
        punches = events_by_record[key]
        if not punches:
            continue
        valid = [punch for punch in punches if punch.status not in excluded]
        adjustments = [item for punch in valid for item in adjustments_by_event[punch.id]]
        clock_in = next((punch for punch in valid if punch.direction == AttendanceDirection.IN), None)
        clock_out = next((punch for punch in reversed(valid) if punch.direction == AttendanceDirection.OUT), None)
        records.append(dict(
            events=punches, staff=punches[0].staff, location=punches[0].location,
            shift=next((punch.shift for punch in punches if punch.shift), None),
            date=(clock_in or clock_out or punches[0]).effective_time,
            clock_in=clock_in, clock_out=clock_out,
            adjusted_in=next((item for item in adjustments if item.direction == AttendanceDirection.IN), None),
            adjusted_out=next((item for item in adjustments if item.direction == AttendanceDirection.OUT), None),
        ))
    return records, pagination
