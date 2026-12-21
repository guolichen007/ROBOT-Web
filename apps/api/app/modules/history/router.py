from __future__ import annotations

import csv
import io
import math
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.core.audit import write_audit
from app.core.audit_archive import (
    classify_audit_risk,
    compress_audit_logs,
    enrich_audit_row,
    get_archive_entry_and_path,
    list_archives,
    preview_archive_records,
    purge_expired_archives,
    save_retention_policy,
)
from app.core.dependencies import AuthContext, CurrentAuth, DbSession, request_meta
from app.core.events import get_redis
from app.core.scope import alarm_scope_clause, scoped_robot_ids, task_scope_clause
from app.core.serialization import serialize_model
from app.db.models import (
    AuditLog,
    Command,
    FireEvent,
    PatrolPlan,
    PatrolSchedule,
    PatrolScheduleOccurrence,
    Robot,
    SensorSample,
    Task,
    TelemetrySample,
    User,
)
from app.modules.robots.router import find_robot

router = APIRouter(prefix="/api/v1/history", tags=["history"])

EXPORT_MAX_ROWS = 10_000
# WEB-R1-MIN 导出授权：每类记录导出所需权限（与页面查看权限一致或更严）。
EXPORT_PERMISSIONS = {
    "tasks": "robot.read",
    "plan-previews": "robot.read",
    "alarms": "alarm.read",
    "operations": "audit.read",
    "audit": "audit.read",
}
# 导出额外要求：普通 viewer 只能查看，不能导出（导出需具备业务操作或审计权限）。
EXPORT_EXTRA = {"patrol.create", "alarm.ack", "audit.read"}


def range_filter(query, column, start: datetime | None, end: datetime | None):
    if start:
        query = query.where(column >= start)
    if end:
        query = query.where(column <= end)
    return query


def _require(auth: AuthContext, permission: str) -> None:
    if permission not in auth.permissions:
        raise HTTPException(403, f"缺少 {permission}")


def _names(db) -> tuple[dict[str, str], dict[str, str]]:
    robots = {r.id: r.vehicle_id for r in db.scalars(select(Robot)).all()}
    users = {u.id: u.display_name for u in db.scalars(select(User)).all()}
    return robots, users


@router.get("/telemetry")
def telemetry(
    db: DbSession,
    auth: CurrentAuth,
    robot_id: str,
    start: datetime | None = None,
    end: datetime | None = None,
    limit: int = 5000,
) -> list[dict]:
    _require(auth, "robot.read")
    robot = find_robot(db, robot_id, auth)
    query = select(TelemetrySample).where(TelemetrySample.robot_id == robot.id)
    query = (
        range_filter(query, TelemetrySample.server_received_at, start, end)
        .order_by(TelemetrySample.server_received_at)
        .limit(min(limit, 20000))
    )
    return [serialize_model(x) for x in db.scalars(query).all()]


@router.get("/sensors")
def sensors(
    db: DbSession,
    auth: CurrentAuth,
    robot_id: str,
    start: datetime | None = None,
    end: datetime | None = None,
    limit: int = 5000,
) -> list[dict]:
    _require(auth, "robot.read")
    robot = find_robot(db, robot_id, auth)
    query = select(SensorSample).where(SensorSample.robot_id == robot.id)
    query = (
        range_filter(query, SensorSample.server_received_at, start, end)
        .order_by(SensorSample.server_received_at)
        .limit(min(limit, 20000))
    )
    return [serialize_model(x) for x in db.scalars(query).all()]


def task_rows(
    db,
    auth: AuthContext,
    *,
    robot_id: str | None,
    status: str | None,
    type_: str | None,
    start: datetime | None,
    end: datetime | None,
    limit: int,
) -> list[dict[str, Any]]:
    _require(auth, "robot.read")
    query = select(Task).order_by(Task.created_at.desc())
    clause = task_scope_clause(db, auth)
    if clause is not None:
        query = query.where(clause)
    if robot_id:
        query = query.where(Task.robot_id == find_robot(db, robot_id, auth).id)
    if status:
        query = query.where(Task.status == status)
    if type_:
        query = query.where(Task.type == type_)
    query = range_filter(query, Task.created_at, start, end).limit(min(limit, EXPORT_MAX_ROWS))
    robots, users = _names(db)
    rows = []
    for task in db.scalars(query).all():
        item = serialize_model(task)
        item["robot_vehicle_id"] = robots.get(task.robot_id)
        item["created_by_name"] = users.get(task.created_by)
        item["source"] = (task.parameters_json or {}).get("source")
        rows.append(item)
    return rows


def plan_preview_rows(
    db,
    auth: AuthContext,
    *,
    robot_id: str | None,
    start: datetime | None,
    end: datetime | None,
    limit: int,
) -> list[dict[str, Any]]:
    _require(auth, "robot.read")
    query = (
        select(PatrolScheduleOccurrence, PatrolSchedule, PatrolPlan)
        .join(PatrolSchedule, PatrolSchedule.id == PatrolScheduleOccurrence.schedule_id)
        .join(PatrolPlan, PatrolPlan.id == PatrolSchedule.patrol_plan_id)
        .order_by(PatrolScheduleOccurrence.created_at.desc())
    )
    visible = scoped_robot_ids(db, auth)
    if visible is not None:
        query = query.where(PatrolPlan.robot_id.in_(visible or {""}))
    if robot_id:
        query = query.where(PatrolPlan.robot_id == find_robot(db, robot_id, auth).id)
    query = range_filter(query, PatrolScheduleOccurrence.scheduled_for, start, end).limit(
        min(limit, EXPORT_MAX_ROWS)
    )
    robots, _ = _names(db)
    return [
        {
            "id": occurrence.id,
            "plan_id": plan.id,
            "plan_code": plan.code,
            "plan_name": plan.name,
            "execution_mode": plan.execution_mode,
            "robot_vehicle_id": robots.get(plan.robot_id),
            "scheduled_for": occurrence.scheduled_for.isoformat(),
            "state": occurrence.state,
            "reason_code": occurrence.reason_code,
            "task_id": occurrence.task_id,
            "created_at": occurrence.created_at.isoformat() if occurrence.created_at else None,
        }
        for occurrence, _schedule, plan in db.execute(query).all()
    ]


def alarm_rows(
    db,
    auth: AuthContext,
    *,
    robot_id: str | None,
    state: str | None,
    start: datetime | None,
    end: datetime | None,
    limit: int,
) -> list[dict[str, Any]]:
    _require(auth, "alarm.read")
    query = select(FireEvent).order_by(FireEvent.last_seen_at.desc())
    clause = alarm_scope_clause(db, auth)
    if clause is not None:
        query = query.where(clause)
    if robot_id:
        query = query.where(FireEvent.robot_id == find_robot(db, robot_id, auth).id)
    if state:
        query = query.where(FireEvent.state == state)
    query = range_filter(query, FireEvent.last_seen_at, start, end).limit(
        min(limit, EXPORT_MAX_ROWS)
    )
    robots, users = _names(db)
    rows = []
    for alarm in db.scalars(query).all():
        item = serialize_model(alarm)
        item["robot_vehicle_id"] = robots.get(alarm.robot_id or "")
        item["ack_by_name"] = users.get(alarm.ack_by or "")
        rows.append(item)
    return rows


def audit_scope_filters(db, auth: AuthContext) -> list:
    """P1-02 审计范围：持 settings.manage 的管理员看全部；其他 audit.read 账号只看
    (a) 本站点车辆关联的记录，(b) 自己本人的操作记录。
    robot_id 为空的全局人员 / 认证 / 导出审计（他人的 USER_* / AUTH_* 等）不再放行。"""
    visible = scoped_robot_ids(db, auth)
    if visible is None:
        return []
    ent_id = getattr(auth, "enterprise_id", None)
    if ent_id and "user.manage" in auth.permissions:
        ent_user_ids = set(
            db.scalars(select(User.id).where(User.enterprise_id == ent_id)).all()
        )
        return [
            AuditLog.robot_id.in_(visible or {""})
            | AuditLog.user_id.in_(ent_user_ids or {auth.user.id})
        ]
    return [AuditLog.robot_id.in_(visible or {""}) | (AuditLog.user_id == auth.user.id)]


OPERATION_PREFIXES = ("USER_", "AUTH_", "PATROL_PLAN", "ALARM_", "TASK_", "EXPORT_")


def audit_rows(
    db,
    auth: AuthContext,
    *,
    operations_only: bool,
    user_id: str | None,
    robot_id: str | None,
    action: str | None,
    result: str | None,
    risk_level: str | None = None,
    dangerous_only: bool = False,
    start: datetime | None,
    end: datetime | None,
    limit: int,
) -> list[dict[str, Any]]:
    _require(auth, "audit.read")
    query = select(AuditLog).order_by(AuditLog.created_at.desc())
    if operations_only:
        query = query.where(AuditLog.actor_type == "USER")
    if user_id:
        query = query.where(AuditLog.user_id == user_id)
    if robot_id:
        query = query.where(AuditLog.robot_id == find_robot(db, robot_id, auth).id)
    action_q = (action or "").strip()
    is_ascii_code_filter = bool(action_q) and action_q.isascii() and " " not in action_q
    if is_ascii_code_filter:
        query = query.where(AuditLog.action.ilike(f"%{action_q}%"))
    if result:
        query = query.where(AuditLog.result == result)
    query = query.where(*audit_scope_filters(db, auth))
    need_post_filter = bool(risk_level or dangerous_only or (action_q and not is_ascii_code_filter))
    fetch_limit = min(max(limit * 3 if need_post_filter else limit, limit), EXPORT_MAX_ROWS)
    query = range_filter(query, AuditLog.created_at, start, end).limit(fetch_limit)
    robots, users = _names(db)
    want_risk = (risk_level or "").upper()
    action_q_lower = action_q.lower()
    rows = []
    for log in db.scalars(query).all():
        item = enrich_audit_row(log, users=users, robots=robots)
        if dangerous_only and not item["is_dangerous"]:
            continue
        if want_risk and item["risk_level"] != want_risk:
            continue
        if action_q and not is_ascii_code_filter:
            haystack = " ".join(
                [
                    str(item.get("action") or ""),
                    str(item.get("button_label") or ""),
                    str(item.get("user_name") or ""),
                    str(item.get("robot_vehicle_id") or ""),
                    str((item.get("after_json") or {}).get("reason") or ""),
                ]
            ).lower()
            if action_q_lower not in haystack:
                continue
        rows.append(item)
        if len(rows) >= min(limit, EXPORT_MAX_ROWS):
            break
    return rows


@router.get("/tasks")
def tasks(
    db: DbSession,
    auth: CurrentAuth,
    robot_id: str | None = None,
    status: str | None = None,
    type: str | None = None,
    start: datetime | None = None,
    end: datetime | None = None,
    limit: int = 1000,
) -> list[dict]:
    return task_rows(
        db, auth, robot_id=robot_id, status=status, type_=type, start=start, end=end, limit=limit
    )


@router.get("/plan-previews")
def plan_previews(
    db: DbSession,
    auth: CurrentAuth,
    robot_id: str | None = None,
    start: datetime | None = None,
    end: datetime | None = None,
    limit: int = 1000,
) -> list[dict]:
    return plan_preview_rows(db, auth, robot_id=robot_id, start=start, end=end, limit=limit)


@router.get("/commands")
def commands(
    db: DbSession,
    auth: CurrentAuth,
    robot_id: str | None = None,
    start: datetime | None = None,
    end: datetime | None = None,
    limit: int = 1000,
) -> list[dict]:
    _require(auth, "robot.read")
    query = select(Command).order_by(Command.issued_at.desc())
    visible = scoped_robot_ids(db, auth)
    if visible is not None:
        query = query.where(Command.robot_id.in_(visible or {""}))
    if robot_id:
        query = query.where(Command.robot_id == find_robot(db, robot_id, auth).id)
    query = range_filter(query, Command.issued_at, start, end).limit(min(limit, EXPORT_MAX_ROWS))
    robots, users = _names(db)
    rows = []
    for cmd in db.scalars(query).all():
        item = serialize_model(cmd)
        item["robot_vehicle_id"] = robots.get(cmd.robot_id)
        item["issued_by_name"] = users.get(cmd.issued_by)
        if cmd.ack_at and cmd.issued_at:
            item["ack_latency_ms"] = max(0, int((cmd.ack_at - cmd.issued_at).total_seconds() * 1000))
        else:
            item["ack_latency_ms"] = None
        rows.append(item)
    return rows


def _downsample(items: list[Any], max_points: int) -> list[Any]:
    if len(items) <= max_points:
        return items
    step = (len(items) - 1) / float(max_points - 1)
    return [items[min(len(items) - 1, int(round(i * step)))] for i in range(max_points)]


def _safe_iso(dt: datetime | None) -> str | None:
    return dt.isoformat() if dt else None


def _latency_ms(src: datetime | None, dst: datetime | None) -> int | None:
    if not src or not dst:
        return None
    val = int((dst - src).total_seconds() * 1000)
    # 过滤时钟未同步产生的极端负值/超大异常值
    if val < -60_000 or val > 600_000:
        return None
    return max(0, val)


@router.get("/analytics/overview")
def analytics_overview(
    db: DbSession,
    auth: CurrentAuth,
    robot_id: str | None = None,
    days: int = 7,
) -> dict[str, Any]:
    """回传数据梳理与运行分析总览（融合时空会话切片 + 通道治理 + 因果证据账本）。"""
    _require(auth, "robot.read")
    window_days = max(1, min(int(days or 7), 90))
    now_dt = datetime.now(UTC)
    since = now_dt - timedelta(days=window_days)

    robots_map, users_map = _names(db)
    target_robot: Robot | None = None
    if robot_id:
        target_robot = find_robot(db, robot_id, auth)
    else:
        visible = scoped_robot_ids(db, auth)
        q_robot = select(Robot).order_by(Robot.vehicle_id)
        if visible is not None:
            q_robot = q_robot.where(Robot.id.in_(visible or {""}))
        target_robot = db.scalars(q_robot).first()

    # 1) 遥测样本（按时间升序，用于里程、速度、定位率、会话切片与曲线）
    telemetry_rows: list[TelemetrySample] = []
    sensor_rows: list[SensorSample] = []
    if target_robot is not None:
        telemetry_rows = list(
            db.scalars(
                select(TelemetrySample)
                .where(
                    TelemetrySample.robot_id == target_robot.id,
                    TelemetrySample.server_received_at >= since,
                )
                .order_by(TelemetrySample.server_received_at.desc())
                .limit(6000)
            ).all()
        )
        telemetry_rows.reverse()

        sensor_rows = list(
            db.scalars(
                select(SensorSample)
                .where(
                    SensorSample.robot_id == target_robot.id,
                    SensorSample.server_received_at >= since,
                )
                .order_by(SensorSample.server_received_at.desc())
                .limit(4000)
            ).all()
        )
        sensor_rows.reverse()

    # 2) 命令、任务、告警、操作日志（同时间窗 & 同权限范围）
    cmd_q = select(Command).where(Command.issued_at >= since).order_by(Command.issued_at.desc()).limit(1000)
    visible = scoped_robot_ids(db, auth)
    if visible is not None:
        cmd_q = cmd_q.where(Command.robot_id.in_(visible or {""}))
    if target_robot is not None:
        cmd_q = cmd_q.where(Command.robot_id == target_robot.id)
    cmd_list = list(db.scalars(cmd_q).all())

    task_list = task_rows(
        db,
        auth,
        robot_id=target_robot.vehicle_id if target_robot else None,
        status=None,
        type_=None,
        start=since,
        end=None,
        limit=500,
    )

    alarm_list: list[dict[str, Any]] = []
    if "alarm.read" in auth.permissions:
        alarm_list = alarm_rows(
            db,
            auth,
            robot_id=target_robot.vehicle_id if target_robot else None,
            state=None,
            start=since,
            end=None,
            limit=300,
        )

    op_list: list[dict[str, Any]] = []
    if "audit.read" in auth.permissions:
        op_list = audit_rows(
            db,
            auth,
            operations_only=True,
            user_id=None,
            robot_id=target_robot.vehicle_id if target_robot else None,
            action=None,
            result=None,
            start=since,
            end=None,
            limit=400,
        )

    # 3) 计算里程、速度、定位有效率、延迟，并按 boot_id + 10 分钟停机空窗自动切分运行段
    total_distance = 0.0
    max_speed = 0.0
    speeds: list[float] = []
    loc_ok = 0
    batteries: list[float] = []
    telemetry_latencies: list[int] = []
    sessions_list: list[dict[str, Any]] = []
    current_sess: dict[str, Any] | None = None
    sample_meta: list[tuple[TelemetrySample, str, float | None]] = []

    prev_sample: TelemetrySample | None = None
    trip_idx = 0
    for s in telemetry_rows:
        bid = s.boot_id or "default"
        gap_sec = (
            (s.server_received_at - prev_sample.server_received_at).total_seconds()
            if prev_sample is not None
            else 0.0
        )
        need_new_trip = (
            current_sess is None
            or prev_sample is None
            or prev_sample.boot_id != s.boot_id
            or gap_sec > 600.0
        )
        if need_new_trip:
            trip_idx += 1
            sid = f"{bid[:8]}#{trip_idx}"
            current_sess = {
                "session_id": sid,
                "boot_id": bid,
                "start_at": s.server_received_at,
                "end_at": s.server_received_at,
                "sample_count": 0,
                "loc_ok_count": 0,
                "distance_m": 0.0,
                "map_version": s.map_version,
                "min_battery": None,
                "max_battery": None,
                "max_smoke": None,
                "max_top_ir": None,
                "command_count": 0,
            }
            sessions_list.append(current_sess)

        assert current_sess is not None
        current_sess["end_at"] = s.server_received_at
        current_sess["sample_count"] += 1
        if s.map_version:
            current_sess["map_version"] = s.map_version

        loc_str = str(s.localization_status or "").upper()
        if loc_str in ("OK", "GOOD", "VALID", "VALID_SOURCE"):
            loc_ok += 1
            current_sess["loc_ok_count"] += 1

        if s.battery is not None:
            bval = float(s.battery)
            batteries.append(bval)
            current_sess["min_battery"] = bval if current_sess["min_battery"] is None else min(current_sess["min_battery"], bval)
            current_sess["max_battery"] = bval if current_sess["max_battery"] is None else max(current_sess["max_battery"], bval)

        lat = _latency_ms(s.source_timestamp, s.server_received_at)
        if lat is not None:
            telemetry_latencies.append(lat)

        step_speed: float | None = abs(float(s.linear_speed)) if s.linear_speed is not None else None
        if prev_sample is not None and not need_new_trip:
            dt_sec = gap_sec
            step_dist = math.hypot(float(s.x) - float(prev_sample.x), float(s.y) - float(prev_sample.y))
            # 过滤单步 >10m 的定位跳变毛刺，保留真实行驶位移
            if 0.02 <= step_dist <= 10.0 and 0.0 < dt_sec <= 15.0:
                total_distance += step_dist
                current_sess["distance_m"] += step_dist
                if step_speed is None:
                    step_speed = min(step_dist / dt_sec, 5.0)
            elif step_speed is None and 0.0 < dt_sec <= 15.0 and step_dist < 0.02:
                step_speed = 0.0
        if step_speed is not None:
            speeds.append(step_speed)
            if step_speed > max_speed:
                max_speed = step_speed
        sample_meta.append((s, current_sess["session_id"], step_speed))
        prev_sample = s

    # 传感器与整车状态体征提取（包含 payload_json 中的电池电压/电流/温度、5G信号、底盘模式、遇障停车、舵轮故障）
    smokes: list[float] = []
    top_irs: list[float] = []
    voltages: list[float] = []
    signals: list[float] = []
    battery_temps: list[float] = []
    sensor_latencies: list[int] = []
    latest_cellular_rat: str | None = None
    latest_chassis_mode: str | None = None
    obstacle_stop_events = 0
    rear_obstacle_events = 0
    wheel_fault_events = 0
    rosbridge_drop_events = 0
    prev_path_stop = False
    prev_rear_obs = False
    prev_rosbridge_ok: bool | None = None

    def _find_session_for_ts(ts: datetime) -> dict[str, Any] | None:
        for sess in sessions_list:
            if sess["start_at"] - timedelta(seconds=30) <= ts <= sess["end_at"] + timedelta(seconds=30):
                return sess
        return None

    for ss in sensor_rows:
        payload = ss.payload_json if isinstance(ss.payload_json, dict) else {}
        rstat = payload.get("robot_status") if isinstance(payload.get("robot_status"), dict) else {}
        binfo = payload.get("battery_info") if isinstance(payload.get("battery_info"), dict) else {}
        sstat = payload.get("smog_status") if isinstance(payload.get("smog_status"), dict) else {}

        smoke_val = ss.smoke
        if smoke_val is None and isinstance(sstat.get("raw_value"), (int, float)):
            smoke_val = float(sstat["raw_value"])
        if smoke_val is not None:
            smokes.append(float(smoke_val))

        ir_val = ss.top_ir_max
        if ir_val is None and isinstance(rstat.get("thermal_max_temp"), (int, float)):
            ir_val = float(rstat["thermal_max_temp"])
        if ir_val is not None:
            top_irs.append(float(ir_val))

        volt = binfo.get("battery_voltage") if isinstance(binfo.get("battery_voltage"), (int, float)) else rstat.get("battery_voltage")
        if isinstance(volt, (int, float)):
            voltages.append(float(volt))

        sig = rstat.get("signal_percent")
        if isinstance(sig, (int, float)):
            signals.append(float(sig))

        btemp = binfo.get("battery_temperature")
        if isinstance(btemp, (int, float)):
            battery_temps.append(float(btemp))

        if isinstance(rstat.get("cellular_rat"), str) and rstat["cellular_rat"]:
            latest_cellular_rat = str(rstat["cellular_rat"]).upper()
        if isinstance(rstat.get("chassis_mode_str"), str) and rstat["chassis_mode_str"]:
            latest_chassis_mode = str(rstat["chassis_mode_str"])

        cur_stop = bool(rstat.get("path_stop_state"))
        if cur_stop and not prev_path_stop:
            obstacle_stop_events += 1
        prev_path_stop = cur_stop

        cur_rear = isinstance(rstat.get("rear_obstacle_distance"), (int, float))
        if cur_rear and not prev_rear_obs:
            rear_obstacle_events += 1
        prev_rear_obs = cur_rear

        wfaults = rstat.get("wheel_faults")
        if isinstance(wfaults, list) and any(int(v or 0) != 0 for v in wfaults):
            wheel_fault_events += 1

        if "rosbridge_connected" in rstat:
            cur_rb = bool(rstat.get("rosbridge_connected"))
            if prev_rosbridge_ok is True and not cur_rb:
                rosbridge_drop_events += 1
            prev_rosbridge_ok = cur_rb

        lat = _latency_ms(ss.source_timestamp, ss.server_received_at)
        if lat is not None:
            sensor_latencies.append(lat)
        sess = _find_session_for_ts(ss.server_received_at)
        if sess is not None:
            if smoke_val is not None:
                sess["max_smoke"] = max(float(smoke_val), sess["max_smoke"]) if sess["max_smoke"] is not None else float(smoke_val)
            if ir_val is not None:
                sess["max_top_ir"] = max(float(ir_val), sess["max_top_ir"]) if sess["max_top_ir"] is not None else float(ir_val)

    # 命令统计 + 分类效能（兼容 ACK_ACCEPTED / ACK_REJECTED / SUCCEEDED 等全生命周期状态）
    cmd_succeeded = 0
    cmd_failed = 0
    cmd_ack_latencies: list[int] = []
    cmd_breakdown_map: dict[str, dict[str, Any]] = {}
    for c in cmd_list:
        st = str(c.lifecycle_status or "").upper()
        ack_st = str(c.ack_status or "").upper()
        is_fail = st in ("FAILED", "REJECTED", "ACK_REJECTED", "EXPIRED", "CANCELLED") or ack_st in ("REJECTED", "FAILED", "ERROR")
        is_ok = (not is_fail) and (
            st in ("SUCCEEDED", "ACKNOWLEDGED", "ACK_ACCEPTED", "COMPLETED")
            or ack_st in ("ACCEPTED", "OK", "SUCCEEDED")
        )
        if is_ok:
            cmd_succeeded += 1
        elif is_fail:
            cmd_failed += 1
        ack_ms = _latency_ms(c.issued_at, c.ack_at)
        if ack_ms is not None:
            cmd_ack_latencies.append(ack_ms)

        bucket = cmd_breakdown_map.setdefault(
            c.cmd,
            {"cmd": c.cmd, "total": 0, "succeeded": 0, "failed": 0, "ack_ms_list": []},
        )
        bucket["total"] += 1
        if is_ok:
            bucket["succeeded"] += 1
        elif is_fail:
            bucket["failed"] += 1
        if ack_ms is not None:
            bucket["ack_ms_list"].append(ack_ms)

        sess = _find_session_for_ts(c.issued_at)
        if sess is not None:
            sess["command_count"] += 1

    command_breakdown = []
    for b in sorted(cmd_breakdown_map.values(), key=lambda x: x["total"], reverse=True)[:12]:
        avg_ms = int(sum(b["ack_ms_list"]) / len(b["ack_ms_list"])) if b["ack_ms_list"] else None
        command_breakdown.append(
            {
                "cmd": b["cmd"],
                "total": b["total"],
                "succeeded": b["succeeded"],
                "failed": b["failed"],
                "success_pct": round(b["succeeded"] * 100.0 / b["total"], 1) if b["total"] else 0.0,
                "avg_ack_ms": avg_ms,
            }
        )

    # 任务统计
    task_succeeded = sum(1 for t in task_list if str(t.get("status") or "").upper() == "SUCCEEDED")
    task_failed = sum(1 for t in task_list if str(t.get("status") or "").upper() in ("FAILED", "CANCELLED"))

    # 4) 回传通道状态（安全空值处理，杜绝 max() 空列表异常）
    tel_count = len(telemetry_rows)
    loc_pct = round(loc_ok * 100.0 / tel_count, 1) if tel_count else 0.0
    bat_pct = round(len(batteries) * 100.0 / tel_count, 1) if tel_count else 0.0
    cmd_pct = round(cmd_succeeded * 100.0 / len(cmd_list), 1) if cmd_list else 0.0
    task_pct = round(task_succeeded * 100.0 / len(task_list), 1) if task_list else 0.0
    dangerous_ops = sum(1 for o in op_list if o.get("is_dangerous"))

    sensor_parts: list[str] = []
    if smokes:
        sensor_parts.append(f"烟雾峰值 {max(smokes):.1f}")
    if top_irs:
        sensor_parts.append(f"红外最高 {max(top_irs):.1f}°C")
    else:
        sensor_parts.append("红外测温未上报")
    if voltages:
        sensor_parts.append(f"电压 {voltages[-1]:.1f}V")
    if signals:
        sensor_parts.append(f"{latest_cellular_rat or '5G'} 信号 {signals[-1]:.0f}%")
    sensor_summary = " · ".join(sensor_parts) if sensor_rows else "当前时段无传感记录"

    channels = [
        {
            "key": "telemetry",
            "name": "位姿与底盘遥测",
            "source_table": "telemetry_samples",
            "count": tel_count,
            "latest_at": _safe_iso(telemetry_rows[-1].server_received_at) if telemetry_rows else None,
            "avg_latency_ms": int(sum(telemetry_latencies) / len(telemetry_latencies)) if telemetry_latencies else None,
            "completeness_pct": loc_pct,
            "status": "HEALTHY" if tel_count > 0 and loc_pct >= 80 else ("DEGRADED" if tel_count > 0 else "EMPTY"),
            "summary": f"定位有效 {loc_pct}% · 电量覆盖 {bat_pct}% · 里程 {total_distance:.1f} m" if tel_count else "当前时段无位姿记录",
        },
        {
            "key": "sensors",
            "name": "传感与整车状态",
            "source_table": "sensor_samples",
            "count": len(sensor_rows),
            "latest_at": _safe_iso(sensor_rows[-1].server_received_at) if sensor_rows else None,
            "avg_latency_ms": int(sum(sensor_latencies) / len(sensor_latencies)) if sensor_latencies else None,
            "completeness_pct": round(len(voltages) * 100.0 / len(sensor_rows), 1) if (sensor_rows and voltages) else (round(len(smokes) * 100.0 / len(sensor_rows), 1) if sensor_rows else 0.0),
            "status": "HEALTHY" if sensor_rows else "EMPTY",
            "summary": sensor_summary,
        },
        {
            "key": "commands",
            "name": "控制指令与回执",
            "source_table": "commands",
            "count": len(cmd_list),
            "latest_at": _safe_iso(cmd_list[0].issued_at) if cmd_list else None,
            "avg_latency_ms": int(sum(cmd_ack_latencies) / len(cmd_ack_latencies)) if cmd_ack_latencies else None,
            "completeness_pct": cmd_pct,
            "status": "HEALTHY" if cmd_list and cmd_pct >= 80 else ("DEGRADED" if cmd_list else "EMPTY"),
            "summary": f"接收/成功 {cmd_succeeded} · 拒绝/失败 {cmd_failed}" if cmd_list else "当前时段无指令记录",
        },
        {
            "key": "tasks",
            "name": "任务调度记录",
            "source_table": "tasks",
            "count": len(task_list),
            "latest_at": task_list[0].get("created_at") if task_list else None,
            "avg_latency_ms": None,
            "completeness_pct": task_pct,
            "status": "HEALTHY" if task_list and task_pct >= 70 else ("DEGRADED" if task_list else "EMPTY"),
            "summary": f"完成 {task_succeeded} · 异常/取消 {task_failed}" if task_list else "当前时段无任务记录（实时控制走指令通道）",
        },
        {
            "key": "alarms",
            "name": "火情与告警事件",
            "source_table": "fire_events",
            "count": len(alarm_list),
            "latest_at": alarm_list[0].get("last_seen_at") if alarm_list else None,
            "avg_latency_ms": None,
            "completeness_pct": 100.0 if alarm_list else 0.0,
            "status": "HEALTHY" if alarm_list else "EMPTY",
            "summary": f"共 {len(alarm_list)} 条告警" if alarm_list else "当前时段无告警事件",
        },
        {
            "key": "operations",
            "name": "操作日志",
            "source_table": "audit_logs",
            "count": len(op_list),
            "latest_at": op_list[0].get("created_at") if op_list else None,
            "avg_latency_ms": None,
            "completeness_pct": 100.0 if op_list else 0.0,
            "status": "HEALTHY" if op_list else "EMPTY",
            "summary": f"操作 {len(op_list)} 次 · 高危/危险 {dangerous_ops} 次" if op_list else "当前时段无操作记录",
        },
    ]

    # 5) 运行分段列表（按结束时间倒序）
    sessions = []
    for sess in sorted(sessions_list, key=lambda x: x["end_at"], reverse=True)[:30]:
        dur = max(0, int((sess["end_at"] - sess["start_at"]).total_seconds()))
        s_cnt = sess["sample_count"]
        sessions.append(
            {
                "session_id": sess["session_id"],
                "boot_id": sess["boot_id"],
                "start_at": _safe_iso(sess["start_at"]),
                "end_at": _safe_iso(sess["end_at"]),
                "duration_sec": dur,
                "sample_count": s_cnt,
                "distance_m": round(sess["distance_m"], 2),
                "localization_ok_pct": round(sess["loc_ok_count"] * 100.0 / s_cnt, 1) if s_cnt else 0.0,
                "min_battery": round(sess["min_battery"], 1) if sess["min_battery"] is not None else None,
                "max_battery": round(sess["max_battery"], 1) if sess["max_battery"] is not None else None,
                "map_version": sess["map_version"] or "—",
                "max_smoke": round(sess["max_smoke"], 2) if sess["max_smoke"] is not None else None,
                "max_top_ir": round(sess["max_top_ir"], 1) if sess["max_top_ir"] is not None else None,
                "command_count": sess["command_count"],
            }
        )

    # 6) 统一因果证据时间线（REA Evidence Ledger 模式：人操作 -> 下发指令 -> 任务推进 -> 告警）
    timeline: list[dict[str, Any]] = []
    for op in op_list[:80]:
        timeline.append(
            {
                "occurred_at": op.get("created_at"),
                "kind": "OPERATION",
                "code": op.get("action") or "",
                "button_label": op.get("button_label") or "",
                "status": op.get("result") or "SUCCESS",
                "risk_level": op.get("risk_level") or "INFO",
                "actor": op.get("user_name") or "系统",
                "vehicle_id": op.get("robot_vehicle_id") or (target_robot.vehicle_id if target_robot else ""),
                "latency_ms": None,
                "reason": (op.get("after_json") or {}).get("reason") or "",
                "evidence": {
                    "source": "audit_logs",
                    "id": op.get("id"),
                    "ip": op.get("ip"),
                    "confirmation_state": op.get("confirmation_state"),
                    "after": op.get("after_json"),
                },
            }
        )
    for c in cmd_list[:80]:
        ack_ms = _latency_ms(c.issued_at, c.ack_at)
        timeline.append(
            {
                "occurred_at": _safe_iso(c.issued_at),
                "kind": "COMMAND",
                "code": c.cmd,
                "button_label": "",
                "status": c.ack_status or c.lifecycle_status,
                "risk_level": "WARNING" if str(c.lifecycle_status or "").upper() in ("FAILED", "REJECTED", "EXPIRED") else "INFO",
                "actor": users_map.get(c.issued_by) or "系统",
                "vehicle_id": robots_map.get(c.robot_id) or "",
                "latency_ms": ack_ms,
                "reason": c.ack_reason or "",
                "evidence": {
                    "source": "commands",
                    "command_id": c.command_id,
                    "lifecycle_status": c.lifecycle_status,
                    "ack_status": c.ack_status,
                    "ack_reason": c.ack_reason,
                    "payload": c.payload_json,
                },
            }
        )
    for t in task_list[:60]:
        timeline.append(
            {
                "occurred_at": t.get("created_at"),
                "kind": "TASK",
                "code": t.get("type") or "",
                "button_label": t.get("task_code") or "",
                "status": t.get("status") or "",
                "risk_level": "WARNING" if str(t.get("status") or "").upper() == "FAILED" else "INFO",
                "actor": t.get("created_by_name") or "系统",
                "vehicle_id": t.get("robot_vehicle_id") or "",
                "latency_ms": None,
                "reason": t.get("failure_message") or t.get("failure_code") or "",
                "evidence": {
                    "source": "tasks",
                    "task_code": t.get("task_code"),
                    "phase": t.get("phase"),
                    "progress": t.get("progress"),
                    "failure_code": t.get("failure_code"),
                },
            }
        )
    for al in alarm_list[:40]:
        timeline.append(
            {
                "occurred_at": al.get("last_seen_at") or al.get("first_seen_at"),
                "kind": "ALARM",
                "code": al.get("fire_type") or "unknown",
                "button_label": al.get("reported_slot_code") or al.get("event_code") or "",
                "status": al.get("state") or "NEW",
                "risk_level": "CRITICAL" if str(al.get("severity") or "").upper() in ("CRITICAL", "HIGH") else "DANGEROUS",
                "actor": al.get("ack_by_name") or "车端自动上报",
                "vehicle_id": al.get("robot_vehicle_id") or "",
                "latency_ms": None,
                "reason": al.get("note") or "",
                "evidence": {
                    "source": "fire_events",
                    "event_code": al.get("event_code"),
                    "severity": al.get("severity"),
                    "location_state": al.get("location_state"),
                    "reported_slot_code": al.get("reported_slot_code"),
                },
            }
        )

    timeline.sort(key=lambda x: str(x.get("occurred_at") or ""), reverse=True)
    timeline = timeline[:120]

    # 7) 升序降采样时序（包含推算速度、session_id 与 payload_json 提取的电压/5G信号/电池温度）
    sampled_tel = _downsample(sample_meta, 400)
    series = [
        {
            "ts": _safe_iso(s.server_received_at),
            "x": round(float(s.x), 3),
            "y": round(float(s.y), 3),
            "theta_deg": round(math.degrees(float(s.theta)), 1),
            "speed": round(float(spd), 2) if spd is not None else 0.0,
            "battery": round(float(s.battery), 1) if s.battery is not None else None,
            "localization_status": s.localization_status,
            "session_id": sid,
            "boot_id": s.boot_id,
            "map_version": s.map_version,
            "latency_ms": _latency_ms(s.source_timestamp, s.server_received_at),
        }
        for s, sid, spd in sampled_tel
    ]

    sampled_sen = _downsample(sensor_rows, 300)
    sensor_series = []
    for ss in sampled_sen:
        payload = ss.payload_json if isinstance(ss.payload_json, dict) else {}
        rstat = payload.get("robot_status") if isinstance(payload.get("robot_status"), dict) else {}
        binfo = payload.get("battery_info") if isinstance(payload.get("battery_info"), dict) else {}
        volt = binfo.get("battery_voltage") if isinstance(binfo.get("battery_voltage"), (int, float)) else rstat.get("battery_voltage")
        sig = rstat.get("signal_percent")
        btemp = binfo.get("battery_temperature")
        sess = _find_session_for_ts(ss.server_received_at)
        sensor_series.append(
            {
                "ts": _safe_iso(ss.server_received_at),
                "smoke": round(float(ss.smoke), 2) if ss.smoke is not None else None,
                "top_ir_max": round(float(ss.top_ir_max), 1) if ss.top_ir_max is not None else None,
                "bottom_ir": round(float(ss.bottom_ir), 1) if ss.bottom_ir is not None else None,
                "voltage": round(float(volt), 2) if isinstance(volt, (int, float)) else None,
                "signal_pct": round(float(sig), 0) if isinstance(sig, (int, float)) else None,
                "battery_temp": round(float(btemp), 1) if isinstance(btemp, (int, float)) else None,
                "session_id": sess["session_id"] if sess else "",
                "boot_id": ss.boot_id,
            }
        )

    return {
        "window_days": window_days,
        "robot_vehicle_id": target_robot.vehicle_id if target_robot else None,
        "generated_at": _safe_iso(now_dt),
        "summary": {
            "total_distance_m": round(total_distance, 1),
            "max_speed_mps": round(max_speed, 2),
            "avg_speed_mps": round(sum(speeds) / len(speeds), 2) if speeds else 0.0,
            "localization_ok_pct": loc_pct,
            "latest_battery": round(batteries[-1], 1) if batteries else None,
            "min_battery": round(min(batteries), 1) if batteries else None,
            "latest_voltage": round(voltages[-1], 1) if voltages else None,
            "latest_signal_pct": round(signals[-1], 0) if signals else None,
            "cellular_rat": latest_cellular_rat,
            "latest_chassis_mode": latest_chassis_mode,
            "latest_battery_temp": round(battery_temps[-1], 1) if battery_temps else None,
            "obstacle_stop_events": obstacle_stop_events,
            "rear_obstacle_events": rear_obstacle_events,
            "wheel_fault_events": wheel_fault_events,
            "rosbridge_drop_events": rosbridge_drop_events,
            "max_smoke": round(max(smokes), 2) if smokes else None,
            "max_top_ir": round(max(top_irs), 1) if top_irs else None,
            "telemetry_count": tel_count,
            "sensor_count": len(sensor_rows),
            "command_total": len(cmd_list),
            "command_succeeded": cmd_succeeded,
            "command_failed": cmd_failed,
            "command_success_pct": cmd_pct,
            "command_avg_ack_ms": int(sum(cmd_ack_latencies) / len(cmd_ack_latencies)) if cmd_ack_latencies else None,
            "task_total": len(task_list),
            "task_succeeded": task_succeeded,
            "task_failed": task_failed,
            "task_success_pct": task_pct,
            "alarm_count": len(alarm_list),
            "operation_count": len(op_list),
            "dangerous_operation_count": dangerous_ops,
            "session_count": len(sessions_list),
        },
        "channels": channels,
        "sessions": sessions,
        "command_breakdown": command_breakdown,
        "timeline": timeline,
        "series": series,
        "sensor_series": sensor_series,
    }


@router.get("/alarms")
def alarms(
    db: DbSession,
    auth: CurrentAuth,
    robot_id: str | None = None,
    state: str | None = None,
    start: datetime | None = None,
    end: datetime | None = None,
    limit: int = 1000,
) -> list[dict]:
    return alarm_rows(db, auth, robot_id=robot_id, state=state, start=start, end=end, limit=limit)


@router.get("/operations")
def operations(
    db: DbSession,
    auth: CurrentAuth,
    user_id: str | None = None,
    robot_id: str | None = None,
    action: str | None = None,
    result: str | None = None,
    risk_level: str | None = None,
    dangerous_only: bool = False,
    start: datetime | None = None,
    end: datetime | None = None,
    limit: int = 1000,
) -> list[dict]:
    return audit_rows(
        db,
        auth,
        operations_only=True,
        user_id=user_id,
        robot_id=robot_id,
        action=action,
        result=result,
        risk_level=risk_level,
        dangerous_only=dangerous_only,
        start=start,
        end=end,
        limit=limit,
    )


class UiClickEventInput(BaseModel):
    action: str = Field(min_length=2, max_length=64, pattern=r"^[A-Za-z0-9_.-]+$")
    page: str = Field(default="/monitor", max_length=128)
    target: str = Field(default="", max_length=128)
    label: str = Field(default="", max_length=128)
    category: str = Field(default="", max_length=32)
    risk_level: str = Field(default="INFO", max_length=16)
    confirmation_state: str = Field(default="NONE", max_length=16)
    reason: str = Field(default="", max_length=300)
    result: str = Field(default="SUCCESS", pattern=r"^(SUCCESS|CANCELLED|BLOCKED|DENIED|FAILED)$")
    robot_id: str | None = Field(default=None, max_length=64)
    detail: dict[str, Any] = Field(default_factory=dict)


@router.post("/ui-events", status_code=201)
def record_ui_click_event(
    payload: UiClickEventInput,
    request: Request,
    db: DbSession,
    auth: CurrentAuth,
) -> dict:
    """记录操作员/管理员在 Web 端的关键点击、高危二次确认及拦截取消行为，供故障排查追溯。"""
    try:
        r = get_redis()
        rate_key = f"ui-audit-rate:{auth.user.id}"
        count = int(r.incr(rate_key))
        if count == 1:
            r.expire(rate_key, 10)
        if count > 120:
            raise HTTPException(429, "操作日志上报频率过高")
    except HTTPException:
        raise
    except Exception:
        pass

    resolved_robot_id: str | None = None
    vehicle_id_label: str | None = None
    if payload.robot_id:
        try:
            robot = find_robot(db, payload.robot_id, auth)
            resolved_robot_id = robot.id
            vehicle_id_label = robot.vehicle_id
        except HTTPException:
            resolved_robot_id = None

    action_code = payload.action.upper()
    if not action_code.startswith("UI_CLICK_"):
        action_code = f"UI_CLICK_{action_code}"

    # 限制 detail 大小，避免恶意大报文污染审计库
    safe_detail = {}
    for k, v in list(payload.detail.items())[:16]:
        if isinstance(v, (str, int, float, bool)) or v is None:
            safe_detail[str(k)[:48]] = v if not isinstance(v, str) else v[:200]

    after_payload: dict[str, Any] = {
        "page": payload.page,
        "target": payload.target,
        "label": payload.label[:128] if payload.label else payload.target[:128],
        "category": payload.category.upper()[:32] if payload.category else "",
        "risk_level": payload.risk_level.upper()[:16],
        "confirmation_state": payload.confirmation_state.upper()[:16],
        "reason": payload.reason[:300] if payload.reason else "",
        "vehicle_id": vehicle_id_label or payload.robot_id,
        "detail": safe_detail,
    }
    classified = classify_audit_risk(action_code[:64], after_payload, payload.result)
    after_payload["risk_level"] = classified["risk_level"]
    after_payload["is_dangerous"] = classified["is_dangerous"]
    after_payload["confirmation_state"] = classified["confirmation_state"]
    after_payload["category"] = classified["category"]

    row = write_audit(
        db,
        action=action_code[:64],
        resource_type="UI_DANGEROUS_ACTION" if classified["is_dangerous"] else "UI_ACTION",
        user_id=auth.user.id,
        robot_id=resolved_robot_id,
        resource_id=payload.target[:64] if payload.target else None,
        after=after_payload,
        result=payload.result,
        **request_meta(request),
    )
    db.commit()
    return {
        "id": row.id,
        "action": row.action,
        "risk_level": classified["risk_level"],
        "is_dangerous": classified["is_dangerous"],
        "confirmation_state": classified["confirmation_state"],
        "created_at": row.created_at.isoformat(),
    }


@router.get("/operations/summary")
def operations_summary(db: DbSession, auth: CurrentAuth) -> dict:
    """管理员操作日志监控 24 小时统计汇总（含危险操作与二次确认拦截统计）。"""
    _require(auth, "audit.read")
    since = datetime.now(UTC) - timedelta(hours=24)
    rows = db.scalars(
        select(AuditLog)
        .where(AuditLog.actor_type == "USER", AuditLog.created_at >= since, *audit_scope_filters(db, auth))
        .order_by(AuditLog.created_at.desc())
        .limit(5000)
    ).all()
    ui_clicks = 0
    control_actions = 0
    auth_events = 0
    denied = 0
    dangerous_24h = 0
    critical_24h = 0
    cancelled_dangerous_24h = 0
    active_users: set[str] = set()
    action_counts: dict[str, int] = {}
    for row in rows:
        if row.user_id:
            active_users.add(row.user_id)
        act = str(row.action or "")
        action_counts[act] = action_counts.get(act, 0) + 1
        meta = classify_audit_risk(act, row.after_json, row.result)
        if meta["is_dangerous"]:
            dangerous_24h += 1
            if meta["risk_level"] == "CRITICAL":
                critical_24h += 1
            if meta["confirmation_state"] == "CANCELLED":
                cancelled_dangerous_24h += 1
        if act.startswith("UI_CLICK_"):
            ui_clicks += 1
        if any(k in act for k in ("COMMAND", "TASK", "MANUAL", "ESTOP", "STOP", "HOME", "PATROL", "SLOT", "DEVICE", "VOICE", "SHIELD", "BLANKET")):
            control_actions += 1
        if act.startswith("AUTH_") or act.startswith("USER_"):
            auth_events += 1
        if str(row.result or "").upper() not in ("OK", "SUCCESS"):
            denied += 1
    top_actions = sorted(action_counts.items(), key=lambda kv: kv[1], reverse=True)[:8]
    return {
        "window_hours": 24,
        "total_24h": len(rows),
        "ui_clicks_24h": ui_clicks,
        "control_actions_24h": control_actions,
        "auth_events_24h": auth_events,
        "denied_24h": denied,
        "dangerous_24h": dangerous_24h,
        "critical_24h": critical_24h,
        "cancelled_dangerous_24h": cancelled_dangerous_24h,
        "active_users_24h": len(active_users),
        "top_actions": [{"action": k, "count": v} for k, v in top_actions],
    }


@router.get("/audit")
def audit(
    db: DbSession,
    auth: CurrentAuth,
    user_id: str | None = None,
    robot_id: str | None = None,
    action: str | None = None,
    result: str | None = None,
    risk_level: str | None = None,
    dangerous_only: bool = False,
    start: datetime | None = None,
    end: datetime | None = None,
    limit: int = 1000,
) -> list[dict]:
    return audit_rows(
        db,
        auth,
        operations_only=False,
        user_id=user_id,
        robot_id=robot_id,
        action=action,
        result=result,
        risk_level=risk_level,
        dangerous_only=dangerous_only,
        start=start,
        end=end,
        limit=limit,
    )


class CompressArchiveInput(BaseModel):
    start: datetime | None = None
    end: datetime | None = None
    older_than_days: int | None = Field(default=None, ge=0, le=3650)
    note: str = Field(default="", max_length=200)
    purge_hot: bool = False


class RetentionPolicyInput(BaseModel):
    hot_days: int = Field(ge=1, le=365)
    archive_retention_days: int = Field(ge=7, le=3650)
    auto_compress_enabled: bool = True
    compress_level: int = Field(default=6, ge=1, le=9)


@router.get("/audit-archives")
def get_audit_archives(db: DbSession, auth: CurrentAuth) -> dict:
    """查看操作日志压缩归档列表与留存策略。"""
    _require(auth, "audit.read")
    return list_archives(db)


@router.post("/audit-archives/compress", status_code=201)
def create_audit_archive(
    payload: CompressArchiveInput,
    request: Request,
    db: DbSession,
    auth: CurrentAuth,
) -> dict:
    """将操作审计记录压缩打包为 .jsonl.gz 归档文件（SHA256 校验留存），供故障追溯。"""
    _require(auth, "audit.read")
    if not ({"settings.manage", "user.manage"} & auth.permissions):
        raise HTTPException(403, "仅管理员可触发审计日志压缩归档")
    result = compress_audit_logs(
        db,
        start=payload.start,
        end=payload.end,
        older_than_days=payload.older_than_days if payload.older_than_days else None,
        created_by_name=auth.user.display_name or auth.user.username,
        note=payload.note,
        purge_hot=payload.purge_hot,
    )
    if result.get("created"):
        archive = result["archive"]
        write_audit(
            db,
            action="AUDIT_ARCHIVE_COMPRESS",
            resource_type="AUDIT_ARCHIVE",
            user_id=auth.user.id,
            resource_id=archive["archive_id"],
            after={
                "risk_level": "DANGEROUS" if payload.purge_hot else "INFO",
                "record_count": archive["record_count"],
                "dangerous_count": archive["dangerous_count"],
                "compressed_bytes": archive["compressed_bytes"],
                "saved_percent": archive["saved_percent"],
                "purged_hot_count": archive["purged_hot_count"],
                "sha256": archive["sha256"],
            },
            **request_meta(request),
        )
        db.commit()
    return result


@router.put("/audit-archives/policy")
def update_audit_archive_policy(
    payload: RetentionPolicyInput,
    request: Request,
    db: DbSession,
    auth: CurrentAuth,
) -> dict:
    """更新热库留存天数与压缩归档保留周期。"""
    _require(auth, "settings.manage")
    policy = save_retention_policy(
        db,
        hot_days=payload.hot_days,
        archive_retention_days=payload.archive_retention_days,
        auto_compress_enabled=payload.auto_compress_enabled,
        compress_level=payload.compress_level,
        updated_by=auth.user.id,
    )
    write_audit(
        db,
        action="AUDIT_RETENTION_POLICY_UPDATE",
        resource_type="AUDIT_ARCHIVE",
        user_id=auth.user.id,
        resource_id="audit_retention_policy",
        after={"risk_level": "WARNING", "policy": policy},
        **request_meta(request),
    )
    db.commit()
    return {"policy": policy}


@router.get("/audit-archives/{archive_id}/preview")
def preview_audit_archive(
    archive_id: str,
    auth: CurrentAuth,
    risk_level: str | None = None,
    dangerous_only: bool = False,
    q: str | None = None,
    limit: int = 200,
) -> dict:
    """在线流式解压检索压缩归档日志，并实时校验 SHA256 完整性。"""
    _require(auth, "audit.read")
    res = preview_archive_records(
        archive_id,
        risk_level=risk_level,
        dangerous_only=dangerous_only,
        q=q,
        limit=limit,
    )
    if res is None:
        raise HTTPException(404, "归档包不存在")
    return res


@router.get("/audit-archives/{archive_id}/download")
def download_audit_archive(
    archive_id: str,
    request: Request,
    db: DbSession,
    auth: CurrentAuth,
) -> StreamingResponse:
    """下载 .jsonl.gz 审计压缩归档包用于离线故障取证。"""
    _require(auth, "audit.read")
    found = get_archive_entry_and_path(archive_id)
    if not found:
        raise HTTPException(404, "归档包不存在")
    entry, fpath = found
    write_audit(
        db,
        action="AUDIT_ARCHIVE_DOWNLOAD",
        resource_type="AUDIT_ARCHIVE",
        user_id=auth.user.id,
        resource_id=archive_id,
        after={"filename": entry["filename"], "sha256": entry["sha256"]},
        **request_meta(request),
    )
    db.commit()

    def _iter_file():
        with fpath.open("rb") as f:
            while chunk := f.read(65536):
                yield chunk

    return StreamingResponse(
        _iter_file(),
        media_type="application/gzip",
        headers={
            "Content-Disposition": f'attachment; filename="{entry["filename"]}"',
            "X-Archive-SHA256": str(entry.get("sha256") or ""),
        },
    )


@router.post("/audit-archives/purge-expired")
def purge_expired_audit_archives(
    request: Request,
    db: DbSession,
    auth: CurrentAuth,
) -> dict:
    """清理已超过留存期的过期压缩归档包（未过期取证归档绝不删除）。"""
    _require(auth, "settings.manage")
    res = purge_expired_archives()
    write_audit(
        db,
        action="AUDIT_ARCHIVE_PURGE_EXPIRED",
        resource_type="AUDIT_ARCHIVE",
        user_id=auth.user.id,
        resource_id="expired",
        after={"risk_level": "DANGEROUS", **res},
        **request_meta(request),
    )
    db.commit()
    return res


EXPORT_COLUMNS: dict[str, list[str]] = {
    "tasks": [
        "task_code",
        "robot_vehicle_id",
        "type",
        "status",
        "phase",
        "source",
        "created_by_name",
        "created_at",
        "completed_at",
        "failure_code",
        "failure_message",
    ],
    "plan-previews": [
        "plan_code",
        "plan_name",
        "execution_mode",
        "robot_vehicle_id",
        "scheduled_for",
        "state",
        "reason_code",
        "created_at",
    ],
    "alarms": [
        "event_code",
        "robot_vehicle_id",
        "location_state",
        "reported_slot_code",
        "fire_type",
        "severity",
        "state",
        "occurrence_count",
        "first_seen_at",
        "last_seen_at",
        "ack_by_name",
        "ack_at",
        "resolved_at",
    ],
    "operations": [
        "created_at",
        "user_name",
        "risk_level",
        "confirmation_state",
        "action",
        "button_label",
        "resource_type",
        "resource_id",
        "robot_vehicle_id",
        "result",
        "ip",
        "request_id",
    ],
    "audit": [
        "created_at",
        "actor_type",
        "user_name",
        "risk_level",
        "confirmation_state",
        "action",
        "button_label",
        "resource_type",
        "resource_id",
        "robot_vehicle_id",
        "result",
        "ip",
        "request_id",
    ],
}


def _csv_cell(value: Any) -> str:
    text = "" if value is None else str(value)
    # CSV 公式注入防护：以 = + - @ 开头的单元格前置单引号。
    if text[:1] in {"=", "+", "-", "@", "\t", "\r"}:
        return "'" + text
    return text


@router.get("/export/{kind}")
def export(
    kind: str,
    request: Request,
    db: DbSession,
    auth: CurrentAuth,
    robot_id: str | None = None,
    user_id: str | None = None,
    status: str | None = None,
    state: str | None = None,
    type: str | None = None,
    action: str | None = None,
    result: str | None = None,
    risk_level: str | None = None,
    dangerous_only: bool = False,
    start: datetime | None = None,
    end: datetime | None = None,
) -> StreamingResponse:
    """授权导出：与页面查询使用同一过滤函数，导出内容 = 页面筛选结果。"""
    if kind not in EXPORT_PERMISSIONS:
        raise HTTPException(404, "不支持的导出类型")
    required = EXPORT_PERMISSIONS[kind]
    if required not in auth.permissions or not (auth.permissions & EXPORT_EXTRA):
        write_audit(
            db,
            action="EXPORT_DENIED",
            resource_type="EXPORT",
            user_id=auth.user.id,
            resource_id=kind,
            result="DENIED",
            **request_meta(request),
        )
        db.commit()
        raise HTTPException(403, "当前账号没有导出该类记录的权限")
    limit = EXPORT_MAX_ROWS
    if kind == "tasks":
        rows = task_rows(
            db,
            auth,
            robot_id=robot_id,
            status=status,
            type_=type,
            start=start,
            end=end,
            limit=limit,
        )
    elif kind == "plan-previews":
        rows = plan_preview_rows(db, auth, robot_id=robot_id, start=start, end=end, limit=limit)
    elif kind == "alarms":
        rows = alarm_rows(
            db, auth, robot_id=robot_id, state=state, start=start, end=end, limit=limit
        )
    else:
        rows = audit_rows(
            db,
            auth,
            operations_only=kind == "operations",
            user_id=user_id,
            robot_id=robot_id,
            action=action,
            result=result,
            risk_level=risk_level,
            dangerous_only=dangerous_only,
            start=start,
            end=end,
            limit=limit,
        )
    columns = EXPORT_COLUMNS[kind]
    buffer = io.StringIO()
    buffer.write("﻿")  # Excel 识别 UTF-8
    writer = csv.writer(buffer)
    writer.writerow(columns)
    for row in rows:
        writer.writerow([_csv_cell(row.get(column)) for column in columns])
    write_audit(
        db,
        action="EXPORT_RECORDS",
        resource_type="EXPORT",
        user_id=auth.user.id,
        resource_id=kind,
        after={
            "kind": kind,
            "rows": len(rows),
            "filters": {
                k: (v.isoformat() if isinstance(v, datetime) else v)
                for k, v in {
                    "robot_id": robot_id,
                    "user_id": user_id,
                    "status": status,
                    "state": state,
                    "type": type,
                    "action": action,
                    "result": result,
                    "start": start,
                    "end": end,
                }.items()
                if v
            },
        },
        **request_meta(request),
    )
    db.commit()
    filename = f"firebot-{kind}-{datetime.now():%Y%m%d%H%M%S}.csv"
    return StreamingResponse(
        iter([buffer.getvalue().encode("utf-8")]),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )
