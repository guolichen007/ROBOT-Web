"""G4-Fleet-R2 / WEB-HMI-UI-01：002 媒体流登记专项入口（app.dev.register_vehicle_streams 002）。

与 001 专项入口同构：目标/流写死（firebot-vehicle-02 的 roof_rgb / roof_thermal）、
默认 dry-run 零写入、--apply 单事务幂等、撤销只删除本工具创建（receipt + 审计双证）的行、
篡改 receipt 零删除、001 流记录前后快照一致、机器人不存在不创建。
"""

from __future__ import annotations

import io
import json

import pytest
from app.db.models import Robot, Site, StreamRegistry
from app.db.session import SessionLocal
from app.dev import register_vehicle_streams as tool
from sqlalchemy import select

VEHICLE = tool.TARGET_VEHICLE_002
RGB, THERMAL = (sid for sid, _ in tool.STREAMS_002)


def _streams(db, *ids):
    return {
        s.stream_id: s
        for s in db.scalars(select(StreamRegistry).where(StreamRegistry.stream_id.in_(ids)))
    }


def _run(capsys, *args, stdin: str | None = None, monkeypatch=None):
    if stdin is not None:
        monkeypatch.setattr("sys.stdin", io.StringIO(stdin))
    capsys.readouterr()
    code = tool.main(list(args))
    out = capsys.readouterr()
    data = json.loads(out.out) if code == 0 and out.out.strip() else None
    return code, data, out.err


def _cleanup_002(*, delete_robot: bool) -> None:
    """只清理本测试的 002 资产：先删本工具的两条流（限定 stream_id 与 002 机器人），flush
    保证 DELETE 顺序，再删本测试创建的机器人。

    StreamRegistry 与 Robot 之间没有 ORM relationship，同一 unit of work 里 SQLAlchemy 不会
    按外键排序 DELETE（CI Run 46863198804：先发 DELETE robots → stream_registry_robot_id_fkey）。
    所以必须显式分两步 flush；不关闭外键约束、不触碰其他车辆/其他流。
    """
    with SessionLocal() as db:
        robot = db.scalar(select(Robot).where(Robot.vehicle_id == VEHICLE))
        stream_filter = StreamRegistry.stream_id.in_((RGB, THERMAL))
        if robot is not None:
            stream_filter = stream_filter & (StreamRegistry.robot_id == robot.id)
        for row in db.scalars(select(StreamRegistry).where(stream_filter)):
            db.delete(row)
        db.flush()
        if delete_robot and robot is not None:
            db.delete(robot)
            db.flush()
        db.commit()


@pytest.fixture()
def vehicle():
    """测试前置：firebot-vehicle-02 机器人存在（本测试创建则只清理本测试创建的）；流 ID 干净。"""
    with SessionLocal() as db:
        leftover = _streams(db, RGB, THERMAL)
        assert not leftover, f"shared DB leak: {sorted(leftover)}"
        robot = db.scalar(select(Robot).where(Robot.vehicle_id == VEHICLE))
        # 按 vehicle_id 记录归属（而不是行 id）：test_missing_robot_is_not_created 会删掉再
        # 重建同一 vehicle_id 的机器人，行 id 会变，按 id 记录会泄漏重建的机器人
        created_robot = robot is None
        if created_robot:
            site = db.scalar(select(Site).order_by(Site.id).limit(1))
            db.add(Robot(vehicle_id=VEHICLE, name="R002", site_id=site.id, enabled=False))
            db.commit()
    try:
        yield
    finally:
        _cleanup_002(delete_robot=created_robot)
        with SessionLocal() as db:
            assert not _streams(db, RGB, THERMAL), "002 流清理不完整"
            if created_robot:
                assert db.scalar(select(Robot).where(Robot.vehicle_id == VEHICLE)) is None


def test_scope_is_hardcoded_to_002_two_streams():
    assert tool.TARGET_VEHICLE_002 == "firebot-vehicle-02"
    assert tool.STREAMS_002 == (
        ("firebot-vehicle-02-roof_rgb", "roof_rgb"),
        ("firebot-vehicle-02-roof_thermal", "roof_thermal"),
    )
    # 002 入口无任何可指定其他车辆/流的参数
    assert tool.main(["002", "--vehicle", "R002"]) == tool.EXIT_USAGE
    # 001 入口的目标不受 002 影响
    assert tool.TARGET_VEHICLE == "firebot-vehicle-01"


def test_dry_run_default_writes_nothing(vehicle, capsys):
    with SessionLocal() as db:
        assert not _streams(db, RGB, THERMAL)
    code, data, err = _run(capsys, "002")
    assert code == 0, err
    assert data["mode"] == "DRY_RUN"
    assert [a["action"] for a in data["actions"]] == ["CREATE", "CREATE"]
    with SessionLocal() as db:
        assert not _streams(db, RGB, THERMAL)


def test_apply_idempotent_single_transaction(vehicle, capsys):
    code, first, err = _run(capsys, "002", "--apply")
    assert code == 0, err
    assert [a["action"] for a in first["actions"]] == ["CREATE", "CREATE"]
    with SessionLocal() as db:
        rows = _streams(db, RGB, THERMAL)
        assert set(rows) == {RGB, THERMAL}
        for row in rows.values():
            assert row.robot_id is not None
            assert row.camera_type in ("roof_rgb", "roof_thermal")
            assert row.provider == "MEDIAMTX"
            assert row.state == "OFFLINE"
    # 再次 --apply 幂等（ALREADY_EXISTS，不产生新行）
    code, again, err = _run(capsys, "002", "--apply")
    assert code == 0, err
    assert [a["action"] for a in again["actions"]] == ["REUSE", "REUSE"]
    with SessionLocal() as db:
        assert len(_streams(db, RGB, THERMAL)) == 2


def test_rollback_only_removes_tool_created_rows(vehicle, capsys, monkeypatch):
    # 撤销前发布会话门：模拟 MediaMTX 确认「无活动发布」（会话门另有专项测试）
    from app.modules.media import registration as core

    monkeypatch.setattr(core, "mediamtx_publisher_probe", lambda ids: dict.fromkeys(ids, False))
    code, receipt, err = _run(capsys, "002", "--apply")
    assert code == 0, err
    assert [a["action"] for a in receipt["actions"]] == ["CREATE", "CREATE"]

    # 撤销 dry-run：零删除
    code, plan, err = _run(
        capsys, "002", "--rollback", "-", stdin=json.dumps(receipt), monkeypatch=monkeypatch
    )
    assert code == 0, err
    assert plan["mode"] == "DRY_RUN" and [a["action"] for a in plan["actions"]] == [
        "DELETE",
        "DELETE",
    ]
    with SessionLocal() as db:
        assert set(_streams(db, RGB, THERMAL)) == {RGB, THERMAL}

    # 篡改 receipt：把 R001 的流塞进 created → 受控拒绝（退出码 5），零删除
    with SessionLocal() as db:
        r001_row = db.scalar(
            select(StreamRegistry).where(StreamRegistry.stream_id == "R001-roof_rgb")
        )
    forged = {"id": r001_row.id, "stream_id": "R001-roof_rgb"}
    bad = {**receipt, "created": [*receipt["created"], forged]}
    code, _, err = _run(
        capsys, "002", "--rollback", "-", "--apply", stdin=json.dumps(bad), monkeypatch=monkeypatch
    )
    assert code == tool.EXIT_ROLLBACK, err
    with SessionLocal() as db:
        assert set(_streams(db, RGB, THERMAL)) == {RGB, THERMAL}
        assert db.get(StreamRegistry, r001_row.id) is not None

    # 合法 receipt → 只删除本工具创建的两行
    code, out, err = _run(
        capsys,
        "002",
        "--rollback",
        "-",
        "--apply",
        stdin=json.dumps(receipt),
        monkeypatch=monkeypatch,
    )
    assert code == 0, err
    assert sorted(a["action"] for a in out["actions"]) == ["DELETE", "DELETE"]
    with SessionLocal() as db:
        assert not _streams(db, RGB, THERMAL)


def test_missing_robot_is_not_created(vehicle, capsys):
    # 临时清掉 002 机器人 → 002 入口报前置失败，绝不新建机器人资产（结束后恢复，供后续测试用）
    with SessionLocal() as db:
        robot = db.scalar(select(Robot).where(Robot.vehicle_id == VEHICLE))
        assert robot is not None
        db.delete(robot)
        db.commit()
    code, data, err = _run(capsys, "002", "--apply")
    assert code != 0
    with SessionLocal() as db:
        assert db.scalar(select(Robot).where(Robot.vehicle_id == VEHICLE)) is None
        assert not _streams(db, RGB, THERMAL)
    with SessionLocal() as db:
        site = db.scalar(select(Site).order_by(Site.id).limit(1))
        db.add(Robot(vehicle_id=VEHICLE, name="R002", site_id=site.id, enabled=False))
        db.commit()
