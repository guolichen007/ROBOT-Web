from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.core.audit import write_audit
from app.core.audit_archive import (
    classify_audit_risk,
    compress_audit_logs,
    get_retention_policy,
    list_archives,
    preview_archive_records,
    purge_expired_archives,
    save_retention_policy,
)
from app.db.models import AppSetting, AuditLog, Base, Robot, User


def _make_db() -> Session:
    engine = create_engine("sqlite:///:memory:", future=True)
    Base.metadata.create_all(
        engine,
        tables=[AuditLog.__table__, AppSetting.__table__, Robot.__table__, User.__table__],
    )
    return Session(engine)


def test_risk_classification_prevents_downgrade() -> None:
    # Client attempts to mark EMERGENCY_STOP as INFO -> server enforces CRITICAL
    res = classify_audit_risk("UI_CLICK_EMERGENCY_STOP", {"risk_level": "INFO", "confirmation_state": "CONFIRMED"}, "SUCCESS")
    assert res["risk_level"] == "CRITICAL"
    assert res["is_dangerous"] is True
    assert res["confirmation_state"] == "CONFIRMED"
    assert res["category"] == "SAFETY"

    # Cancelled dangerous operation is captured cleanly
    cancelled = classify_audit_risk("UI_CLICK_FIRE_BLANKET_DEPLOY", {"risk_level": "CRITICAL"}, "CANCELLED")
    assert cancelled["risk_level"] == "CRITICAL"
    assert cancelled["is_dangerous"] is True
    assert cancelled["confirmation_state"] == "CANCELLED"

    # Regular click stays INFO
    info = classify_audit_risk("UI_CLICK_SELECT_PARKING_SLOT", {"label": "点击 05 号车位"}, "SUCCESS")
    assert info["risk_level"] == "INFO"
    assert info["is_dangerous"] is False


def test_compress_preview_policy_and_expiry(tmp_path: Path) -> None:
    db = _make_db()
    old_ts = datetime.now(UTC) - timedelta(days=45)
    now_ts = datetime.now(UTC)

    old_ok = write_audit(
        db,
        action="UI_CLICK_SELECT_PARKING_SLOT",
        resource_type="UI_ACTION",
        user_id="u-op",
        after={"label": "选择 08 号车位", "risk_level": "INFO"},
    )
    old_ok.created_at = old_ts

    old_danger = write_audit(
        db,
        action="UI_CLICK_FIRE_BLANKET_DEPLOY",
        resource_type="UI_DANGEROUS_ACTION",
        user_id="u-op",
        after={"label": "展开防火布", "risk_level": "CRITICAL", "confirmation_state": "CONFIRMED"},
    )
    old_danger.created_at = old_ts + timedelta(minutes=2)

    recent = write_audit(
        db,
        action="UI_CLICK_RETURN_HOME",
        resource_type="UI_ACTION",
        user_id="u-op",
        after={"label": "一键返航"},
    )
    recent.created_at = now_ts
    db.commit()

    # Policy save & read
    saved = save_retention_policy(db, hot_days=30, archive_retention_days=90, auto_compress_enabled=True)
    db.commit()
    assert get_retention_policy(db)["archive_retention_days"] == 90
    assert saved["hot_days"] == 30

    # Compress older than 30 days and purge hot rows
    res = compress_audit_logs(
        db,
        older_than_days=30,
        created_by_name="系统管理员",
        note="月度压缩归档",
        purge_hot=True,
        override_dir=tmp_path,
    )
    db.commit()
    assert res["created"] is True
    archive = res["archive"]
    assert archive["record_count"] == 2
    assert archive["dangerous_count"] == 1
    assert archive["purged_hot_count"] == 2
    assert archive["compressed_bytes"] < archive["raw_bytes"]

    # Hot DB only retains the recent record
    assert db.query(AuditLog).count() == 1

    # List & preview with dangerous_only filter + SHA256 check
    listing = list_archives(db, override_dir=tmp_path)
    assert listing["stats"]["total_archives"] == 1
    assert listing["stats"]["hot_db_count"] == 1
    preview = preview_archive_records(archive["archive_id"], dangerous_only=True, override_dir=tmp_path)
    assert preview is not None
    assert preview["integrity_ok"] is True
    assert preview["returned_count"] == 1
    assert preview["records"][0]["action"] == "UI_CLICK_FIRE_BLANKET_DEPLOY"

    # Unexpired archive is NOT removed by purge_expired_archives
    purge_none = purge_expired_archives(override_dir=tmp_path)
    assert purge_none["removed_count"] == 0
    assert purge_none["remaining_count"] == 1

    # Force expiry in index and verify purge removes it cleanly
    idx_file = tmp_path / "index.json"
    idx_file.write_text(
        idx_file.read_text(encoding="utf-8").replace(
            archive["expires_at"], (datetime.now(UTC) - timedelta(days=1)).isoformat()
        ),
        encoding="utf-8",
    )
    purge_done = purge_expired_archives(override_dir=tmp_path)
    assert purge_done["removed_count"] == 1
    assert purge_done["remaining_count"] == 0


def test_password_policy_allows_8_chars_and_rejects_7_chars() -> None:
    import pytest
    from pydantic import ValidationError
    from app.modules.admin.router import PasswordResetInput, UserInput, _validate_password
    from app.modules.auth.router import ChangePasswordRequest

    assert _validate_password("Abc12345") == "Abc12345"
    assert UserInput(username="op_test8", display_name="测试员", password="Abc12345").password == "Abc12345"
    assert PasswordResetInput(new_password="Abc12345").new_password == "Abc12345"
    assert (
        ChangePasswordRequest(current_password="OldPass1!", new_password="Abc12345").new_password
        == "Abc12345"
    )

    with pytest.raises(ValidationError):
        UserInput(username="op_test7", display_name="测试员", password="Abc1234")
    with pytest.raises(ValidationError):
        UserInput(username="op_weak8", display_name="弱密码", password="alllower")

