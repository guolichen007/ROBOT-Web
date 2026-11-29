"""WEB-R3 real-stack SIM mission flows on the REAL corp map (isolated loopback stack only).

Processes: API + PostgreSQL + Redis + mosquitto + mqtt-ingress + mock-robot (firebot-sim-r002-01
reporting a corp pose) + vite preview + chrome-headless-shell. This script plays ONLY the SIM
EXECUTOR (SceneLoadReceipt / MissionFeedback on _sim/v21/...); everything else is decided by the
running platform, and every console action is a real browser click (scripts/r3-console-ui.mjs).
The executor is the SIM mock, NOT Gazebo: the mock vehicle never moves by itself, so a mission
is confirmed SUCCEEDED by the platform only when the target is where the mock vehicle stands.

Flows: 1 import corp -> publish -> SIM load -> home confirms; 2 patrol via route dialog ->
feedback incl. WAITING_OBSTACLE -> platform-confirmed final; 3 navigate to a map point -> confirmed;
5 navigate -> vehicle PAUSED -> operator cancel request -> CANCELLED; out-of-order feedback; a
REJECTED mission -> FAILED; 4 HOME return -> vehicle SUCCEEDED claim NOT confirmed (pose 1.4 m off)
-> stays "待终态确认".
usage: python scripts/r3_sim_mission_flows.py <resource_dir> <out_dir>
env: SIM mock checksum TEST-ONLY via R3_TEST_CHECKSUM (default mock-corp-checksum)
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import httpx
import paho.mqtt.client as mqtt

API = "http://127.0.0.1:8000/api/v1"
VEH = "firebot-sim-r002-01"
CV = "2.1.0-draft.3"
ROOT = Path(__file__).resolve().parents[1]
LOG: list[dict] = []


def step(name: str, ok: bool, **detail) -> None:
    LOG.append({"step": name, "ok": ok, **detail})
    print(("PASS " if ok else "FAIL ") + name, json.dumps(detail, ensure_ascii=False)[:400])
    if not ok:
        raise SystemExit(1)


def now() -> str:
    return datetime.now(UTC).isoformat()


def main() -> None:
    resource, out = sys.argv[1], Path(sys.argv[2])
    out.mkdir(parents=True, exist_ok=True)
    c = httpx.Client(timeout=30)
    pw = "Firebot-E2E-Changed-2026!"

    def ui(action: str, name: str, *args: str) -> dict:
        r = subprocess.run(
            ["node", "scripts/r3-console-ui.mjs", str(out), VEH, action, name, *args],
            cwd=ROOT / "apps/web",
            capture_output=True,
            text=True,
            timeout=90,
        )
        line = [x for x in r.stdout.splitlines() if x.startswith("{")]
        if r.returncode != 0 or not line:
            step(f"ui_{name}", False, stderr=r.stderr[-600:])
        data = json.loads(line[-1])
        (out / f"ui_{name}.json").write_text(json.dumps(data, ensure_ascii=False, indent=1))
        if data["errors"]:
            step(f"ui_{name}_page_errors", False, errors=data["errors"])
        return data

    # first browser login performs the forced password change; then API login
    subprocess.run(
        ["node", "scripts/r1c-peek.mjs", "/tmp"],
        cwd=ROOT / "apps/web",
        capture_output=True,
        env={**os.environ, "SIZES": "1366x768"},
        timeout=90,
    )
    tok = c.post(f"{API}/auth/login", json={"username": "admin", "password": pw}).json()
    c.headers["Authorization"] = f"Bearer {tok['access_token']}"
    mq = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=f"sim-exec-{uuid4().hex[:6]}")
    mq.connect("127.0.0.1", 1883)
    mq.loop_start()

    def pub(kind: str, body: dict) -> None:
        mq.publish(f"_sim/v21/{VEH}/{kind}", json.dumps(body), qos=1).wait_for_publish(5)
        time.sleep(0.7)

    robot = None
    for _ in range(40):
        robot = next(
            r for r in c.get(f"{API}/monitor/snapshot").json()["robots"] if r["vehicle_id"] == VEH
        )
        if (
            robot["online_state"] == "ONLINE"
            and robot.get("boot_id")
            and robot.get("x") is not None
        ):
            break
        time.sleep(0.5)
    step(
        "sim_vehicle_online_on_corp",
        robot["online_state"] == "ONLINE",
        boot=robot["boot_id"],
        pose=[robot.get("x"), robot.get("y")],
    )
    boot = robot["boot_id"]

    # ---------------- flow 1: import -> publish -> SIM load -> home confirms
    rep = out / "import_corp.json"
    r = subprocess.run(
        [
            sys.executable,
            "scripts/r2_import_corp_scene.py",
            resource,
            str(rep),
            "--api",
            API,
            "--version",
            "corp-r3-sim",
            "--bind",
            VEH,
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        env={**os.environ, "FIREBOT_API_PASSWORD": pw},
    )
    step(
        "f1_import_corp_via_api",
        r.returncode == 0,
        stdout=r.stdout.strip()[-200:],
        stderr=r.stderr[-300:],
    )
    sid = json.loads(rep.read_text())["scene_id"]
    s = c.get(f"{API}/scenes/{sid}").json()
    s = c.put(
        f"{API}/scenes/{sid}/nav-map-checksum",
        json={
            "expected_revision": s["revision"],
            "map_checksum": os.environ.get("R3_TEST_CHECKSUM", "mock-corp-checksum"),
        },
    ).json()
    v = c.get(f"{API}/scenes/console/{VEH}").json()
    step(
        "f1_draft_admission_refused",
        not v["mission_admission"]["actions"]["patrol_start"]["allowed"]
        and "SCENE_DRAFT" in v["mission_admission"]["actions"]["patrol_start"]["reasons"],
        reasons=v["mission_admission"]["actions"]["patrol_start"]["reasons"],
    )
    d = ui("shot", "f1_home_draft")
    step("f1_home_draft_buttons_disabled", d["facts"]["patrol_enabled"] is False, facts=d["facts"])
    r = c.post(f"{API}/scenes/{sid}/publish", json={"expected_revision": s["revision"]})
    step("f1_publish", r.status_code == 200, digest=r.json().get("scene_digest"))
    m = c.get(f"{API}/scenes/{sid}/manifest").json()
    step("f1_manifest_digest_v2", m["manifest"]["digest_alg"] == "scene-digest/2")
    d = ui("shot", "f1_home_published_not_loaded")
    step("f1_published_not_loaded_refused", d["facts"]["patrol_enabled"] is False, facts=d["facts"])
    lr = c.post(f"{API}/scenes/{sid}/load", json={"vehicle_id": VEH})
    step("f1_sim_load_request", lr.status_code == 202, code=lr.status_code)
    load = lr.json()
    receipt = {
        "contract_version": CV,
        "kind": "SceneLoadReceipt",
        "receipt_id": str(uuid4()),
        "load_id": load["load_id"],
        "vehicle_id": VEH,
        "environment": "SIM",
        "boot_id": boot,
        "seq": 1,
        "scene_id": load["scene_id"],
        "scene_version": load["scene_version"],
        "scene_digest": load["scene_digest"],
        "nav_map_checksum": load["nav_map_checksum"],
        "result": "LOADED",
        "reason_code": None,
        "loaded_at": now(),
        "reported_at": now(),
    }
    pub("scene_receipt", {**receipt, "receipt_id": str(uuid4()), "boot_id": str(uuid4())})
    st = c.get(f"{API}/scenes/sim-vehicles/{VEH}/loaded-scene").json()
    step("f1_old_boot_receipt_not_confirmed", st["load_state"] == "LOAD_PENDING", state=st)
    pub("scene_receipt", receipt)
    st = c.get(f"{API}/scenes/sim-vehicles/{VEH}/loaded-scene").json()
    step("f1_receipt_confirms_load", st["load_state"] == "LOADED_CONFIRMED", state=st)
    v = c.get(f"{API}/scenes/console/{VEH}").json()
    step(
        "f1_admission_after_load",
        v["mission_admission"]["actions"]["patrol_start"]["allowed"],
        mode=v["mode"],
        identity=v["map_identity"]["state"],
        pose=v["pose"]["state"],
        reasons=v["mission_admission"]["actions"]["patrol_start"]["reasons"],
    )
    d = ui("shot", "f1_home_loaded_confirmed")
    step(
        "f1_home_loaded_confirmed",
        "已加载" in (d["facts"]["mode"] or "") and d["facts"]["patrol_enabled"],
        facts=d["facts"],
    )

    seq = [100]

    def task_of(mid: str) -> dict:
        return c.get(f"{API}/scenes/sim-missions/{mid}").json()

    def fb(mid: str, req: dict, state: str, wp: int, total: int, goal=None, **extra) -> dict:
        seq[0] += 1
        body = {
            "contract_version": CV,
            "kind": "MissionFeedback",
            "vehicle_id": VEH,
            "environment": "SIM",
            "boot_id": boot,
            "seq": extra.pop("seq", seq[0]),
            "mission_id": mid,
            "command_id": req["command_id"],
            "execution_gen": 1,
            "goal_id": goal,
            "state": state,
            "phase": state,
            "progress": extra.pop("progress", 0),
            "waypoint_index": wp,
            "waypoint_total": total,
            "current_point_id": None,
            "observed_at": now(),
            **extra,
        }
        pub("mission_feedback", body)
        return task_of(mid)

    def latest_mission() -> tuple[str, dict]:
        tasks = [t for t in c.get(f"{API}/tasks?limit=20").json() if t["type"] == "SIM_V21_MISSION"]
        t = max(tasks, key=lambda x: x["created_at"])
        mid = t["parameters_json"]["mission_id"]
        return mid, task_of(mid)["mission_request"]

    def settle(mid: str, want: str) -> dict:
        t = task_of(mid)
        for _ in range(12):
            if t["status"] == want:
                break
            time.sleep(0.5)
            t = task_of(mid)
        return t

    manifest = m["manifest"]
    pts = {p["code"]: p for p in manifest["points"]}
    wp08 = pts["WP08"]["pose"]

    # ---------------- flow 2: patrol via the route dialog
    d = ui("patrol", "f2_patrol")
    step(
        "f2_patrol_dialog_and_confirm",
        d["confirm_enabled"] and "CORP-REF" in d["dialog"],
        dialog=d["dialog"][:200],
    )
    mid, req = latest_mission()
    step(
        "f2_patrol_request_frozen",
        req["mission_kind"] == "PATROL" and len(req["route_snapshot"]["waypoints"]) == 8,
        waypoints=len(req["route_snapshot"]["waypoints"]),
    )
    t = fb(mid, req, "ACCEPTED", 0, 8)
    for i in range(4):
        t = fb(mid, req, "EXECUTING", i, 8, goal=f"p-{i}", progress=10 * (i + 1))
    t = fb(mid, req, "WAITING_OBSTACLE", 3, 8, goal="p-3", progress=40, obstacle_since=now())
    d = ui("shot", "f2_waiting_obstacle")
    step(
        "f2_waiting_obstacle_shown",
        t["phase"] == "WAITING_OBSTACLE" and "等待障碍" in (d["facts"]["mission"] or ""),
        phase=t["phase"],
        strip=d["facts"]["mission"],
    )
    for i in range(3, 8):
        t = fb(mid, req, "EXECUTING", i, 8, goal=f"p-{i}", progress=50 + 6 * i)
    t = fb(
        mid, req, "SUCCEEDED", 7, 8, goal="p-7", progress=100, final_pose={**wp08}, stationary=True
    )
    t = settle(mid, "SUCCEEDED")
    step(
        "f2_platform_confirms_patrol",
        t["status"] == "SUCCEEDED" and t["confirm_code"] == "OK",
        status=t["status"],
        confirm=t["confirm_code"],
    )
    late = fb(mid, req, "EXECUTING", 7, 8, goal="p-7", progress=99)
    step(
        "f2_late_feedback_after_terminal_rejected",
        late["status"] == "SUCCEEDED" and sum(late["rejected"].values()) >= 1,
        rejected=late["rejected"],
    )
    ui("shot", "f2_patrol_done")

    # ---------------- flow 3: navigate to a map point (WP08 = where the mock stands)
    d = ui("point", "f3_navigate_wp08", "WP08")
    step("f3_point_go_enabled", d["go_enabled"], bar=d["facts"]["point_bar"])
    mid, req = latest_mission()
    step(
        "f3_navigate_request",
        req["mission_kind"] == "NAVIGATE_TO_POINT"
        and req["target"]["point_id"] == pts["WP08"]["point_id"],
    )
    fb(mid, req, "ACCEPTED", 0, 1)
    fb(mid, req, "EXECUTING", 0, 1, goal="n-0", progress=50)
    fb(mid, req, "SUCCEEDED", 0, 1, goal="n-0", progress=100, final_pose={**wp08}, stationary=True)
    t = settle(mid, "SUCCEEDED")
    step("f3_navigate_confirmed", t["status"] == "SUCCEEDED", confirm=t["confirm_code"])

    # ---------------- flow 5: pause (vehicle-reported) -> operator cancel -> CANCELLED; FAILED path
    d = ui("point", "f5_navigate_wp01", "WP01")
    mid, req = latest_mission()
    fb(mid, req, "ACCEPTED", 0, 1)
    fb(mid, req, "EXECUTING", 0, 1, goal="c-0", progress=20)
    t = fb(mid, req, "PAUSED", 0, 1, goal="c-0", progress=20)
    step(
        "f5_vehicle_paused_shown",
        t["phase"] == "PAUSED" and t["status"] == "EXECUTING",
        phase=t["phase"],
    )
    old = fb(mid, req, "EXECUTING", 0, 1, goal="c-0", progress=10, seq=seq[0] - 2)
    step(
        "f5_out_of_order_feedback_rejected",
        old["rejected"].get("STALE_SEQ", 0) >= 1,
        rejected=old["rejected"],
    )
    d = ui("cancel", "f5_cancel_request")
    t = task_of(mid)
    step(
        "f5_cancel_is_a_request",
        t["cancel_requested_at"] and t["status"] == "EXECUTING",
        status=t["status"],
        strip=d["facts"]["mission"],
    )
    t = fb(mid, req, "CANCELLED", 0, 1, goal="c-0", progress=20)
    step("f5_cancelled_by_executor_receipt", t["status"] == "CANCELLED", status=t["status"])
    d = ui("point", "f5_navigate_wp02_rejected", "WP02")
    mid, req = latest_mission()
    t = fb(mid, req, "REJECTED", 0, 1, failure_code="GOAL_UNREACHABLE")
    step("f5_rejected_becomes_failed", t["status"] == "FAILED", status=t["status"])
    ui("shot", "f5_after_failed")

    # ---------------- flow 4: HOME return; vehicle claims success 1.4 m away -> not confirmed
    d = ui("home", "f4_return_home")
    step("f4_home_enabled", d["home_enabled"], facts=d["facts"])
    mid, req = latest_mission()
    home = pts["HOME"]
    step(
        "f4_return_home_targets_scene_home",
        req["mission_kind"] == "RETURN_HOME" and req["target"]["point_id"] == home["point_id"],
        target=req["target"],
    )
    fb(mid, req, "ACCEPTED", 0, 1)
    fb(mid, req, "EXECUTING", 0, 1, goal="h-0", progress=60)
    fb(
        mid,
        req,
        "SUCCEEDED",
        0,
        1,
        goal="h-0",
        progress=100,
        final_pose={**home["pose"]},
        stationary=True,
    )
    time.sleep(2.5)
    t = task_of(mid)
    step(
        "f4_claim_not_confirmed_without_evidence",
        t["status"] != "SUCCEEDED" and t["phase"] == "SUCCEEDED_UNCONFIRMED",
        status=t["status"],
        confirm=t["confirm_code"],
    )
    d = ui("shot", "f4_pending_final_confirmation")
    step(
        "f4_console_shows_pending_confirmation",
        "待平台终态确认" in (d["facts"]["mission"] or ""),
        strip=d["facts"]["mission"],
    )
    v = c.get(f"{API}/scenes/console/{VEH}").json()
    step(
        "f4_new_task_blocked_while_unconfirmed",
        "TASK_CONFLICT" in v["mission_admission"]["actions"]["patrol_start"]["reasons"],
    )
    for size in ("1366x768", "1920x1080"):
        ui("shot", f"f4_pending_{size}", "", size)
    mq.loop_stop()
    (out / "r3_sim_flows.json").write_text(
        json.dumps({"steps": LOG, "scene_id": sid}, ensure_ascii=False, indent=1)
    )
    print(f"R3_SIM_FLOWS PASS {len(LOG)} steps")


if __name__ == "__main__":
    main()
