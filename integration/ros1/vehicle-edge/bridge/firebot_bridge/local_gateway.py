"""LAN 只读网关（默认关闭、默认 loopback、无 ROS proxy、生产命令恒 CONTROL_DISABLED）。

端点：
  GET  /local/v1/health
  GET  /local/v1/snapshot
  GET  /local/v1/events   （RFC6455 WebSocket 事件流：连接即 snapshot resync，之后增量）
  POST /local/v1/commands:dry-run   → 恒 {"accepted": false, "reason": "CONTROL_DISABLED"}
  POST /local/v1/commands:simulate  → 无注入 handler 时恒 CONTROL_DISABLED；
     仅测试构造时注入 command_handler（真实 CommandProcessor + Fake MQTT + Fake Executor）。

安全边界（fail-closed，R1 修订）：
- 非 loopback 恒拒绝启动：0.0.0.0 / :: / LAN IP / 未知 hostname 全部拒绝；
  旧 FIREBOT_LOCAL_GATEWAY_ALLOW_LAN_BIND 不再具有任何绕过作用（真实 LAN bind/TLS/认证
  是 OWNER 批准事项 OAG-01，本轮不实现、不启用）。
- 不提供任何 ROS topic/service proxy；不暴露 ROS Master 11311 / rosbridge 9090。
- 生产 main.py 不注入 command_handler：命令端点永远 CONTROL_DISABLED，绝不触碰真实执行器。
- 只读：health/snapshot 不修改任何状态；广播版本来自 BridgeState.snapshot_revision
  （同 channel 原位更新 / stale 过期清除 / location 变化均递增），不使用
  len(telemetry_samples) 之类的假版本。
- WebSocket：完整处理客户端 mask、16/64 位 payload 长度、close/ping/pong、RSV 校验、
  最大帧长限制；连接数受限；慢客户端（发送超时）与死连接自动清理。
- HTTP：请求体大小、Content-Type、JSON 格式受限，错误请求返回明确 4xx。
"""
from __future__ import annotations

import base64
import hashlib
import ipaddress
import json
import logging
import socket
import struct
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Callable

logger = logging.getLogger("firebot_bridge.local_gateway")

WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
MAX_WS_CLIENTS = 16
MAX_WS_FRAME_BYTES = 1 * 1024 * 1024
MAX_JSON_BODY_BYTES = 64 * 1024
DEFAULT_WS_TIMEOUT_SECONDS = 5.0


class _WsProtocolError(Exception):
    """协议级错误：携带 WebSocket close code。"""

    def __init__(self, code: int, reason: str) -> None:
        super().__init__(reason)
        self.code = code


def _json_bytes(payload) -> bytes:
    return json.dumps(payload, ensure_ascii=False).encode("utf-8")


def _ws_accept_header(key: str) -> str:
    digest = hashlib.sha1((key + WS_GUID).encode("utf-8")).digest()
    return base64.b64encode(digest).decode("ascii")


def _ws_send_text(sock: socket.socket, text: str) -> None:
    data = text.encode("utf-8")
    length = len(data)
    if length < 126:
        header = b"\x81" + bytes([length])
    elif length < 65536:
        header = b"\x81\x7e" + struct.pack(">H", length)
    else:
        header = b"\x81\x7f" + struct.pack(">Q", length)
    sock.sendall(header + data)


def _ws_send_pong(sock: socket.socket, payload: bytes) -> None:
    header = b"\x8a" + bytes([min(len(payload), 125)])
    sock.sendall(header + payload[:125])


def _ws_send_close(sock: socket.socket, code: int = 1000) -> None:
    payload = struct.pack(">H", code)
    sock.sendall(b"\x88" + bytes([len(payload)]) + payload)


def _recv_exact(sock: socket.socket, length: int) -> bytes:
    """读取恰好 length 字节；EOF/连接错误 → 协议错误（1006）；timeout 原样上抛。"""
    chunks: list[bytes] = []
    remaining = length
    while remaining > 0:
        try:
            chunk = sock.recv(min(65536, remaining))
        except socket.timeout:
            raise
        except OSError as exc:
            raise _WsProtocolError(1006, f"recv failed: {exc}") from exc
        if not chunk:
            raise _WsProtocolError(1006, "unexpected EOF")
        chunks.append(chunk)
        remaining -= len(chunk)
    return b"".join(chunks)


def _ws_read_frame(sock: socket.socket, max_frame: int) -> tuple[int, bytes]:
    """读取一个完整 WS 帧并解 mask；返回 (opcode, payload)。

    socket.timeout 原样上抛（调用方视为“暂无帧”）；协议违规抛 _WsProtocolError。
    """
    head = _recv_exact(sock, 2)
    b0, b1 = head[0], head[1]
    fin = bool(b0 & 0x80)
    rsv = b0 & 0x70
    opcode = b0 & 0x0F
    if rsv:
        raise _WsProtocolError(1002, "RSV bits set without negotiated extension")
    masked = bool(b1 & 0x80)
    length = b1 & 0x7F
    if length == 126:
        length = struct.unpack(">H", _recv_exact(sock, 2))[0]
    elif length == 127:
        length = struct.unpack(">Q", _recv_exact(sock, 8))[0]
    if opcode >= 0x8 and (not fin or length > 125):
        raise _WsProtocolError(1002, "fragmented or oversized control frame")
    if length > max_frame:
        raise _WsProtocolError(1009, "frame too large")
    mask = _recv_exact(sock, 4) if masked else None
    payload = _recv_exact(sock, length) if length else b""
    if mask:
        payload = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
    return opcode, payload


def _resolve_loopback(host: str, port: int) -> tuple[str, int, int]:
    """只允许绑定到 loopback 地址；返回 (ip, port, family)。

    旧 FIREBOT_LOCAL_GATEWAY_ALLOW_LAN_BIND 已被移除其绕过作用：无论开关为何，
    0.0.0.0 / :: / LAN IP / 非 loopback 解析结果 / 未知 hostname 一律拒绝启动。
    """
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise RuntimeError(
            "LAN gateway refuses to bind: host does not resolve "
            f"(host={host!r}); real LAN bind requires OWNER approval (OAG-01)"
        ) from exc
    candidates: list[tuple[int, str, int]] = []
    for family, _, _, _, sockaddr in infos:
        ip = sockaddr[0].split("%", 1)[0]
        try:
            is_loopback = ipaddress.ip_address(ip).is_loopback
        except ValueError:
            continue
        if is_loopback:
            candidates.append((family, ip, sockaddr[1]))
    # 优先 IPv4 loopback（默认 server 类为 AF_INET）
    for family, ip, resolved_port in sorted(
        candidates, key=lambda item: item[0] != socket.AF_INET
    ):
        return ip, resolved_port, family
    raise RuntimeError(
        "LAN gateway refuses non-loopback bind "
        f"(host={host!r}); FIREBOT_LOCAL_GATEWAY_ALLOW_LAN_BIND is no longer honored "
        "(OWNER approval OAG-01 required)"
    )


def make_handler(gateway: "LocalGateway"):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        server_version = "firebot-local-gateway/1.0"

        def log_message(self, format, *args):  # noqa: A002 — 只读网关静默（不进 journal）
            return

        def _json(self, code: int, payload: dict) -> None:
            body = _json_bytes(payload)
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _read_json_body(self) -> tuple[dict | None, int, str | None]:
            """请求体合同：Content-Type / 大小上限 / JSON object。

            返回 (body, http_code, error_reason)；error 非 None 时 body 为 None。
            """
            ctype = self.headers.get("Content-Type", "")
            if "application/json" not in ctype:
                return None, 415, "CONTENT_TYPE_NOT_JSON"
            try:
                length = int(self.headers.get("Content-Length", "0") or "0")
            except ValueError:
                return None, 400, "BAD_CONTENT_LENGTH"
            if length < 0 or length > MAX_JSON_BODY_BYTES:
                return None, 413, "BODY_TOO_LARGE"
            raw = self.rfile.read(length) if length else b""
            if not raw.strip():
                return None, 400, "EMPTY_BODY"
            try:
                body = json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                return None, 400, "INVALID_JSON"
            if not isinstance(body, dict):
                return None, 400, "JSON_NOT_OBJECT"
            return body, 200, None

        def do_GET(self):  # noqa: N802
            if self.path == "/local/v1/health":
                self._json(200, gateway.health())
                return
            if self.path == "/local/v1/snapshot":
                self._json(200, gateway.snapshot())
                return
            if self.path == "/local/v1/events":
                self._ws_events()
                return
            self._json(404, {"error": "NOT_FOUND"})

        def do_POST(self):  # noqa: N802
            if self.path == "/local/v1/commands:dry-run":
                # 兼容保留：只读网关，任何命令都返回 CONTROL_DISABLED（Fake Executor 都不接）。
                self._json(
                    200,
                    {
                        "accepted": False,
                        "reason": "CONTROL_DISABLED",
                        "message": "LAN gateway is read-only; commands require OWNER approval",
                    },
                )
                return
            if self.path == "/local/v1/commands:simulate":
                self._simulate_command()
                return
            self._json(404, {"error": "NOT_FOUND"})

        def _simulate_command(self) -> None:
            """仅测试注入 handler 时运行；无 handler（生产）恒 CONTROL_DISABLED。"""
            handler = gateway.command_handler
            if handler is None:
                self._json(
                    200,
                    {
                        "accepted": False,
                        "reason": "CONTROL_DISABLED",
                        "simulated": False,
                        "message": (
                            "No command handler injected; commands require OWNER "
                            "approval (OAG-05/OAG-07)"
                        ),
                    },
                )
                return
            body, code, error = self._read_json_body()
            if error:
                self._json(code, {"accepted": False, "reason": error, "simulated": False})
                return
            try:
                result = handler(body)
            except Exception:  # noqa: BLE001 — 注入 handler 异常不外泄、不崩服务
                logger.warning("command handler failed", exc_info=True)
                result = {"accepted": False, "reason": "INTERNAL_COMMAND_ERROR"}
            if not isinstance(result, dict):
                result = {"accepted": False, "reason": "INTERNAL_COMMAND_ERROR"}
            self._json(200, result)

        def _ws_events(self) -> None:
            key = self.headers.get("Sec-WebSocket-Key")
            if not key or self.headers.get("Upgrade", "").lower() != "websocket":
                self._json(400, {"error": "WEBSOCKET_HANDSHAKE_REQUIRED"})
                return
            if not gateway.add_ws_client(self.connection):
                self._json(503, {"error": "TOO_MANY_WS_CLIENTS"})
                return
            self.send_response(101, "Switching Protocols")
            self.send_header("Upgrade", "websocket")
            self.send_header("Connection", "Upgrade")
            self.send_header("Sec-WebSocket-Accept", _ws_accept_header(key))
            self.end_headers()
            try:
                # 立即推送当前快照（snapshot resync），随后由广播线程推送增量
                self.connection.settimeout(gateway.ws_timeout_seconds)
                _ws_send_text(
                    self.connection,
                    json.dumps(
                        {"type": "snapshot", "snapshot": gateway.snapshot()},
                        ensure_ascii=False,
                    ),
                )
                while True:
                    try:
                        opcode, payload = _ws_read_frame(
                            self.connection, MAX_WS_FRAME_BYTES
                        )
                    except socket.timeout:
                        continue  # 空闲客户端：无帧到达，继续等待
                    except _WsProtocolError as exc:
                        try:
                            _ws_send_close(self.connection, exc.code)
                        except OSError:
                            pass
                        break
                    except OSError:
                        break
                    if opcode == 0x8:  # close：回显 close 后断开
                        code = 1000
                        if len(payload) >= 2:
                            code = struct.unpack(">H", payload[:2])[0]
                        try:
                            _ws_send_close(self.connection, code)
                        except OSError:
                            pass
                        break
                    if opcode == 0x9:  # ping → pong（payload 原样、server 帧不 mask）
                        try:
                            _ws_send_pong(self.connection, payload)
                        except OSError:
                            break
                    # 0xA pong / 0x1 文本 / 0x2 二进制 / 0x0 continuation：消费后忽略
            finally:
                gateway.remove_ws_client(self.connection)
                self.close_connection = True

    return Handler


class LocalGateway:
    """LAN 只读网关（线程安全；广播线程推送 snapshot 增量）。

    command_handler（可选，仅测试注入）：callable(request_dict) -> response_dict。
    生产 main.py 不注入 → 命令端点恒 CONTROL_DISABLED。
    """

    def __init__(
        self,
        config,
        state,
        vehicle_id: str,
        boot_id: str,
        command_handler: Callable[[dict], dict] | None = None,
        ws_timeout_seconds: float = DEFAULT_WS_TIMEOUT_SECONDS,
    ) -> None:
        self.config = config
        self.state = state
        self.vehicle_id = vehicle_id
        self.boot_id = boot_id
        self.command_handler = command_handler
        self.ws_timeout_seconds = ws_timeout_seconds
        self.max_ws_clients = MAX_WS_CLIENTS
        self._httpd: ThreadingHTTPServer | None = None
        self._ws_clients: set[socket.socket] = set()
        self._lock = threading.Lock()
        self._stop = threading.Event()

    def health(self) -> dict:
        # 线程安全：只经 telemetry_snapshot()（内部持锁拷贝）读内部 dict
        snap = self.state.telemetry_snapshot()
        return {
            "status": "ok",
            "vehicle_id": self.vehicle_id,
            "boot_id": self.boot_id,
            "read_only": True,
            "command_status": "CONTROL_DISABLED" if self.command_handler is None else "SIMULATED",
            "location_enabled": self.config.location_enabled,
            "location_provider": self.config.location_provider,
            "mode": snap["mode"],
            "telemetry_channels": sorted(snap["telemetry"].keys()),
            "snapshot_revision": self.state.get_snapshot_revision(),
        }

    def snapshot(self) -> dict:
        from .uplink.snapshot import make_snapshot

        return make_snapshot(self.state, self.config, self.vehicle_id, self.boot_id)

    def add_ws_client(self, sock: socket.socket) -> bool:
        with self._lock:
            if len(self._ws_clients) >= self.max_ws_clients:
                return False
            self._ws_clients.add(sock)
            return True

    def remove_ws_client(self, sock: socket.socket) -> None:
        with self._lock:
            self._ws_clients.discard(sock)

    def ws_client_count(self) -> int:
        with self._lock:
            return len(self._ws_clients)

    def start(self) -> None:
        host = self.config.local_gateway_host
        port = int(self.config.local_gateway_port)
        # R1-LAN-02：非 loopback 恒拒绝（旧 allow flag 无绕过作用）
        bind_ip, bind_port, family = _resolve_loopback(host, port)
        handler = make_handler(self)
        if family == socket.AF_INET6:

            class IPv6ThreadingHTTPServer(ThreadingHTTPServer):
                address_family = socket.AF_INET6

            server_class = IPv6ThreadingHTTPServer
        else:
            server_class = ThreadingHTTPServer
        self._httpd = server_class((bind_ip, bind_port), handler)
        threading.Thread(target=self._httpd.serve_forever, daemon=True).start()
        threading.Thread(target=self._broadcast_loop, daemon=True).start()

    def stop(self) -> None:
        self._stop.set()
        with self._lock:
            clients = list(self._ws_clients)
            self._ws_clients.clear()
        for sock in clients:
            try:
                sock.close()
            except OSError:
                pass
        if self._httpd is not None:
            try:
                self._httpd.shutdown()
                self._httpd.server_close()
            except Exception:  # noqa: BLE001
                pass
            self._httpd = None

    def _broadcast_loop(self) -> None:
        # R1-LAN-01：广播版本 = BridgeState.snapshot_revision（单调递增，覆盖
        # 同 channel 原位更新 / stale 过期清除 / location 变化）。
        last_revision = self.state.get_snapshot_revision()
        while not self._stop.is_set():
            revision = self.state.get_snapshot_revision()
            if revision != last_revision:
                last_revision = revision
                event = json.dumps(
                    {"type": "snapshot", "snapshot": self.snapshot()}, ensure_ascii=False
                )
                with self._lock:
                    clients = list(self._ws_clients)
                dead: list[socket.socket] = []
                for sock in clients:
                    try:
                        # 慢客户端：发送超时 → 清理（发送失败/断连同样清理）
                        sock.settimeout(self.ws_timeout_seconds)
                        _ws_send_text(sock, event)
                    except OSError:
                        dead.append(sock)
                for sock in dead:
                    self.remove_ws_client(sock)
                    try:
                        sock.close()
                    except OSError:
                        pass
            self._stop.wait(0.2)
