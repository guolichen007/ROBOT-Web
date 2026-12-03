"""WEB-FIRST G4：车辆接入只读面（能力矩阵 + 统一 Adapter 状态）。

- GET /api/v1/robots/{id}/vehicle-capabilities：结构化能力分级（UNKNOWN / DECLARED /
  CONTRACT_VERIFIED / FIELD_VERIFIED）+ 机械设备合同逐项
  （命令/ACK/反馈/限位/互锁/超时/停止方式/故障）。
- GET /api/v1/robots/{id}/adapter-status：统一 AdapterResult 结构的状态 / 新鲜度 / boot_id /
  地图身份 / 急停（NULL=UNKNOWN）/ OperationReadiness / 安全语义说明。

全部只读：不创建命令、不写出站事件、不调用任何适配器写方法。站点范围与其他车辆读取一致。
"""

from __future__ import annotations

from datetime import UTC, datetime

from fastapi import APIRouter, Depends

from app.core.config import get_settings
from app.core.dependencies import AuthContext, DbSession, require_permission
from app.modules.commands.operation_readiness import operation_readiness
from app.modules.commands.readiness import robot_readiness
from app.modules.robots.router import find_robot
from app.modules.vehicle_adapter import (
    COMMAND_LIFECYCLE,
    EXECUTION_STATES,
    STOP_SEMANTICS,
    adapter_for,
)
from app.modules.vehicle_capabilities import vehicle_capabilities

router = APIRouter(prefix="/api/v1/robots", tags=["vehicle-integration"])


@router.get("/{robot_id}/vehicle-capabilities")
def get_vehicle_capabilities(
    robot_id: str, db: DbSession, auth: AuthContext = Depends(require_permission("robot.read"))
) -> dict:
    robot = find_robot(db, robot_id, auth)
    return vehicle_capabilities(db, robot)


@router.get("/{robot_id}/adapter-status")
def get_adapter_status(
    robot_id: str, db: DbSession, auth: AuthContext = Depends(require_permission("robot.read"))
) -> dict:
    robot = find_robot(db, robot_id, auth)
    readiness = operation_readiness(
        robot,
        robot_readiness(db, robot),
        settings=get_settings(),
        permissions=set(auth.permissions),
        now=datetime.now(UTC),
    )
    adapter = adapter_for(robot, readiness=readiness)
    status = adapter.get_status().to_dict()
    return {
        "adapter_name": adapter.adapter_name,
        "protocol_version": adapter.protocol_version,
        "status": status,
        "operation_readiness": readiness,
        "real_control": "NO-GO",
        "execution_states": list(EXECUTION_STATES),
        "command_lifecycle": list(COMMAND_LIFECYCLE),
        "stop_semantics": STOP_SEMANTICS,
    }
