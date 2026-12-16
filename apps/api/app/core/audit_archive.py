from __future__ import annotations

import gzip
import hashlib
import json
import os
import re
import tempfile
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.serialization import serialize_model
from app.db.models import AppSetting, AuditLog, Robot, User

ARCHIVE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{8,64}$")
POLICY_SETTING_KEY = "audit_retention_policy"

RISK_ORDER = {"INFO": 0, "WARNING": 1, "DANGEROUS": 2, "CRITICAL": 3}
VALID_RISK_LEVELS = frozenset(RISK_ORDER.keys())
VALID_CONFIRMATION_STATES = frozenset({"NONE", "PROMPTED", "CONFIRMED", "CANCELLED", "BLOCKED"})

CRITICAL_KEYWORDS = (
    "EMERGENCY_STOP",
    "ESTOP",
    "RESET_ESTOP",
    "SHUTDOWN_VEHICLE",
    "VEHICLE_SHUTDOWN",
    "FIRE_SHIELD_OPEN",
    "FIRE_SHIELD_CLOSE",
    "FIRE_BLANKET_DEPLOY",
    "FIRE_BLANKET_RETRACT",
    "CLEAR_ALL_SLOTS",
    "CLEAR_ALL_POINTS",
    "USER_DEACTIVATE",
    "USER_STATUS",
    "USER_RESET_PASSWORD",
    "DELETE_ALL",
)

DANGEROUS_KEYWORDS = (
    "STOP_MOTION",
    "STOP_PATROL",
    "CANCEL_TASK",
    "TASK_CANCEL",
    "MANUAL_CONTROL",
    "MANUAL_TAKEOVER",
    "USER_AUTHZ",
    "USER_AUTHORIZATION",
    "USER_ROLES",
    "ROLE_ASSIGN",
    "MAP_PUBLISH",
    "SCENE_PUBLISH",
    "ALARM_DISMISS",
    "ALARM_RESOLVE",
    "PURGE_EXPIRED",
    "ARCHIVE_PURGE",
    "DEVICE_CONTROL",
    "FIRE_SHIELD_STOP",
)

WARNING_KEYWORDS = (
    "RETURN_HOME",
    "START_PATROL",
    "RESUME_PATROL",
    "NAVIGATE_SLOT",
    "VOICE_BROADCAST",
    "VOICE_PTT",
    "AUTH_LOGIN_FAILED",
    "EXPORT_DENIED",
    "DENIED",
    "OBSTACLE_MODE",
)

DEFAULT_RETENTION_POLICY: dict[str, Any] = {
    "hot_days": 30,
    "archive_retention_days": 180,
    "auto_compress_enabled": True,
    "compress_level": 6,
}


def classify_audit_risk(
    action: str,
    after_json: dict[str, Any] | None = None,
    result: str | None = None,
) -> dict[str, Any]:
    """统一服务端风险评级与危险操作归类，避免客户端伪造降级。"""
    act = str(action or "").upper()
    after = after_json if isinstance(after_json, dict) else {}
    res = str(result or "SUCCESS").upper()

    inferred = "INFO"
    if any(k in act for k in CRITICAL_KEYWORDS):
        inferred = "CRITICAL"
    elif any(k in act for k in DANGEROUS_KEYWORDS):
        inferred = "DANGEROUS"
    elif any(k in act for k in WARNING_KEYWORDS) or res not in ("OK", "SUCCESS"):
        inferred = "WARNING"

    declared = str(after.get("risk_level") or "").upper()
    if declared in VALID_RISK_LEVELS and RISK_ORDER[declared] > RISK_ORDER[inferred]:
        risk_level = declared
    else:
        risk_level = inferred

    raw_confirm = str(after.get("confirmation_state") or "NONE").upper()
    confirmation_state = raw_confirm if raw_confirm in VALID_CONFIRMATION_STATES else "NONE"
    if res == "CANCELLED":
        confirmation_state = "CANCELLED"
    elif res in ("DENIED", "BLOCKED", "FAILED") and confirmation_state == "NONE":
        confirmation_state = "BLOCKED"

    category = str(after.get("category") or "").upper()
    if not category:
        if any(k in act for k in ("ESTOP", "STOP", "EMERGENCY", "OBSTACLE")):
            category = "SAFETY"
        elif any(k in act for k in ("SHIELD", "BLANKET", "SHUTDOWN", "START_VEHICLE", "DEVICE")):
            category = "DEVICE"
        elif any(k in act for k in ("PATROL", "HOME", "SLOT", "NAVIGATE", "TASK")):
            category = "NAVIGATION"
        elif "VOICE" in act or "PTT" in act:
            category = "VOICE"
        elif "VIDEO" in act or "CAMERA" in act or "MEDIA" in act:
            category = "VIDEO"
        elif any(k in act for k in ("MAP", "SCENE", "POINT")):
            category = "MAP"
        elif any(k in act for k in ("USER", "AUTH", "ROLE", "SCOPE")):
            category = "AUTHZ"
        elif "ALARM" in act:
            category = "ALARM"
        else:
            category = "SYSTEM"

    return {
        "risk_level": risk_level,
        "is_dangerous": RISK_ORDER[risk_level] >= RISK_ORDER["DANGEROUS"],
        "confirmation_state": confirmation_state,
        "category": category,
        "button_label": str(after.get("label") or after.get("target") or ""),
    }


def enrich_audit_row(
    row: AuditLog,
    *,
    users: dict[str, str],
    robots: dict[str, str],
) -> dict[str, Any]:
    item = serialize_model(row)
    item["user_name"] = users.get(row.user_id or "") or ("系统" if row.actor_type != "USER" else "")
    item["robot_vehicle_id"] = robots.get(row.robot_id or "")
    meta = classify_audit_risk(row.action, row.after_json, row.result)
    item.update(meta)
    return item


def resolve_archive_dir(override_dir: Path | None = None) -> Path:
    if override_dir is not None:
        override_dir.mkdir(parents=True, exist_ok=True)
        return override_dir
    env_override = os.getenv("FIREBOT_AUDIT_ARCHIVE_DIR")
    if env_override:
        target = Path(env_override)
        target.mkdir(parents=True, exist_ok=True)
        return target
    settings = get_settings()
    preferred = Path(settings.asset_root) / "audit_archives"
    try:
        preferred.mkdir(parents=True, exist_ok=True)
        probe = preferred / ".write_probe"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink(missing_ok=True)
        return preferred
    except OSError:
        fallback = Path(tempfile.gettempdir()) / "firebot_audit_archives"
        fallback.mkdir(parents=True, exist_ok=True)
        return fallback


def get_retention_policy(db: Session) -> dict[str, Any]:
    row = db.get(AppSetting, POLICY_SETTING_KEY)
    stored = row.value_json if row and isinstance(row.value_json, dict) else {}
    settings = get_settings()
    policy = {
        "hot_days": int(stored.get("hot_days", DEFAULT_RETENTION_POLICY["hot_days"])),
        "archive_retention_days": int(
            stored.get(
                "archive_retention_days",
                min(max(settings.audit_retention_days, 30), 3650),
            )
        ),
        "auto_compress_enabled": bool(
            stored.get("auto_compress_enabled", DEFAULT_RETENTION_POLICY["auto_compress_enabled"])
        ),
        "compress_level": int(stored.get("compress_level", DEFAULT_RETENTION_POLICY["compress_level"])),
    }
    policy["hot_days"] = max(1, min(policy["hot_days"], 365))
    policy["archive_retention_days"] = max(7, min(policy["archive_retention_days"], 3650))
    policy["compress_level"] = max(1, min(policy["compress_level"], 9))
    return policy


def save_retention_policy(
    db: Session,
    *,
    hot_days: int,
    archive_retention_days: int,
    auto_compress_enabled: bool,
    compress_level: int = 6,
    updated_by: str | None = None,
) -> dict[str, Any]:
    policy = {
        "hot_days": max(1, min(int(hot_days), 365)),
        "archive_retention_days": max(7, min(int(archive_retention_days), 3650)),
        "auto_compress_enabled": bool(auto_compress_enabled),
        "compress_level": max(1, min(int(compress_level), 9)),
    }
    row = db.get(AppSetting, POLICY_SETTING_KEY)
    if row is None:
        row = AppSetting(key=POLICY_SETTING_KEY, value_json=policy, updated_by=updated_by)
        db.add(row)
    else:
        row.value_json = policy
        row.updated_by = updated_by
    return policy


def _index_path(archive_dir: Path) -> Path:
    return archive_dir / "index.json"


def _load_index(archive_dir: Path) -> list[dict[str, Any]]:
    idx_file = _index_path(archive_dir)
    if not idx_file.exists():
        return []
    try:
        data = json.loads(idx_file.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except Exception:
        return []


def _save_index(archive_dir: Path, entries: list[dict[str, Any]]) -> None:
    idx_file = _index_path(archive_dir)
    tmp_file = archive_dir / f".index.{os.getpid()}.tmp"
    tmp_file.write_text(json.dumps(entries, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp_file.replace(idx_file)


def _file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def list_archives(db: Session, *, override_dir: Path | None = None) -> dict[str, Any]:
    archive_dir = resolve_archive_dir(override_dir)
    policy = get_retention_policy(db)
    entries = _load_index(archive_dir)

    enriched: list[dict[str, Any]] = []
    total_records = 0
    total_dangerous = 0
    total_raw = 0
    total_compressed = 0
    now = datetime.now(UTC)

    for entry in entries:
        fname = str(entry.get("filename") or "")
        fpath = archive_dir / fname
        exists = bool(fname) and fpath.is_file()
        expires_at_raw = entry.get("expires_at")
        expired = False
        if expires_at_raw:
            try:
                expired = datetime.fromisoformat(str(expires_at_raw)) <= now
            except ValueError:
                expired = False
        rec_count = int(entry.get("record_count") or 0)
        dang_count = int(entry.get("dangerous_count") or 0)
        raw_b = int(entry.get("raw_bytes") or 0)
        comp_b = int(entry.get("compressed_bytes") or 0)
        total_records += rec_count
        total_dangerous += dang_count
        total_raw += raw_b
        total_compressed += comp_b
        enriched.append({**entry, "file_exists": exists, "is_expired": expired})

    enriched.sort(key=lambda x: str(x.get("created_at") or ""), reverse=True)
    hot_db_count = int(db.scalar(select(func.count(AuditLog.id))) or 0)
    saved_pct = round((1.0 - (total_compressed / total_raw)) * 100.0, 1) if total_raw > 0 else 0.0

    return {
        "policy": policy,
        "stats": {
            "hot_db_count": hot_db_count,
            "total_archives": len(enriched),
            "total_records_archived": total_records,
            "total_dangerous_archived": total_dangerous,
            "total_raw_bytes": total_raw,
            "total_compressed_bytes": total_compressed,
            "saved_percent": max(0.0, saved_pct),
        },
        "archives": enriched,
    }


def compress_audit_logs(
    db: Session,
    *,
    start: datetime | None = None,
    end: datetime | None = None,
    older_than_days: int | None = None,
    created_by_name: str = "系统管理员",
    note: str = "",
    purge_hot: bool = False,
    override_dir: Path | None = None,
) -> dict[str, Any]:
    """将指定时间窗（或超过 N 天）的操作与审计记录压缩为 .jsonl.gz 归档包并写入校验索引。"""
    archive_dir = resolve_archive_dir(override_dir)
    policy = get_retention_policy(db)
    now = datetime.now(UTC)

    query = select(AuditLog).order_by(AuditLog.created_at.asc())
    cutoff: datetime | None = None
    if older_than_days is not None and older_than_days > 0:
        cutoff = now - timedelta(days=int(older_than_days))
        query = query.where(AuditLog.created_at <= cutoff)
    if start is not None:
        query = query.where(AuditLog.created_at >= start)
    if end is not None:
        query = query.where(AuditLog.created_at <= end)

    rows = list(db.scalars(query.limit(50_000)).all())
    if not rows:
        return {"created": False, "reason": "NO_MATCHING_RECORDS", "record_count": 0}

    robots = {r.id: r.vehicle_id for r in db.scalars(select(Robot)).all()}
    users = {u.id: u.display_name for u in db.scalars(select(User)).all()}

    lines: list[str] = []
    dangerous_count = 0
    row_ids: list[str] = []
    for row in rows:
        item = enrich_audit_row(row, users=users, robots=robots)
        if item.get("is_dangerous"):
            dangerous_count += 1
        row_ids.append(row.id)
        lines.append(json.dumps(item, ensure_ascii=False, separators=(",", ":")))

    raw_bytes = ("\n".join(lines) + "\n").encode("utf-8")
    compressed_bytes = gzip.compress(raw_bytes, compresslevel=int(policy["compress_level"]))
    sha256 = hashlib.sha256(compressed_bytes).hexdigest()

    archive_id = f"audit_{now:%Y%m%d_%H%M%S}_{sha256[:8]}"
    filename = f"{archive_id}.jsonl.gz"
    target_path = archive_dir / filename
    tmp_path = archive_dir / f".{filename}.{os.getpid()}.tmp"
    tmp_path.write_bytes(compressed_bytes)
    tmp_path.replace(target_path)

    # 写入后二次校验：解压并核验 SHA256 与行数，确保压缩归档完整无损。
    if _file_sha256(target_path) != sha256:
        target_path.unlink(missing_ok=True)
        raise RuntimeError("归档文件 SHA256 校验失败")
    verified_lines = gzip.decompress(target_path.read_bytes()).decode("utf-8").splitlines()
    if len(verified_lines) != len(rows):
        target_path.unlink(missing_ok=True)
        raise RuntimeError("归档文件行数校验失败")

    purged_count = 0
    if purge_hot and older_than_days is not None and older_than_days >= 1:
        # 仅当明确指定压缩历史旧日志（>=1天前）且压缩包已校验通过时，才释放热库空间。
        chunk_size = 500
        for i in range(0, len(row_ids), chunk_size):
            batch = row_ids[i : i + chunk_size]
            res = db.execute(delete(AuditLog).where(AuditLog.id.in_(batch)))
            purged_count += int(res.rowcount or 0)

    ratio = round((1.0 - (len(compressed_bytes) / len(raw_bytes))) * 100.0, 1) if raw_bytes else 0.0
    expires_at = now + timedelta(days=int(policy["archive_retention_days"]))
    manifest: dict[str, Any] = {
        "archive_id": archive_id,
        "filename": filename,
        "created_at": now.isoformat(),
        "created_by": created_by_name,
        "note": note[:200],
        "period_start": rows[0].created_at.isoformat() if rows[0].created_at else None,
        "period_end": rows[-1].created_at.isoformat() if rows[-1].created_at else None,
        "record_count": len(rows),
        "dangerous_count": dangerous_count,
        "raw_bytes": len(raw_bytes),
        "compressed_bytes": len(compressed_bytes),
        "saved_percent": max(0.0, ratio),
        "sha256": sha256,
        "retention_days": int(policy["archive_retention_days"]),
        "expires_at": expires_at.isoformat(),
        "purged_hot_count": purged_count,
    }

    entries = _load_index(archive_dir)
    entries.append(manifest)
    _save_index(archive_dir, entries)
    return {"created": True, "archive": manifest}


def get_archive_entry_and_path(
    archive_id: str,
    *,
    override_dir: Path | None = None,
) -> tuple[dict[str, Any], Path] | None:
    if not ARCHIVE_ID_RE.fullmatch(archive_id):
        return None
    archive_dir = resolve_archive_dir(override_dir)
    entries = _load_index(archive_dir)
    for entry in entries:
        if entry.get("archive_id") == archive_id:
            fpath = archive_dir / str(entry.get("filename") or "")
            if fpath.is_file():
                return entry, fpath
            return None
    return None


def preview_archive_records(
    archive_id: str,
    *,
    risk_level: str | None = None,
    dangerous_only: bool = False,
    q: str | None = None,
    limit: int = 200,
    override_dir: Path | None = None,
) -> dict[str, Any] | None:
    found = get_archive_entry_and_path(archive_id, override_dir=override_dir)
    if not found:
        return None
    entry, fpath = found
    actual_sha = _file_sha256(fpath)
    integrity_ok = actual_sha == entry.get("sha256")
    needle = (q or "").strip().lower()
    want_risk = (risk_level or "").upper()
    bounded_limit = max(1, min(limit, 1000))

    matched: list[dict[str, Any]] = []
    total_scanned = 0
    with gzip.open(fpath, "rt", encoding="utf-8") as gz:
        for line in gz:
            line = line.strip()
            if not line:
                continue
            total_scanned += 1
            try:
                rec = json.loads(line)
            except json.JSONDecodeError:
                continue
            if dangerous_only and not rec.get("is_dangerous"):
                continue
            if want_risk and str(rec.get("risk_level") or "").upper() != want_risk:
                continue
            if needle:
                hay = " ".join(
                    str(rec.get(k) or "")
                    for k in ("action", "user_name", "robot_vehicle_id", "button_label", "resource_id", "ip")
                ).lower()
                if needle not in hay and needle not in json.dumps(rec.get("after_json") or {}, ensure_ascii=False).lower():
                    continue
            if len(matched) < bounded_limit:
                matched.append(rec)

    matched.reverse()
    return {
        "archive": entry,
        "integrity_ok": integrity_ok,
        "actual_sha256": actual_sha,
        "total_scanned": total_scanned,
        "returned_count": len(matched),
        "records": matched,
    }


def purge_expired_archives(*, override_dir: Path | None = None) -> dict[str, Any]:
    archive_dir = resolve_archive_dir(override_dir)
    entries = _load_index(archive_dir)
    now = datetime.now(UTC)
    kept: list[dict[str, Any]] = []
    removed: list[str] = []
    freed_bytes = 0

    for entry in entries:
        expires_raw = entry.get("expires_at")
        expired = False
        if expires_raw:
            try:
                expired = datetime.fromisoformat(str(expires_raw)) <= now
            except ValueError:
                expired = False
        if expired:
            fpath = archive_dir / str(entry.get("filename") or "")
            if fpath.is_file():
                freed_bytes += fpath.stat().st_size
                fpath.unlink(missing_ok=True)
            removed.append(str(entry.get("archive_id") or ""))
        else:
            kept.append(entry)

    _save_index(archive_dir, kept)
    return {
        "removed_count": len(removed),
        "removed_ids": removed,
        "freed_bytes": freed_bytes,
        "remaining_count": len(kept),
    }
