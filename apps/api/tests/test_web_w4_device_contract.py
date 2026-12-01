"""W4 §7.2 机械面板合同反例：动作名是 UI 产品文案与合同候选，不是可下发接口。

- 平台不得暴露伸缩杆/水阀/前升降/后升降/门帘的可触发动作（无真实端点=请求必被拒绝）。
- 既有 fire_shield_* 保持 DEVICE_FEEDBACK_CONTRACT_NOT_VERIFIED 拒绝语义（缺反馈合同禁用）。
"""

from app.modules.commands import operation_readiness as mod


class TestNoMechanicalActionBackdoor:
    def test_readiness_actions_expose_no_firefighting_mech_actions(self):
        keys = set(mod.ACTIONS) | set(mod.V1_ACTIONS)
        mech_candidates = {
            "mast_extend",
            "mast_retract",
            "mast_stop",
            "water_valve_open",
            "water_valve_close",
            "front_lift_up",
            "front_lift_down",
            "front_lift_stop",
            "rear_lift_up",
            "rear_lift_down",
            "rear_lift_stop",
            "curtain_expand",
            "curtain_retract",
            "curtain_stop",
        }
        assert keys.isdisjoint(mech_candidates), (
            "机械动作候选不得出现在 readiness 动作表（无合同端点）"
        )

    def test_existing_fire_shield_actions_keep_the_unverified_feedback_refusal(self):
        for action in ("fire_shield_open", "fire_shield_stop", "fire_shield_close"):
            assert mod.NOT_IMPLEMENTED.get(action) == "DEVICE_FEEDBACK_CONTRACT_NOT_VERIFIED"

    def test_vehicle_power_actions_stay_defined_for_the_existing_flow(self):
        assert "start_vehicle" in mod.ACTIONS
        assert "shutdown_vehicle" in mod.ACTIONS
