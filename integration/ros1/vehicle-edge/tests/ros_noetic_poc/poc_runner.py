#!/usr/bin/env python3
"""R002-R11 Phase C｜ROS Noetic POC 编排器（在 Ubuntu 20.04 / ROS Noetic / Py3.8.10 容器内运行）。

真实组件：rospy、roscore（隔离端口 127.0.0.1:11339）、firebot_bridge.ros_adapter 子进程
（newline-JSON IPC）、firebot_bridge.ros.lifecycle.RosChildManager、BridgeState、
firebot_bridge.uplink.location.make_location。仅 Fake Publisher；禁止实车/真实 ROS
Master/传感器/硬件（容器以 --network none 运行，只有容器内回环）。

S1 环境基线记录 → S2 Master 不可用真实行为基线（Noetic init_node 静默阻塞；fail-closed 在父层
ready-timeout）→ S3 生命周期（无 master 不 spawn / master 出现 spawn / 断连清除（不续命）/ 重启
全新 generation / 发布端 seq 单调）
→ S4 AMCL 回调证据 + 全部负例（缺 stamp/未来 stamp/错 frame/NaN/坏四元数/高协方差
DEGRADED/旧 stamp STALE）+ typed telemetry 全类型 + 命令发布回路 + feedback + placeholder
+ status 类型白名单 + SIGTERM 关闭 → S5 Cartographer 分开测试 + 双源防抢占 + 默认 none /
非法回落 none → S6 地图身份与上行 fail-closed（topic 不推断 checksum；
location_enabled=false 不上行；wrong frame 不上行）→ S7 容器内单测套件 → S8 汇总。

exit 0 = 全部 PASS；任何 FAIL → exit 1。原始日志落 /out（transcript/roscore/pytest/summary）。
"""
from __future__ import annotations

import argparse
import json
import os
import signal
import subprocess
import sys
import threading
import time
from collections import deque
from pathlib import Path
from types import SimpleNamespace

POC_DIR = Path(__file__).resolve().parent
WS = Path(os.environ.get("FIREBOT_POC_WORKSPACE", "/workspace"))
sys.path.insert(0, str(WS / "integration" / "ros1" / "vehicle-edge"))
sys.path.insert(0, str(WS / "integration" / "ros1" / "vehicle-edge" / "bridge"))

# ---- 环境必须在 import bridge 模块之前设置（Config 类属性在 import 时求值）----
MASTER_URI = "http://127.0.0.1:11339"
os.environ.setdefault("FIREBOT_VEHICLE_ID", "R002-POC")
os.environ.setdefault("FIREBOT_SITE_CODE", "POC_SITE")
os.environ.setdefault("FIREBOT_MAP_CODE", "poc-map")
os.environ.setdefault("FIREBOT_MAP_VERSION", "poc-1")
os.environ.setdefault("FIREBOT_MAP_CHECKSUM", "poc-checksum-0123")
os.environ.setdefault("FIREBOT_LOCATION_ENABLED", "true")
os.environ.setdefault("FIREBOT_LOCATION_PROVIDER", "amcl_pose")
os.environ.setdefault("FIREBOT_POSE_FRAME_ID", "map")
os.environ["ROS_MASTER_URI"] = MASTER_URI
# --network none 下容器 hostname 不在 /etc/hosts、无 DNS：全部 ROS 进程显式走回环
os.environ.setdefault("ROS_HOSTNAME", "127.0.0.1")

from firebot_bridge.config import Config  # noqa: E402
from firebot_bridge.protocol import Protocol  # noqa: E402
from firebot_bridge.ros.lifecycle import RosChildManager, ros_master_reachable  # noqa: E402
from firebot_bridge.state import BridgeState  # noqa: E402
from firebot_bridge.uplink.location import make_location  # noqa: E402

EVENT_PREFIX = "FIREBOT_ROS_EVENT\t"

OUT = Path("/out")
TRANSCRIPT = None
FAILED: list[str] = []
TOTAL_CHECKS = 0


def log(msg: str) -> None:
    print(msg, flush=True)
    if TRANSCRIPT:
        TRANSCRIPT.write(msg + "\n")
        TRANSCRIPT.flush()


def check(label: str, ok: bool, detail: str = "") -> None:
    global TOTAL_CHECKS
    TOTAL_CHECKS += 1
    tag = "PASS" if ok else "FAIL"
    log(f"  [{tag}] {label} {detail}")
    if not ok:
        FAILED.append(f"{label}: {detail}")


def section(name: str) -> None:
    log(f"\n===== {name} =====")


def wait_until(pred, timeout: float) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            if pred():
                return True
        except Exception:  # noqa: BLE001
            pass
        time.sleep(0.05)
    return False


def approx(a, b, tol: float = 1e-6) -> bool:
    try:
        return abs(float(a) - float(b)) <= tol
    except (TypeError, ValueError):
        return a == b


class Roscore:
    """隔离 roscore（127.0.0.1:11339；原始日志落 /out/roscore.log）。"""

    def __init__(self) -> None:
        self.proc = None
        self.log_fh = open(str(OUT / "roscore.log"), "a", encoding="utf-8")

    def start(self) -> None:
        self.proc = subprocess.Popen(
            ["roscore", "-p", "11339"],
            env=os.environ.copy(),
            stdout=self.log_fh,
            stderr=subprocess.STDOUT,
        )
        deadline = time.monotonic() + 40.0
        while time.monotonic() < deadline:
            if self.proc.poll() is not None:
                raise AssertionError(f"roscore exited rc={self.proc.poll()}")
            if ros_master_reachable(timeout=0.5):
                log("  roscore 就绪（127.0.0.1:11339 隔离端口）")
                return
            time.sleep(0.25)
        raise AssertionError("roscore 40s 未就绪")

    def stop(self) -> None:
        if self.proc is None:
            return
        self.proc.terminate()
        try:
            self.proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait()
        self.proc = None


class AdapterProc:
    """直接 spawn firebot_bridge.ros_adapter 子进程，收集 newline-JSON IPC 事件。"""

    def __init__(self, env_overrides: dict | None = None) -> None:
        env = os.environ.copy()
        env.update(env_overrides or {})
        self.proc = subprocess.Popen(
            [sys.executable, "-m", "firebot_bridge.ros_adapter"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            bufsize=1,
            env=env,
        )
        self.events: list[dict] = []
        self.lines: deque[str] = deque(maxlen=300)
        self.err_lines: deque[str] = deque(maxlen=100)
        self._lock = threading.Lock()
        threading.Thread(target=self._read, daemon=True).start()
        threading.Thread(target=self._read_err, daemon=True).start()

    def _read(self) -> None:
        for line in self.proc.stdout:
            line = line.rstrip("\n")
            self.lines.append(line)
            if line.startswith(EVENT_PREFIX):
                try:
                    payload = json.loads(line[len(EVENT_PREFIX):])
                except json.JSONDecodeError:
                    continue
                with self._lock:
                    self.events.append(payload)

    def _read_err(self) -> None:
        for line in self.proc.stderr:
            self.err_lines.append(line.rstrip())

    def _dead_tail(self) -> str:
        return "\n".join(list(self.lines)[-15:] + ["-- stderr --"] + list(self.err_lines)[-5:])

    def wait_event_match(self, match, from_idx: int, timeout: float = 12.0,
                         label: str = "event"):
        """返回 (event, next_idx)；next_idx 为匹配事件之后的扫描起点（避免重复匹配）。"""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            with self._lock:
                events = list(self.events)
            for i in range(from_idx, len(events)):
                if match(events[i]):
                    return events[i], i + 1
            if self.proc.poll() is not None:
                raise AssertionError(
                    f"adapter exited rc={self.proc.poll()} waiting {label}:\n{self._dead_tail()}"
                )
            time.sleep(0.05)
        raise AssertionError(f"no {label} within {timeout}s:\n{self._dead_tail()}")

    def count_events(self, etype: str) -> int:
        with self._lock:
            return sum(1 for e in self.events if e.get("type") == etype)

    def send_command(self, command: dict) -> None:
        self.proc.stdin.write(json.dumps({"type": "command", "command": command}) + "\n")
        self.proc.stdin.flush()

    def terminate(self, timeout: float = 10.0) -> int:
        if self.proc.poll() is None:
            self.proc.send_signal(signal.SIGTERM)
        try:
            self.proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait()
        return self.proc.returncode

    def dump(self, tag: str) -> None:
        log(f"  --- {tag}: 最近 IPC 事件 ---")
        with self._lock:
            for e in self.events[-12:]:
                log(f"    {json.dumps(e, ensure_ascii=False)[:240]}")


class FakePub:
    """fake_publisher.py 子进程：按场景发布合成 ROS 消息，收集命令回路证据。"""

    def __init__(self) -> None:
        self.proc = subprocess.Popen(
            [sys.executable, str(POC_DIR / "fake_publisher.py")],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            bufsize=1,
            env=os.environ.copy(),
        )
        self.done_events: list[str] = []
        self.cmd_lines: list[str] = []
        self._ready = threading.Event()
        self._lock = threading.Lock()
        threading.Thread(target=self._read, daemon=True).start()
        if not self._ready.wait(timeout=20.0):
            raise AssertionError("fake publisher 20s 未就绪（FAKE_PUB_READY 缺失）")

    def _read(self) -> None:
        for line in self.proc.stdout:
            line = line.rstrip("\n")
            if line == "FAKE_PUB_READY":
                self._ready.set()
            elif line.startswith("FAKE_PUB_DONE\t"):
                with self._lock:
                    self.done_events.append(line.split("\t", 1)[1])
            elif line.startswith("FAKE_PUB_CMD\t"):
                with self._lock:
                    self.cmd_lines.append(line.split("\t", 1)[1])
            elif line.startswith("FAKE_PUB_UNKNOWN\t"):
                raise AssertionError(f"fake publisher 未知场景: {line}")

    def pub(self, scenario: str, timeout: float = 12.0) -> None:
        deadline = time.monotonic() + timeout
        self.proc.stdin.write(json.dumps({"type": "pub", "scenario": scenario}) + "\n")
        self.proc.stdin.flush()
        while time.monotonic() < deadline:
            with self._lock:
                if scenario in self.done_events:
                    self.done_events.remove(scenario)
                    return
            time.sleep(0.05)
        raise AssertionError(f"fake publisher 未完成场景 {scenario}（{timeout}s）")

    def wait_cmd(self, timeout: float = 8.0) -> str:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            with self._lock:
                if self.cmd_lines:
                    return self.cmd_lines.pop(0)
            time.sleep(0.05)
        raise AssertionError(f"未收到 /firebot_bridge/command（{timeout}s）")

    def stop(self) -> None:
        self.proc.terminate()
        try:
            self.proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait()


# ---------------- S1 环境基线 ----------------
def s1_environment() -> None:
    section("S1 环境基线（Ubuntu 20.04 / Noetic / Py3.8.10）")
    parts: list[str] = []
    for label, args in [
        ("lsb_release", ["lsb_release", "-a"]),
        ("rosversion", ["rosversion", "-d"]),
        ("python3", ["python3", "--version"]),
        ("os-release", ["cat", "/etc/os-release"]),
        ("uname", ["uname", "-a"]),
        ("ros-core-dpkg", ["bash", "-c",
                           "dpkg -l | grep -E 'ros-noetic-(ros-core|roscpp|rospy)' | head -5"]),
    ]:
        try:
            proc = subprocess.run(args, capture_output=True, text=True, timeout=60)
            text = (proc.stdout or "") + (proc.stderr or "")
            rc = proc.returncode
        except subprocess.TimeoutExpired:
            text, rc = "<timeout>", -1
        parts.append(f"$ {' '.join(args)}\n{text}rc={rc}")
        log(f"  {label}: rc={rc}")
    try:
        proc = subprocess.run(["pip3", "freeze"], capture_output=True, text=True, timeout=60)
        freeze = (proc.stdout or "") + (proc.stderr or "")
    except subprocess.TimeoutExpired:
        freeze = "<timeout>"
    (OUT / "requirements.lock.txt").write_text(freeze, encoding="utf-8")
    env_text = "\n\n".join(parts)
    (OUT / "00-environment.txt").write_text(env_text, encoding="utf-8")
    check("Ubuntu 20.04.x", "20.04" in env_text)
    check("ROS Noetic", "noetic" in env_text.lower())
    check("Python 3.8.10", "3.8.10" in env_text)
    check("pip freeze 落盘", (OUT / "requirements.lock.txt").stat().st_size > 0)


# ---------------- S2 Master 不可用 ----------------
def s2_master_unavailable() -> None:
    """Master 不可用 fail-closed（真实行为基线）。

    实测（容器内）：Noetic 的 rospy.init_node 对不可达 master **静默无限阻塞**
    （无输出、不抛异常、不返回），因此：
    - 直接 spawn adapter 死 master → 15s 内无 ready、进程存活（绝不伪报就绪）；
    - 真正的 fail-closed 在父层监督（RosChildManager：TCP 探测不 spawn；ready 8s
      超时 terminate + 退避——S3 覆盖）。adapter 内 init_node 异常分支（NODE_INIT_FAILED）
      是防御性代码，Noetic 下不可达（进程阻塞不抛异常）。
    """
    section("S2 ROS Master 不可用 fail-closed（真实行为基线）")
    ap = AdapterProc({"ROS_MASTER_URI": "http://127.0.0.1:19999"})
    timed_out = False
    try:
        ap.wait_event_match(lambda e: e.get("type") == "ready", 0,
                            timeout=15.0, label="ready")
    except AssertionError as exc:
        timed_out = "no ready within" in str(exc)
    check("15s 内无 ready（rospy init_node 静默阻塞，Noetic 实测行为）", timed_out)
    check("进程存活且未伪报就绪", ap.proc.poll() is None)
    # SIGTERM → rospy.signal_shutdown → start_node 中断 → ROSInitException →
    # adapter 捕获 → ready ok=False（NODE_INIT_FAILED）→ exit 1。
    # 这正是父层 RosChildManager 的 terminate 对阻塞子进程的实际处置路径。
    rc = ap.terminate(timeout=10)
    ev, _ = ap.wait_event_match(lambda e: e.get("type") == "ready", 0,
                                timeout=10.0, label="ready(after SIGTERM)")
    check("SIGTERM 中断阻塞 → ready ok=False（adapter 自身 fail-closed 分支可达）",
          ev.get("ok") is False, f"ok={ev.get('ok')}")
    check("reason=NODE_INIT_FAILED*",
          str(ev.get("reason", "")).startswith("NODE_INIT_FAILED"),
          f"reason={ev.get('reason')}")
    check("exit=1", rc == 1, f"rc={rc}")


# ---------------- S3 生命周期（真实 RosChildManager） ----------------
def s3_lifecycle(manager, state, master: Roscore) -> FakePub:
    section("S3 生命周期（无 master 不 spawn / spawn / 断连清除 / 重启新 generation）")
    manager.start()
    time.sleep(3.4)  # > 一个 poll 周期（2s）
    check("无 master 不 spawn", manager._proc is None and not manager.adapter_ready)
    check("master_available=False", manager.master_available is False)
    master.start()
    check("master 出现→spawn→READY（≤45s）", wait_until(lambda: manager.adapter_ready, 45.0))
    check("node_ready", manager.node_ready)
    check("command_publisher_ready", manager.command_publisher_ready)
    check("feedback_ready", manager.feedback_ready)
    check("provider_ready（全部真实 msg class 订阅成功）", manager.provider_ready)

    # fake publisher 必须等 master 就绪后 spawn（Noetic init_node 对死 master 静默阻塞）
    fake = FakePub()
    fake.pub("amcl_good")
    check("真实 AMCL 样本入栈", wait_until(lambda: state.last_location is not None, 12.0))
    loc = state.last_location or {}
    check("provider=amcl_pose", loc.get("provider") == "amcl_pose")
    pos = loc.get("position") or {}
    check("position x=1.0 y=2.0 theta=0.0",
          approx(pos.get("x"), 1.0) and approx(pos.get("y"), 2.0)
          and approx(pos.get("theta"), 0.0),
          json.dumps(pos))
    check("localization_status=OK", loc.get("localization_status") == "OK")
    check("covariance_xy=0.05", approx(loc.get("covariance_xy"), 0.05),
          f"cov={loc.get('covariance_xy')}")
    check("source_seq=1（rospy 发布端自动序号起点）", loc.get("source_seq") == 1,
          f"seq={loc.get('source_seq')}")
    check("provider_session=gen1:amcl_pose",
          state.location_provider_session == "gen1:amcl_pose",
          state.location_provider_session)

    fake.pub("odom_mecanum")
    check("odom 诊断样本入栈", wait_until(
        lambda: "odom" in state.telemetry_snapshot()["telemetry"], 10.0))
    odom = (state.telemetry_snapshot()["telemetry"].get("odom") or {}).get("data") or {}
    check("odom linear=0.5（Mecanum hypot）", approx(odom.get("linear"), 0.5),
          json.dumps(odom))
    check("odom angular=0.5", approx(odom.get("angular"), 0.5))

    fake.pub("amcl_good")
    check("第二样本 source_seq 递增（ROS 层 header.seq 由发布端单调递增）",
          wait_until(lambda: (state.last_location or {}).get("source_seq") == 2, 12.0),
          f"seq={state.last_location and state.last_location.get('source_seq')}")

    fake.pub("amcl_wrong_frame")
    check("invalid 样本清除 canonical pose（不续命旧 LIVE）",
          wait_until(lambda: state.last_location is None, 10.0))

    master.stop()
    check("master 死亡→child 终止+NOT_READY", wait_until(
        lambda: (not manager.adapter_ready) and manager._proc is None, 25.0))
    snap = state.telemetry_snapshot()
    check("断源后 telemetry/location 清除",
          "odom" not in snap["telemetry"] and snap["location"] is None)

    gen_before = manager._generation
    master.start()
    check("master 恢复→全新 child 完整重注册", wait_until(
        lambda: manager.adapter_ready and manager._generation == gen_before + 1, 45.0))
    # ROS1 已知限制：节点不自动向重启后的 master 重注册 → fake publisher 重启
    # （fresh 注册），模拟真实场景中发布端随 master 恢复重启。
    fake.stop()
    fake = FakePub()
    fake.pub("amcl_good")
    check("新 generation 样本入栈", wait_until(lambda: state.last_location is not None, 12.0))
    check("provider_session 更新为新一代（旧 boot/旧代样本不生效）",
          state.location_provider_session == f"gen{manager._generation}:amcl_pose",
          state.location_provider_session)
    manager.stop()
    check("manager.stop() 后 child 被 reap", wait_until(lambda: manager._proc is None, 10.0))
    return fake


# ---------------- S4 AMCL 回调证据 + 负例 ----------------
def s4_amcl_evidence(fake: FakePub) -> None:
    section("S4 AMCL：typed 回调证据 + 命令回路 + placeholder + 负例（直接子进程 IPC）")
    ap = AdapterProc()
    ev, idx = ap.wait_event_match(lambda e: e.get("type") == "ready", 0,
                                  timeout=30.0, label="ready")
    check("ready ok=True", ev.get("ok") is True)
    check("command_publisher=True", ev.get("command_publisher") is True)
    check("feedback=True", ev.get("feedback") is True)
    p = ev.get("providers") or {}
    for key in ("battery", "smoke", "status", "location", "battery_typed", "smog_typed",
                "thermal_typed", "robot_status_typed", "map_typed", "path_typed",
                "amcl_pose"):
        check(f"provider {key}=True（真实 msg class 订阅建立）", p.get(key) is True,
              f"value={p.get(key)}")
    check("cartographer_tracked_pose 未订阅（AMCL 与 Cartographer 分开）",
          p.get("cartographer_tracked_pose") is not True)

    def next_telemetry(channel, from_idx):
        return ap.wait_event_match(
            lambda e: e.get("type") == "telemetry" and e.get("channel") == channel,
            from_idx, label=f"telemetry({channel})")

    fake.pub("battery_typed")
    ev, idx = next_telemetry("battery", idx)
    data = ev.get("data") or {}
    expect = {"battery_percentage": 86.0, "battery_voltage": 48.2, "battery_current": -2.1,
              "battery_temperature": 31.5, "battery_capacity": 60.0,
              "battery_charge_state": 1, "battery_cycle_count": 12}
    ok_fields = set(data) == set(expect) and all(approx(data[k], expect[k]) for k in expect)
    check("battery 七字段合同逐值一致", ok_fields, json.dumps(data))
    check("battery 无 Header→source_stamp=None（绝不伪造）", ev.get("source_stamp") is None)

    fake.pub("smog_typed")
    ev, idx = next_telemetry("smog", idx)
    data = ev.get("data") or {}
    check("smog raw/percentage/alarm 合同",
          approx(data.get("raw_value"), 0.4) and approx(data.get("percentage"), 1.2)
          and data.get("alarm") is False, json.dumps(data))
    check("smog header 保留 stamp/frame（seq 由发布端自动赋值）",
          isinstance(ev.get("source_stamp"), str) and ev.get("frame_id") == "map"
          and isinstance(ev.get("seq"), int))

    fake.pub("robot_status_typed")
    ev, idx = next_telemetry("robot_status", idx)
    data = ev.get("data") or {}
    check("robot_status 11 字段合同（estop 缺失不推断）",
          len(data) == 11 and data.get("mode_str") == "patrol"
          and data.get("control_mode") == "AUTO" and "estop_active" not in data,
          json.dumps(data))

    fake.pub("thermal_typed")
    ev, idx = next_telemetry("thermal", idx)
    check("thermal Float32→value", approx((ev.get("data") or {}).get("value"), 61.5))

    fake.pub("map_grid")
    ev, idx = next_telemetry("map", idx)
    data = ev.get("data") or {}
    check("OccupancyGrid meta（resolution/width/height）",
          approx(data.get("resolution"), 0.05) and data.get("width") == 640
          and data.get("height") == 480, json.dumps(data))
    check("map header 从 msg.header 读取（R1-ROS-01）",
          isinstance(ev.get("source_stamp"), str) and isinstance(ev.get("seq"), int),
          f"source_stamp={ev.get('source_stamp')} seq={ev.get('seq')}")
    check("地图身份绝不从 topic 推断（frame_id=None）", ev.get("frame_id") is None)

    fake.pub("map_wrong_frame")
    ev, idx = next_telemetry("map", idx)
    check("错 frame 地图仍不携带身份声明（checksum 只来自配置）",
          ev.get("frame_id") is None)

    fake.pub("path_typed")
    ev, idx = next_telemetry("path", idx)
    check("Path 元信息 pose_count=3", (ev.get("data") or {}).get("pose_count") == 3)

    fake.pub("placeholder_battery")
    ev, idx = ap.wait_event_match(
        lambda e: e.get("type") == "provider" and e.get("channel") == "battery",
        idx, label="provider(battery)")
    check("placeholder battery Float32=87.5", approx(ev.get("value"), 87.5))

    fake.pub("placeholder_status")
    ev, idx = ap.wait_event_match(lambda e: e.get("type") == "status", idx,
                                  label="status")
    check("status 白名单：mode=PATROL/estop=True/active_task_id",
          ev.get("mode") == "PATROL" and ev.get("estop_active") is True
          and ev.get("active_task_id") == "t-42", json.dumps(ev))

    fake.pub("placeholder_status_badtype")
    ev, idx = ap.wait_event_match(lambda e: e.get("type") == "status", idx,
                                  label="status(badtype)")
    check("estop 字符串 'false' 被类型白名单丢弃（不误判 True）",
          ev.get("mode") == "PATROL" and "estop_active" not in ev, json.dumps(ev))

    fake.pub("feedback_good")
    ev, idx = ap.wait_event_match(lambda e: e.get("type") == "feedback", idx,
                                  label="feedback")
    fb = ev.get("feedback") or {}
    check("feedback 事件透传", fb.get("command_id") == "cmd-1"
          and fb.get("state") == "ACCEPTED", json.dumps(fb))

    before_fb = ap.count_events("feedback")
    fake.pub("feedback_badjson")
    time.sleep(2.5)
    check("坏 JSON feedback 丢弃且不杀 adapter",
          ap.count_events("feedback") == before_fb and ap.proc.poll() is None)

    ap.send_command({"cmd": "stop_motion", "command_id": "cmd-9", "task_id": "t-1",
                     "issued_at": "2026-12-05T00:00:00Z",
                     "expires_at": "2026-12-05T00:01:00Z"})
    payload = json.loads(fake.wait_cmd(timeout=10.0))
    check("命令发布回路：MQTT→ROS command 映射",
          payload.get("command") == "STOP_MOTION"
          and payload.get("interface_version") == "1.0"
          and payload.get("command_id") == "cmd-9", json.dumps(payload))

    def next_location(from_idx, label):
        return ap.wait_event_match(lambda e: e.get("type") == "location",
                                   from_idx, label=label)

    fake.pub("amcl_good")
    ev, idx = next_location(idx, "location(amcl_good)")
    loc = ev.get("location") or {}
    check("AMCL 好样本：OK + 坐标 + 时间戳分离",
          ev.get("reason") is None and loc.get("localization_status") == "OK"
          and approx((loc.get("position") or {}).get("x"), 1.0)
          and isinstance(loc.get("ros_stamp_iso"), str)
          and isinstance(loc.get("bridge_received_at"), str), json.dumps(loc))

    negatives = [
        ("amcl_missing_stamp", "MISSING_STAMP"),
        ("amcl_future", "FUTURE_STAMP"),
        ("amcl_wrong_frame", "WRONG_FRAME"),
        ("amcl_nan", "NON_FINITE_COORDINATE"),
        ("amcl_bad_quat", "INVALID_QUATERNION"),
    ]
    for scenario, reason in negatives:
        fake.pub(scenario)
        ev, idx = next_location(idx, f"location({scenario})")
        check(f"{scenario} → {reason}（fail-closed，样本置空）",
              ev.get("location") is None and ev.get("reason") == reason,
              f"reason={ev.get('reason')}")

    fake.pub("amcl_high_cov")
    ev, idx = next_location(idx, "location(amcl_high_cov)")
    loc = ev.get("location") or {}
    check("高协方差 → DEGRADED（收到≠OK，绝不 LIVE）",
          loc.get("localization_status") == "DEGRADED"
          and approx(loc.get("covariance_xy"), 9.0), json.dumps(loc))

    fake.pub("amcl_stale")
    ev, idx = next_location(idx, "location(amcl_stale)")
    loc = ev.get("location") or {}
    check("旧 stamp → STALE（保留但绝不 LIVE）",
          loc.get("localization_status") == "STALE", json.dumps(loc))

    rc = ap.terminate()
    check("SIGTERM 优雅退出 rc=0（回调线程随 spin 关闭）", rc == 0, f"rc={rc}")


# ---------------- S5 Provider 分开 / 默认 none ----------------
def s5_provider_separation(fake: FakePub) -> None:
    section("S5 Cartographer 分开测试 / 双源防抢占 / 默认 none / 非法回落 none")
    ap = AdapterProc({"FIREBOT_LOCATION_PROVIDER": "cartographer_tracked_pose"})
    ev, idx = ap.wait_event_match(lambda e: e.get("type") == "ready", 0,
                                  timeout=30.0, label="ready")
    p = ev.get("providers") or {}
    check("cartographer_tracked_pose=True", p.get("cartographer_tracked_pose") is True)
    check("amcl_pose 未订阅（分开测试：Fake AMCL ≠ Cartographer 验证）",
          p.get("amcl_pose") is not True)
    fake.pub("tracked_good")
    ev, idx = ap.wait_event_match(lambda e: e.get("type") == "location", idx,
                                  label="location(tracked_good)")
    loc = ev.get("location") or {}
    check("Cartographer 好样本 OK（PoseStamped）",
          ev.get("reason") is None and loc.get("localization_status") == "OK"
          and loc.get("provider") == "cartographer_tracked_pose", json.dumps(loc))
    check("PoseStamped 无 covariance 值（非 AMCL 不携带协方差）",
          loc.get("covariance_xy") is None)
    before = ap.count_events("location")
    fake.pub("amcl_good")
    time.sleep(2.5)
    check("Cartographer 运行不收 AMCL 消息（双源防抢占）",
          ap.count_events("location") == before)
    fake.pub("tracked_wrong_frame")
    ev, idx = ap.wait_event_match(lambda e: e.get("type") == "location", idx,
                                  label="location(tracked_wrong_frame)")
    check("tracked 错 frame → WRONG_FRAME（fail-closed）",
          ev.get("location") is None and ev.get("reason") == "WRONG_FRAME",
          f"reason={ev.get('reason')}")
    rc = ap.terminate()
    check("Cartographer 运行 SIGTERM rc=0", rc == 0, f"rc={rc}")

    ap2 = AdapterProc({"FIREBOT_LOCATION_PROVIDER": "none"})
    ev2, idx2 = ap2.wait_event_match(lambda e: e.get("type") == "ready", 0,
                                     timeout=30.0, label="ready")
    p2 = ev2.get("providers") or {}
    check("默认 none：amcl 未订阅", p2.get("amcl_pose") is not True)
    check("默认 none：cartographer 未订阅", p2.get("cartographer_tracked_pose") is not True)
    b2 = ap2.count_events("location")
    fake.pub("tracked_good")
    fake.pub("amcl_good")
    time.sleep(2.5)
    check("默认 none：typed location 无任何事件", ap2.count_events("location") == b2)
    fake.pub("placeholder_location")
    ev2b, idx2 = ap2.wait_event_match(lambda e: e.get("type") == "location", idx2,
                                      label="location(placeholder)")
    check("placeholder 通道仍可用（来源显式标注）",
          (ev2b.get("location") or {}).get("provider") == "firebot_bridge_placeholder")
    rc = ap2.terminate()
    check("none 运行 SIGTERM rc=0", rc == 0, f"rc={rc}")

    ap3 = AdapterProc({"FIREBOT_LOCATION_PROVIDER": "banana"})
    ev3, _ = ap3.wait_event_match(lambda e: e.get("type") == "ready", 0,
                                  timeout=30.0, label="ready")
    p3 = ev3.get("providers") or {}
    check("非法 provider 回落 none（绝不自动订阅/抢占）",
          p3.get("amcl_pose") is not True
          and p3.get("cartographer_tracked_pose") is not True)
    rc = ap3.terminate()
    check("非法值运行 SIGTERM rc=0", rc == 0, f"rc={rc}")


# ---------------- S6 地图身份与上行 fail-closed ----------------
def s6_map_identity(config: Config, state: BridgeState) -> None:
    section("S6 地图身份与上行 fail-closed（make_location 真实代码）")
    proto = Protocol(config.vehicle_id, "poc-boot-0001")
    sample = {
        "provider": "amcl_pose",
        "position": {"x": 1.0, "y": 2.0, "theta": 0.0},
        "frame_id": "map",
        "source_seq": 1,
        "ros_stamp_iso": "2026-12-05T00:00:01+00:00",
        "bridge_received_at": "2026-12-05T00:00:01+00:00",
        "localization_status": "OK",
        "covariance_xy": 0.05,
    }
    state.clear_location()
    if state.accept_location_sample(dict(sample), "gen1:amcl_pose") is not None:
        raise AssertionError("样本未被接受")
    msg = make_location(proto, state, config)  # location_enabled=true（环境已设）
    check("enabled+完整身份→上行", msg is not None)
    check("map_code/map_version/map_checksum 只来自配置（ROS topic 零影响）",
          msg is not None and msg.get("map_code") == "poc-map"
          and msg.get("map_version") == "poc-1"
          and msg.get("map_checksum") == "poc-checksum-0123"
          and msg.get("site_code") == "POC_SITE", json.dumps(msg or {}))
    check("ROS 观测时间与 envelope 时间分离",
          msg is not None and msg.get("ros_observed_at") == "2026-12-05T00:00:01+00:00")
    disabled = SimpleNamespace(location_enabled=False)
    check("location_enabled=false→不上行（地图身份未确认 fail-closed，默认基线）",
          make_location(proto, state, disabled) is None)
    state.clear_location()
    if state.accept_location_sample({**sample, "source_seq": 2, "frame_id": "odom"},
                                    "gen1:amcl_pose") is not None:
        raise AssertionError("wrong frame 样本未被接受")
    check("wrong frame→不上行（belt & braces）", make_location(proto, state, config) is None)
    # ROS 层 header.seq 由发布端自动单调递增（S3 已证）；乱序/回退只可能来自多发布源
    # 或重连边角 —— 守卫在状态层（真实 BridgeState.accept_location_sample）验证：
    state.clear_location()
    if state.accept_location_sample(
            {**sample, "source_seq": 5, "position": {"x": 5.0, "y": 5.0, "theta": 0.0}},
            "gen2:amcl_pose") is not None:
        raise AssertionError("seq=5 样本未被接受")
    rejected = state.accept_location_sample(
        {**sample, "source_seq": 3, "position": {"x": 3.0, "y": 3.0, "theta": 0.0}},
        "gen2:amcl_pose")
    check("seq 回退拒绝（SEQ_REGRESSION，fail-closed）", rejected == "SEQ_REGRESSION",
          f"rejected={rejected}")
    check("回退样本不刷新（旧值不被替换）",
          (state.last_location or {}).get("source_seq") == 5)


# ---------------- S7 容器内单测套件 ----------------
def s7_unit_suite() -> None:
    section("S7 容器内 bridge 单测套件（真实 ROS 环境 ros_types 全部就绪）")
    tests_dir = WS / "integration" / "ros1" / "vehicle-edge" / "tests"
    env = os.environ.copy()
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    cmd = [
        sys.executable, "-m", "pytest", str(tests_dir),
        "--ignore=" + str(tests_dir / "test_e2e_sim_chain.py"),
        "-q", "-p", "no:cacheprovider", "--tb=short",
        # 仓库 addopts 含 --maxfail=1；POC 容器一轮跑完收集全部失败（更快暴露 Py3.8 兼容点）。
        "-o", "addopts=-q",
        # 仓库 pyproject 的 starlette 弃用警告过滤器引用其私有索引 1.6.0 才有的警告类
        # （公开 PyPI 无该类，解析即失败）；该过滤器只与 API httpx TestClient 弃用提示
        # 有关，与车辆侧桥接测试无关 —— POC 容器以通用弃用过滤器等价覆盖。
        "-o", "filterwarnings=ignore::DeprecationWarning",
        "--junitxml=" + str(OUT / "pytest-container.xml"),
    ]
    log(f"  $ {' '.join(cmd)}")
    try:
        proc = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=600)
    except subprocess.TimeoutExpired:
        check("pytest 全 PASS", False, "timeout 600s")
        return
    raw = (proc.stdout or "") + (proc.stderr or "")
    (OUT / "pytest-container.log").write_text(raw, encoding="utf-8")
    log("\n".join(raw.splitlines()[-25:]))
    check("pytest 全 PASS", proc.returncode == 0, f"rc={proc.returncode}")


# ---------------- S8 汇总 ----------------
def s8_summary() -> int:
    section("S8 汇总")
    summary = {
        "schema": "firebot.poc-summary",
        "schema_version": 1,
        "poc": "R002-R11 Phase C ROS Noetic",
        "environment": (OUT / "00-environment.txt").read_text(encoding="utf-8")
        if (OUT / "00-environment.txt").exists() else "",
        "total_checks": TOTAL_CHECKS,
        "passed": TOTAL_CHECKS - len(FAILED),
        "failed": len(FAILED),
        "failures": FAILED,
    }
    (OUT / "summary.json").write_text(
        json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf-8")
    log(f"POC_RESULT {'PASS' if not FAILED else 'FAIL'} "
        f"total={TOTAL_CHECKS} pass={TOTAL_CHECKS - len(FAILED)} fail={len(FAILED)}")
    return 0 if not FAILED else 1


def main() -> int:
    global OUT, TRANSCRIPT
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", default="/out")
    args = parser.parse_args()
    OUT = Path(args.out)
    OUT.mkdir(parents=True, exist_ok=True)
    TRANSCRIPT = open(str(OUT / "00-runner-transcript.log"), "a", encoding="utf-8")
    try:
        s1_environment()
        s2_master_unavailable()
        master = Roscore()
        state = BridgeState()
        config = Config()
        manager = RosChildManager(config, state)
        fake: FakePub | None = None
        try:
            fake = s3_lifecycle(manager, state, master)  # master 就绪后创建并返回 fake publisher
            s4_amcl_evidence(fake)
            s5_provider_separation(fake)
        finally:
            if fake is not None:
                fake.stop()
            manager.stop()
            master.stop()
        s6_map_identity(config, state)
        s7_unit_suite()
        return s8_summary()
    finally:
        if TRANSCRIPT:
            TRANSCRIPT.close()


if __name__ == "__main__":
    raise SystemExit(main())
