"""WEB-R2 import of the real corp navigation map as a DRAFT V2.1 scene through the server API.

The map files are NOT in this repository (real site map; do not publish it). Point the script at
the unpacked OWNER resource (Firebot_MAP_SIM_R2_implementation/) and an API you are authorised to
write to. Every check is the server's: YAML/PGM full decode, pixel-for-pixel display layers,
revision-guarded save. Nothing is published, loaded or sent to any vehicle.

  base/source/corp.yaml + corp.pgm  -> POST /scenes/import  (raw navigation map, unchanged)
  base/corp_operational.png        -> PUT  /scenes/{id}/display-layers/OPERATIONAL (default view)
  base/corp_raw.png                -> PUT  /scenes/{id}/display-layers/RAW
  base/source/waypoints.xml (8)    -> INSPECTION points WP01..WP08, file order kept
  base/source/homing.xml (1)       -> RETURN_HOME point HOME (2-D x/y/yaw only; source z, roll,
                                      pitch are recorded in the provenance report, not used)
  reference route CORP-REF         -> WP01..WP08, every waypoint STOP (inspection stops)
  parking.xml is byte-identical to waypoints.xml: not imported, no parking slots invented.
  No FIRE_OPERATION point exists in the sources: none is created.
  map_checksum is NOT registered: the vehicle-side checksum is not yet evidenced (identity
  stays UNVERIFIED; publishing therefore stays impossible until it is).

usage: python scripts/r2_import_corp_scene.py <resource_dir> <report.json>
          [--api http://127.0.0.1:8000/api/v1] [--version corp-r2-draft] [--bind R002]
env:   FIREBOT_API_USER (default admin), FIREBOT_API_PASSWORD (required)
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import sys
import xml.etree.ElementTree as ET
from pathlib import Path
from uuid import uuid4

import httpx


def yaw_from_quaternion(x: float, y: float, z: float, w: float) -> float:
    """Planar yaw (rotation about map Z) of a possibly non-planar quaternion."""
    return math.atan2(2.0 * (w * z + x * y), 1.0 - 2.0 * (y * y + z * z))


def read_waypoints(path: Path) -> list[dict]:
    out = []
    for index, wp in enumerate(ET.parse(path).getroot().findall("Waypoint")):

        def f(tag: str, node=wp, at=index) -> float:
            value = float(node.findtext(tag))
            if not math.isfinite(value):
                raise ValueError(f"{path.name}#{at} {tag} not finite")
            return value

        q = (f("Ori_x"), f("Ori_y"), f("Ori_z"), f("Ori_w"))
        out.append(
            {
                "source_file": path.name,
                "source_index": index,
                "source_name": wp.findtext("Name"),
                "x": f("Pos_x"),
                "y": f("Pos_y"),
                "source_z": f("Pos_z"),
                "source_quaternion": list(q),
                "yaw": yaw_from_quaternion(*q),
            }
        )
    return out


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("resource")
    ap.add_argument("report")
    ap.add_argument("--api", default="http://127.0.0.1:8000/api/v1")
    ap.add_argument("--version", default="corp-r2-draft")
    ap.add_argument("--map-code", default="corp")
    ap.add_argument("--bind", default=None, help="vehicle whose console shows this draft preview")
    a = ap.parse_args()
    base = Path(a.resource) / "base"
    src = base / "source"
    if (src / "parking.xml").exists() and sha(src / "parking.xml") != sha(src / "waypoints.xml"):
        raise SystemExit("parking.xml differs from waypoints.xml: review before importing")
    password = os.environ.get("FIREBOT_API_PASSWORD")
    if not password:
        raise SystemExit("FIREBOT_API_PASSWORD is required")
    c = httpx.Client(base_url=a.api, timeout=60)
    tok = c.post(
        "/auth/login",
        json={"username": os.environ.get("FIREBOT_API_USER", "admin"), "password": password},
    )
    tok.raise_for_status()
    c.headers["Authorization"] = f"Bearer {tok.json()['access_token']}"
    robots = {r["vehicle_id"]: r for r in c.get("/robots").json()}
    site_id = robots[a.bind or "R002"]["site_id"]

    r = c.post(
        "/scenes/import",
        data={"site_id": site_id, "map_code": a.map_code, "version": a.version},
        files={
            "yaml_file": ("corp.yaml", (src / "corp.yaml").read_bytes(), "text/yaml"),
            "image_file": ("corp.pgm", (src / "corp.pgm").read_bytes(), "image/x-portable-graymap"),
        },
    )
    if r.status_code != 201:
        raise SystemExit(f"import refused: {r.status_code} {r.text}")
    scene = r.json()
    sid = scene["scene_id"]
    layers = {}
    for kind, name in (("OPERATIONAL", "corp_operational.png"), ("RAW", "corp_raw.png")):
        r = c.put(
            f"/scenes/{sid}/display-layers/{kind}",
            files={"image_file": (name, (base / name).read_bytes(), "image/png")},
            data={"source_note": f"Firebot_MAP_SIM_R2 base/{name} sha256={sha(base / name)}"},
        )
        if r.status_code != 201:
            raise SystemExit(f"{kind} layer refused: {r.status_code} {r.text}")
        layers[kind] = r.json()

    waypoints = read_waypoints(src / "waypoints.xml")
    homing = read_waypoints(src / "homing.xml")
    if len(waypoints) != 8 or len(homing) != 1:
        raise SystemExit(f"expected 8 waypoints + 1 HOME, got {len(waypoints)} + {len(homing)}")
    points, provenance = [], []
    for i, wp in enumerate(waypoints, start=1):
        pid = str(uuid4())
        points.append(
            {
                "point_id": pid,
                "code": f"WP{i:02d}",
                "kind": "INSPECTION",
                "x": wp["x"],
                "y": wp["y"],
                "yaw": round(wp["yaw"], 6),
                "taught_from": "MANUAL_INPUT",
            }
        )
        provenance.append({"code": f"WP{i:02d}", "point_id": pid, **wp})
    hid = str(uuid4())
    points.append(
        {
            "point_id": hid,
            "code": "HOME",
            "kind": "RETURN_HOME",
            "x": homing[0]["x"],
            "y": homing[0]["y"],
            "yaw": round(homing[0]["yaw"], 6),
            "taught_from": "MANUAL_INPUT",
        }
    )
    provenance.append({"code": "HOME", "point_id": hid, **homing[0]})
    route = {
        "route_id": str(uuid4()),
        "code": "CORP-REF",
        "closed": False,
        "points": [{"point_id": p["point_id"], "arrival": "STOP"} for p in points[:8]],
        "corridor_ids": [],
    }
    r = c.put(
        f"/scenes/{sid}",
        json={
            "expected_revision": scene["revision"],
            "points": points,
            "routes": [route],
            "parking_slots": [],
            "corridors": [],
        },
    )
    if r.status_code != 200:
        raise SystemExit(f"save refused: {r.status_code} {r.text}")
    scene = r.json()
    console = None
    if a.bind:
        r = c.put(f"/scenes/{sid}/console-binding", json={"vehicle_id": a.bind})
        r.raise_for_status()
        console = {k: r.json()[k] for k in ("vehicle_id", "mode", "draft_preview", "authority")}
    report = {
        "scene_id": sid,
        "status": scene["status"],
        "revision": scene["revision"],
        "map_code": scene["map_code"],
        "version": scene["version"],
        "nav_map": scene["nav_map"],
        "display_layers": layers,
        "source_sha256": {
            n: sha(src / n) for n in ("corp.pgm", "corp.yaml", "waypoints.xml", "homing.xml")
        },
        "points": provenance,
        "route": {"code": route["code"], "order": [p["code"] for p in points[:8]]},
        "not_imported": {
            "parking.xml": "identical to waypoints.xml",
            "FIRE_OPERATION": "no source; not configured",
            "map_checksum": "vehicle checksum not evidenced; identity UNVERIFIED",
        },
        "console": console,
    }
    Path(a.report).write_text(json.dumps(report, ensure_ascii=False, indent=2), "utf-8")
    print(json.dumps({"scene_id": sid, "points": len(points), "layers": list(layers)}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
