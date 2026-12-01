"""W3 §6.1 threshold preview counterexamples (pure; no DB side effects).

Boundary contract of THIS round (strict ">" per OWNER text; historical >= stays recorded in the
contract change log; real detector thresholds / hardware protection are untouched):
  battery   49.9 triggers / 50 does not
  temp      80.1 triggers / 80 does not (celsius, verified source only)
  smoke     300.1 ppm triggers / 300 does not; raw or % values never trigger
Channel rules: CONNECTED + finite + unit verified only; STALE/NOT_CONNECTED/ERROR/UNSUPPORTED
never trigger; a heartbeat can never refresh an old channel (freshness is per-channel).
"""

from app.modules.robots.preview_alarms import (
    basis_of,
    preview_alarm,
    preview_alarms_for,
)


def _pa(kind, value, unit="%", verified=True, state="CONNECTED"):
    return preview_alarm(kind, value=value, unit=unit, unit_verified=verified, channel_state=state)


class TestBatteryLow:
    def test_49_9_triggers_and_50_does_not(self):
        assert _pa("battery", 49.9) == "BATTERY_LOW"
        assert _pa("battery", 50.0) is None
        assert _pa("battery", 50.1) is None

    def test_null_non_finite_and_out_of_range_never_trigger(self):
        assert _pa("battery", None) is None
        assert _pa("battery", float("nan")) is None
        assert _pa("battery", float("inf")) is None
        assert _pa("battery", -1.0) is None  # 0..100 之外不作为正常

    def test_stale_channel_never_triggers(self):
        assert _pa("battery", 49.9, state="STALE") is None
        assert _pa("battery", 49.9, state="NOT_CONNECTED") is None
        assert _pa("battery", 49.9, state="ERROR") is None
        assert _pa("battery", 49.9, state="UNSUPPORTED") is None


class TestTemperatureHigh:
    def test_80_1_triggers_and_80_does_not(self):
        assert _pa("temperature", 80.1, unit="celsius") == "TEMPERATURE_HIGH"
        assert _pa("temperature", 80.0, unit="celsius") is None
        assert _pa("temperature", 79.9, unit="celsius") is None

    def test_unverified_unit_or_other_unit_never_triggers(self):
        assert _pa("temperature", 99.0, unit="celsius", verified=False) is None
        assert _pa("temperature", 99.0, unit=None) is None
        assert _pa("temperature", 99.0, unit="percent") is None

    def test_no_verified_source_is_basis_not_a_value(self):
        out = preview_alarms_for(
            battery=80.0,
            battery_channel={"support_state": "CONNECTED"},
            smoke=None,
            smoke_unit=None,
            smoke_unit_verified=False,
            smoke_channel=None,
        )
        assert out["temperature"]["code"] is None
        assert out["temperature"]["basis"] == "NO_VERIFIED_SOURCE"
        assert out["temperature"]["value"] is None


class TestSmokeHigh:
    def test_300_1_ppm_triggers_and_300_does_not(self):
        assert _pa("smoke", 300.1, unit="ppm") == "SMOKE_HIGH"
        assert _pa("smoke", 300.0, unit="ppm") is None
        assert _pa("smoke", 299.9, unit="ppm") is None

    def test_raw_or_percentage_values_never_trigger(self):
        # raw=301 / percent=301 不当 ppm（历史合同单位差异保留拒绝语义）
        assert _pa("smoke", 301.0, unit="ppm", verified=False) is None
        assert _pa("smoke", 301.0, unit="percent", verified=True) is None
        assert _pa("smoke", 301.0, unit=None, verified=True) is None


class TestPreviewProjection:
    def test_per_channel_freshness_is_independent(self):
        """sensor 断流不影响 battery 提示；battery 断流不影响 sensor 提示。"""
        out = preview_alarms_for(
            battery=30.0,
            battery_channel={"support_state": "CONNECTED"},
            smoke=400.0,
            smoke_unit="ppm",
            smoke_unit_verified=True,
            smoke_channel={"support_state": "STALE"},
        )
        assert out["battery"]["code"] == "BATTERY_LOW"
        assert out["smoke"]["code"] is None and out["smoke"]["basis"] == "STALE"

        out2 = preview_alarms_for(
            battery=30.0,
            battery_channel={"support_state": "STALE"},
            smoke=400.0,
            smoke_unit="ppm",
            smoke_unit_verified=True,
            smoke_channel={"support_state": "CONNECTED"},
        )
        assert out2["battery"]["code"] is None
        assert out2["smoke"]["code"] == "SMOKE_HIGH"

    def test_unverified_unit_basis(self):
        out = preview_alarms_for(
            battery=None,
            battery_channel=None,
            smoke=120.0,
            smoke_unit="%",
            smoke_unit_verified=True,
            smoke_channel={"support_state": "CONNECTED"},
        )
        assert out["smoke"]["code"] is None  # % 永不触发 300ppm 规则
        assert out["smoke"]["basis"] == "LIVE"

    def test_basis_mapping(self):
        assert basis_of("CONNECTED") == "LIVE"
        assert basis_of("STALE") == "STALE"
        assert basis_of("NOT_CONNECTED") == "NOT_CONNECTED"
        assert basis_of("UNSUPPORTED") == "UNSUPPORTED"
        assert basis_of(None) == "NO_CHANNEL"
