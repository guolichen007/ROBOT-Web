"""On-vehicle ROS1 + Modbus -> MQTT Cloud Telemetry Collector (50-vehicle ready).

Subscribes on the vehicle IPC to the exact ROS topics already running in autocar-2-release:
  - /tracked_pose           (geometry_msgs/PoseStamped)   -> robot/{vehicle_id}/location (adaptive 0.5-5 Hz)
  - /battery/status         (battery_sdk/BatteryInfo)     -> aggregated in robot/{vehicle_id}/chassis (0.5 Hz / urgent)
  - /smog/status            (smog_detect/SmogStatus)      -> aggregated + immediate alarm
  - /thermal/max_temp       (std_msgs/Float32)            -> aggregated + immediate alarm
  - /avoidance_mode_state   (std_msgs/Bool)               -> aggregated
  - /modbus_reg_result      (std_msgs/Int32MultiArray)    -> chassis_mode (0x0190), limit_io (0x0194), 8 wheel faults (0x0144..0x014B)

Runs completely safely without rospy in unit tests or isolated simulation mode.
"""

from __future__ import annotations

import json
import logging
import math
import os
import sqlite3
import threading
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Callable
from uuid import uuid4

from services.chassis_edge_bridge.schema import (
    WHEEL_FAULT_REGS,
    AdaptivePublishGate,
    ChassisSnapshot,
)

logger = logging.getLogger("chassis-edge-bridge")

WHEEL_ADDR_TO_KEY = {addr: key for key, addr in WHEEL_FAULT_REGS.items()}
CHASSIS_MODE_REG = 0x0190
LIMIT_IO_REG = 0x0194
WHEEL_SPEED_ADDRS = {
    0x0079: ("forward_mps", 100.0),
    0x009D: ("lateral_mps", 100.0),
    0x007A: ("rotation_radps", 100.0),
    0x00AD: ("running_rpm", 1.0),
}


class DurableOutbox:
    """Bounded local SQLite queue for critical events (alarms / command acks) across 4G dropouts."""

    def __init__(self, db_path: Path, max_rows: int = 2000) -> None:
        self.db_path = db_path
        self.max_rows = max_rows
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS outbox (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    topic TEXT NOT NULL,
                    payload TEXT NOT NULL,
                    created_at TEXT NOT NULL
                )
                """
            )

    def _connect(self) -> sqlite3.Connection:
        return sqlite3.connect(str(self.db_path), timeout=5.0)

    def enqueue(self, topic: str, payload: dict[str, Any]) -> None:
        raw = json.dumps(payload, ensure_ascii=False)
        now = datetime.now(UTC).isoformat()
        with self._lock, self._connect() as conn:
            conn.execute(
                "INSERT INTO outbox (topic, payload, created_at) VALUES (?, ?, ?)",
                (topic, raw, now),
            )
            conn.execute(
                """
                DELETE FROM outbox WHERE id NOT IN (
                    SELECT id FROM outbox ORDER BY id DESC LIMIT ?
                )
                """,
                (self.max_rows,),
            )

    def drain(self, publish_fn: Callable[[str, str], bool], limit: int = 50) -> int:
        sent = 0
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT id, topic, payload FROM outbox ORDER BY id ASC LIMIT ?",
                (limit,),
            ).fetchall()
            for row_id, topic, payload in rows:
                if publish_fn(topic, payload):
                    conn.execute("DELETE FROM outbox WHERE id = ?", (row_id,))
                    sent += 1
                else:
                    break
        return sent


class ChassisCollectorState:
    """Thread-safe ROS/Modbus state aggregator -> canonical cloud MQTT messages."""

    def __init__(
        self,
        vehicle_id: str,
        *,
        boot_id: str | None = None,
        gate: AdaptivePublishGate | None = None,
    ) -> None:
        self.vehicle_id = vehicle_id
        self.boot_id = boot_id or str(uuid4())
        self.gate = gate or AdaptivePublishGate()
        self._lock = threading.Lock()
        self._seq = 0
        self.chassis_mode = "UNKNOWN"
        self.avoidance_mode: str | None = None
        self.estop_active: bool | None = None
        self.battery: dict[str, Any] = {}
        self.thermal: dict[str, Any] = {}
        self.smog: dict[str, Any] = {}
        self.wheel_faults: dict[str, int] = {k: 0 for k in WHEEL_FAULT_REGS}
        self.wheel_speeds: dict[str, float] = {}
        self.limit_io_mask: int | None = None
        self.host: dict[str, Any] = {}
        self.programs: dict[str, bool] = {}

    def _next_seq(self) -> int:
        self._seq += 1
        return self._seq

    def on_battery(
        self,
        *,
        percentage: float,
        voltage: float | None = None,
        current: float | None = None,
        temperature: float | None = None,
        remain_capacity: float | None = None,
        charge_state: int | None = None,
    ) -> None:
        with self._lock:
            self.battery = {
                "percentage": round(float(percentage), 2),
                "voltage": round(float(voltage), 2) if voltage is not None else None,
                "current": round(float(current), 2) if current is not None else None,
                "temperature": round(float(temperature), 1) if temperature is not None else None,
                "remain_capacity": round(float(remain_capacity), 2) if remain_capacity is not None else None,
                "charge_state": charge_state,
            }

    def on_smog(self, *, percentage: float, raw_value: int | None = None, alarm: bool = False) -> None:
        with self._lock:
            self.smog = {
                "percentage": round(float(percentage), 3),
                "raw_value": int(raw_value) if raw_value is not None else None,
                "alarm": bool(alarm),
            }

    def on_thermal(self, *, max_temp: float) -> None:
        with self._lock:
            self.thermal = {"max_temp": round(float(max_temp), 1)}

    def on_avoidance_mode(self, auto_avoid: bool) -> None:
        with self._lock:
            self.avoidance_mode = "AUTO_AVOID" if auto_avoid else "OBSTACLE_STOP"

    def on_modbus_register(self, address: int, value: int, ok: bool = True) -> None:
        if not ok:
            return
        with self._lock:
            if address == CHASSIS_MODE_REG:
                self.chassis_mode = "AUTO" if value == 3 else ("MANUAL" if value == 0 else "UNKNOWN")
            elif address == LIMIT_IO_REG:
                self.limit_io_mask = int(value) & 0xFFFF
            elif address in WHEEL_ADDR_TO_KEY:
                self.wheel_faults[WHEEL_ADDR_TO_KEY[address]] = int(value)
            elif address in WHEEL_SPEED_ADDRS:
                key, scale = WHEEL_SPEED_ADDRS[address]
                self.wheel_speeds[key] = round(float(value) / scale, 3)

    def on_host_stats(self, *, load_1m: float, mem_used_pct: float, disk_free_pct: float) -> None:
        with self._lock:
            self.host = {
                "load_1m": round(float(load_1m), 2),
                "mem_used_pct": round(float(mem_used_pct), 1),
                "disk_free_pct": round(float(disk_free_pct), 1),
            }

    def build_pose_message(
        self,
        *,
        x: float,
        y: float,
        yaw: float,
        now_s: float | None = None,
        map_version: str = "1",
    ) -> dict[str, Any] | None:
        ts = time.monotonic() if now_s is None else now_s
        with self._lock:
            if not self.gate.should_publish_pose(x, y, yaw, ts):
                return None
            return {
                "schema_version": "1.2",
                "message_id": str(uuid4()),
                "type": "location",
                "vehicle_id": self.vehicle_id,
                "boot_id": self.boot_id,
                "seq": self._next_seq(),
                "timestamp": datetime.now(UTC).isoformat(),
                "x": round(float(x), 4),
                "y": round(float(y), 4),
                "theta": round(float(yaw), 4),
                "localization_status": "OK",
                "map_version": map_version,
            }

    def build_chassis_message(self, *, now_s: float | None = None, force: bool = False) -> dict[str, Any] | None:
        ts = time.monotonic() if now_s is None else now_s
        with self._lock:
            snap = ChassisSnapshot(
                vehicle_id=self.vehicle_id,
                boot_id=self.boot_id,
                seq=self._seq + 1,
                chassis_mode=self.chassis_mode,
                avoidance_mode=self.avoidance_mode,
                estop_active=self.estop_active,
                battery=dict(self.battery),
                thermal=dict(self.thermal),
                smog=dict(self.smog),
                wheel_faults=dict(self.wheel_faults),
                wheel_speeds=dict(self.wheel_speeds),
                limit_io_mask=self.limit_io_mask,
                host=dict(self.host),
                programs=dict(self.programs),
            )
            if not force and not self.gate.should_publish_chassis(snap, ts):
                return None
            self._seq += 1
            snap.seq = self._seq
            return snap.to_mqtt_payload()


def quat_to_yaw(qx: float, qy: float, qz: float, qw: float) -> float:
    return math.atan2(2.0 * (qw * qz + qx * qy), 1.0 - 2.0 * (qy * qy + qz * qz))


def run_ros_bridge() -> None:  # pragma: no cover - requires live ROS Noetic on vehicle IPC
    """Entry point on vehicle IPC (Ubuntu 20.04 / ROS Noetic). Never auto-invoked in CI."""
    import paho.mqtt.client as mqtt
    import rospy
    from geometry_msgs.msg import PoseStamped
    from std_msgs.msg import Bool, Float32, Int32MultiArray

    vehicle_id = os.environ["FIREBOT_VEHICLE_ID"]
    mqtt_host = os.environ["FIREBOT_MQTT_HOST"]
    mqtt_port = int(os.getenv("FIREBOT_MQTT_PORT", "8883"))
    outbox = DurableOutbox(Path(os.getenv("FIREBOT_OUTBOX_DB", f"/var/lib/firebot/{vehicle_id}_outbox.db")))
    collector = ChassisCollectorState(vehicle_id)

    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=f"chassis-{vehicle_id}", protocol=mqtt.MQTTv5)
    if os.getenv("FIREBOT_MQTT_USER"):
        client.username_pw_set(os.environ["FIREBOT_MQTT_USER"], os.getenv("FIREBOT_MQTT_PASS", ""))
    if os.getenv("FIREBOT_MQTT_CA"):
        client.tls_set(
            ca_certs=os.environ["FIREBOT_MQTT_CA"],
            certfile=os.getenv("FIREBOT_MQTT_CERT"),
            keyfile=os.getenv("FIREBOT_MQTT_KEY"),
        )
    client.will_set(
        f"robot/{vehicle_id}/availability",
        json.dumps({"schema_version": "1.2", "type": "availability", "vehicle_id": vehicle_id, "boot_id": collector.boot_id, "seq": 0, "state": "offline", "timestamp": datetime.now(UTC).isoformat()}),
        qos=1,
        retain=True,
    )
    client.connect(mqtt_host, mqtt_port, keepalive=30)
    client.loop_start()

    rospy.init_node("firebot_chassis_cloud_bridge", anonymous=False)
    rospy.Subscriber("/tracked_pose", PoseStamped, lambda m: _pub_pose(client, collector, m), queue_size=1)
    rospy.Subscriber("/thermal/max_temp", Float32, lambda m: collector.on_thermal(max_temp=m.data), queue_size=1)
    rospy.Subscriber("/avoidance_mode_state", Bool, lambda m: collector.on_avoidance_mode(bool(m.data)), queue_size=1)
    rospy.Subscriber(
        "/modbus_reg_result",
        Int32MultiArray,
        lambda m: collector.on_modbus_register(m.data[1], m.data[2], bool(m.data[3])) if len(m.data) >= 4 else None,
        queue_size=16,
    )
    try:
        from battery_sdk.msg import BatteryInfo
        rospy.Subscriber(
            "/battery/status",
            BatteryInfo,
            lambda m: collector.on_battery(
                percentage=m.percentage, voltage=m.voltage, current=m.current,
                temperature=m.temperature, remain_capacity=m.remain_capacity, charge_state=m.charge_state,
            ),
            queue_size=1,
        )
    except ImportError:
        logger.warning("battery_sdk not installed; skipping /battery/status subscription")
    try:
        from smog_detect.msg import SmogStatus
        rospy.Subscriber(
            "/smog/status",
            SmogStatus,
            lambda m: collector.on_smog(percentage=m.smog_percentage, raw_value=m.raw_value, alarm=m.alarm),
            queue_size=1,
        )
    except ImportError:
        logger.warning("smog_detect not installed; skipping /smog/status subscription")

    rate = rospy.Rate(2)
    while not rospy.is_shutdown():
        msg = collector.build_chassis_message()
        if msg:
            client.publish(f"robot/{vehicle_id}/chassis", json.dumps(msg, ensure_ascii=False), qos=1)
        outbox.drain(lambda t, p: client.publish(t, p, qos=1).rc == mqtt.MQTT_ERR_SUCCESS)
        rate.sleep()


def _pub_pose(client, collector: ChassisCollectorState, m) -> None:
    p = m.pose.position
    q = m.pose.orientation
    msg = collector.build_pose_message(x=p.x, y=p.y, yaw=quat_to_yaw(q.x, q.y, q.z, q.w))
    if msg:
        client.publish(f"robot/{collector.vehicle_id}/location", json.dumps(msg, ensure_ascii=False), qos=0)
