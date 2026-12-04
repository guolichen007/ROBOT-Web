#!/usr/bin/env python3
"""Firebot 车端 ROS Bridge 主入口（父进程）。

职责（通信层）：
  - MQTT/TLS 常驻连接（单一 owner：connect_async + loop_start）
  - 上行：availability/heartbeat/capabilities/status(battery)/sensor(smoke)/location
  - 下行：订阅 robot/{id}/command → 校验/去重 → 转发 ROS 子进程 → 据 feedback 回 ACK/task_status
  - 不做任何车辆运动/巡航/急停/灭火/回充/手动控制执行

架构：MQTT 父进程 + ROS adapter 子进程。ROS 由 RosChildManager 管理——无 roscore 时
MQTT 仍在线（命令 rejected + BRIDGE_ADAPTER_NOT_CONNECTED），roscore 出现 spawn 子进程、
死亡 terminate、恢复 spawn 全新子进程完整重注册；进程/boot_id 不变。
"""
from __future__ import annotations

import logging
import os
import signal
import threading
import time

from .config import get_config
from .downlink.command_receiver import CommandProcessor
from .event_recorder import EventRecorder
from .field_trace import FieldTrace
from .identity import Identity
from .mqtt_client import MqttClient
from .protocol import Protocol
from .ros.lifecycle import RosChildManager
from .runtime_status import RuntimeStatus
from .state import BridgeState
from .uplink import availability as avail_uplink
from .uplink import heartbeat as hb_uplink
from .uplink import location as loc_uplink
from .uplink import sensor as sensor_uplink
from .uplink import status as status_uplink

LOG = logging.getLogger("firebot-bridge")
logging.basicConfig(
    level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s"
)


def make_stop_handler(stop: threading.Event):
    """返回一个 signal handler：设置 stop，触发优雅停机（SIGTERM/SIGINT 通用）。"""
    def _handler(signum, frame) -> None:
        stop.set()
    return _handler


# ---------------- 周期上报 ----------------
def utcnow_iso() -> str:
    from datetime import datetime, timezone

    return datetime.now(timezone.utc).isoformat()


def heartbeat_loop(proto, mqtt, status, stop: threading.Event) -> None:
    uptime = 0.0
    period = 1.0 / get_config().heartbeat_hz
    while not stop.is_set():
        uptime += period
        mqtt.publish(proto.topic("heartbeat"), hb_uplink.make_heartbeat(proto, uptime), qos=0)
        # P0-3：heartbeat freshness 必须是真实时间——每次实际执行更新 last_heartbeat_at，
        # 健康模型动态计算 age（不再依赖持久静态 age 数字）。
        if status:
            status.set(last_heartbeat_at=utcnow_iso())
        stop.wait(period)


def telemetry_loop(proto, mqtt, state, status, trace, stop: threading.Event) -> None:
    config = get_config()
    period = 1.0 / config.status_hz
    provider_ttls = {
        "battery": config.battery_stale_seconds,
        "smog": config.smoke_stale_seconds,
        "thermal": config.thermal_stale_seconds,
        "robot_status": config.robot_status_stale_seconds,
        "odom": config.odom_stale_seconds,
        "map": config.map_stale_seconds,
        "path": config.path_stale_seconds,
    }
    while not stop.is_set():
        # 先执行 provider freshness 过期：断源超过 TTL 即清除旧值，避免旧值永久续命重发
        stale = state.expire_stale_telemetry(
            config.battery_stale_seconds, config.smoke_stale_seconds
        )
        if stale.get("battery_stale"):
            if status:
                status.set(battery_fresh=False)
            if trace:
                trace.emit("ros.battery.stale", level="warn", source=config.battery_source)
        if stale.get("smoke_stale"):
            if status:
                status.set(smoke_fresh=False)
            if trace:
                trace.emit("ros.smoke.stale", level="warn", source=config.smoke_source)
        for channel in state.expire_stale_providers(provider_ttls):
            if trace:
                trace.emit("ros.telemetry.stale", level="warn", channel=channel)
        status_msg = status_uplink.make_status(proto, state)
        if status_msg is not None:
            # status 为业务遥测，契约 QoS1；heartbeat/sensor/location 为 QoS0。
            mqtt.publish(proto.topic("status"), status_msg, qos=1)
            # P0-4：真实 status message 发布时更新 last_status_at（本地 observability）
            if status:
                status.set(last_status_at=utcnow_iso())
        sensor_msg = sensor_uplink.make_sensor(proto, state)
        if sensor_msg is not None:
            mqtt.publish(proto.topic("sensor"), sensor_msg, qos=0)
        stop.wait(period)


def location_loop(proto, mqtt, state, stop: threading.Event) -> None:
    config = get_config()
    min_interval = 1.0 / max(config.location_max_hz, 0.5)
    last_sent = 0.0
    last_sent_revision = 0
    while not stop.is_set():
        now = time.monotonic()
        # 1) freshness：provider 断源超过 TTL 即清除，绝不把旧位置重新包装成新消息
        if state.expire_stale_location(config.location_stale_seconds, now):
            LOG.warning("location provider stale：清除旧位置，暂停上行 location")
        # 2) 只发布尚未发送过的新 revision（没有新 ROS 观测就不发）
        revision = state.get_location_revision()
        if revision > last_sent_revision and now - last_sent >= min_interval:
            loc_msg = loc_uplink.make_location(proto, state, config)
            if loc_msg is not None:
                mqtt.publish(proto.topic("location"), loc_msg, qos=0)
                last_sent = now
                last_sent_revision = revision
        stop.wait(0.1)


# ---------------- 主流程 ----------------
def main() -> int:
    config = get_config()
    identity = Identity(config.vehicle_id)
    proto = Protocol(config.vehicle_id, identity.boot_id)
    state = BridgeState()

    LOG.info("bridge 启动: vehicle=%s boot=%s stub=%s",
             config.vehicle_id, identity.boot_id[:8], config.bridge_stub_mode)

    status = RuntimeStatus()
    # release_sha：Vehicle Edge release 标识（环境注入；只写本地 status，不进 MQTT schema）
    release_sha = os.environ.get("FIREBOT_EDGE_RELEASE_SHA", "")
    if not release_sha:
        import json as _json

        try:
            manifest = _json.load(
                open(
                    os.path.join(
                        os.environ.get("FIREBOT_EDGE_HOME", "/home/tl/firebot-edge"),
                        "current",
                        "manifest.json",
                    ),
                    encoding="utf-8",
                )
            )
            release_sha = manifest.get("source_sha", "")
        except (OSError, ValueError):
            release_sha = ""
    status.set(
        # P0-1：本次进程绑定字段（readonly-start 的 stale 检测依据）
        process_started_at=utcnow_iso(),
        mqtt_connected=False,
        boot_id=identity.boot_id,
        vehicle_id=config.vehicle_id,
        protocol_version=config.protocol_version,
        pid=os.getpid(),
        stub_mode=config.bridge_stub_mode,
        supported_commands=config.supported_commands,
        sensors=config.sensors,
        location_enabled=config.location_enabled,
        field_trace_enabled=config.field_trace_enabled,
        battery_source=config.battery_source,
        release_sha=release_sha,
    )

    # 异步事件 recorder（fail-open：任何失败都不影响 Bridge 启动/运行）
    recorder = None
    try:
        recorder = EventRecorder(config, status=status)
    except Exception as exc:  # noqa: BLE001
        LOG.warning("EventRecorder 构造异常（fail-open，不影响控制）: %s", exc)
        recorder = None

    trace = FieldTrace(
        config.field_trace_enabled,
        config.telemetry_log_enabled,
        config.vehicle_id,
        identity.boot_id,
        recorder,
    )
    if recorder is not None:
        recorder.start()
    trace.emit(
        "bridge.started",
        level="ok",
        vehicle=config.vehicle_id,
        boot=identity.boot_id,
        protocol=config.protocol_version,
        pid=os.getpid(),
        stub=config.bridge_stub_mode,
        commands=config.supported_commands,
    )

    # 1) ROS 子进程生命周期管理（与 MQTT 解耦，绝不阻塞）
    ros = RosChildManager(config, state, status=status, trace=trace)
    processor = CommandProcessor(config, state, identity, proto, mqtt_client=None, placeholder=ros, trace=trace)
    ros.set_on_feedback(processor.on_feedback)

    # 2) MQTT（单一连接 owner）
    mqtt = MqttClient(config, identity, proto, processor.on_command, status=status, trace=trace)
    processor.client = mqtt  # 注入 MQTT client 用于回执

    # 3) 信号：SIGTERM/SIGINT → 优雅停机（offline/BRIDGE_STOP）
    stop = threading.Event()
    handler = make_stop_handler(stop)
    signal.signal(signal.SIGTERM, handler)
    signal.signal(signal.SIGINT, handler)

    ros.start()
    mqtt.start()

    # 5) LAN 只读网关（默认关闭；默认 loopback；命令恒 CONTROL_DISABLED）
    gateway = None
    if config.local_gateway_enabled:
        from .local_gateway import LocalGateway

        gateway = LocalGateway(config, state, config.vehicle_id, identity.boot_id)
        try:
            gateway.start()
            LOG.info(
                "LAN 只读网关已启动 %s:%s（read-only, command=CONTROL_DISABLED）",
                config.local_gateway_host,
                config.local_gateway_port,
            )
        except RuntimeError as exc:
            LOG.error("LAN 网关拒绝启动（非 loopback 需 OWNER 批准 OAG-01）：%s", exc)
            gateway = None
        except OSError as exc:
            LOG.error("LAN 网关端口占用，启动失败：%s", exc)
            gateway = None

    # 4) 周期上报线程
    threads = [
        threading.Thread(target=heartbeat_loop, args=(proto, mqtt, status, stop), daemon=True),
        threading.Thread(target=telemetry_loop, args=(proto, mqtt, state, status, trace, stop), daemon=True),
        threading.Thread(target=location_loop, args=(proto, mqtt, state, stop), daemon=True),
    ]
    for t in threads:
        t.start()

    try:
        while not stop.is_set():
            stop.wait(1.0)
    finally:
        trace.emit("bridge.stopping", level="ok", boot=identity.boot_id)
        ros.stop()
        if gateway is not None:
            gateway.stop()
        info = mqtt.publish(
            proto.topic("availability"),
            avail_uplink.make_availability(proto, "offline", reason="BRIDGE_STOP"),
            qos=1,
            retain=True,
        )
        try:
            info.wait_for_publish(timeout=3)
        except Exception:  # noqa: BLE001
            pass
        # 先 disconnect 发送 MQTT DISCONNECT，再停 network loop（顺序不能反，否则 DISCONNECT 发不出去）
        mqtt.disconnect()
        mqtt.loop_stop()
        if recorder is not None:
            recorder.stop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
