"""WEB-FIRST G3：V2.1 场景巡检计划（/api/v1/scene-patrol-plans）。

与旧版 ``/api/v1/plans``（PatrolPlan + Trajectory + PatrolSchedule）完全分离：

- 只引用 **PUBLISHED** 场景；保存时冻结身份：scene_id / scene_version / scene_digest /
  nav_map_code / nav_map_checksum / 路线快照（航点顺序、停靠属性、闭合、走廊、点位姿态与容差）。
  快照直接取自已发布的不可变场景资产（与 sim-missions 同一来源），地图之后再发布新版本
  也不会静默改变已保存计划；更换场景/路线必须显式重新选择。
- 车辆与场景必须同站点；所有读写按站点范围隔离（越权与不存在一致返回 404）。
- 航点动作只做**配置**（CAPTURE_RGB / CAPTURE_THERMAL / READ_SENSOR / WAIT / OPERATOR_CONFIRM /
  MARK_POINT），按车辆能力声明标注 CAPABILITY_UNKNOWN，不假定任何传感器已接入；
  消防设备动作不允许进入自动巡检动作序列。
- 时间预演按 IANA 时区计算未来触发时间（含夏令时、日期区间、重复/冲突提示），只计算不写库。
- **执行隔离（服务端强制）**：execution_mode 恒 PREVIEW_ONLY（DB CHECK 兜底）；保存/预演/状态变更
  不创建 Task / Command / OutboxEvent / MQTT，不调用 Vehicle Adapter / SceneLoadRequest /
  MissionRequest；``/enable`` 恒 409 PLAN_EXECUTION_FORBIDDEN 并写审计。
- 每个写接口：权限 + 站点隔离 + 乐观锁（expected_revision，条件 UPDATE 原子提交）+ 审计；
  创建/复制支持 Idempotency-Key（同 key 同请求重放同响应，同 key 不同请求 409）。
"""

from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta
from typing import Any, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import APIRouter, Depends, Header, Request
from pydantic import BaseModel, Field, model_validator
from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.audit import write_audit
from app.core.dependencies import AuthContext, DbSession, request_meta, require_permission
from app.core.errors import PlatformError
from app.core.idempotency import lookup, store
from app.core.scope import allowed_site_ids, robot_visible
from app.db.models import Map, MapVersion, Robot, ScenePatrolPlan, User

router = APIRouter(prefix="/api/v1/scene-patrol-plans", tags=["scene-patrol-plans"])

PREVIEW_ONLY = "PREVIEW_ONLY"
PLAN_STATUSES = ("DRAFT", "PAUSED", "ARCHIVED")
WEEKDAY_CODES = ("MON", "TUE", "WED", "THU", "FRI", "SAT", "SUN")
PREVIEW_COUNT_MAX = 20
# 搜索未来触发时间的上限（天）：防止日期区间/星期组合导致无限搜索
SEARCH_HORIZON_DAYS = 3 * 366
ACTION_TYPES = (
    "CAPTURE_RGB",
    "CAPTURE_THERMAL",
    "READ_SENSOR",
    "WAIT",
    "OPERATOR_CONFIRM",
    "MARK_POINT",
)
# 动作类型 → 需要的车辆能力（与车辆能力声明的 channel 对应；None = 不依赖车载能力）
ACTION_CAPABILITY: dict[str, str | None] = {
    "CAPTURE_RGB": "roof_rgb",
    "CAPTURE_THERMAL": "roof_thermal",
    "READ_SENSOR": "environment_sensor",
    "WAIT": None,
    "OPERATOR_CONFIRM": None,
    "MARK_POINT": None,
}
# 消防设备动作：任何别名都不得进入自动巡检动作序列（需独立审批与安全验证）
FORBIDDEN_ACTION_PREFIXES = ("FIRE_", "EXTINGUISH", "WATER_", "SHIELD", "CURTAIN", "LIFT", "NOZZLE")


# ---------------------------------------------------------------- schemas


class ScheduleIn(BaseModel):
    """执行周期（只用于预演；不建调度器）。

    ONCE：指定日期 + 时刻；DAILY：每天时刻；WEEKLY：所选星期的时刻（可多个时刻）。
    timezone 必须是 IANA 名称；有效日期区间可选（含首尾，按计划时区的本地日期）。
    """

    frequency: Literal["ONCE", "DAILY", "WEEKLY"]
    times: list[str] = Field(min_length=1, max_length=12)
    weekdays: list[Literal["MON", "TUE", "WED", "THU", "FRI", "SAT", "SUN"]] = Field(
        default_factory=list, max_length=7
    )
    date: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    timezone: str = Field(min_length=1, max_length=64)
    valid_from: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    valid_until: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")

    @model_validator(mode="after")
    def _shape(self) -> ScheduleIn:
        for t in self.times:
            try:
                time.fromisoformat(t)
            except ValueError as exc:
                raise ValueError(f"时刻格式必须为 HH:MM：{t}") from exc
            if len(t) != 5:
                raise ValueError(f"时刻格式必须为 HH:MM：{t}")
        if len(set(self.times)) != len(self.times):
            raise ValueError("同一周期内时刻重复")
        if self.frequency == "WEEKLY" and not self.weekdays:
            raise ValueError("每周计划至少选择一天")
        if self.frequency != "WEEKLY" and self.weekdays:
            raise ValueError("只有每周计划可以选择星期")
        if self.frequency == "ONCE" and not self.date:
            raise ValueError("单次计划必须指定日期")
        if self.frequency != "ONCE" and self.date:
            raise ValueError("只有单次计划可以指定日期")
        for name in ("date", "valid_from", "valid_until"):
            value = getattr(self, name)
            if value:
                try:
                    date.fromisoformat(value)
                except ValueError as exc:
                    raise ValueError(f"{name} 不是有效日期：{value}") from exc
        if self.valid_from and self.valid_until and self.valid_from > self.valid_until:
            raise ValueError("有效日期区间开始晚于结束")
        return self


class WaypointActionIn(BaseModel):
    action_id: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_.:-]+$")
    action_type: str = Field(min_length=1, max_length=48)
    point_id: str = Field(min_length=1, max_length=36)
    order: int = Field(ge=0, le=999)
    timeout_s: int = Field(ge=1, le=3600)
    required: bool = True
    failure_policy: Literal["STOP", "CONTINUE", "REQUIRE_OPERATOR"] = "REQUIRE_OPERATOR"
    params: dict[str, Any] = Field(default_factory=dict)


class PlanIn(BaseModel):
    name: str = Field(min_length=1, max_length=128)
    description: str = Field(default="", max_length=2000)
    vehicle_id: str = Field(min_length=1, max_length=64)
    scene_id: str = Field(min_length=1, max_length=36)
    route_id: str = Field(min_length=1, max_length=36)
    # 客户端声明它看到的场景身份：与服务器不一致 → 409 SCENE_DIGEST_MISMATCH（不静默接受）
    expected_scene_digest: str = Field(min_length=64, max_length=64)
    schedule: ScheduleIn
    waypoint_actions: list[WaypointActionIn] = Field(default_factory=list, max_length=500)
    # 只用于检测误提交：任何执行意图都被拒绝，而不是静默忽略
    execution_mode: str = PREVIEW_ONLY
    enabled: bool = False


class PlanUpdateIn(PlanIn):
    expected_revision: int = Field(ge=1)


class RevisionIn(BaseModel):
    expected_revision: int = Field(ge=1)


class CopyIn(BaseModel):
    name: str = Field(min_length=1, max_length=128)


class PreviewIn(BaseModel):
    count: int = Field(default=5, ge=1, le=PREVIEW_COUNT_MAX)


class SchedulePreviewIn(BaseModel):
    schedule: ScheduleIn
    count: int = Field(default=5, ge=1, le=PREVIEW_COUNT_MAX)
    vehicle_id: str | None = Field(default=None, max_length=64)
    exclude_plan_id: str | None = Field(default=None, max_length=36)


# ---------------------------------------------------------------- schedule preview


def _zone(name: str) -> ZoneInfo:
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise PlatformError(
            "INVALID_TIMEZONE", "时区必须是有效的 IANA 时区名称", status_code=422
        ) from exc


def _local_candidates(spec: ScheduleIn, day: date) -> list[time]:
    if spec.frequency == "WEEKLY" and WEEKDAY_CODES[day.weekday()] not in spec.weekdays:
        return []
    if spec.frequency == "ONCE" and day.isoformat() != spec.date:
        return []
    return sorted(time.fromisoformat(t) for t in spec.times)


def schedule_occurrences(
    spec: ScheduleIn, count: int, now: datetime | None = None
) -> tuple[list[dict[str, Any]], list[str]]:
    """未来 count 次触发（IANA 时区，含夏令时处理）。只计算，不写任何记录。

    夏令时：本地时刻不存在（春季跳变）→ 跳过并给出 DST_GAP_SKIPPED；本地时刻重复（秋季回拨）
    → 只取第一次（fold=0）并给出 DST_AMBIGUOUS_FIRST。返回 (occurrences, notes)。
    """
    zone = _zone(spec.timezone)
    now = (now or datetime.now(UTC)).astimezone(zone)
    start = now.date()
    if spec.valid_from:
        start = max(start, date.fromisoformat(spec.valid_from))
    end = date.fromisoformat(spec.valid_until) if spec.valid_until else None
    if spec.frequency == "ONCE":
        once = date.fromisoformat(spec.date or "")
        end = once if end is None else min(end, once)
    out: list[dict[str, Any]] = []
    notes: list[str] = []
    day = start
    for _ in range(SEARCH_HORIZON_DAYS):
        if end is not None and day > end:
            break
        for t in _local_candidates(spec, day):
            naive = datetime.combine(day, t)
            local = naive.replace(tzinfo=zone, fold=0)
            # 不存在的本地时刻：UTC 往返后墙钟时间改变
            roundtrip = local.astimezone(UTC).astimezone(zone)
            if roundtrip.replace(tzinfo=None) != naive:
                notes.append(f"DST_GAP_SKIPPED:{naive.isoformat()}")
                continue
            if local.replace(fold=1).utcoffset() != local.utcoffset():
                notes.append(f"DST_AMBIGUOUS_FIRST:{naive.isoformat()}")
            if local <= now:
                continue
            out.append(
                {
                    "local": local.isoformat(),
                    "utc": local.astimezone(UTC).isoformat().replace("+00:00", "Z"),
                    "weekday": WEEKDAY_CODES[day.weekday()],
                }
            )
            if len(out) >= count:
                return out, list(dict.fromkeys(notes))
        day += timedelta(days=1)
    if not out:
        notes.append("NO_FUTURE_OCCURRENCE")
    return out, list(dict.fromkeys(notes))


def _conflicts(
    db: Session,
    robot_id: str,
    occurrences: list[dict[str, Any]],
    exclude_plan_id: str | None,
    window_s: int = 15 * 60,
) -> list[dict[str, Any]]:
    """同车辆其他未归档 V2 计划在 ±window 内的触发时间（预演提示，不做调度仲裁）。"""
    if not occurrences:
        return []
    mine = [datetime.fromisoformat(o["utc"].replace("Z", "+00:00")) for o in occurrences]
    horizon = max(mine) - datetime.now(UTC)
    count = min(PREVIEW_COUNT_MAX, max(5, len(mine) * 4))
    others = db.scalars(
        select(ScenePatrolPlan).where(
            ScenePatrolPlan.robot_id == robot_id,
            ScenePatrolPlan.status != "ARCHIVED",
            *([ScenePatrolPlan.id != exclude_plan_id] if exclude_plan_id else []),
        )
    ).all()
    found: list[dict[str, Any]] = []
    for plan in others:
        try:
            spec = ScheduleIn(**plan.schedule_json)
            theirs, _ = schedule_occurrences(spec, count)
        except Exception:  # noqa: BLE001 —— 旧数据不可解析时不阻断预演
            continue
        for o in theirs:
            at = datetime.fromisoformat(o["utc"].replace("Z", "+00:00"))
            if at - datetime.now(UTC) > horizon + timedelta(seconds=window_s):
                break
            hit = next((m for m in mine if abs((m - at).total_seconds()) <= window_s), None)
            if hit is not None:
                found.append(
                    {
                        "plan_id": plan.id,
                        "plan_code": plan.plan_code,
                        "at": o["utc"],
                        "delta_s": int(abs((hit - at).total_seconds())),
                    }
                )
    return found


# ---------------------------------------------------------------- scene / route snapshot


def _published_scene(db: Session, scene_id: str) -> tuple[MapVersion, Map, dict[str, Any]]:
    from app.modules.scenes.router import _manifest_or_none

    version = db.get(MapVersion, scene_id)
    if version is None or version.storage_version != 2:
        raise PlatformError("SCENE_NOT_FOUND", "场景不存在", status_code=404)
    if version.status != "PUBLISHED":
        raise PlatformError(
            "SCENE_NOT_PUBLISHED",
            "巡检计划只能引用已发布场景（草稿/归档场景不可用于计划）",
            status_code=409,
            details={"scene_status": version.status},
        )
    map_row = db.get(Map, version.map_id)
    if map_row is None:
        raise PlatformError("SCENE_NOT_FOUND", "场景不存在", status_code=404)
    manifest = _manifest_or_none(db, version)
    if manifest is None:
        raise PlatformError("SCENE_ASSET_MISSING", "已发布场景资产缺失", status_code=409)
    if not version.scene_digest:
        raise PlatformError("SCENE_DIGEST_MISSING", "已发布场景缺少摘要", status_code=409)
    if not version.nav_map_checksum:
        raise PlatformError(
            "NAV_MAP_CHECKSUM_MISSING", "场景未登记导航地图校验和，不能用于计划", status_code=409
        )
    return version, map_row, manifest


def route_snapshot(
    db: Session, version: MapVersion, manifest: dict[str, Any], route_id: str
) -> dict[str, Any]:
    """冻结路线快照（与 sim-missions 相同结构：index / point_id / pose / arrival / 容差）。"""
    from app.modules.scenes.router import route_arrivals

    route = next((r for r in manifest.get("routes", []) if r["route_id"] == route_id), None)
    if route is None:
        raise PlatformError("ROUTE_NOT_IN_SCENE", "路线不属于该已发布场景版本", status_code=422)
    points = {p["point_id"]: p for p in manifest["points"]}
    arrivals = (manifest.get("route_arrivals") or {}).get(route_id) or route_arrivals(
        db, version.id
    ).get(route_id, [])
    if len(arrivals) != len(route["point_refs"]):
        raise PlatformError("ROUTE_ARRIVALS_MISMATCH", "路线停靠属性不完整", status_code=409)
    waypoints = []
    for i, ref in enumerate(route["point_refs"]):
        p = points[ref]
        waypoints.append(
            {
                "index": i,
                "point_id": ref,
                "code": p["code"],
                "kind": p["kind"],
                "pose": p["pose"],
                "arrival": arrivals[i],
                **{k: p[k] for k in ("xy_tolerance_m", "yaw_tolerance_rad") if k in p},
            }
        )
    home = next((p for p in manifest["points"] if p["kind"] == "RETURN_HOME"), None)
    return {
        "route_id": route_id,
        "code": route["code"],
        "closed": bool(route.get("closed")),
        "corridor_refs": list(route.get("corridor_refs") or []),
        "start_point_id": route["point_refs"][0],
        "home_point_id": home["point_id"] if home else None,
        "waypoints": waypoints,
    }


# ---------------------------------------------------------------- actions / capability


def robot_capabilities(db: Session, robot: Robot) -> dict[str, str]:
    """车辆能力声明 → 动作能力分级（UNKNOWN / DECLARED / CONTRACT_VERIFIED / FIELD_VERIFIED）。

    车端自报或平台登记只能到 DECLARED；没有任何独立验证证据时绝不升级。
    """
    from app.modules.vehicle_capabilities import capability_levels

    return capability_levels(db, robot)


def validate_actions(
    actions: list[WaypointActionIn], snapshot: dict[str, Any], caps: dict[str, str]
) -> list[dict[str, Any]]:
    waypoint_points = {w["point_id"] for w in snapshot["waypoints"]}
    seen_ids: set[str] = set()
    seen_order: set[tuple[str, int]] = set()
    out: list[dict[str, Any]] = []
    for a in sorted(actions, key=lambda x: (x.point_id, x.order)):
        kind = a.action_type.upper()
        if any(kind.startswith(prefix) for prefix in FORBIDDEN_ACTION_PREFIXES):
            raise PlatformError(
                "ACTION_FIRE_DEVICE_FORBIDDEN",
                "消防设备动作不允许进入自动巡检动作序列（需独立审批与安全验证）",
                status_code=422,
                details={"action_id": a.action_id, "action_type": a.action_type},
            )
        if kind not in ACTION_TYPES:
            raise PlatformError(
                "ACTION_TYPE_UNKNOWN",
                f"未知动作类型：{a.action_type}",
                status_code=422,
                details={"allowed": list(ACTION_TYPES)},
            )
        if a.action_id in seen_ids:
            raise PlatformError(
                "ACTION_ID_DUPLICATE", f"动作编号重复：{a.action_id}", status_code=422
            )
        if (a.point_id, a.order) in seen_order:
            raise PlatformError("ACTION_ORDER_DUPLICATE", "同一航点的动作顺序重复", status_code=422)
        if a.point_id not in waypoint_points:
            raise PlatformError(
                "ACTION_POINT_NOT_IN_ROUTE",
                "动作所在点位不在所选路线的航点中",
                status_code=422,
                details={"action_id": a.action_id, "point_id": a.point_id},
            )
        if kind == "WAIT" and not (1 <= int(a.params.get("seconds", 0) or 0) <= a.timeout_s):
            raise PlatformError(
                "ACTION_WAIT_SECONDS_INVALID",
                "WAIT 动作需 1 ≤ seconds ≤ timeout_s",
                status_code=422,
            )
        seen_ids.add(a.action_id)
        seen_order.add((a.point_id, a.order))
        requirement = ACTION_CAPABILITY[kind]
        level = "NOT_REQUIRED" if requirement is None else caps.get(requirement, "UNKNOWN")
        out.append(
            {
                "action_id": a.action_id,
                "action_type": kind,
                "point_id": a.point_id,
                "order": a.order,
                "timeout_s": a.timeout_s,
                "required": a.required,
                "failure_policy": a.failure_policy,
                "params": a.params,
                "capability_requirement": requirement,
                "capability_level": level,
                # 能力未知 ≠ 已接入：预演/报告必须显式标注，不得默认假定可执行
                "capability_state": (
                    "NOT_REQUIRED"
                    if requirement is None
                    else ("CAPABILITY_UNKNOWN" if level == "UNKNOWN" else level)
                ),
            }
        )
    return out


# ---------------------------------------------------------------- helpers


def _reject_execution(payload: PlanIn) -> None:
    if payload.enabled or payload.execution_mode != PREVIEW_ONLY:
        raise PlatformError(
            "PLAN_EXECUTION_FORBIDDEN",
            "V2 场景巡检计划仅支持草稿与时间预演，禁止启用真实执行",
            status_code=409,
            details={"execution_mode": PREVIEW_ONLY},
        )


def _visible_robot(db: Session, auth: AuthContext, vehicle_id: str) -> Robot:
    robot = db.scalar(
        select(Robot).where((Robot.vehicle_id == vehicle_id) | (Robot.id == vehicle_id))
    )
    if robot is None or not robot_visible(db, auth.permissions, robot):
        raise PlatformError(
            "PLAN_ROBOT_REQUIRED", "请选择已登记且在本站点范围内的执行车辆", status_code=422
        )
    return robot


def _get(db: Session, auth: AuthContext, plan_id: str, *, lock: bool = False) -> ScenePatrolPlan:
    plan = db.get(ScenePatrolPlan, plan_id, with_for_update=lock)
    sites = allowed_site_ids(db, auth.permissions)
    if plan is None or (sites is not None and plan.site_id not in sites):
        raise PlatformError("RESOURCE_NOT_FOUND", "巡检计划不存在", status_code=404)
    return plan


def _next_code(db: Session) -> str:
    stamp = datetime.now(UTC).strftime("%Y%m%d")
    count = db.scalar(
        select(func.count(ScenePatrolPlan.id)).where(
            ScenePatrolPlan.plan_code.like(f"SPP-{stamp}-%")
        )
    )
    return f"SPP-{stamp}-{int(count or 0) + 1:03d}"


def _resolve(
    db: Session, auth: AuthContext, payload: PlanIn
) -> tuple[Robot, MapVersion, Map, dict[str, Any], list[dict[str, Any]], dict[str, Any]]:
    robot = _visible_robot(db, auth, payload.vehicle_id)
    version, map_row, manifest = _published_scene(db, payload.scene_id)
    if map_row.site_id != robot.site_id:
        raise PlatformError("PLAN_SCENE_SITE_MISMATCH", "车辆与场景不属于同一站点", status_code=422)
    sites = allowed_site_ids(db, auth.permissions)
    if sites is not None and map_row.site_id not in sites:
        raise PlatformError("SCENE_NOT_FOUND", "场景不存在", status_code=404)
    if payload.expected_scene_digest != version.scene_digest:
        raise PlatformError(
            "SCENE_DIGEST_MISMATCH",
            "场景版本身份已变化（摘要不一致），请重新选择场景后再保存",
            status_code=409,
            details={"server_scene_digest": version.scene_digest},
        )
    snapshot = route_snapshot(db, version, manifest, payload.route_id)
    caps = robot_capabilities(db, robot)
    actions = validate_actions(payload.waypoint_actions, snapshot, caps)
    schedule_occurrences(payload.schedule, 1)  # 时区/周期可计算性（INVALID_TIMEZONE 等）
    return robot, version, map_row, snapshot, actions, caps


def plan_view(db: Session, plan: ScenePatrolPlan) -> dict[str, Any]:
    robot = db.get(Robot, plan.robot_id)
    version = db.get(MapVersion, plan.scene_id)
    creator = db.get(User, plan.created_by)
    updater = db.get(User, plan.updated_by)
    current_status = version.status if version else "MISSING"
    return {
        "id": plan.id,
        "plan_code": plan.plan_code,
        "name": plan.name,
        "description": plan.description,
        "site_id": plan.site_id,
        "robot_id": plan.robot_id,
        "vehicle_id": robot.vehicle_id if robot else None,
        "robot_name": robot.name if robot else None,
        "scene_id": plan.scene_id,
        "scene_version": plan.scene_version,
        "scene_digest": plan.scene_digest,
        "nav_map_code": plan.nav_map_code,
        "nav_map_checksum": plan.nav_map_checksum,
        "route_id": plan.route_id,
        "route_code_snapshot": plan.route_code_snapshot,
        "route_snapshot": plan.route_snapshot_json,
        "waypoint_actions": plan.waypoint_actions_json,
        "schedule": plan.schedule_json,
        "status": plan.status,
        "execution_mode": plan.execution_mode,
        "real_execution": False,
        "revision": plan.revision,
        # 冻结身份与场景当前状态对照（场景被归档时计划仍保留冻结快照，但需人工复核）
        "scene_current_status": current_status,
        "scene_identity_state": (
            "FROZEN_MATCH"
            if version is not None
            and version.scene_digest == plan.scene_digest
            and version.status == "PUBLISHED"
            else "FROZEN_SCENE_NOT_PUBLISHED"
        ),
        "created_by": plan.created_by,
        "created_by_name": creator.display_name if creator else None,
        "updated_by": plan.updated_by,
        "updated_by_name": updater.display_name if updater else None,
        "created_at": plan.created_at.isoformat() if plan.created_at else None,
        "updated_at": plan.updated_at.isoformat() if plan.updated_at else None,
    }


def _claim(db: Session, plan: ScenePatrolPlan, expected: int) -> None:
    """条件 UPDATE 原子乐观锁：WHERE revision = expected；并发第二个事务命中 0 行 → 409。"""
    claimed = db.execute(
        update(ScenePatrolPlan)
        .where(ScenePatrolPlan.id == plan.id, ScenePatrolPlan.revision == expected)
        .values(revision=ScenePatrolPlan.revision + 1)
        .execution_options(synchronize_session=False)
    ).rowcount
    if claimed != 1:
        db.rollback()
        raise PlatformError(
            "PLAN_REVISION_CONFLICT",
            "计划已被其他人修改，请刷新后再保存",
            status_code=409,
            details={"current_revision": plan.revision},
        )
    db.refresh(plan)


def _commit(db: Session) -> None:
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise PlatformError(
            "PLAN_NAME_EXISTS", "该车辆已存在同名（未归档）巡检计划", status_code=409
        ) from exc


def _name_taken(db: Session, robot_id: str, name: str, exclude: str | None = None) -> bool:
    return bool(
        db.scalar(
            select(ScenePatrolPlan.id).where(
                ScenePatrolPlan.robot_id == robot_id,
                func.lower(ScenePatrolPlan.name) == name.strip().lower(),
                ScenePatrolPlan.status != "ARCHIVED",
                *([ScenePatrolPlan.id != exclude] if exclude else []),
            )
        )
    )


# ---------------------------------------------------------------- endpoints


@router.get("")
def list_plans(
    db: DbSession,
    auth: AuthContext = Depends(require_permission("robot.read")),
    status: str | None = None,
    vehicle_id: str | None = None,
    q: str | None = None,
) -> list[dict]:
    query = select(ScenePatrolPlan).order_by(ScenePatrolPlan.updated_at.desc()).limit(500)
    sites = allowed_site_ids(db, auth.permissions)
    if sites is not None:
        query = query.where(ScenePatrolPlan.site_id.in_(sites or {""}))
    if status:
        query = query.where(ScenePatrolPlan.status == status)
    if vehicle_id:
        robot = db.scalar(select(Robot).where(Robot.vehicle_id == vehicle_id))
        query = query.where(ScenePatrolPlan.robot_id == (robot.id if robot else ""))
    if q:
        like = f"%{q.strip().lower()}%"
        query = query.where(
            func.lower(ScenePatrolPlan.name).like(like)
            | func.lower(ScenePatrolPlan.plan_code).like(like)
        )
    return [plan_view(db, row) for row in db.scalars(query).all()]


@router.get("/options")
def plan_options(
    db: DbSession, auth: AuthContext = Depends(require_permission("robot.read"))
) -> dict:
    """可选车辆与 PUBLISHED 场景（站点范围内）。草稿/归档场景不出现在候选中。"""
    sites = allowed_site_ids(db, auth.permissions)
    robots = db.scalars(select(Robot).order_by(Robot.vehicle_id)).all()
    scenes = db.execute(
        select(MapVersion, Map)
        .join(Map, Map.id == MapVersion.map_id)
        .where(MapVersion.storage_version == 2, MapVersion.status == "PUBLISHED")
        .order_by(MapVersion.published_at.desc())
        .limit(200)
    ).all()
    return {
        "vehicles": [
            {"vehicle_id": r.vehicle_id, "name": r.name, "site_id": r.site_id}
            for r in robots
            if sites is None or r.site_id in sites
        ],
        "scenes": [
            {
                "scene_id": v.id,
                "map_code": m.code,
                "version": v.version,
                "revision": v.revision,
                "site_id": m.site_id,
                "scene_digest": v.scene_digest,
                "nav_map_checksum": v.nav_map_checksum,
                "published_at": v.published_at.isoformat() if v.published_at else None,
            }
            for v, m in scenes
            if sites is None or m.site_id in sites
        ],
        "action_types": list(ACTION_TYPES),
        "failure_policies": ["STOP", "CONTINUE", "REQUIRE_OPERATOR"],
        "execution_mode": PREVIEW_ONLY,
    }


@router.get("/scenes/{scene_id}/routes")
def scene_routes(
    scene_id: str, db: DbSession, auth: AuthContext = Depends(require_permission("robot.read"))
) -> dict:
    """已发布场景的路线快照候选（只读，来自不可变场景资产）。"""
    version, map_row, manifest = _published_scene(db, scene_id)
    sites = allowed_site_ids(db, auth.permissions)
    if sites is not None and map_row.site_id not in sites:
        raise PlatformError("SCENE_NOT_FOUND", "场景不存在", status_code=404)
    return {
        "scene_id": version.id,
        "scene_version": version.revision,
        "scene_digest": version.scene_digest,
        "nav_map_code": map_row.code,
        "nav_map_checksum": version.nav_map_checksum,
        "routes": [
            route_snapshot(db, version, manifest, r["route_id"]) for r in manifest["routes"]
        ],
    }


@router.post("/schedule-preview")
def schedule_preview(
    payload: SchedulePreviewIn,
    db: DbSession,
    auth: AuthContext = Depends(require_permission("robot.read")),
) -> dict:
    """编辑中（未保存）的周期预演：只计算，不写库、不建计划、不执行。"""
    occurrences, notes = schedule_occurrences(payload.schedule, payload.count)
    conflicts: list[dict[str, Any]] = []
    if payload.vehicle_id:
        robot = _visible_robot(db, auth, payload.vehicle_id)
        conflicts = _conflicts(db, robot.id, occurrences, payload.exclude_plan_id)
    return {
        "timezone": payload.schedule.timezone,
        "occurrences": occurrences,
        "notes": notes,
        "conflicts": conflicts,
        "real_execution": False,
        "persisted": False,
    }


@router.get("/{plan_id}")
def plan_detail(
    plan_id: str, db: DbSession, auth: AuthContext = Depends(require_permission("robot.read"))
) -> dict:
    return plan_view(db, _get(db, auth, plan_id))


@router.post("", status_code=201)
def create_plan(
    payload: PlanIn,
    request: Request,
    db: DbSession,
    auth: AuthContext = Depends(require_permission("patrol.create")),
    idempotency_key: str = Header(alias="Idempotency-Key", min_length=8, max_length=128),
) -> dict:
    body = payload.model_dump()
    cached = lookup(
        db, actor_id=auth.user.id, endpoint="/scene-patrol-plans", key=idempotency_key, payload=body
    )
    if cached:
        return cached.response_json
    _reject_execution(payload)
    robot, version, map_row, snapshot, actions, _ = _resolve(db, auth, payload)
    if _name_taken(db, robot.id, payload.name):
        raise PlatformError(
            "PLAN_NAME_EXISTS", "该车辆已存在同名（未归档）巡检计划", status_code=409
        )
    plan = ScenePatrolPlan(
        plan_code=_next_code(db),
        name=payload.name.strip(),
        description=payload.description or None,
        site_id=map_row.site_id,
        robot_id=robot.id,
        scene_id=version.id,
        scene_version=version.revision,
        scene_digest=version.scene_digest,
        nav_map_code=map_row.code,
        nav_map_checksum=version.nav_map_checksum,
        route_id=snapshot["route_id"],
        route_code_snapshot=snapshot["code"],
        route_snapshot_json=snapshot,
        waypoint_actions_json=actions,
        schedule_json=payload.schedule.model_dump(),
        status="DRAFT",
        execution_mode=PREVIEW_ONLY,
        revision=1,
        created_by=auth.user.id,
        updated_by=auth.user.id,
    )
    db.add(plan)
    db.flush()
    response = plan_view(db, plan)
    write_audit(
        db,
        action="SCENE_PATROL_PLAN_CREATE",
        resource_type="SCENE_PATROL_PLAN",
        user_id=auth.user.id,
        robot_id=robot.id,
        resource_id=plan.id,
        after={**response, "route_snapshot": {"route_id": snapshot["route_id"]}},
        **request_meta(request),
    )
    store(
        db,
        actor_id=auth.user.id,
        endpoint="/scene-patrol-plans",
        key=idempotency_key,
        payload=body,
        response=response,
    )
    _commit(db)
    return response


@router.put("/{plan_id}")
def update_plan(
    plan_id: str,
    payload: PlanUpdateIn,
    request: Request,
    db: DbSession,
    auth: AuthContext = Depends(require_permission("patrol.create")),
) -> dict:
    plan = _get(db, auth, plan_id)
    _reject_execution(payload)
    if plan.status == "ARCHIVED":
        raise PlatformError("PLAN_ARCHIVED", "已归档计划不可编辑，请复制后修改", status_code=409)
    if payload.expected_revision != plan.revision:
        raise PlatformError(
            "PLAN_REVISION_CONFLICT",
            "计划已被其他人修改，请刷新后再保存",
            status_code=409,
            details={"current_revision": plan.revision},
        )
    robot, version, map_row, snapshot, actions, _ = _resolve(db, auth, payload)
    if _name_taken(db, robot.id, payload.name, exclude=plan.id):
        raise PlatformError(
            "PLAN_NAME_EXISTS", "该车辆已存在同名（未归档）巡检计划", status_code=409
        )
    before = plan_view(db, plan)
    _claim(db, plan, payload.expected_revision)
    plan.name = payload.name.strip()
    plan.description = payload.description or None
    plan.site_id = map_row.site_id
    plan.robot_id = robot.id
    plan.scene_id = version.id
    plan.scene_version = version.revision
    plan.scene_digest = version.scene_digest or ""
    plan.nav_map_code = map_row.code
    plan.nav_map_checksum = version.nav_map_checksum or ""
    plan.route_id = snapshot["route_id"]
    plan.route_code_snapshot = snapshot["code"]
    plan.route_snapshot_json = snapshot
    plan.waypoint_actions_json = actions
    plan.schedule_json = payload.schedule.model_dump()
    plan.updated_by = auth.user.id
    plan.execution_mode = PREVIEW_ONLY
    db.flush()
    after = plan_view(db, plan)
    write_audit(
        db,
        action="SCENE_PATROL_PLAN_UPDATE",
        resource_type="SCENE_PATROL_PLAN",
        user_id=auth.user.id,
        robot_id=robot.id,
        resource_id=plan.id,
        before=_audit_view(before),
        after=_audit_view(after),
        **request_meta(request),
    )
    _commit(db)
    return after


def _audit_view(view: dict[str, Any]) -> dict[str, Any]:
    """审计里保留可比对字段（快照只记路线身份与航点数，避免审计行膨胀）。"""
    snap = view.get("route_snapshot") or {}
    return {
        **{k: v for k, v in view.items() if k not in ("route_snapshot", "waypoint_actions")},
        "route_snapshot": {
            "route_id": snap.get("route_id"),
            "waypoints": len(snap.get("waypoints") or []),
        },
        "waypoint_actions": [
            {k: a.get(k) for k in ("action_id", "action_type", "point_id", "order")}
            for a in view.get("waypoint_actions") or []
        ],
    }


def _transition(
    plan_id: str,
    payload: RevisionIn,
    target: str,
    allowed_from: set[str],
    action: str,
    request: Request,
    db: Session,
    auth: AuthContext,
) -> dict:
    plan = _get(db, auth, plan_id)
    if plan.status not in allowed_from:
        raise PlatformError(
            "PLAN_STATUS_INVALID",
            f"计划当前状态 {plan.status} 不能变更为 {target}",
            status_code=409,
        )
    if payload.expected_revision != plan.revision:
        raise PlatformError(
            "PLAN_REVISION_CONFLICT",
            "计划已被其他人修改，请刷新后再操作",
            status_code=409,
            details={"current_revision": plan.revision},
        )
    before = plan.status
    _claim(db, plan, payload.expected_revision)
    plan.status = target
    plan.updated_by = auth.user.id
    plan.execution_mode = PREVIEW_ONLY
    write_audit(
        db,
        action=action,
        resource_type="SCENE_PATROL_PLAN",
        user_id=auth.user.id,
        robot_id=plan.robot_id,
        resource_id=plan.id,
        before={"status": before, "revision": payload.expected_revision},
        after={"status": target, "revision": plan.revision},
        **request_meta(request),
    )
    _commit(db)
    return plan_view(db, plan)


@router.post("/{plan_id}/pause")
def pause_plan(
    plan_id: str,
    payload: RevisionIn,
    request: Request,
    db: DbSession,
    auth: AuthContext = Depends(require_permission("patrol.create")),
) -> dict:
    return _transition(
        plan_id, payload, "PAUSED", {"DRAFT"}, "SCENE_PATROL_PLAN_PAUSE", request, db, auth
    )


@router.post("/{plan_id}/resume")
def resume_plan(
    plan_id: str,
    payload: RevisionIn,
    request: Request,
    db: DbSession,
    auth: AuthContext = Depends(require_permission("patrol.create")),
) -> dict:
    """恢复为草稿（仍是 PREVIEW_ONLY，不会启动执行）。"""
    return _transition(
        plan_id,
        payload,
        "DRAFT",
        {"PAUSED"},
        "SCENE_PATROL_PLAN_RESUME_DRAFT",
        request,
        db,
        auth,
    )


@router.post("/{plan_id}/archive")
def archive_plan(
    plan_id: str,
    payload: RevisionIn,
    request: Request,
    db: DbSession,
    auth: AuthContext = Depends(require_permission("patrol.create")),
) -> dict:
    return _transition(
        plan_id,
        payload,
        "ARCHIVED",
        {"DRAFT", "PAUSED"},
        "SCENE_PATROL_PLAN_ARCHIVE",
        request,
        db,
        auth,
    )


@router.post("/{plan_id}/copy", status_code=201)
def copy_plan(
    plan_id: str,
    payload: CopyIn,
    request: Request,
    db: DbSession,
    auth: AuthContext = Depends(require_permission("patrol.create")),
    idempotency_key: str = Header(alias="Idempotency-Key", min_length=8, max_length=128),
) -> dict:
    """复制为新草稿：冻结快照原样复制（不重新解析场景），新计划编号、revision=1。"""
    body = {"plan_id": plan_id, **payload.model_dump()}
    cached = lookup(
        db,
        actor_id=auth.user.id,
        endpoint="/scene-patrol-plans/copy",
        key=idempotency_key,
        payload=body,
    )
    if cached:
        return cached.response_json
    src = _get(db, auth, plan_id)
    if _name_taken(db, src.robot_id, payload.name):
        raise PlatformError(
            "PLAN_NAME_EXISTS", "该车辆已存在同名（未归档）巡检计划", status_code=409
        )
    plan = ScenePatrolPlan(
        plan_code=_next_code(db),
        name=payload.name.strip(),
        description=src.description,
        site_id=src.site_id,
        robot_id=src.robot_id,
        scene_id=src.scene_id,
        scene_version=src.scene_version,
        scene_digest=src.scene_digest,
        nav_map_code=src.nav_map_code,
        nav_map_checksum=src.nav_map_checksum,
        route_id=src.route_id,
        route_code_snapshot=src.route_code_snapshot,
        route_snapshot_json=src.route_snapshot_json,
        waypoint_actions_json=src.waypoint_actions_json,
        schedule_json=src.schedule_json,
        status="DRAFT",
        execution_mode=PREVIEW_ONLY,
        revision=1,
        created_by=auth.user.id,
        updated_by=auth.user.id,
    )
    db.add(plan)
    db.flush()
    response = plan_view(db, plan)
    write_audit(
        db,
        action="SCENE_PATROL_PLAN_COPY",
        resource_type="SCENE_PATROL_PLAN",
        user_id=auth.user.id,
        robot_id=plan.robot_id,
        resource_id=plan.id,
        after={"copied_from": src.id, "plan_code": plan.plan_code, "name": plan.name},
        **request_meta(request),
    )
    store(
        db,
        actor_id=auth.user.id,
        endpoint="/scene-patrol-plans/copy",
        key=idempotency_key,
        payload=body,
        response=response,
    )
    _commit(db)
    return response


@router.post("/{plan_id}/preview")
def preview_plan(
    plan_id: str,
    payload: PreviewIn,
    db: DbSession,
    auth: AuthContext = Depends(require_permission("robot.read")),
) -> dict:
    """已保存计划的时间预演：只计算，不写库、不触发 Vehicle Adapter / SceneLoad / Mission。"""
    plan = _get(db, auth, plan_id)
    spec = ScheduleIn(**plan.schedule_json)
    occurrences, notes = schedule_occurrences(spec, payload.count)
    version = db.get(MapVersion, plan.scene_id)
    reasons: list[str] = []
    if plan.status != "DRAFT":
        reasons.append(f"PLAN_{plan.status}")
    if version is None or version.status != "PUBLISHED":
        reasons.append("SCENE_NOT_PUBLISHED")
    elif version.scene_digest != plan.scene_digest:
        reasons.append("SCENE_DIGEST_CHANGED")
    unknown = [
        a["action_id"]
        for a in plan.waypoint_actions_json or []
        if a.get("capability_state") == "CAPABILITY_UNKNOWN"
    ]
    if unknown:
        reasons.append("ACTION_CAPABILITY_UNKNOWN")
    from app.modules.plans.router import V2_RUNTIME_GATES

    return {
        "plan_id": plan.id,
        "plan_code": plan.plan_code,
        "timezone": spec.timezone,
        "occurrences": occurrences,
        "notes": notes,
        "conflicts": _conflicts(db, plan.robot_id, occurrences, plan.id),
        "planning_reasons": list(dict.fromkeys(reasons)),
        "capability_unknown_actions": unknown,
        "runtime_gates": V2_RUNTIME_GATES,
        "snapshot": {
            "scene_id": plan.scene_id,
            "scene_version": plan.scene_version,
            "scene_digest": plan.scene_digest,
            "nav_map_code": plan.nav_map_code,
            "nav_map_checksum": plan.nav_map_checksum,
            "route_id": plan.route_id,
            "route_code": plan.route_code_snapshot,
        },
        "real_execution": False,
        "persisted": False,
    }


@router.post("/{plan_id}/enable")
def enable_plan(
    plan_id: str,
    request: Request,
    db: DbSession,
    auth: AuthContext = Depends(require_permission("patrol.create")),
) -> dict:
    """显式拒绝：V2 场景巡检计划本期不能启用真实执行（留审计，便于追查误操作）。"""
    plan = _get(db, auth, plan_id)
    write_audit(
        db,
        action="SCENE_PATROL_PLAN_ENABLE_REJECTED",
        resource_type="SCENE_PATROL_PLAN",
        user_id=auth.user.id,
        robot_id=plan.robot_id,
        resource_id=plan.id,
        result="REJECTED",
        after={"reason": "PREVIEW_ONLY", "schedule_execution": "PREVIEW_ONLY"},
        **request_meta(request),
    )
    db.commit()
    raise PlatformError(
        "PLAN_EXECUTION_FORBIDDEN",
        "V2 场景巡检计划仅支持草稿与时间预演，禁止启用真实执行",
        status_code=409,
        details={"execution_mode": PREVIEW_ONLY},
    )
