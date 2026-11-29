"""WEB-R4 real-stack SIM lifecycle flows on the REAL corp map (isolated loopback stack only).

Processes (scripts via stack.sh): API + PostgreSQL + Redis + mosquitto + mqtt-ingress +
task-worker + mock-robot (firebot-sim-r002-01, NOT Gazebo: it stands still where it is placed and
publishes canonical location at 10 Hz) + vite preview + chrome-headless-shell. This script plays
ONLY the SIM EXECUTOR (SceneLoadReceipt / MissionFeedback on _sim/v21/...); every decision is
made by the running platform; console actions are real browser clicks (r3-console-ui.mjs).

Each phase is one stack run; a stack restart restarts the mock = a REAL new boot session.
  A  mock @ WP08 (fresh DB): import corp -> publish -> SIM load; queued mission cancelled by the
     executor before start (DISPATCHED -> CANCELLED); navigate WP08 -> platform success from >= 3
     independent ingress frames; R002 (SCENE_V2) shows 未配置 and every legacy entry is refused.
  B  mock @ WP08 (new boot): reload; HOME claim 1.4 m off -> never success -> worker
     CONFIRM_TIMEOUT -> NEEDS_REVIEW (console) -> UI disposition -> FAILED; then a WP01 mission is
     accepted and left open.
  C  mock @ HOME (new boot): the open WP01 mission is INTERRUPTED_REBOOT (NEEDS_REVIEW), old-boot
     feedback refused, disposition; reload; normal HOME return -> platform-confirmed SUCCEEDED ->
     history -> next mission admissible.
usage: python scripts/r4_sim_lifecycle_flows.py <A|B|C> <resource_dir> <out_dir>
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
PW = "Firebot-E2E-Changed-2026!"
LOG: list[dict] = []


def step(name: str, ok: bool, **detail) -> None:
    LOG.append({"step": name, "ok": bool(ok), **detail})
    print(("PASS " if ok else "FAIL ") + name, json.dumps(detail, ensure_ascii=False)[:400])
    if not ok:
        raise SystemExit(1)


def now() -> str:
    return datetime.now(UTC).isoformat()


class Flow:
    def __init__(self, out: Path) -> None:
        self.out = out
        self.c = httpx.Client(timeout=30)
        subprocess.run(
            ["node", "scripts/r1c-peek.mjs", "/tmp"],
            cwd=ROOT / "apps/web",
            capture_output=True,
            env={**os.environ, "SIZES": "1366x768"},
            timeout=90,
        )
        tok = self.c.post(f"{API}/auth/login", json={"username": "admin", "password": PW}).json()
        self.c.headers["Authorization"] = f"Bearer {tok['access_token']}"
        self.mq = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=f"r4-{uuid4().hex[:6]}")
        self.mq.connect("127.0.0.1", 1883)
        self.mq.loop_start()
        self.seq = int(time.time())  # monotonic across phases of one boot
        self.boot = self.wait_online()

    def ui(self, action: str, name: str, *args: str, vehicle: str = VEH) -> dict:
        r = subprocess.run(
            ["node", "scripts/r3-console-ui.mjs", str(self.out), vehicle, action, name, *args],
            cwd=ROOT / "apps/web",
            capture_output=True,
            text=True,
            timeout=90,
        )
        line = [x for x in r.stdout.splitlines() if x.startswith("{")]
        if r.returncode != 0 or not line:
            step(f"ui_{name}", False, stderr=r.stderr[-600:])
        data = json.loads(line[-1])
        (self.out / f"ui_{name}.json").write_text(json.dumps(data, ensure_ascii=False, indent=1))
        if data["errors"]:
            step(f"ui_{name}_page_errors", False, errors=data["errors"])
        return data

    def pub(self, kind: str, body: dict) -> None:
        self.mq.publish(f"_sim/v21/{VEH}/{kind}", json.dumps(body), qos=1).wait_for_publish(5)
        time.sleep(0.7)

    def wait_online(self) -> str:
        robot: dict = {}
        for _ in range(40):
            robot = next(
                r
                for r in self.c.get(f"{API}/monitor/snapshot").json()["robots"]
                if r["vehicle_id"] == VEH
            )
            if robot["online_state"] == "ONLINE" and robot.get("boot_id") and robot.get("x"):
                break
            time.sleep(0.5)
        step(
            "vehicle_online",
            robot.get("online_state") == "ONLINE",
            boot=robot.get("boot_id"),
            pose=[robot.get("x"), robot.get("y")],
        )
        return robot["boot_id"]

    def load(self, sid: str, tag: str) -> None:
        lr = self.c.post(f"{API}/scenes/{sid}/load", json={"vehicle_id": VEH})
        step(f"{tag}_load_request", lr.status_code == 202, code=lr.status_code, body=lr.text[:200])
        load = lr.json()
        self.pub(
            "scene_receipt",
            {
                "contract_version": CV,
                "kind": "SceneLoadReceipt",
                "receipt_id": str(uuid4()),
                "load_id": load["load_id"],
                "vehicle_id": VEH,
                "environment": "SIM",
                "boot_id": self.boot,
                "seq": 1,
                "scene_id": load["scene_id"],
                "scene_version": load["scene_version"],
                "scene_digest": load["scene_digest"],
                "nav_map_checksum": load["nav_map_checksum"],
                "result": "LOADED",
                "reason_code": None,
                "loaded_at": now(),
                "reported_at": now(),
            },
        )
        st = self.c.get(f"{API}/scenes/sim-vehicles/{VEH}/loaded-scene").json()
        step(f"{tag}_load_confirmed", st["load_state"] == "LOADED_CONFIRMED", state=st)

    def task(self, mid: str) -> dict:
        return self.c.get(f"{API}/scenes/sim-missions/{mid}").json()

    def fb(
        self, mid: str, req: dict, state: str, wp: int, total: int, goal=None, boot=None, **extra
    ) -> dict:
        self.seq += 1
        self.pub(
            "mission_feedback",
            {
                "contract_version": CV,
                "kind": "MissionFeedback",
                "vehicle_id": VEH,
                "environment": "SIM",
                "boot_id": boot or self.boot,
                "seq": self.seq,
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
            },
        )
        return self.task(mid)

    def latest(self) -> tuple[str, dict]:
        tasks = [
            t for t in self.c.get(f"{API}/tasks?limit=50").json() if t["type"] == "SIM_V21_MISSION"
        ]
        t = max(tasks, key=lambda x: x["created_at"])
        mid = t["parameters_json"]["mission_id"]
        return mid, self.task(mid)["mission_request"]

    def wait(self, mid: str, pred, tries: int = 40, delay: float = 0.5) -> dict:
        t = self.task(mid)
        for _ in range(tries):
            if pred(t):
                break
            time.sleep(delay)
            t = self.task(mid)
        return t

    def close(self, name: str, state: dict) -> None:
        self.mq.loop_stop()
        (self.out / f"r4_phase_{name}.json").write_text(
            json.dumps({"steps": LOG, **state}, ensure_ascii=False, indent=1)
        )
        print(f"R4_SIM_PHASE_{name} PASS {len(LOG)} steps")


def phase_a(f: Flow, resource: str) -> dict:
    rep = f.out / "import_corp.json"
    r = subprocess.run(
        [
            sys.executable,
            "scripts/r2_import_corp_scene.py",
            resource,
            str(rep),
            "--api",
            API,
            "--version",
            "corp-r4-sim",
            "--bind",
            VEH,
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        env={**os.environ, "FIREBOT_API_PASSWORD": PW},
    )
    step("a_import_corp", r.returncode == 0, stderr=r.stderr[-300:])
    sid = json.loads(rep.read_text())["scene_id"]
    s = f.c.get(f"{API}/scenes/{sid}").json()
    s = f.c.put(
        f"{API}/scenes/{sid}/nav-map-checksum",
        json={
            "expected_revision": s["revision"],
            "map_checksum": os.environ.get("R3_TEST_CHECKSUM", "mock-corp-checksum"),
        },
    ).json()
    r = f.c.post(f"{API}/scenes/{sid}/publish", json={"expected_revision": s["revision"]})
    step("a_publish", r.status_code == 200)
    m = f.c.get(f"{API}/scenes/{sid}/manifest").json()["manifest"]
    step(
        "a_nav_map_version_is_nav_content",
        m["nav_map"]["map_version"].startswith("nav-"),
        map_version=m["nav_map"]["map_version"],
        scene_version=m["scene_version"],
    )
    f.load(sid, "a")
    pts = {p["code"]: p for p in m["points"]}

    # A1 queued mission cancelled before start: DISPATCHED -> CANCELLED (R3: ILLEGAL_TRANSITION)
    d = f.ui("point", "a1_navigate_wp02", "WP02")
    mid, req = f.latest()
    d = f.ui("cancel", "a1_cancel_queued")
    t = f.task(mid)
    step(
        "a1_cancel_is_request",
        bool(t["cancel_requested_at"]) and t["status"] == "QUEUED",
        status=t["status"],
    )
    t = f.fb(mid, req, "CANCELLED", 0, 1)
    step(
        "a1_queued_cancel_confirmed",
        t["status"] == "CANCELLED" and not t["rejected"],
        status=t["status"],
        rejected=t["rejected"],
    )

    # A2 navigate to WP08 (where the mock stands): success from >= 3 independent ingress frames
    d = f.ui("point", "a2_navigate_wp08", "WP08")
    step("a2_go_enabled", d["go_enabled"], bar=d["facts"]["point_bar"])
    step(
        "a2_overlap_picker_offered_wp08_and_home",
        {"WP08", "HOME"} <= set(d.get("overlap") or []),
        overlap=d.get("overlap"),
    )
    mid, req = f.latest()
    step(
        "a2_request_freezes_nav_map_code",
        req.get("nav_map_code") == m["nav_map"]["map_code"],
        nav_map_code=req.get("nav_map_code"),
    )
    f.fb(mid, req, "ACCEPTED", 0, 1)
    f.fb(mid, req, "EXECUTING", 0, 1, goal="n-0", progress=50)
    f.fb(
        mid,
        req,
        "SUCCEEDED",
        0,
        1,
        goal="n-0",
        progress=100,
        final_pose={**pts["WP08"]["pose"]},
        stationary=True,
    )
    t = f.wait(mid, lambda x: x["status"] == "SUCCEEDED")
    ev = (t.get("terminal_evidence") or {}).get("stationary_samples") or []
    seqs = [e["seq"] for e in ev]
    step(
        "a2_platform_confirms_with_3_independent_frames",
        t["status"] == "SUCCEEDED"
        and len(ev) == 3
        and len(set(seqs)) == 3
        and seqs == sorted(seqs)
        and all(e["boot_id"] == f.boot for e in ev),
        status=t["status"],
        confirm=t["confirm_code"],
        seqs=seqs,
    )
    f.ui("shot", "a2_wp08_confirmed")

    # A3 R002 (SCENE_V2): no legacy map, no legacy task entry
    v = f.c.get(f"{API}/scenes/console/R002").json()
    step(
        "a3_r002_scene_v2_no_legacy_map",
        v["business_mode"] == "SCENE_V2" and v["legacy_map_allowed"] is False,
        scene_status=v["scene_status"],
    )
    refused = {}
    for url, body in [
        ("/tasks/return-dock", {"robot_id": "R002"}),
        ("/tasks/patrol-plan", {"robot_id": "R002", "patrol_plan_id": str(uuid4())}),
        ("/robots/R002/commands/return-dock", {"params": {}}),
        ("/robots/R002/navigate-preset", {"navigation_preset_id": str(uuid4())}),
    ]:
        r = f.c.post(f"{API}{url}", json=body, headers={"Idempotency-Key": str(uuid4())})
        refused[url] = (r.status_code, r.json().get("error", {}).get("code"))
    step(
        "a3_r002_legacy_entries_refused",
        all(x == (409, "VEHICLE_REQUIRES_SCENE_V2") for x in refused.values()),
        refused=refused,
    )
    r1 = f.c.get(f"{API}/scenes/console/R001").json()
    step("a3_r001_legacy_kept", r1["business_mode"] == "LEGACY_V1")
    d = f.ui("plain", "a3_r002_console_not_configured", vehicle="R002")
    step(
        "a3_r002_console_shows_not_configured",
        "未配置业务场景" in (d["facts"]["map_empty"] or ""),
        facts=d["facts"]["map_empty"],
    )
    return {"scene_id": sid}


def phase_b(f: Flow, state: dict) -> dict:
    sid = state["scene_id"]
    v = f.c.get(f"{API}/scenes/console/{VEH}").json()
    step(
        "b_reboot_voided_load",
        "SCENE_NOT_LOADED_ON_VEHICLE" in v["mission_admission"]["common_reasons"],
    )
    f.load(sid, "b")
    m = f.c.get(f"{API}/scenes/{sid}/manifest").json()["manifest"]
    home = next(p for p in m["points"] if p["kind"] == "RETURN_HOME")
    d = f.ui("home", "b1_return_home_off")
    step("b1_home_enabled", d["home_enabled"])
    mid, req = f.latest()
    f.fb(mid, req, "ACCEPTED", 0, 1)
    f.fb(mid, req, "EXECUTING", 0, 1, goal="h-0", progress=60)
    f.fb(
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
    time.sleep(2)
    t = f.task(mid)
    step(
        "b1_claim_1_4m_off_not_confirmed",
        t["status"] != "SUCCEEDED" and t["confirm_code"] == "POSITION_OUT_OF_TOLERANCE",
        status=t["status"],
        confirm=t["confirm_code"],
    )
    t = f.wait(mid, lambda x: x["status"] == "NEEDS_REVIEW", tries=40, delay=1.0)
    step(
        "b1_confirm_timeout_needs_review",
        t["status"] == "NEEDS_REVIEW" and t["phase"] == "CONFIRM_TIMEOUT",
        review=t["review"],
    )
    v = f.c.get(f"{API}/scenes/console/{VEH}").json()
    step(
        "b1_review_blocks_new_tasks",
        "TASK_CONFLICT" in v["mission_admission"]["actions"]["return_home"]["reasons"],
    )
    d = f.ui("shot", "b1_needs_review")
    step(
        "b1_console_shows_review",
        d["facts"]["mission_status"] == "NEEDS_REVIEW"
        and "待人工核实" in (d["facts"]["mission"] or ""),
        strip=d["facts"]["mission"],
    )
    d = f.ui("dispose", "b1_dispose", "现场确认车辆停在HOME前1.4米处，未到位")
    t = f.task(mid)
    step(
        "b1_disposed_failed_not_success",
        t["status"] == "FAILED"
        and t["failure_code"] == "REVIEW_CONFIRM_TIMEOUT"
        and len(t["review"]["stationary_samples"]) == 3,
        status=t["status"],
        code=t["failure_code"],
    )
    d = f.ui("point", "b2_navigate_wp01_open", "WP01")
    mid2, req2 = f.latest()
    t = f.fb(mid2, req2, "ACCEPTED", 0, 1)
    step("b2_open_mission_accepted", t["status"] == "ACCEPTED", status=t["status"])
    return {**state, "open_mission": mid2, "open_request": req2, "old_boot": f.boot}


def phase_c(f: Flow, state: dict) -> dict:
    sid, mid = state["scene_id"], state["open_mission"]
    step("c_new_boot", f.boot != state["old_boot"], old=state["old_boot"], new=f.boot)
    t = f.wait(mid, lambda x: x["status"] == "NEEDS_REVIEW", tries=10)
    step(
        "c_reboot_interrupts_open_mission",
        t["status"] == "NEEDS_REVIEW" and t["phase"] == "INTERRUPTED_REBOOT",
        phase=t["phase"],
    )
    t = f.fb(mid, state["open_request"], "EXECUTING", 0, 1, goal="o-0", boot=state["old_boot"])
    step(
        "c_old_boot_feedback_refused",
        t["status"] == "NEEDS_REVIEW" and t["rejected"].get("BOOT_NOT_CURRENT", 0) >= 1,
        rejected=t["rejected"],
    )
    d = f.ui("shot", "c1_interrupted_reboot")
    step(
        "c1_console_shows_interruption",
        "车辆已重启" in (d["facts"]["mission"] or ""),
        strip=d["facts"]["mission"],
    )
    f.ui("dispose", "c1_dispose", "重启后现场确认车辆在HOME静止")
    t = f.task(mid)
    step(
        "c1_disposed", t["status"] == "FAILED" and t["failure_code"] == "REVIEW_INTERRUPTED_REBOOT"
    )
    f.load(sid, "c")
    d = f.ui("home", "c2_return_home")
    step("c2_home_enabled", d["home_enabled"])
    hid, req = f.latest()
    f.fb(hid, req, "ACCEPTED", 0, 1)
    f.fb(hid, req, "EXECUTING", 0, 1, goal="h2-0", progress=60)
    f.fb(
        hid,
        req,
        "SUCCEEDED",
        0,
        1,
        goal="h2-0",
        progress=100,
        final_pose={**req["target"]["pose"]},
        stationary=True,
    )
    t = f.wait(hid, lambda x: x["status"] == "SUCCEEDED")
    ev = (t.get("terminal_evidence") or {}).get("stationary_samples") or []
    step(
        "c2_home_return_platform_confirmed",
        t["status"] == "SUCCEEDED" and len(ev) == 3 and len({e["seq"] for e in ev}) == 3,
        confirm=t["confirm_code"],
        seqs=[e["seq"] for e in ev],
    )
    rows = f.c.get(f"{API}/tasks?limit=50").json()
    mine = [x for x in rows if x["type"] == "SIM_V21_MISSION"]
    step(
        "c2_history_lists_all_scene_missions",
        any(x["parameters_json"]["mission_id"] == hid and x["status"] == "SUCCEEDED" for x in mine),
        count=len(mine),
        statuses=sorted({x["status"] for x in mine}),
    )
    v = f.c.get(f"{API}/scenes/console/{VEH}").json()
    step(
        "c2_next_mission_admissible",
        v["mission_admission"]["actions"]["patrol_start"]["allowed"],
        reasons=v["mission_admission"]["actions"]["patrol_start"]["reasons"],
    )
    for size in ("1366x768", "1920x1080"):
        f.ui("shot", f"c2_home_done_{size}", "", size)
    return {**state, "home_mission": hid}


def main() -> None:
    phase, resource, out = sys.argv[1], sys.argv[2], Path(sys.argv[3])
    out.mkdir(parents=True, exist_ok=True)
    state_file = out / "r4_state.json"
    state = json.loads(state_file.read_text()) if state_file.exists() and phase != "A" else {}
    f = Flow(out)
    if phase == "A":
        state = phase_a(f, resource)
    elif phase == "B":
        state = phase_b(f, state)
    else:
        state = phase_c(f, state)
    state_file.write_text(json.dumps(state, ensure_ascii=False, indent=1))
    f.close(phase, state)


if __name__ == "__main__":
    main()
