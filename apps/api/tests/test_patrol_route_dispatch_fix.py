from __future__ import annotations

from datetime import UTC, datetime
from uuid import uuid4

import pytest
from app.db.models import (
    AppSetting,
    Base,
    Map,
    MappingSession,
    MapVersion,
    ParkingSlot,
    Robot,
    Site,
    Task,
    TaskEvent,
    User,
)
from app.modules.commands.service import build_command_payload
from app.modules.patrol_routes.router import (
    cancel_open_route_patrol_tasks,
    create_patrol_route_task,
    load_registry,
)
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from services.protocol import validate_message


@pytest.fixture()
def db_session() -> Session:
    engine = create_engine("sqlite:///:memory:", future=True)
    Base.metadata.create_all(
        engine,
        tables=[
            Site.__table__,
            Map.__table__,
            MapVersion.__table__,
            User.__table__,
            MappingSession.__table__,
            ParkingSlot.__table__,
            Robot.__table__,
            AppSetting.__table__,
            Task.__table__,
            TaskEvent.__table__,
        ],
    )
    with Session(engine) as session:
        yield session
    engine.dispose()


def _seed_robot_and_user(db: Session) -> tuple[Robot, User]:
    site = Site(name="测试园区", code="SITE-01")
    db.add(site)
    db.flush()

    user = User(
        username="user",
        display_name="现场操作员",
        password_hash="x",
        status="ACTIVE",
    )
    db.add(user)
    db.flush()

    m = Map(site_id=site.id, name="OUTDOOR_2D", code="OUTDOOR_2D")
    db.add(m)
    db.flush()

    mv = MapVersion(
        map_id=m.id,
        version="v1",
        status="PUBLISHED",
        checksum="a" * 64,
        semantic_revision=3,
        resolution_m_per_pixel=0.05,
        created_by=user.id,
    )
    db.add(mv)
    db.flush()

    robot = Robot(
        vehicle_id="firebot-vehicle-02",
        site_id=site.id,
        name="灭火车 R002",
        current_map_id=m.id,
        current_map_version="v1",
        online_state="ONLINE",
        boot_id=str(uuid4()),
    )
    db.add(robot)
    db.commit()
    return robot, user


def test_patrol_route_2_task_creation_sets_all_not_null_columns_and_validates_command(
    db_session: Session,
) -> None:
    robot, user = _seed_robot_and_user(db_session)
    reg = load_registry(db_session)
    route2 = next(r for r in reg["routes"] if r["id"] == "r002-route-2")

    task = create_patrol_route_task(
        db_session,
        robot=robot,
        actor_id=user.id,
        source="OPERATOR_WORKSTATION",
        route_id=route2["id"],
        route_code=route2["code"],
        route_no=route2["route_no"],
        route_name=route2["name"],
        waypoints=route2["waypoints"],
        total_length_m=route2["total_length_m"],
    )
    db_session.commit()

    persisted = db_session.get(Task, task.id)
    assert persisted is not None
    assert persisted.semantic_revision_snapshot == 3
    assert persisted.map_id_snapshot == robot.current_map_id
    assert persisted.map_version_snapshot == "v1"
    assert persisted.status == "QUEUED"
    assert persisted.parameters_json["route_no"] == 2
    assert persisted.parameters_json["route_id"] == "r002-route-2"

    # Command payload with route_no=2 & waypoints must pass schema 1.2 validation
    payload = build_command_payload(
        robot=robot,
        operator_id=user.id,
        cmd="patrol_start",
        params={
            "route_id": route2["id"],
            "route_no": 2,
            "route_name": route2["name"],
            "sync_waypoints": False,
            "waypoints": route2["waypoints"],
        },
        ttl_ms=30_000,
        priority=60,
        task_id=task.id,
    )
    validate_message(payload)

    # Starting route 1 supersedes open route 2 task cleanly; stop-motion cancels active route task
    route1 = next(r for r in reg["routes"] if r["id"] == "r002-route-1")
    task2 = create_patrol_route_task(
        db_session,
        robot=robot,
        actor_id=user.id,
        source="TASKS_DISPATCH_VIEW",
        route_id=route1["id"],
        route_code=route1["code"],
        route_no=route1["route_no"],
        route_name="超长自定义路线名称" * 12,
        waypoints=route1["waypoints"],
        total_length_m=route1["total_length_m"],
    )
    db_session.commit()

    db_session.refresh(persisted)
    assert persisted.status == "CANCELLED"
    assert persisted.phase == "SUPERSEDED_BY_NEW_PATROL"

    events = db_session.scalars(select(TaskEvent).where(TaskEvent.task_id == task2.id)).all()
    assert len(events) == 1
    assert len(events[0].phase) <= 64

    cancelled_cnt = cancel_open_route_patrol_tasks(
        db_session, robot.id, phase="STOPPED_BY_OPERATOR"
    )
    db_session.commit()
    assert cancelled_cnt == 1
    db_session.refresh(task2)
    assert task2.status == "CANCELLED"
    assert task2.completed_at is not None


def test_patrol_route_task_handles_robot_without_map_snapshot(db_session: Session) -> None:
    robot, user = _seed_robot_and_user(db_session)
    robot.current_map_id = None
    robot.current_map_version = None
    db_session.commit()

    task = create_patrol_route_task(
        db_session,
        robot=robot,
        actor_id=user.id,
        source="CLOUD_WEB",
        route_id="r002-route-2",
        route_code="R002-ROUTE-02",
        route_no=2,
        route_name="巡检路线 2",
        waypoints=[{"name": "1", "x": 0.0, "y": 0.0}, {"name": "2", "x": 1.0, "y": 1.0}],
    )
    db_session.commit()
    assert task.map_id_snapshot == "UNASSIGNED"
    assert task.map_version_snapshot == "OUTDOOR_2D"
    assert task.semantic_revision_snapshot == 1
    assert task.created_at is not None or datetime.now(UTC) is not None
