from __future__ import annotations

import hashlib
import html
from datetime import UTC, datetime
from pathlib import Path

from fastapi import APIRouter, Depends
from fastapi.responses import FileResponse
from sqlalchemy import select

from app.core.config import get_settings
from app.core.dependencies import AuthContext, DbSession, require_permission
from app.core.errors import PlatformError
from app.core.scope import scoped_robot_ids
from app.core.serialization import serialize_model
from app.db.models import (
    Asset,
    InspectionObservation,
    MediaRecord,
    PatrolReport,
    Robot,
    Task,
    TaskEvent,
)

router = APIRouter(prefix="/api/v1/patrol-reports", tags=["patrol-reports"])


def report_root() -> Path:
    root = (get_settings().asset_root / "private" / "patrol-reports").resolve()
    root.mkdir(parents=True, exist_ok=True)
    return root


def safe_file(name: str) -> Path:
    root = report_root()
    target = (root / name).resolve()
    if root not in target.parents:
        raise PlatformError("INVALID_REPORT_PATH", "非法报告路径")
    return target


def _report_files_exist(row: PatrolReport) -> bool:
    """R1-REPORT-01：READY 状态必须以文件实际存在为前提。

    容器重启 / 资产目录丢失后，DB 行可能仍为 READY 而文件已消失；
    READY fast path 与下载都不得把「文件缺失」当成正常 READY。
    """
    names = [
        name for name in (row.pdf_object_name, row.html_object_name, row.xlsx_object_name) if name
    ]
    if not names:
        return False
    try:
        return all(safe_file(name).is_file() for name in names)
    except PlatformError:
        return False


@router.get("")
def list_reports(
    db: DbSession, auth: AuthContext = Depends(require_permission("patrol.report.read"))
) -> list[dict]:
    query = select(PatrolReport).order_by(PatrolReport.created_at.desc())
    visible = scoped_robot_ids(db, auth.permissions)
    if visible is not None:
        query = query.join(Task, Task.id == PatrolReport.task_id).where(
            Task.robot_id.in_(visible or {""})
        )
    return [serialize_model(row) for row in db.scalars(query).all()]


def _assert_task_in_scope(db, auth: AuthContext, task: Task | None) -> None:
    visible = scoped_robot_ids(db, auth.permissions)
    if task is not None and visible is not None and task.robot_id not in visible:
        raise PlatformError("RESOURCE_NOT_FOUND", "任务不存在", status_code=404)


@router.post("/tasks/{task_id}", status_code=201)
def generate_report(
    task_id: str,
    db: DbSession,
    auth: AuthContext = Depends(require_permission("patrol.report.read")),
) -> dict:
    from openpyxl import Workbook
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.cidfonts import UnicodeCIDFont
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

    task = db.get(Task, task_id)
    _assert_task_in_scope(db, auth, task)
    # W6/U20: legacy PATROL 与 V2 SIM 任务均可生成报表；SIM 报表闭环不等于真实巡检报告。
    if not task or task.type not in ("PATROL", "SIM_V21_MISSION"):
        raise PlatformError("RESOURCE_NOT_FOUND", "巡检任务不存在", status_code=404)
    existing = db.scalar(select(PatrolReport).where(PatrolReport.task_id == task.id))
    # R1-REPORT-01：README fast path 必须核验文件存在；文件缺失时安全、幂等地重新生成
    # （沿用同一 PatrolReport 行重写文件与元数据），绝不把文件缺失伪装成 READY。
    if existing and existing.status == "READY" and _report_files_exist(existing):
        return serialize_model(existing)
    row = existing or PatrolReport(
        report_code=f"PR{datetime.now(UTC):%Y%m%d%H%M%S}-{task.id[:8]}", task_id=task.id
    )
    db.add(row)
    db.flush()
    robot = db.get(Robot, task.robot_id)
    observations = db.scalars(
        select(InspectionObservation)
        .where(InspectionObservation.task_id == task.id)
        .order_by(InspectionObservation.server_received_at)
    ).all()
    events = db.scalars(
        select(TaskEvent).where(TaskEvent.task_id == task.id).order_by(TaskEvent.created_at)
    ).all()
    params = task.parameters_json or {}
    is_v2 = task.type == "SIM_V21_MISSION"
    mission_meta = {}
    if is_v2:
        # 只记录真实快照事实；没有采样不填 0、不生成全正常结果。
        mission_meta = {
            "mission_kind": params.get("mission_kind"),
            "mission_id": params.get("mission_id"),
            "scene_id": params.get("scene_id"),
            "data_source": params.get("v21", {}).get("environment", "SIM"),
        }
    # WEB-FIRST G5：报告分类与可追溯结构（只记录事实；无数据显示未采集，不填正常值）
    report_class = _report_class(task, robot, observations)
    traceability = _traceability(db, task, params, observations, events)
    summary = {
        "report_code": row.report_code,
        "task_code": task.task_code,
        "vehicle_id": robot.vehicle_id if robot else None,
        "map_version": task.map_version_snapshot,
        "status": task.status,
        "started_at": task.started_at.isoformat() if task.started_at else None,
        "completed_at": task.completed_at.isoformat() if task.completed_at else None,
        "observation_total": len(observations),
        "abnormal_total": sum(item.result != "NORMAL" for item in observations),
        "generated_at": datetime.now(UTC).isoformat(),
        **mission_meta,
        "report_class": report_class,
        "traceability": traceability,
    }
    prefix = row.report_code.lower()
    html_name, pdf_name, xlsx_name = f"{prefix}.html", f"{prefix}.pdf", f"{prefix}.xlsx"
    lines = (
        "".join(
            f"<tr><td>{html.escape(item.observation_type)}</td><td>{html.escape(item.result)}</td>"
            f"<td>{html.escape(item.data_state)}</td><td>{html.escape(str(item.value_json))}</td></tr>"
            for item in observations
        )
        or '<tr><td colspan="4">本次任务暂无传感器观测记录</td></tr>'
    )
    v2_meta_html = ""
    v2_meta_rows: list[list[str]] = []
    if is_v2:
        v2_meta_html = (
            f"<div>任务类型：{summary['mission_kind']}</div>"
            f"<div>数据源：{summary['data_source']}（SIM 报表闭环，非真实巡检报告）</div>"
        )
        v2_meta_rows = [
            ["任务类型", str(summary["mission_kind"])],
            ["数据源", f"{summary['data_source']}（SIM 报表闭环，非真实巡检报告）"],
        ]
    terminal_note = ""
    if task.status not in ("SUCCEEDED", "FAILED", "CANCELLED"):
        terminal_note = (
            f"<p>任务未终态（{task.status}）：本报告记录生成时刻的事实，不视为任务成功。</p>"
        )
    document = f"""<!doctype html><html lang='zh-CN'><meta charset='utf-8'>
    <style>body{{font-family:'Noto Sans CJK SC',sans-serif;color:#1f2933;margin:32px}}
    h1{{font-size:24px}} .meta{{display:grid;grid-template-columns:repeat(2,1fr);gap:8px}}
    table{{border-collapse:collapse;width:100%;margin-top:20px}}
    th,td{{border:1px solid #cbd2d9;padding:8px}}
    th{{background:#edf1f4;text-align:left}}</style>
    <h1>智能灭火机器人巡检报告</h1>
    <p><b>报告分类：{report_class}</b>（{REPORT_CLASS_LABEL[report_class]}）</p><div class='meta'>
    <div>报告编号：{row.report_code}</div><div>任务编号：{task.task_code}</div>
    <div>车辆：{summary["vehicle_id"]}</div><div>地图版本：{task.map_version_snapshot}</div>
    <div>任务状态：{task.status}</div><div>异常数：{summary["abnormal_total"]}</div>
    {v2_meta_html}</div>
    <table><thead><tr><th>观测项</th><th>结果</th><th>数据状态</th><th>值</th></tr></thead>
    <tbody>{lines}</tbody></table>{_trace_html(traceability)}{terminal_note}<p>生成时间（UTC）：{summary["generated_at"]}</p></html>"""
    safe_file(html_name).write_text(document, encoding="utf-8")
    pdfmetrics.registerFont(UnicodeCIDFont("STSong-Light"))
    styles = getSampleStyleSheet()
    for style_name in ("Title", "Normal"):
        styles[style_name].fontName = "STSong-Light"
    pdf_rows = [
        ["报告分类", f"{report_class}（{REPORT_CLASS_LABEL[report_class]}）"],
        ["场景摘要", str(traceability["scene_digest"] or "未冻结")],
        ["报告编号", row.report_code],
        ["任务编号", task.task_code],
        ["车辆", str(summary["vehicle_id"] or "--")],
        ["地图版本", task.map_version_snapshot],
        ["任务状态", task.status],
        ["异常数", str(summary["abnormal_total"])],
        *v2_meta_rows,
    ]
    details = [["观测项", "结果", "数据状态", "值"]] + [
        [item.observation_type, item.result, item.data_state, str(item.value_json)]
        for item in observations
    ]
    if len(details) == 1:
        details.append(["本次任务暂无传感器观测记录", "--", "--", "--"])
    meta_table = Table(pdf_rows, colWidths=[90, 350])
    detail_table = Table(details, repeatRows=1, colWidths=[100, 70, 90, 180])
    common_style = TableStyle(
        [
            ("FONTNAME", (0, 0), (-1, -1), "STSong-Light"),
            ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#cbd2d9")),
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("BACKGROUND", (0, 0), (0, -1), colors.HexColor("#edf1f4")),
            ("PADDING", (0, 0), (-1, -1), 7),
        ]
    )
    meta_table.setStyle(common_style)
    detail_table.setStyle(
        TableStyle(
            [
                ("FONTNAME", (0, 0), (-1, -1), "STSong-Light"),
                ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#cbd2d9")),
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#edf1f4")),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("PADDING", (0, 0), (-1, -1), 6),
            ]
        )
    )
    pdf = SimpleDocTemplate(str(safe_file(pdf_name)), pagesize=A4)
    pdf.build(
        [
            Paragraph("智能灭火机器人巡检报告", styles["Title"]),
            Spacer(1, 14),
            meta_table,
            Spacer(1, 18),
            detail_table,
            Spacer(1, 12),
            Paragraph(f"生成时间（UTC）：{summary['generated_at']}", styles["Normal"]),
        ]
    )
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "巡检汇总"
    sheet.append(["报告分类", f"{report_class}（{REPORT_CLASS_LABEL[report_class]}）"])
    sheet.append(["场景摘要", traceability["scene_digest"] or "未冻结"])
    sheet.append(["报告编号", row.report_code])
    sheet.append(["任务编号", task.task_code])
    sheet.append(["车辆", summary["vehicle_id"]])
    sheet.append(["地图版本", task.map_version_snapshot])
    sheet.append(["任务状态", task.status])
    if is_v2:
        sheet.append(["任务类型", summary["mission_kind"]])
        sheet.append(["数据源", f"{summary['data_source']}（SIM 报表闭环，非真实巡检报告）"])
    detail = workbook.create_sheet("观测明细")
    detail.append(["观测项", "结果", "数据状态", "源时间", "接收时间", "值"])
    for item in observations:
        detail.append(
            [
                item.observation_type,
                item.result,
                item.data_state,
                item.source_timestamp.isoformat() if item.source_timestamp else None,
                item.server_received_at.isoformat(),
                str(item.value_json),
            ]
        )
    timeline = workbook.create_sheet("任务时间线")
    timeline.append(["状态", "阶段", "进度", "服务端接收时间", "源时间"])
    for event in events:
        timeline.append(
            [
                event.status,
                event.phase,
                event.progress,
                event.created_at.isoformat(),
                (event.payload_json or {}).get("source_timestamp") or "未提供",
            ]
        )
    wp_sheet = workbook.create_sheet("航点结果")
    wp_sheet.append(["序号", "点位", "停靠", "结果"])
    for wp in traceability["waypoints"]:
        wp_sheet.append([wp["index"], wp["point_id"], wp["arrival"], wp["result"]])
    if not traceability["waypoints"]:
        wp_sheet.append(["--", "无路线快照", "--", "NOT_COLLECTED"])
    workbook.save(safe_file(xlsx_name))
    for format_name, object_name, mime_type in (
        ("html", html_name, "text/html; charset=utf-8"),
        ("pdf", pdf_name, "application/pdf"),
        (
            "xlsx",
            xlsx_name,
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        ),
    ):
        path = safe_file(object_name)
        object_key = f"private/patrol-reports/{object_name}"
        # R1-REPORT-01：重新生成（READY 但文件丢失）时 Asset 行已存在——更新而非重复插入，
        # 绝不制造违反 assets_object_name_key 的无意义重复记录。
        asset = db.scalar(select(Asset).where(Asset.object_name == object_key))
        if asset is None:
            asset = Asset(
                object_name=object_key,
                original_filename=object_name,
                mime_type=mime_type,
                size_bytes=path.stat().st_size,
                sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
                created_by=auth.user.id,
            )
            db.add(asset)
        else:
            asset.mime_type = mime_type
            asset.size_bytes = path.stat().st_size
            asset.sha256 = hashlib.sha256(path.read_bytes()).hexdigest()
        db.flush()
        setattr(row, f"{format_name}_asset_id", asset.id)
    row.status = "READY"
    row.summary_json = summary
    row.html_object_name = html_name
    row.pdf_object_name = pdf_name
    row.xlsx_object_name = xlsx_name
    row.generated_at = datetime.now(UTC)
    db.commit()
    return serialize_model(row)


@router.get("/{report_id}/download/{format_name}")
def download_report(
    report_id: str,
    format_name: str,
    db: DbSession,
    auth: AuthContext = Depends(require_permission("patrol.report.read")),
) -> FileResponse:
    row = db.get(PatrolReport, report_id)
    if not row or row.status != "READY":
        raise PlatformError("RESOURCE_NOT_FOUND", "报告尚未生成", status_code=404)
    _assert_task_in_scope(db, auth, db.get(Task, row.task_id))
    mapping = {
        "html": (row.html_object_name, "text/html; charset=utf-8"),
        "pdf": (row.pdf_object_name, "application/pdf"),
        "xlsx": (
            row.xlsx_object_name,
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        ),
    }
    if format_name not in mapping:
        raise PlatformError("FORMAT_UNSUPPORTED", "只支持 html/pdf/xlsx")
    name, media_type = mapping[format_name]
    if not name or not safe_file(name).exists():
        # R1-REPORT-01：区分「尚未生成」与「READY 但文件缺失」（可恢复：重新 POST 生成）
        if row.status == "READY":
            raise PlatformError(
                "REPORT_FILES_MISSING",
                "报告状态为 READY 但文件缺失（容器重启/资产目录丢失）；请重新生成报告",
                status_code=404,
            )
        raise PlatformError("RESOURCE_NOT_FOUND", "报告文件不存在", status_code=404)
    return FileResponse(safe_file(name), media_type=media_type, filename=name)


REPORT_CLASS_LABEL = {
    "SIMULATED_REPORT": "模拟报告，非真实巡检",
    "REAL_REPORT": "真实车辆报告",
    "PARTIAL_REPORT": "部分数据，未完整采集",
    "NO_DATA": "无采集数据",
}


def _report_class(task, robot, observations) -> str:
    """SIM 报告绝不冒充真实报告：模拟执行器 / 合成命名空间 / MOCK 数据源 → SIMULATED_REPORT。"""
    from app.core.config import is_synthetic_namespace

    params = task.parameters_json or {}
    environment = (params.get("v21") or {}).get("environment")
    simulated = (
        task.type == "SIM_V21_MISSION"
        or environment == "SIM"
        or params.get("executor") == "SIM_EXECUTOR"
        or (robot is not None and is_synthetic_namespace(robot.vehicle_id))
        or get_settings().mock_enabled
    )
    if simulated:
        return "SIMULATED_REPORT"
    if not observations:
        return "NO_DATA"
    if task.status != "SUCCEEDED" or any(o.source_timestamp is None for o in observations):
        return "PARTIAL_REPORT"
    return "REAL_REPORT"


def _obs_rows(observations, needles: tuple[str, ...]) -> list[dict]:
    rows = [
        {
            "type": o.observation_type,
            "result": o.result,
            "data_state": o.data_state,
            "value": o.value_json,
            "source_timestamp": o.source_timestamp.isoformat() if o.source_timestamp else None,
            "server_received_at": o.server_received_at.isoformat(),
        }
        for o in observations
        if any(n in o.observation_type.lower() for n in needles)
    ]
    return rows or [{"type": needles[0], "result": "NOT_COLLECTED"}]


def _traceability(db, task, params, observations, events) -> dict:
    req = params.get("request") or {}
    snap = req.get("route_snapshot") or {}
    v21 = params.get("v21") or {}
    reached = v21.get("waypoint_index")
    return {
        "scene_id": req.get("scene_id") or params.get("scene_id"),
        "scene_version": req.get("scene_version"),
        "scene_digest": req.get("scene_digest"),
        "nav_map_code": req.get("nav_map_code"),
        "nav_map_checksum": req.get("nav_map_checksum"),
        "route_id": snap.get("route_id"),
        "route_closed": snap.get("closed"),
        "waypoints": [
            {
                "index": w.get("index"),
                "point_id": w.get("point_id"),
                "arrival": w.get("arrival"),
                "result": (
                    "REACHED"
                    if reached is not None and int(w.get("index", 0)) < int(reached)
                    else "NOT_COLLECTED"
                ),
            }
            for w in snap.get("waypoints") or []
        ],
        "thermal_observations": _obs_rows(observations, ("top_ir", "thermal", "temperature")),
        "smoke_observations": _obs_rows(observations, ("smoke",)),
        "image_refs": [
            {
                "media_type": m.media_type,
                "source": m.source,
                "captured_at": m.captured_at.isoformat(),
            }
            for m in db.scalars(select(MediaRecord).where(MediaRecord.task_id == task.id)).all()
        ],
        "timeline": [
            {
                "status": e.status,
                "phase": e.phase,
                "server_received_at": e.created_at.isoformat(),
                "source_timestamp": (e.payload_json or {}).get("source_timestamp"),
            }
            for e in events
        ],
        "operator_review": params.get("review"),
        "data_quality": {
            "observations": len(observations),
            "observations_with_source_timestamp": sum(
                1 for o in observations if o.source_timestamp is not None
            ),
            "note": "无数据项显示「未采集」，不以正常值填充",
        },
    }


def _trace_html(t: dict) -> str:
    wps = (
        "".join(
            f"<tr><td>{w['index']}</td><td>{html.escape(str(w['point_id']))}</td>"
            f"<td>{w['arrival']}</td><td>{w['result']}</td></tr>"
            for w in t["waypoints"]
        )
        or "<tr><td colspan='4'>无路线快照（未采集）</td></tr>"
    )
    tl = (
        "".join(
            f"<tr><td>{html.escape(e['status'])}</td><td>{html.escape(e['phase'])}</td>"
            f"<td>{e['server_received_at']}</td><td>{e['source_timestamp'] or '未提供'}</td></tr>"
            for e in t["timeline"]
        )
        or "<tr><td colspan='4'>无时间线记录</td></tr>"
    )
    return (
        "<h2>追溯信息</h2>"
        f"<div>场景：{html.escape(str(t['scene_id'] or '未冻结'))} · rev {t['scene_version']} · "
        f"摘要 {html.escape(str(t['scene_digest'] or '未冻结'))}</div>"
        f"<div>导航地图：{html.escape(str(t['nav_map_code'] or '—'))} · "
        f"{html.escape(str(t['nav_map_checksum'] or '—'))}</div>"
        "<h3>航点结果</h3><table><thead><tr><th>序号</th><th>点位</th><th>停靠</th><th>结果</th>"
        f"</tr></thead><tbody>{wps}</tbody></table>"
        "<h3>时间线（服务端接收 / 源时间）</h3><table><thead><tr><th>状态</th><th>阶段</th>"
        f"<th>接收时间</th><th>源时间</th></tr></thead><tbody>{tl}</tbody></table>"
        f"<p>图片引用：{len(t['image_refs'])} 条 · 数据质量：{t['data_quality']['note']}</p>"
    )
