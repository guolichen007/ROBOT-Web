from __future__ import annotations

import re
from functools import lru_cache
from pathlib import Path

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# 已登记的真实车辆 canonical ID：任何模拟/合成配置都不得把它们当作合成资产。
REAL_VEHICLE_IDS = frozenset({"firebot-vehicle-01", "firebot-vehicle-02", "R001", "R002"})
# G3-R1 正向约束：合成/模拟资产必须位于专用命名空间 firebot-sim-<name>（小写字母数字/连字符），
# 真实车辆命名空间（firebot-vehicle-NN、R00N 等）在结构上不可能匹配——未来 firebot-vehicle-03
# 等新车即使被误加进白名单或流被误标 source_ref，也无法取得合成发布资格。
SYNTHETIC_ID_PATTERN = re.compile(r"^firebot-sim-[a-z0-9]+(?:-[a-z0-9]+)*$")


def is_synthetic_namespace(vehicle_id: str) -> bool:
    return bool(SYNTHETIC_ID_PATTERN.fullmatch(vehicle_id)) and vehicle_id not in REAL_VEHICLE_IDS


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", case_sensitive=False)

    app_env: str = "dev"
    # WEB-R4 P0-01: vehicles whose business operation is the V2.1 scene system ONLY. They never
    # fall back to the legacy site/demo map and never use the legacy task entries (patrol, patrol
    # plan, return-dock, extinguish, navigate-preset); without a V2 scene they show "未配置".
    # Synthetic SIM vehicles (firebot-sim-*) are always SCENE_V2.
    scene_v2_vehicles: str = "R002,firebot-vehicle-02"
    # Explicit TEST-ONLY exception (honoured only when APP_ENV=test): lets a dedicated legacy-map
    # test use one of the vehicles above on the legacy map. Empty by default; never in production.
    legacy_map_test_vehicles: str = ""
    app_name: str = "Firebot Cloud Control Platform"
    database_url: str = "postgresql+psycopg://firebot:firebot_dev@postgres:5432/firebot"
    database_url_file: str | None = None
    redis_url: str = "redis://redis:6379/0"
    redis_url_file: str | None = None
    mqtt_host: str = "mosquitto"
    mqtt_port: int = 1883
    mqtt_username: str | None = None
    mqtt_password: str | None = None
    mqtt_password_file: str | None = None
    mqtt_allow_anonymous: bool = True
    mqtt_tls: bool = False
    mqtt_ca_file: str | None = None
    mqtt_client_cert_file: str | None = None
    mqtt_client_key_file: str | None = None
    # MQTT5 会话语义（R2-6/7）：全部客户端经 configure_mqtt_client/
    # mqtt_connect_properties 统一注入。
    # realtime 客户端（高频遥测）保持 clean session（无离线 backlog）；
    # durable 客户端（command_ack/task_status/alarm/event）用固定 client id
    # + Session Expiry 短时恢复。
    mqtt_clean_start: bool = True
    mqtt_session_expiry_seconds: int = Field(default=0, ge=0)
    mqtt_durable_session_expiry_seconds: int = Field(default=600, ge=0)
    mqtt_reconnect_min_delay: float = Field(default=1.0, ge=0.1)
    mqtt_reconnect_max_delay: float = Field(default=30.0, ge=1.0)
    media_publish_token: str = "dev-media-publisher-token"
    media_publish_token_file: str | None = None
    asr_service_url: str = "http://10.240.1.1:18090"
    asr_timeout_seconds: float = Field(default=12.0, ge=1.0, le=60.0)

    jwt_secret: str = "dev-only-jwt-secret-change-before-server"
    jwt_secret_file: str | None = None
    refresh_secret: str = "dev-only-refresh-secret-change-before-server"
    refresh_secret_file: str | None = None
    csrf_secret: str = "dev-only-csrf-secret-change-before-server"
    csrf_secret_file: str | None = None
    access_token_minutes: int = 15
    refresh_token_days: int = 7

    bootstrap_admin_username: str = "admin"
    bootstrap_admin_password: str = ""
    bootstrap_admin_password_file: str | None = None
    bootstrap_admin_display_name: str = "系统管理员"
    bootstrap_admin_must_change_password: bool = True
    bootstrap_operator_username: str = "user"
    bootstrap_operator_password: str = ""
    bootstrap_operator_display_name: str = "场地操作员"
    cookie_secure: bool = False
    allowed_origins: str = "http://localhost,http://127.0.0.1"
    public_base_url: str = "http://localhost"
    enable_api_docs: bool = True

    seed_demo: bool = True
    # WEB-R1-MIN 单组织单站点：普通账号只能访问该站点的车辆/告警/任务/媒体/历史。
    # 留空 = 按 code 排序的第一个 active Site（与监控快照选择规则一致）。
    operating_site_code: str = ""
    mock_enabled: bool = True
    log_level: str = "INFO"
    asset_root: Path = Path("/data/assets")
    telemetry_retention_days: int = 30
    sensor_retention_days: int = 90
    audit_retention_days: int = 365
    manual_lease_ttl_seconds: int = 5
    command_ack_timeout_seconds: int = 3
    vehicle_agent_v1_downlink_enabled: bool = False
    # 二级下行安全门：即使 global downlink=true，也仅 allowlist 内车辆具备下行资格
    # （禁止一开总开关所有车辆同时获得下行）。默认空 = 无车可下行。
    vehicle_agent_v1_downlink_allowlist: str = ""
    # G1-P2 专属 Adapter/Ingress 的 vehicle_id 白名单（逗号分隔；空=不限）。
    # 独立 Broker 专属实例只处理白名单车辆，非目标车辆消息直接丢弃，不落入共享 PG/Redis。
    vehicle_agent_scope_vehicle_ids: str = ""
    # WEB-R1A 最终发布门禁（services/dispatch_gate.py，仅 CANONICAL_MQTT 路径）：
    #   FIREBOT_DEPLOYMENT_ENV=REAL|SIM —— SIM 只放行 firebot-sim-* 车辆且禁止连接生产 Broker；
    #   CANONICAL_DOWNLINK_ALLOWLIST —— 默认空 = REAL 默认拒绝（001 走 V1，不得列入）；
    #   DOWNLINK_FROZEN —— 默认 true（WEB-R1B 全局冻结显式开启）；REAL 只能由 OWNER 显式设 false；
    #   SIM_DOWNLINK_ENABLED=true —— 独立 SIM 放行：仅 FIREBOT_DEPLOYMENT_ENV=SIM、车辆在
    #   firebot-sim-* 命名空间、且未用生产 Broker/凭证时，冻结状态下仍允许该 SIM 车辆下行。
    firebot_deployment_env: str = "REAL"
    canonical_downlink_allowlist: str = ""
    downlink_frozen: bool = True
    sim_downlink_enabled: bool = False
    # G2 逐车路由/执行档（API、Dispatcher、Adapter 三侧必须读取同一份配置）：
    #   VEHICLE_TRANSPORT_PROFILES="firebot-vehicle-01=r001-independent-v1"（未列出=default）
    #   TRANSPORT_PROFILE_ADAPTERS="r001-independent-v1=r001-dedicated-adapter"
    #     （声明已知非默认 profile 及其专属 Adapter 实例）
    #   VEHICLE_EXECUTION_PROFILES="firebot-vehicle-01=ros-software-test"
    #     （未列出车辆=原有控制门禁，不变）
    # G3 模拟来源登记：只有列在此处的 vehicle_id 被标识为 SIMULATED（独立模拟身份；
    # 与 integration.source_kind=MOCK 测试元数据无关，也绝不用于真实车辆 ID）。
    simulated_vehicle_ids: str = "firebot-sim-ir-01"
    # G3：允许用按流派生的合成 token 发布媒体的“合成测试资产”vehicle_id（与流登记 source_ref
    # 双重条件；原始全局主密钥永不作为发布凭据）。
    # 默认空 = 生产无任何合成发布资格；仅隔离测试栈显式配置。
    synthetic_media_vehicle_ids: str = ""
    vehicle_transport_profiles: str = ""
    transport_profile_adapters: str = ""
    vehicle_execution_profiles: str = ""
    # 本实例（Adapter）所服务的 transport_profile；只下行路由到本 profile 的车辆。
    vehicle_agent_transport_profile: str = "default"
    # Dispatcher 非默认 Broker 连接描述文件（JSON；口令只以 *_file 路径给出）。
    dispatcher_broker_profiles_file: str | None = None
    vehicle_agent_v1_ack_timeout_seconds: int = Field(default=90, ge=1, le=240)
    vehicle_agent_v1_status_stale_seconds: int = Field(default=8, ge=6)
    vehicle_agent_v1_offline_seconds: int = Field(default=15, ge=10)
    vehicle_agent_v1_adapter_max_age_seconds: int = Field(default=5, ge=1, le=15)
    event_stream_maxlen: int = 10_000
    media_ticket_seconds: int = 60
    max_mqtt_payload_bytes: int = 256 * 1024
    max_json_depth: int = 20
    mqtt_rate_limit_per_second: int = 50
    mqtt_location_rate_limit_per_second: int = 30
    robot_stale_seconds: int = 3
    robot_offline_seconds: int = 10
    ros_compat_stale_seconds: int = 8
    ros_compat_offline_seconds: int = 15
    # ROS_COMPAT_MODE=true 时才把 ros-compat-adapter 当作 readiness 必需项；
    # canonical MQTT 正式路径下为 false，ros-compat-adapter 是 optional/not_required。
    ros_compat_mode: bool = False
    ros_compat_pose_max_age_seconds: float = 2.0
    ros_compat_heartbeat_max_age_seconds: float = 8.0
    ros_compat_max_future_skew_seconds: float = 2.0
    ros_compat_metadata_refresh_seconds: int = 60
    ros_compat_ws_max_hz: float = 10.0
    login_failure_limit: int = 5
    login_lock_seconds: int = 300
    upload_max_bytes: int = 10 * 1024 * 1024
    ws_ticket_seconds: int = 60
    protocol_schema: Path = Field(
        default=Path("/workspace/packages/protocol-schemas/firebot-message-1.2.schema.json")
    )

    @model_validator(mode="after")
    def validate_v1_liveness(self):
        if self.vehicle_agent_v1_offline_seconds <= self.vehicle_agent_v1_status_stale_seconds:
            raise ValueError("v1 offline threshold must exceed status stale threshold")
        return self

    @property
    def vehicle_downlink_allowlist_set(self) -> set[str]:
        return {
            item.strip()
            for item in self.vehicle_agent_v1_downlink_allowlist.split(",")
            if item.strip()
        }

    def is_synthetic_media_vehicle(self, vehicle_id: str) -> bool:
        listed = {v.strip() for v in self.synthetic_media_vehicle_ids.split(",") if v.strip()}
        # 白名单（显式登记）且位于合成专用命名空间，二者缺一不可
        return vehicle_id in listed and is_synthetic_namespace(vehicle_id)

    def is_simulated_vehicle(self, vehicle_id: str) -> bool:
        listed = {v.strip() for v in self.simulated_vehicle_ids.split(",") if v.strip()}
        return vehicle_id in listed and is_synthetic_namespace(vehicle_id)

    @property
    def canonical_downlink_allowlist_set(self) -> frozenset[str]:
        return frozenset(
            v.strip() for v in self.canonical_downlink_allowlist.split(",") if v.strip()
        )

    def vehicle_downlink_allowed(self, vehicle_id: str) -> bool:
        """global downlink=true 且 vehicle_id 在 allowlist 中才允许下行。"""
        return (
            self.vehicle_agent_v1_downlink_enabled
            and vehicle_id in self.vehicle_downlink_allowlist_set
        )

    @property
    def origins(self) -> list[str]:
        return [item.strip() for item in self.allowed_origins.split(",") if item.strip()]

    @staticmethod
    def _read_secret(value: str, filename: str | None) -> str:
        if filename:
            path = Path(filename)
            if not path.exists():
                raise RuntimeError(f"secret file does not exist: {filename}")
            return path.read_text(encoding="utf-8").strip()
        return value

    @property
    def effective_jwt_secret(self) -> str:
        return self._read_secret(self.jwt_secret, self.jwt_secret_file)

    @property
    def effective_database_url(self) -> str:
        return self._read_secret(self.database_url, self.database_url_file)

    @property
    def effective_redis_url(self) -> str:
        return self._read_secret(self.redis_url, self.redis_url_file)

    @property
    def effective_refresh_secret(self) -> str:
        return self._read_secret(self.refresh_secret, self.refresh_secret_file)

    @property
    def effective_csrf_secret(self) -> str:
        return self._read_secret(self.csrf_secret, self.csrf_secret_file)

    @property
    def effective_admin_password(self) -> str:
        return self._read_secret(self.bootstrap_admin_password, self.bootstrap_admin_password_file)

    @property
    def effective_mqtt_password(self) -> str | None:
        if self.mqtt_password_file and Path(self.mqtt_password_file).exists():
            return Path(self.mqtt_password_file).read_text(encoding="utf-8").strip()
        return self.mqtt_password

    @property
    def effective_media_publish_token(self) -> str:
        return self._read_secret(self.media_publish_token, self.media_publish_token_file)

    def configure_mqtt_client(self, client) -> None:
        # 有界重连退避（R2-7）：短暂断连靠 paho 自动重连恢复，
        # 不依赖「healthcheck unhealthy → Docker 重启」假设。
        client.reconnect_delay_set(
            min_delay=self.mqtt_reconnect_min_delay,
            max_delay=self.mqtt_reconnect_max_delay,
        )
        if not self.mqtt_tls:
            return
        client.tls_set(
            ca_certs=self.mqtt_ca_file,
            certfile=self.mqtt_client_cert_file,
            keyfile=self.mqtt_client_key_file,
        )
        client.tls_insecure_set(False)

    def mqtt_connect_properties(self, *, durable: bool = False):
        """MQTT5 CONNECT 属性：Session Expiry Interval（durable 客户端短时恢复 QoS1 业务事件）。

        paho 2.x 的 Properties 用法：先以包类型构造，再动态赋值属性（名称不带空格），
        不接受 __init__ 关键字参数。
        """
        from paho.mqtt.packettypes import PacketTypes
        from paho.mqtt.properties import Properties

        expiry = (
            self.mqtt_durable_session_expiry_seconds
            if durable
            else self.mqtt_session_expiry_seconds
        )
        props = Properties(PacketTypes.CONNECT)
        props.SessionExpiryInterval = expiry
        return props

    def assert_profile_safety(self) -> None:
        if self.app_env != "server":
            return
        errors: list[str] = []
        if self.seed_demo or self.mock_enabled:
            errors.append("server profile forbids demo seed and Mock Robot")
        if self.mqtt_allow_anonymous:
            errors.append("server profile forbids anonymous MQTT")
        if not self.cookie_secure:
            errors.append("server profile requires secure cookies")
        if self.enable_api_docs:
            errors.append("server profile requires ENABLE_API_DOCS=false")
        if not self.database_url_file or not self.redis_url_file:
            errors.append("server profile requires DATABASE_URL_FILE and REDIS_URL_FILE")
        for name, secret in {
            "JWT": self.effective_jwt_secret,
            "refresh": self.effective_refresh_secret,
            "CSRF": self.effective_csrf_secret,
        }.items():
            if len(secret) < 32 or "dev-only" in secret or "REPLACE" in secret:
                errors.append(f"server profile requires strong {name} secret")
        if len(self.effective_admin_password) < 16:
            errors.append("server profile requires a strong bootstrap admin secret")
        if not self.mqtt_username or not self.effective_mqtt_password:
            errors.append("server profile requires MQTT credentials")
        if (
            len(self.effective_media_publish_token) < 24
            or "dev-" in self.effective_media_publish_token
        ):
            errors.append("server profile requires a strong media publisher token")
        if not self.mqtt_tls or self.mqtt_port != 8883 or not self.mqtt_ca_file:
            errors.append("server profile requires verified MQTT TLS on port 8883")
        for name, value in {
            "DATABASE_URL": self.effective_database_url,
            "REDIS_URL": self.effective_redis_url,
            "ALLOWED_ORIGINS": self.allowed_origins,
            "PUBLIC_BASE_URL": self.public_base_url,
        }.items():
            if any(marker in value.upper() for marker in ("REPLACE_", "CHANGE_ME", "TODO")):
                errors.append(f"server profile contains placeholder in {name}")
        if errors:
            raise RuntimeError("; ".join(errors))


def mqtt_message_expiry_properties(interval: int):
    """MQTT5 PUBLISH Message Expiry Interval（paho 2.x：先构造再赋值属性）。"""
    from paho.mqtt.packettypes import PacketTypes
    from paho.mqtt.properties import Properties

    props = Properties(PacketTypes.PUBLISH)
    props.MessageExpiryInterval = interval
    return props


@lru_cache
def get_settings() -> Settings:
    settings = Settings()
    settings.assert_profile_safety()
    return settings
