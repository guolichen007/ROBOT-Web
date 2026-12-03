"""WEB-FIRST G5：任务进度、异常状态与人工处置的统一展示投影（纯函数，只读）。

- 进度只来自真实反馈：没有车端航点反馈时 ``progress_source=NO_FEEDBACK``，不伪造百分比。
- 状态语义严格区分：CANCEL_REQUESTED ≠ CANCELLED；TIMEOUT ≠ FAILED；NEEDS_REVIEW ≠ SUCCEEDED。
- 异常分类（UI 状态）：车辆离线 / 定位失效 / 地图不一致 / 传感器失效 / 导航超时 / 任务拒绝 /
  执行结果未知 / 等待人工处理 / 需要重新核实；未知原因不归入已知类，显示原始代码。
"""

from __future__ import annotations

from typing import Any

# 失败/拒绝原因代码 → 异常类别（前缀匹配；未匹配 → OTHER，界面显示原始代码）
# 顺序敏感：具体代码必须排在通用前缀之前（如 FINAL_POSE_UNVERIFIED 不能被 POSE_ 吞掉）
EXCEPTION_RULES: tuple[tuple[str, str], ...] = (
    ("FINAL_POSE_UNVERIFIED", "NEEDS_VERIFICATION"),
    ("PUBLISHED_UNCONFIRMED", "OUTCOME_UNKNOWN"),
    ("NAVIGATION_TIMEOUT", "NAVIGATION_TIMEOUT"),
    ("GOAL_TIMEOUT", "NAVIGATION_TIMEOUT"),
    ("ROBOT_OFFLINE", "VEHICLE_OFFLINE"),
    ("VEHICLE_OFFLINE", "VEHICLE_OFFLINE"),
    ("OFFLINE", "VEHICLE_OFFLINE"),
    ("POSE_", "LOCALIZATION_LOST"),
    ("LOCALIZATION", "LOCALIZATION_LOST"),
    ("MAP_", "MAP_MISMATCH"),
    ("NAV_MAP", "MAP_MISMATCH"),
    ("SCENE_DIGEST", "MAP_MISMATCH"),
    ("SENSOR", "SENSOR_FAILURE"),
    ("CAMERA", "SENSOR_FAILURE"),
    ("TIMEOUT", "NAVIGATION_TIMEOUT"),
    ("ACK_REJECTED", "TASK_REJECTED"),
    ("REJECTED", "TASK_REJECTED"),
    ("NOT_ADMITTED", "TASK_REJECTED"),
)
EXCEPTION_LABEL = {
    "VEHICLE_OFFLINE": "车辆离线",
    "LOCALIZATION_LOST": "定位失效",
    "MAP_MISMATCH": "地图不一致",
    "SENSOR_FAILURE": "传感器失效",
    "NAVIGATION_TIMEOUT": "导航超时",
    "TASK_REJECTED": "任务拒绝",
    "OUTCOME_UNKNOWN": "执行结果未知",
    "AWAITING_OPERATOR": "等待人工处理",
    "NEEDS_VERIFICATION": "需要重新核实",
    "OTHER": "其他（见原始代码）",
}
# 状态 → 语义（界面不得把左侧显示为右侧）
STATUS_SEMANTICS = {
    "CANCEL_REQUESTED": "已请求取消，等待车辆确认（≠ 已取消）",
    "TIMEOUT": "超时，结果未知（≠ 失败）",
    "NEEDS_REVIEW": "需要人工核实（≠ 成功）",
    "PUBLISHED_UNCONFIRMED": "已发布未确认，结果未知",
}
UNKNOWN_OUTCOME_STATES = frozenset({"TIMEOUT", "NEEDS_REVIEW", "PUBLISHED_UNCONFIRMED"})


def classify(code: str | None) -> str | None:
    if not code:
        return None
    upper = code.upper()
    for prefix, kind in EXCEPTION_RULES:
        if prefix in upper:
            return kind
    return "OTHER"


def effective_status(task: Any) -> str:
    """把「取消已请求但未确认」从 CANCELLED/执行中里区分出来（只读投影，不改库）。"""
    params = task.parameters_json or {}
    if (
        params.get("cancel_requested_at")
        and not params.get("cancel_confirmed_at")
        and task.status not in ("CANCELLED", "SUCCEEDED", "FAILED")
    ):
        return "CANCEL_REQUESTED"
    return task.status


def progress_view(task: Any, events: list[Any]) -> dict[str, Any]:
    """航点进度只来自车端反馈（v21.waypoint_index / waypoint_total 或 legacy 事件进度）。"""
    params = task.parameters_json or {}
    v21 = params.get("v21") or {}
    total = v21.get("waypoint_total")
    index = v21.get("waypoint_index")
    if total:
        completed = 0 if index is None else min(int(index), int(total))
        return {
            "progress_source": "VEHICLE_FEEDBACK" if index is not None else "NO_FEEDBACK",
            "waypoint_total": int(total),
            "current_waypoint_index": index,
            "completed_waypoints": completed,
            "percent": None if index is None else round(100.0 * completed / int(total), 1),
        }
    feedback_events = [e for e in events if (e.payload_json or {}).get("source") == "VEHICLE"]
    if feedback_events:
        return {
            "progress_source": "VEHICLE_FEEDBACK",
            "waypoint_total": None,
            "current_waypoint_index": None,
            "completed_waypoints": None,
            "percent": float(task.progress or 0),
        }
    return {
        "progress_source": "NO_FEEDBACK" if task.status not in ("SUCCEEDED",) else "TERMINAL",
        "waypoint_total": None,
        "current_waypoint_index": None,
        "completed_waypoints": None,
        # 没有车端反馈时不展示百分比（避免伪造进度）；终态成功也只说明终态
        "percent": None,
    }


def exception_view(task: Any, commands: list[dict[str, Any]]) -> dict[str, Any]:
    status = effective_status(task)
    params = task.parameters_json or {}
    codes: list[str] = []
    if task.failure_code:
        codes.append(task.failure_code)
    rejected = params.get("rejected") or {}
    if isinstance(rejected, dict) and rejected.get("code"):
        codes.append(str(rejected["code"]))
    for c in commands:
        if c.get("lifecycle_status") in ("PUBLISHED_UNCONFIRMED", "ACK_REJECTED", "EXPIRED"):
            codes.append(str(c["lifecycle_status"]))
        if c.get("ack_reason"):
            codes.append(str(c["ack_reason"]))
    kinds = [k for k in (classify(c) for c in codes) if k]
    if status == "NEEDS_REVIEW":
        kinds.append("AWAITING_OPERATOR")
    if status in UNKNOWN_OUTCOME_STATES and "OUTCOME_UNKNOWN" not in kinds:
        kinds.append("OUTCOME_UNKNOWN")
    review = params.get("review") or None
    return {
        "effective_status": status,
        "status_semantics": STATUS_SEMANTICS.get(status),
        "exception_kinds": list(dict.fromkeys(kinds)),
        "exception_labels": [EXCEPTION_LABEL[k] for k in dict.fromkeys(kinds)],
        "raw_codes": list(dict.fromkeys(codes)),
        "operator_review": review,
        "requires_operator": status in UNKNOWN_OUTCOME_STATES or "AWAITING_OPERATOR" in kinds,
    }
