# Copyright (c) 2026 Tay Yang Long. All Rights Reserved. Designed & Developed by Tay Yang Long.
from __future__ import annotations

from flask import g, current_app, jsonify, request
from itsdangerous import BadData, URLSafeTimedSerializer

from . import bp
from ..extensions import db
from ..models import AttendanceDirection, AttendanceEvent, AttendanceMethod, PunchStep, WorkLogStatus
from ..services.attendance import (
    AttendanceError,
    activate_device,
    create_event,
    decrypt_device_payload,
    encrypt_device_response,
    enroll_device,
    event_json,
    identify_account,
    identify_card,
    parse_occurred_at,
    punch_log,
    select_punch_direction,
    submit_punch_log,
    submit_reason,
    verify_device_request,
)
from ..services.scheduling import schedule_serialized


def error(exc: AttendanceError, context=None):
    db.session.rollback()
    if context is not None:
        return jsonify(encrypt_device_response(
            context, {"error": {"code": exc.code, "message": str(exc)}}, exc.status
        )), exc.status
    return jsonify({"error": {"code": exc.code, "message": str(exc)}}), exc.status


def device_request():
    body = request.get_data(cache=True)
    if current_app.config.get("ATTENDANCE_TRANSPORT_MODE") == "ENCRYPTED_HTTP":
        return decrypt_device_payload(body, path=request.path)
    return None, request.get_json(force=True) if body else {}


def success(payload: dict, context=None, status=200):
    if context is not None:
        return jsonify(encrypt_device_response(context, payload, status)), status
    return jsonify(payload), status


def punch_response(event, device, *, interactive=True):
    result = event_json(event)
    if interactive and event.punch_step in {PunchStep.DIRECTION, PunchStep.WORK_LOG}:
        result["step_token"] = URLSafeTimedSerializer(current_app.secret_key, salt="attendance-punch-step").dumps(
            [event.event_uuid, device.id, event.staff_id]
        )
        if event.punch_step == PunchStep.WORK_LOG:
            log = punch_log(event)
            result["draft"] = log.content
            result["draft_version"] = log.updated_at.isoformat()
    return result


@bp.post("/enroll")
def enroll():
    try:
        if current_app.config.get("ATTENDANCE_TRANSPORT_MODE") == "ENCRYPTED_HTTP":
            raise AttendanceError(
                "PACKAGE_REQUIRED", "加密 HTTP 模式請匯入管理員下載的註冊包。", 410
            )
        device, secret = enroll_device((request.get_json(silent=True) or {}).get("token", ""))
        return jsonify({
            "device_id": device.device_code,
            "device_name": device.name,
            "location": device.location.name,
            "secret": secret,
        })
    except AttendanceError as exc:
        return error(exc)


@bp.post("/activate")
def activate():
    context = None
    try:
        if current_app.config.get("ATTENDANCE_TRANSPORT_MODE") != "ENCRYPTED_HTTP":
            raise AttendanceError("ACTIVATION_NOT_AVAILABLE", "此傳輸模式不使用加密註冊包。", 400)
        context, payload = decrypt_device_payload(request.get_data(cache=True), path=request.path)
        activate_device(context.device, payload)
        db.session.commit()
        return success({
            "device_name": context.device.name,
            "location": context.device.location.name,
            "activated": True,
        }, context)
    except AttendanceError as exc:
        return error(exc, context)


@bp.post("/punch")
@schedule_serialized
def punch():
    context = None
    try:
        context, payload = device_request()
        device = context.device if context else verify_device_request(request.get_data(cache=True), path=request.path)
        method = AttendanceMethod(payload.get("method"))
        if not g.license.active and not (
            method == AttendanceMethod.CARD and payload.get("offline") is True
            and g.license.accepts_card(parse_occurred_at(payload.get("occurred_at", "")))
        ):
            raise AttendanceError("LICENSE_REQUIRED", "系統授權已到期 / System license expired", 403)
        payload["method"] = method.value
        if method == AttendanceMethod.CARD:
            profile, card = identify_card(payload.get("card_uid", ""))
        elif method == AttendanceMethod.ACCOUNT:
            profile = identify_account(payload.get("username", ""), payload.get("password", ""), device)
            card = None
        else:
            raise AttendanceError("INVALID_METHOD", "打卡驗證方式不正確。")
        event = create_event(device=device, profile=profile, card=card, payload=payload)
        return success(punch_response(event, device, interactive=not payload.get("offline")), context)
    except (AttendanceError, ValueError) as exc:
        if not isinstance(exc, AttendanceError):
            exc = AttendanceError("INVALID_REQUEST", "打卡資料格式錯誤。")
        return error(exc, context)


@bp.post("/events/<event_uuid>/step")
@schedule_serialized
def punch_step(event_uuid: str):
    context = None
    try:
        context, payload = device_request()
        device = context.device if context else verify_device_request(request.get_data(cache=True), path=request.path)
        event = db.session.scalar(db.select(AttendanceEvent).where(
            AttendanceEvent.event_uuid == event_uuid,
        ))
        try:
            identity = URLSafeTimedSerializer(current_app.secret_key, salt="attendance-punch-step").loads(
                str(payload.get("step_token", "")), max_age=600
            )
        except BadData:
            identity = None
        if (event is None or event.staff is None or not event.staff.user.is_active
                or identity != [event_uuid, device.id, event.staff_id] or event.location.id != device.location_id):
            raise AttendanceError("STEP_EXPIRED", "打卡操作已逾時，請至「我的出勤」繼續處理。", 403)
        if payload.get("direction") is not None:
            event = select_punch_direction(event, AttendanceDirection(payload["direction"]))
        elif event.direction == AttendanceDirection.OUT and event.punch_step in {PunchStep.WORK_LOG, PunchStep.COMPLETE}:
            if event.punch_step == PunchStep.WORK_LOG:
                log = punch_log(event)
                if not log or log.status != WorkLogStatus.DRAFT:
                    raise AttendanceError("LOG_NOT_EDITABLE", "此工作日誌目前無法提交。", 409)
                if payload.get("draft_version") != log.updated_at.isoformat():
                    raise AttendanceError("DRAFT_CHANGED", "草稿已在其他頁面更新，請至「我的工作日誌」確認後送出。", 409)
                content = payload.get("content")
                if not isinstance(content, str):
                    raise AttendanceError("WORK_LOG_REQUIRED", "請輸入工作日誌。")
                log.content = content.strip()
                submit_punch_log(log, actor_user_id=event.staff.user_id)
        else:
            raise AttendanceError("STEP_NOT_ALLOWED", "此打卡目前無法提交日誌。", 409)
        db.session.commit()
        return success(punch_response(event, device), context)
    except (ValueError, PermissionError) as exc:
        if not isinstance(exc, AttendanceError):
            exc = AttendanceError("INVALID_STEP", str(exc))
        return error(exc, context)


@bp.post("/events/<event_uuid>/reason")
def reason(event_uuid: str):
    context = None
    try:
        context, payload = device_request()
        device = context.device if context else verify_device_request(request.get_data(cache=True), path=request.path)
        event = db.session.scalar(
            db.select(AttendanceEvent).where(
                AttendanceEvent.event_uuid == event_uuid,
                AttendanceEvent.device_id == device.id,
            )
        )
        if event is None:
            raise AttendanceError("EVENT_NOT_FOUND", "找不到打卡紀錄。", 404)
        submit_reason(
            event,
            category=payload.get("category", "其他"),
            reason=payload.get("reason", ""),
            claimed_arrival=payload.get("claimed_arrival_at"),
        )
        return success({"message": "事由已送交管理員確認。", "status": event.status.value}, context)
    except AttendanceError as exc:
        return error(exc, context)


@bp.route("/health", methods=["GET", "POST"])
def health():
    context = None
    try:
        context, _payload = device_request()
        device = context.device if context else verify_device_request(request.get_data(cache=True), path=request.path)
        payload = _payload if context else request.get_json(silent=True)
        counts = payload.get("queue") if isinstance(payload, dict) else None
        if isinstance(counts, dict) and all(type(counts.get(key)) is int and 0 <= counts[key] <= 2147483647
                                            for key in ("pending", "rejected", "unreadable")):
            device.queue_status = {key: counts[key] for key in ("pending", "rejected", "unreadable")}
        db.session.commit()
        return success({"status": "ok", "device": device.device_code, "device_name": device.name, "location": device.location.name}, context)
    except AttendanceError as exc:
        return error(exc, context)
