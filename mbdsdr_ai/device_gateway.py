# SPDX-License-Identifier: MIT
"""多设备网关（M2 内核）：配对角色的**只读**端点 + 位姿上报。

它解决什么
==========
用户要「两台手机挂望远镜、手机/电脑/头显同时互联」。在把任何东西暴露到
局域网之前，先把三件事做成可测的内核：

1. **配对**：权威端生成 6 位一次性配对码；设备用码换自己的 token；
   token 只在内存里，带 TTL，可吊销。
2. **角色**：`lens`（镜头粗指向）/ `eyepiece`（目镜认星）/ `handheld`（手持只读）
   / `headset`（空间化展示命令消费者）。角色不符就拒绝对应动作。
3. **只读 + 位姿**：`/panorama`、`/passes`、`/status`、`/spectrum`、`/roster`、
   `/poses`、`/captures/<frame_id>`、`/fuse` 是读；
   只有 `lens/eyepiece` 能 `POST /pose`。`/pose` 可带可选 `capture`
   （`mbdsdr.camera-capture/1`：拍摄时刻 + 设备/镜头标识 + 帧 SHA/尺寸 + base64
   JPEG）；图像字节移入有界内存存储，`/poses` 只回元数据，原图走
   `GET /captures/<frame_id>`。**没有任何写硬件/改站址/调谐端点**——
   那些仍归桌面权威端。
4. **多机融合**：`/fuse` 把两条位姿喂给 `sky_pointing.fuse_poses`（与
   `sky_pose_fuse` 工具同一内核）；不可用时 `valid=false` + 原因，不猜朝向。
   目镜可选带 `identification`（星名/HIP/角距），**只存不融合**，
   镜头机携带即拒绝。
5. **SDR 一次性授权（M4.2）**：`POST /sdr/lease` 只给 `headset` 签发独占租约
   （谁占用、多久、何时释放），`POST /sdr/release` 由持有者释放，
   `GET /sdr/lease` 查状态。桌面自报占用或已有他人租约时**拒绝**；
   本网关不启动 rtl_tcp、不碰 dongle，只维护授权。rtl_tcp 地址只回给持有者。
6. **头显命令**：`POST /command` 只接受桌面 operator token；已配对 `headset`
   用设备 token 轮询 `GET /command/next?session_id=<device.id>` 并
   `POST /command/ack`。命令只包含展示动作，不直接写硬件；队列、去重台账与
   审计均在进程内存中，重启不恢复，详见 `headset_command.py`。

安全边界（与 `web_bridge_host.py` 的本地桥分开）
================================================
* 默认只绑回环；绑非回环必须显式 ``allow_lan=True``，且只允许私有网段
  （拒绝公网地址与 ``0.0.0.0``/``::`` 通配）。
* 所有局域网端点都要 ``Authorization: Bearer <token>``；只有 `/health` 与
  `/pair` 免 token。
* 配对失败 5 次/60 秒即锁 60 秒，防 6 位码被无限试。
* 无 CORS 头；不带 cookie；不把 token 写日志。
* 命令通道已提供电脑 Agent 到头显的认证轮询/回执契约；PICO 客户端执行层
  与真实局域网端到端验收仍待接线。
"""
from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import ipaddress
import json
import logging
import math
import re
import secrets
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable, Dict, List, Optional, Tuple, Union
from urllib.parse import parse_qs, urlparse

from .headset_command import (
    COMMAND_ACTIONS,
    COMMAND_SCHEMA,
    CommandValidationError,
    HeadsetCommandRegistry,
)
from .proactive_briefing import ProactiveBriefingEngine
from .proactive_gateway import PROACTIVE_SCHEMA, build_proactive_payload
from .serial_gnss import SerialGNSSReader
from .tle_epoch import parse_tle_epoch

logger = logging.getLogger(__name__)

__all__ = [
    "ROLES",
    "POSE_ROLES",
    "CAPTURE_SCHEMA",
    "COMMAND_SCHEMA",
    "COMMAND_ACTIONS",
    "POINTING_SCHEMA",
    "HeadsetCommandRegistry",
    "SDR_LEASE_SCHEMA",
    "SDR_LEASE_SCHEMA_V2",
    "SDR_LEASE_ROLES",
    "SPECTRUM_SCHEMA",
    "Device",
    "PairingRegistry",
    "SdrLeaseRegistry",
    "DeviceGateway",
    "build_default_panorama_provider",
    "build_serial_gnss_runtime",
    "build_desktop_spectrum_provider",
    "build_station_panorama_provider",
    "parse_tle_groups",
    "build_tle_passes_provider",
    "build_station_passes_provider",
]

#: 可配对角色：桌面是权威端，不通过本网关配对。
ROLES = ("lens", "eyepiece", "handheld", "headset")
#: 允许上报位姿的角色。
POSE_ROLES = ("lens", "eyepiece")
#: 允许申请直连 SDR 租约的角色（头显；手机不直连 dongle）。
SDR_LEASE_ROLES = ("headset",)

PAIR_FAIL_WINDOW_S = 60.0
PAIR_FAIL_LIMIT = 5
PAIR_LOCK_S = 60.0
DEFAULT_TOKEN_TTL_S = 12 * 3600.0

#: 过境预报信封 schema（头显/手机增量拉取用）。
PASSES_SCHEMA = "mbdsdr.sat-passes/1"
#: 权威端状态信封 schema（只读 /status）。
STATUS_SCHEMA = "mbdsdr.desktop-status/1"
#: 权威端频谱只读快照 schema（`mbdsdr.spectrum-snapshot/1`）。
SPECTRUM_SCHEMA = "mbdsdr.spectrum-snapshot/1"
#: SDR 一次性授权信封 schema（v1 兼容查询 / v2 显式续租与释放）。
SDR_LEASE_SCHEMA = "mbdsdr.sdr-lease/1"
SDR_LEASE_SCHEMA_V2 = "mbdsdr.sdr-lease/2"
#: 默认租约时长：到期自动失效，持有者可续租。
DEFAULT_SDR_LEASE_TTL_S = 300.0
_LEASE_ID_MAX_LEN = 128
POSE_MAX_AGE_S = 300.0
_POSES_LIMIT = 64
#: 手机相机观测帧（挂在 `sky-pose/1.capture`）的稳定 schema。
CAPTURE_SCHEMA = "mbdsdr.camera-capture/1"
#: 手机/头显原始传感器与绝对位姿的固定上报 schema。
SENSOR_IMU_SCHEMA = "mbdsdr.sensor-imu/1"
SENSOR_POSE_SCHEMA = "mbdsdr.sensor-pose/1"
SENSOR_MAX_AGE_S = 300.0
SENSOR_MAX_FUTURE_S = 5.0
#: 头显「一指」指向结果回传（对星/行星/过境卫星），只存不改星空。
POINTING_SCHEMA = "mbdsdr.headset-pointing/1"
POINTING_KINDS = ("STAR", "PLANET", "SATELLITE")
POINTING_HANDS = ("LEFT", "RIGHT")
POINTING_MAX_AGE_S = 300.0
_POINTING_TEXT_MAX = 128
_POINTING_NOTE_MAX = 512
#: 单帧解码后的上限；更大一律拒收，不截断、不下采样冒充原图。
CAPTURE_MAX_BYTES = 1024 * 1024
_CAPTURE_ID_MAX_LEN = 128
#: 只在内存里保留最近几帧；`/poses` 永远不带图像字节。
_CAPTURES_LIMIT = 8
_CAPTURE_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
#: 请求体上限：1 MiB 帧 base64（≈1.33 MiB）+ JSON 元数据，4 MiB 留足余量。
_MAX_REQUEST_BYTES = 4 * 1024 * 1024


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _validate_bind(host: str, allow_lan: bool) -> str:
    """绑定地址体检：默认只回环；显式 allow_lan 也只收私有网段。"""
    raw = str(host or "").strip()
    try:
        ip = ipaddress.ip_address(raw)
    except ValueError as exc:
        raise ValueError(f"绑定地址必须是 IP 字面量（{raw!r}）：{exc}") from exc
    if ip.is_loopback:
        return raw
    if not allow_lan:
        raise ValueError("非回环地址必须显式 allow_lan=True（默认只绑 127.0.0.1）")
    if ip.is_unspecified or not ip.is_private:
        raise ValueError(f"只允许回环或私有网段地址，拒绝 {raw}")
    return raw


@dataclass
class Device:
    token: str
    device_id: str
    name: str
    role: str
    paired_at: float
    last_seen: float
    expires_at: float

    def public(self) -> Dict[str, Any]:
        return {
            "id": self.device_id,
            "name": self.name,
            "role": self.role,
            "paired_at": _iso(datetime.fromtimestamp(self.paired_at, timezone.utc)),
            "last_seen": _iso(datetime.fromtimestamp(self.last_seen, timezone.utc)),
        }


class PairingRegistry:
    """配对码 + 设备 token 台账（线程安全、内存态、可注入时钟）。"""

    def __init__(self, *, token_ttl_s: float = DEFAULT_TOKEN_TTL_S,
                 now: Callable[[], float] = time.time,
                 code_factory: Optional[Callable[[], str]] = None,
                 token_factory: Optional[Callable[[], str]] = None):
        self._lock = threading.Lock()
        self._now = now
        self._token_ttl_s = float(token_ttl_s)
        self._code_factory = code_factory or (
            lambda: f"{secrets.randbelow(1000000):06d}")
        self._token_factory = token_factory or (
            lambda: secrets.token_urlsafe(24))
        self._code = self._code_factory()
        self._devices: Dict[str, Device] = {}
        self._fail_times: List[float] = []
        self._lock_until = 0.0

    @property
    def code(self) -> str:
        """当前配对码（只给权威端控制台看，不进 API 回执）。"""
        return self._code

    def rotate_code(self) -> str:
        with self._lock:
            self._code = self._code_factory()
            return self._code

    def pair(self, code: str, device_name: str, role: str) -> Dict[str, Any]:
        """用配对码换 token；失败返回稳定原因，不做模糊提示。"""
        name = str(device_name or "").strip()
        role = str(role or "").strip()
        with self._lock:
            now = float(self._now())
            if now < self._lock_until:
                return {"ok": False, "code": "locked",
                        "reason": f"配对失败过多，已锁定到 "
                                  f"{_iso(datetime.fromtimestamp(self._lock_until, timezone.utc))}"}
            if role not in ROLES:
                return {"ok": False, "code": "bad_role",
                        "reason": f"角色必须是 {'/'.join(ROLES)} 之一，收到 {role!r}"}
            if not name:
                return {"ok": False, "code": "bad_name",
                        "reason": "device_name 不能为空"}
            if not hmac.compare_digest(str(code or ""), self._code):
                self._fail_times = [t for t in self._fail_times
                                    if now - t <= PAIR_FAIL_WINDOW_S]
                self._fail_times.append(now)
                if len(self._fail_times) >= PAIR_FAIL_LIMIT:
                    self._lock_until = now + PAIR_LOCK_S
                    self._fail_times = []
                return {"ok": False, "code": "bad_code",
                        "reason": "配对码不正确或已轮换"}
            token = self._token_factory()
            device = Device(
                token=token,
                device_id=f"dev-{secrets.token_hex(4)}",
                name=name,
                role=role,
                paired_at=now,
                last_seen=now,
                expires_at=now + self._token_ttl_s,
            )
            self._devices[token] = device
            return {"ok": True, "code": "paired", "token": token,
                    "device": device.public()}

    def authorize(self, token: str) -> Optional[Device]:
        """校验 token（Bearer 原样传入）；过期即删，返回 None。"""
        tok = str(token or "").strip()
        if not tok:
            return None
        with self._lock:
            device = self._devices.get(tok)
            if device is None:
                return None
            now = float(self._now())
            if now >= device.expires_at:
                self._devices.pop(tok, None)
                return None
            device.last_seen = now
            return device

    def revoke(self, token: str) -> bool:
        with self._lock:
            return self._devices.pop(str(token or "").strip(), None) is not None

    def roster(self) -> Dict[str, Any]:
        with self._lock:
            now = float(self._now())
            devices = [d.public() for d in self._devices.values()
                       if now < d.expires_at]
        devices.sort(key=lambda d: (d["role"], d["id"]))
        return {
            "schema": "mbdsdr.device-roster/1",
            "at_utc": _iso(datetime.fromtimestamp(now, timezone.utc)),
            "authority": "desktop",
            "devices": devices,
        }


class SdrLeaseRegistry:
    """SDR 独占租约（一次性授权）：谁占用 dongle、占多久、何时释放。

    只在内存里；到期自动失效；**同一**持有者可续租（延长到期时刻），
    其它设备一律拒绝。桌面自身占用由调用方通过 ``desktop_busy`` 声明，
    这里不碰硬件、不启动 rtl_tcp，只维护「谁被允许用」。
    """

    def __init__(self, *, ttl_s: float = DEFAULT_SDR_LEASE_TTL_S,
                 now: Callable[[], float] = time.time,
                 lease_factory: Optional[Callable[[], str]] = None):
        self._lock = threading.Lock()
        self._now = now
        self._ttl_s = float(ttl_s)
        self._lease_factory = lease_factory or (
            lambda: f"sdr-{secrets.token_hex(4)}")
        self._lease: Optional[Dict[str, Any]] = None

    @property
    def ttl_s(self) -> float:
        return self._ttl_s

    @staticmethod
    def _public(lease: Dict[str, Any]) -> Dict[str, Any]:
        return {
            "lease_id": lease["lease_id"],
            "device_id": lease["device_id"],
            "name": lease["name"],
            "role": lease["role"],
            "purpose": lease.get("purpose"),
            "granted_utc": _iso(datetime.fromtimestamp(
                lease["granted_unix"], timezone.utc)),
            "expires_utc": _iso(datetime.fromtimestamp(
                lease["expires_unix"], timezone.utc)),
            "expires_unix": float(lease["expires_unix"]),
        }

    def _current_locked(self, now: float) -> Optional[Dict[str, Any]]:
        lease = self._lease
        if lease is not None and now >= lease["expires_unix"]:
            self._lease = lease = None
        return lease

    def status(self) -> Dict[str, Any]:
        with self._lock:
            now = float(self._now())
            lease = self._current_locked(now)
            return {
                "schema": SDR_LEASE_SCHEMA,
                "now_utc": _iso(datetime.fromtimestamp(now, timezone.utc)),
                "active": lease is not None,
                "lease": None if lease is None else self._public(lease),
                "ttl_s": self._ttl_s,
            }

    def acquire(self, device: Device, *, rtl_tcp_host: str, rtl_tcp_port: int,
                desktop_busy: bool = False,
                purpose: Optional[str] = None) -> Tuple[int, Dict[str, Any]]:
        """申请/续租；返回 (HTTP 状态, 回执)。拒绝路径都带稳定 error/reason。"""
        with self._lock:
            now = float(self._now())
            lease = self._current_locked(now)
            if desktop_busy:
                return 503, {
                    "ok": False, "error": "sdr_busy_desktop",
                    "reason": "桌面权威端正在占用 SDR；先释放桌面占用再授权头显",
                }
            if lease is not None and lease["device_id"] != device.device_id:
                return 409, {
                    "ok": False, "error": "sdr_leased",
                    "reason": (f"SDR 已被 {lease['role']}（{lease['device_id']}）"
                               f"占用到 {_iso(datetime.fromtimestamp(lease['expires_unix'], timezone.utc))}"),
                    "lease": self._public(lease),
                }
            if lease is not None and lease.get("protocol") == 2:
                return 409, {
                    "ok": False, "error": "sdr_lease_stale",
                    "reason": "v1 不能续租 v2 签发的租约；请使用匹配的 lease_id 走 v2",
                    "lease": self._public(lease),
                }
            renewed = lease is not None
            expires = now + self._ttl_s
            if lease is None:
                lease = {
                    "lease_id": self._lease_factory(),
                    "device_id": device.device_id,
                    "name": device.name,
                    "role": device.role,
                    "purpose": purpose,
                    "granted_unix": now,
                    "expires_unix": expires,
                    "protocol": 1,
                }
            else:
                lease["expires_unix"] = expires
                if purpose:
                    lease["purpose"] = purpose
            self._lease = lease
            return 200, {
                "schema": SDR_LEASE_SCHEMA,
                "ok": True,
                "renewed": renewed,
                "exclusive": True,
                "lease": self._public(lease),
                "rtl_tcp": {"host": str(rtl_tcp_host),
                            "port": int(rtl_tcp_port)},
                "note": "一次性授权：仅本设备可用；到期或释放后自动失效",
            }

    def acquire_v2(self, device: Device, *, rtl_tcp_host: str, rtl_tcp_port: int,
                   desktop_busy: bool = False,
                   renew_lease_id: Optional[str] = None,
                   purpose: Optional[str] = None) -> Tuple[int, Dict[str, Any]]:
        """v2 显式续租：省略 ID 只允许新申请，匹配才延长当前租约。

        冲突与陈旧检查先于桌面占用检查，保证拒绝路径不会消耗新 ID 或改写
        现有租约。过期租约与重启后的空账本一样，旧 ID 只能报陈旧，不能复活。
        """
        with self._lock:
            now = float(self._now())
            lease = self._current_locked(now)
            if lease is None:
                if renew_lease_id is not None:
                    return 409, {
                        "ok": False, "error": "sdr_lease_stale",
                        "reason": "当前没有生效的 SDR 授权，续租 ID 已陈旧",
                    }
                if desktop_busy:
                    return 503, {
                        "ok": False, "error": "sdr_busy_desktop",
                        "reason": "桌面权威端正在占用 SDR；先释放桌面占用再授权头显",
                    }
                lease = {
                    "lease_id": self._lease_factory(),
                    "device_id": device.device_id,
                    "name": device.name,
                    "role": device.role,
                    "purpose": purpose,
                    "granted_unix": now,
                    "expires_unix": now + self._ttl_s,
                    "protocol": 2,
                }
                renewed = False
            else:
                if renew_lease_id is None:
                    return 409, {
                        "ok": False, "error": "sdr_leased",
                        "reason": (f"SDR 已被 {lease['role']}（{lease['device_id']}）"
                                   f"占用到 {_iso(datetime.fromtimestamp(lease['expires_unix'], timezone.utc))}"),
                        "lease": self._public(lease),
                    }
                if (lease["device_id"] != device.device_id
                        or lease["lease_id"] != renew_lease_id):
                    return 409, {
                        "ok": False, "error": "sdr_lease_stale",
                        "reason": "续租 ID 与当前持有者或生效租约不匹配",
                    }
                previous_expiry = lease["expires_unix"]
                expires = max(now + self._ttl_s,
                              math.nextafter(previous_expiry, math.inf))
                lease["expires_unix"] = expires
                lease["protocol"] = 2
                if purpose:
                    lease["purpose"] = purpose
                renewed = True
            self._lease = lease
            return 200, {
                "schema": SDR_LEASE_SCHEMA_V2,
                "ok": True,
                "renewed": renewed,
                "exclusive": True,
                "lease": self._public(lease),
                "rtl_tcp": {"host": str(rtl_tcp_host),
                            "port": int(rtl_tcp_port)},
                "note": "一次性授权：仅本设备可用；到期或释放后自动失效",
            }

    def release(self, device: Device) -> Tuple[int, Dict[str, Any]]:
        with self._lock:
            now = float(self._now())
            lease = self._current_locked(now)
            if lease is None:
                return 409, {
                    "ok": False, "error": "no_lease",
                    "reason": "当前没有生效的 SDR 授权",
                }
            if lease["device_id"] != device.device_id:
                return 403, {
                    "ok": False, "error": "not_holder",
                    "reason": "只有当前持有者可以释放 SDR 授权",
                    "lease": self._public(lease),
                }
            if lease.get("protocol") == 2:
                return 409, {
                    "ok": False, "error": "sdr_lease_stale",
                    "reason": "v1 不能释放 v2 签发的租约；请使用匹配的 lease_id 走 v2",
                    "lease": self._public(lease),
                }
            self._lease = None
            return 200, {
                "schema": SDR_LEASE_SCHEMA,
                "ok": True,
                "released": True,
                "lease_id": lease["lease_id"],
            }

    def release_v2(self, device: Device, *, lease_id: str
                   ) -> Tuple[int, Dict[str, Any]]:
        """v2 显式释放：持有者与租约 ID 必须同时精确匹配。"""
        with self._lock:
            now = float(self._now())
            lease = self._current_locked(now)
            if lease is None:
                return 409, {
                    "ok": False, "error": "no_lease",
                    "reason": "当前没有生效的 SDR 授权",
                }
            if lease["device_id"] != device.device_id:
                return 403, {
                    "ok": False, "error": "not_holder",
                    "reason": "只有当前持有者可以释放 SDR 授权",
                    "lease": self._public(lease),
                }
            if lease["lease_id"] != lease_id:
                return 409, {
                    "ok": False, "error": "sdr_lease_stale",
                    "reason": "释放 ID 与当前生效租约不匹配",
                }
            self._lease = None
            return 200, {
                "schema": SDR_LEASE_SCHEMA_V2,
                "ok": True,
                "released": True,
                "lease_id": lease["lease_id"],
            }


def _bearer(headers: Dict[str, str]) -> str:
    hs = {k.lower(): v for k, v in (headers or {}).items()}
    raw = hs.get("authorization", "")
    if raw.lower().startswith("bearer "):
        return raw[7:].strip()
    return ""


def _finite(value: Any) -> Optional[float]:
    try:
        v = float(value)
    except (TypeError, ValueError):
        return None
    return v if v == v and abs(v) != float("inf") else None


def _normalize_lease_id(value: Any) -> Optional[str]:
    """v2 租约 ID 体检：只收非空字符串，拒绝数字与超长输入。"""
    if not isinstance(value, str):
        return None
    lease_id = value.strip()
    if not lease_id or len(lease_id) > _LEASE_ID_MAX_LEN:
        return None
    return lease_id


def _validate_capture(payload: Any,
                      now: float) -> Tuple[Optional[Dict[str, Any]], str]:
    """`mbdsdr.camera-capture/1` 体检；合法返回规范化字典（含 `_frame_bytes`）。

    历史上 `/pose` 只认 sky-pose/1 的固定字段，未知键会被静默丢掉；这里
    显式校验 capture，避免手机以为上报了、桌面却什么都收不到。
    """
    if not isinstance(payload, dict):
        return None, "capture 必须是对象（或省略）"
    if str(payload.get("schema") or "") != CAPTURE_SCHEMA:
        return None, f"capture.schema 必须是 {CAPTURE_SCHEMA}"
    frame_id = payload.get("frame_id")
    if (not isinstance(frame_id, str) or not frame_id.strip()
            or len(frame_id) > _CAPTURE_ID_MAX_LEN):
        return None, "capture.frame_id 必须是非空且 ≤128 字符的字符串"
    captured = _finite(payload.get("captured_at_utc"))
    if captured is None:
        return None, "capture.captured_at_utc 必须是 Unix 秒"
    if abs(now - captured) > POSE_MAX_AGE_S:
        return None, f"capture.captured_at_utc 与权威端时钟相差超过 {POSE_MAX_AGE_S:g}s"
    time_basis = payload.get("time_basis")
    if time_basis not in ("app_clock_mid_take_picture",
                          "exif_datetime_original"):
        return None, "capture.time_basis 必须是受支持的时间来源"
    window = _finite(payload.get("capture_window_ms"))
    if window is None or not (0.0 <= window <= 60_000.0):
        return None, "capture.capture_window_ms 必须在 [0, 60000]"
    uncertainty = _finite(payload.get("timestamp_uncertainty_ms"))
    if uncertainty is None or not (0.0 <= uncertainty <= 30_000.0):
        return None, "capture.timestamp_uncertainty_ms 必须在 [0, 30000]"

    camera = payload.get("camera")
    if not isinstance(camera, dict):
        return None, "capture.camera 必须是对象"
    name = camera.get("name")
    if not isinstance(name, str) or not name.strip() or len(name) > 128:
        return None, "capture.camera.name 必须是非空且 ≤128 字符的字符串"
    direction = camera.get("lens_direction")
    if direction not in ("front", "back", "external", "unknown"):
        return None, ("capture.camera.lens_direction 必须是 "
                      "front/back/external/unknown")
    lens_type = camera.get("lens_type")
    if lens_type not in ("wide", "telephoto", "ultraWide", "unknown"):
        return None, "capture.camera.lens_type 必须是 wide/telephoto/ultraWide/unknown"
    orientation = camera.get("sensor_orientation_deg")
    # 系统相机 Intent 不暴露传感器安装角：允许 null（unknown），宁可空态
    # 也不填一个“看起来精确”的假角度。
    if orientation is not None and (
            isinstance(orientation, bool) or not isinstance(orientation, int)
            or orientation not in (0, 90, 180, 270)):
        return None, ("capture.camera.sensor_orientation_deg 必须是 "
                      "0/90/180/270 或 null")

    # 焦距/近似视场是可选项：缺失允许，出现了就必须自洽。近似 FOV 由
    # 35mm 等效焦距换算，主点/畸变未标定，因此 calibrated 必须为 false。
    focal_mm = camera.get("focal_length_mm")
    if focal_mm is not None:
        focal_mm = _finite(focal_mm)
        if focal_mm is None or not (0.1 <= focal_mm <= 2000.0):
            return None, "capture.camera.focal_length_mm 必须在 (0, 2000] 或省略"
    focal_35 = camera.get("focal_length_35mm")
    if focal_35 is not None and (
            isinstance(focal_35, bool) or not isinstance(focal_35, int)
            or not (1 <= focal_35 <= 2000)):
        return None, "capture.camera.focal_length_35mm 必须是 1..2000 的整数或省略"
    horizontal_fov = camera.get("horizontal_fov_deg")
    if horizontal_fov is not None:
        horizontal_fov = _finite(horizontal_fov)
        if horizontal_fov is None or not (0.0 < horizontal_fov <= 180.0):
            return None, "capture.camera.horizontal_fov_deg 必须在 (0, 180] 或省略"
    fov_source = camera.get("fov_source", "unavailable")
    if fov_source not in ("exif_35mm_equivalent", "unavailable"):
        return None, ("capture.camera.fov_source 必须是 "
                      "exif_35mm_equivalent/unavailable")
    if (horizontal_fov is None) != (fov_source == "unavailable"):
        return None, "capture.camera.horizontal_fov_deg 与 fov_source 必须一致"
    fov_calibrated = camera.get("fov_calibrated", False)
    if not isinstance(fov_calibrated, bool):
        return None, "capture.camera.fov_calibrated 必须是布尔"

    lens = payload.get("lens")
    if not isinstance(lens, dict):
        return None, "capture.lens 必须是对象"
    scene = lens.get("scene")
    if scene not in ("wide", "standard", "telephoto", "periscope"):
        return None, "capture.lens.scene 必须是 wide/standard/telephoto/periscope"
    zooms: Dict[str, float] = {}
    for key in ("requested_zoom", "applied_zoom", "min_zoom", "max_zoom"):
        value = _finite(lens.get(key))
        if value is None or not (0.0 < value <= 200.0):
            return None, f"capture.lens.{key} 必须在 (0, 200]"
        zooms[key] = float(value)
    if zooms["min_zoom"] > zooms["max_zoom"]:
        return None, "capture.lens.min_zoom 不能大于 max_zoom"
    if not (zooms["min_zoom"] - 1e-6
            <= zooms["applied_zoom"] <= zooms["max_zoom"] + 1e-6):
        return None, "capture.lens.applied_zoom 必须在 [min_zoom, max_zoom]"
    optical = lens.get("optical_confirmed")
    if not isinstance(optical, bool):
        return None, "capture.lens.optical_confirmed 必须是布尔"
    zoom_readback = lens.get("zoom_readback", False)
    if not isinstance(zoom_readback, bool):
        return None, "capture.lens.zoom_readback 必须是布尔"

    image = payload.get("image")
    if not isinstance(image, dict):
        return None, "capture.image 必须是对象"
    mime = image.get("mime")
    if mime not in ("image/jpeg", "image/png"):
        return None, "capture.image.mime 必须是 image/jpeg 或 image/png"
    if image.get("encoding") != "base64":
        return None, "capture.image.encoding 必须是 base64"
    width = image.get("width_px")
    height = image.get("height_px")
    for label, value in (("width_px", width), ("height_px", height)):
        if (isinstance(value, bool) or not isinstance(value, int)
                or not (1 <= value <= 20_000)):
            return None, f"capture.image.{label} 必须是 1..20000 的整数"
    byte_length = image.get("byte_length")
    if (isinstance(byte_length, bool) or not isinstance(byte_length, int)
            or not (1 <= byte_length <= CAPTURE_MAX_BYTES)):
        return None, f"capture.image.byte_length 必须在 1..{CAPTURE_MAX_BYTES}"
    digest = image.get("sha256")
    if not isinstance(digest, str) or not _CAPTURE_SHA256_RE.fullmatch(digest):
        return None, "capture.image.sha256 必须是 64 位小写 hex"
    data = image.get("data")
    if not isinstance(data, str) or not data:
        return None, "capture.image.data 必须是非空 base64 字符串"
    try:
        raw = base64.b64decode(data, validate=True)
    except (binascii.Error, ValueError):
        return None, "capture.image.data 不是合法 base64"
    if len(raw) != byte_length:
        return None, "capture.image.byte_length 与 data 解码长度不一致"
    if len(raw) > CAPTURE_MAX_BYTES:
        return None, f"capture.image 解码后超过 {CAPTURE_MAX_BYTES} 字节"
    if hashlib.sha256(raw).hexdigest() != digest:
        return None, "capture.image.sha256 与帧内容不一致"
    if not isinstance(image.get("downscaled"), bool):
        return None, "capture.image.downscaled 必须是布尔"
    quality = image.get("jpeg_quality")
    if (isinstance(quality, bool) or not isinstance(quality, int)
            or not (1 <= quality <= 100)):
        return None, "capture.image.jpeg_quality 必须是 1..100 的整数"
    source_dims: Dict[str, int] = {}
    for key in ("source_width_px", "source_height_px"):
        value = image.get(key)
        if (isinstance(value, bool) or not isinstance(value, int)
                or not (1 <= value <= 20_000)):
            return None, f"capture.image.{key} 必须是 1..20000 的整数"
        source_dims[key] = value

    return {
        "schema": CAPTURE_SCHEMA,
        "frame_id": frame_id.strip(),
        "captured_at_utc": float(captured),
        "time_basis": time_basis,
        "capture_window_ms": float(window),
        "timestamp_uncertainty_ms": float(uncertainty),
        "camera": {
            "name": name.strip(),
            "lens_direction": direction,
            "lens_type": lens_type,
            "sensor_orientation_deg": None if orientation is None else int(orientation),
            "focal_length_mm": None if focal_mm is None else float(focal_mm),
            "focal_length_35mm": focal_35,
            "horizontal_fov_deg": (
                None if horizontal_fov is None else float(horizontal_fov)
            ),
            "fov_source": fov_source,
            "fov_calibrated": fov_calibrated,
        },
        "lens": {
            "scene": scene,
            "requested_zoom": zooms["requested_zoom"],
            "applied_zoom": zooms["applied_zoom"],
            "min_zoom": zooms["min_zoom"],
            "max_zoom": zooms["max_zoom"],
            "zoom_readback": zoom_readback,
            "optical_confirmed": optical,
        },
        "image": {
            "mime": mime,
            "width_px": int(width),
            "height_px": int(height),
            "source_width_px": source_dims["source_width_px"],
            "source_height_px": source_dims["source_height_px"],
            "byte_length": int(byte_length),
            "sha256": digest,
            "downscaled": image.get("downscaled"),
            "jpeg_quality": int(quality),
            "_frame_bytes": raw,
        },
    }, ""


def _validate_pose(payload: Any, device: Device,
                   now: float) -> Tuple[Optional[Dict[str, Any]], str]:
    """`sky-pose/1` 体检；合法返回规范化字典，否则给稳定原因。"""
    if not isinstance(payload, dict):
        return None, "pose 必须是 JSON 对象"
    if str(payload.get("schema") or "") != "sky-pose/1":
        return None, "schema 必须是 sky-pose/1"
    source = str(payload.get("source") or "")
    if source != device.device_id:
        return None, "source 必须是本设备的 device_id（不能替别人上报）"
    role = str(payload.get("role") or "")
    if role != device.role:
        return None, f"role 与本设备配对角色不符（本设备是 {device.role}）"
    if device.role not in POSE_ROLES:
        return None, f"角色 {device.role} 只读，不能上报位姿"
    t = _finite(payload.get("t_utc"))
    if t is None:
        return None, "t_utc 必须是 Unix 秒"
    if abs(now - t) > POSE_MAX_AGE_S:
        return None, f"t_utc 与权威端时钟相差超过 {POSE_MAX_AGE_S:g}s"
    az = _finite(payload.get("az_deg"))
    alt = _finite(payload.get("alt_deg"))
    acc = _finite(payload.get("accuracy_deg"))
    if az is None or not (0.0 <= az < 360.0):
        return None, "az_deg 必须在 [0, 360)"
    if alt is None or not (-90.0 <= alt <= 90.0):
        return None, "alt_deg 必须在 [-90, 90]"
    if acc is None or not (0.0 < acc <= 30.0):
        return None, "accuracy_deg 必须在 (0, 30]"
    roll = _finite(payload.get("roll_deg"))
    roll = 0.0 if roll is None else roll
    fov = payload.get("fov_deg")
    fov_v = None if fov is None else _finite(fov)
    if fov is not None and (fov_v is None or not (0.0 < fov_v <= 180.0)):
        return None, "fov_deg 必须在 (0, 180]（或省略）"

    ident = payload.get("identification")
    ident_v = None
    if ident is not None:
        if device.role != "eyepiece":
            return None, "只有 eyepiece 角色可以携带识别结果"
        if not isinstance(ident, dict):
            return None, "identification 必须是对象（或省略）"
        name_raw = ident.get("name")
        name = None if name_raw is None else str(name_raw).strip()
        if name is not None and (not name or len(name) > 64):
            return None, "identification.name 必须非空且 ≤64 字符（或省略）"
        hip_raw = ident.get("hip")
        hip = None
        if hip_raw is not None:
            if (isinstance(hip_raw, bool) or not isinstance(hip_raw, int)
                    or not (1 <= hip_raw <= 10_000_000)):
                return None, "identification.hip 必须是正整数（或省略）"
            hip = int(hip_raw)
        sep_raw = ident.get("separation_deg")
        sep = None if sep_raw is None else _finite(sep_raw)
        if sep_raw is not None and (sep is None or not (0.0 <= sep <= 180.0)):
            return None, "identification.separation_deg 必须在 [0, 180]"
        if name is None and hip is None and sep is None:
            return None, "identification 至少要有 name/hip/separation_deg 之一"
        ident_v = {
            "name": name,
            "hip": hip,
            "separation_deg": None if sep is None else float(sep),
        }

    capture = payload.get("capture")
    capture_v = None
    if capture is not None:
        capture_v, why = _validate_capture(capture, now)
        if capture_v is None:
            return None, why

    pose = {
        "schema": "sky-pose/1",
        "source": source,
        "role": role,
        "t_utc": float(t),
        "az_deg": float(az),
        "alt_deg": float(alt),
        "accuracy_deg": float(acc),
        "roll_deg": float(roll),
        "fov_deg": fov_v,
        "identification": ident_v,
    }
    if capture_v is not None:
        pose["capture"] = capture_v
    return pose, ""


_POINTING_FIELDS = {
    "schema", "marker_id", "target_name", "display_name", "kind",
    "az_deg", "alt_deg", "ra_deg", "dec_deg", "mag", "captured_at_unix",
    "site_lat_deg", "site_lon_deg", "source_hand", "note",
}


def _pointing_text(value: Any, name: str, limit: int) -> Optional[str]:
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text or len(text) > limit:
        return None
    return text


def _validate_pointing(payload: Any, device: Device,
                       now: float) -> Tuple[Optional[Dict[str, Any]], str]:
    """`mbdsdr.headset-pointing/1` 体检；合法返回规范化字典，否则给稳定原因。

    指向结果是**观测声明**，不是新的星表/解算输入：只回传头显当场指到的目标
    与地平坐标，缺站址/低于地平线一律拒收，不拿 0,0 或端点值冒充。
    """
    if not isinstance(payload, dict):
        return None, "pointing 必须是 JSON 对象"
    if device.role != "headset":
        return None, f"角色 {device.role} 不能回传指向（只有 headset）"
    unknown = set(payload) - _POINTING_FIELDS
    if unknown:
        return None, "未知字段：" + ", ".join(sorted(map(str, unknown)))
    if str(payload.get("schema") or "") != POINTING_SCHEMA:
        return None, f"schema 必须是 {POINTING_SCHEMA}"

    marker_id = _pointing_text(payload.get("marker_id"), "marker_id", _POINTING_TEXT_MAX)
    if marker_id is None:
        return None, "marker_id 必须是非空且 ≤128 字符的字符串"
    target_name = _pointing_text(
        payload.get("target_name"), "target_name", _POINTING_TEXT_MAX)
    if target_name is None:
        return None, "target_name 必须是非空且 ≤128 字符的字符串"
    display_name = _pointing_text(
        payload.get("display_name"), "display_name", _POINTING_TEXT_MAX)
    if display_name is None:
        return None, "display_name 必须是非空且 ≤128 字符的字符串"

    kind = str(payload.get("kind") or "")
    if kind not in POINTING_KINDS:
        return None, "kind 必须是 STAR/PLANET/SATELLITE"
    hand = str(payload.get("source_hand") or "")
    if hand not in POINTING_HANDS:
        return None, "source_hand 必须是 LEFT/RIGHT"

    az = _finite(payload.get("az_deg"))
    alt = _finite(payload.get("alt_deg"))
    if az is None or not (0.0 <= az < 360.0):
        return None, "az_deg 必须在 [0, 360)"
    if alt is None or not (0.0 <= alt <= 90.0):
        return None, "alt_deg 必须在 [0, 90]（低于地平线不当作指向）"
    lat = _finite(payload.get("site_lat_deg"))
    lon = _finite(payload.get("site_lon_deg"))
    if lat is None or not (-90.0 <= lat <= 90.0):
        return None, "site_lat_deg 必须在 [-90, 90]"
    if lon is None or not (-180.0 <= lon <= 180.0):
        return None, "site_lon_deg 必须在 [-180, 180]"

    captured_raw = payload.get("captured_at_unix")
    if isinstance(captured_raw, bool) or not isinstance(captured_raw, (int, float)):
        return None, "captured_at_unix 必须是 Unix 秒"
    captured = _finite(captured_raw)
    if captured is None or captured <= 0.0:
        return None, "captured_at_unix 必须是有限正 Unix 秒"
    if abs(now - captured) > POINTING_MAX_AGE_S:
        return None, f"captured_at_unix 与权威端时钟相差超过 {POINTING_MAX_AGE_S:g}s"

    ra = _finite(payload.get("ra_deg")) if payload.get("ra_deg") is not None else None
    if payload.get("ra_deg") is not None and (ra is None or not (0.0 <= ra < 360.0)):
        return None, "ra_deg 必须在 [0, 360)（或省略）"
    dec = _finite(payload.get("dec_deg")) if payload.get("dec_deg") is not None else None
    if payload.get("dec_deg") is not None and (dec is None or not (-90.0 <= dec <= 90.0)):
        return None, "dec_deg 必须在 [-90, 90]（或省略）"
    mag = _finite(payload.get("mag")) if payload.get("mag") is not None else None
    if payload.get("mag") is not None and mag is None:
        return None, "mag 必须是有限数（或省略）"
    note = payload.get("note")
    if note is not None:
        note = _pointing_text(note, "note", _POINTING_NOTE_MAX)
        if note is None:
            return None, "note 必须是非空且 ≤512 字符的字符串（或省略）"

    return {
        "schema": POINTING_SCHEMA,
        "marker_id": marker_id,
        "target_name": target_name,
        "display_name": display_name,
        "kind": kind,
        "az_deg": float(az),
        "alt_deg": float(alt),
        "ra_deg": None if ra is None else float(ra),
        "dec_deg": None if dec is None else float(dec),
        "mag": None if mag is None else float(mag),
        "captured_at_unix": float(captured),
        "site_lat_deg": float(lat),
        "site_lon_deg": float(lon),
        "source_hand": hand,
        "note": note,
    }, ""


def _sensor_calibration(value: Any):
    from .sensor_hub import CalibrationState

    keys = {"accelerometer", "gyroscope", "magnetometer"}
    if not isinstance(value, dict) or set(value) != keys:
        raise ValueError("calibration 必须且只能包含 accelerometer/gyroscope/magnetometer")
    if any(not isinstance(value[key], bool) for key in keys):
        raise ValueError("calibration 字段必须为布尔值")
    return CalibrationState(value["accelerometer"], value["gyroscope"],
                            value["magnetometer"])


def _sensor_number(value: Any, name: str) -> float:
    number = _finite(value)
    if number is None:
        raise ValueError(f"{name} 必须是有限数值")
    return number


def _sensor_vector(value: Any, name: str, *, optional: bool = False):
    if value is None and optional:
        return None
    if not isinstance(value, list) or len(value) != 3:
        raise ValueError(f"{name} 必须是三项数值数组")
    return tuple(_sensor_number(item, name) for item in value)


def _sensor_envelope(payload: Any, device: Device, schema: str,
                     fields: set[str], now: float) -> Dict[str, Any]:
    if not isinstance(payload, dict) or set(payload) != fields:
        raise ValueError(f"{schema} 字段必须且只能为 {sorted(fields)}")
    if payload.get("schema") != schema:
        raise ValueError(f"schema 必须是 {schema}")
    if payload.get("device_id") != device.device_id:
        raise ValueError("device_id 必须等于本设备配对 id")
    timestamp = _sensor_number(payload.get("timestamp"), "timestamp")
    if timestamp <= 0:
        raise ValueError("timestamp 必须为正 Unix 秒")
    if timestamp < now - SENSOR_MAX_AGE_S or timestamp > now + SENSOR_MAX_FUTURE_S:
        raise ValueError("timestamp 已陈旧或超前于权威端时钟")
    if payload.get("axis_frame") not in ("android_device", "enu_body"):
        raise ValueError("axis_frame 必须是 android_device 或 enu_body")
    return payload


def _sensor_imu_from_payload(payload: Any, device: Device, now: float):
    from .sensor_hub import ImuSample

    fields = {"schema", "device_id", "timestamp", "accel", "gyro", "mag",
              "axis_frame", "calibration"}
    data = _sensor_envelope(payload, device, SENSOR_IMU_SCHEMA, fields, now)
    accel = _sensor_vector(data.get("accel"), "accel", optional=True)
    gyro = _sensor_vector(data.get("gyro"), "gyro", optional=True)
    mag = _sensor_vector(data.get("mag"), "mag", optional=True)
    if accel is None and gyro is None and mag is None:
        raise ValueError("accel/gyro/mag 至少需要一项真实样本")
    calibration = _sensor_calibration(data.get("calibration"))
    sample = ImuSample(device.device_id, float(data["timestamp"]), accel, gyro,
                       mag, data["axis_frame"])
    return sample, calibration


def _sensor_pose_from_payload(payload: Any, device: Device, now: float):
    from .sensor_hub import PhonePoseSample

    fields = {"schema", "device_id", "timestamp", "quaternion", "axis_frame",
              "world_frame", "position_enu", "magnetic_declination_deg",
              "calibration"}
    data = _sensor_envelope(payload, device, SENSOR_POSE_SCHEMA, fields, now)
    quaternion = data.get("quaternion")
    if not isinstance(quaternion, list) or len(quaternion) != 4:
        raise ValueError("quaternion 必须是 [w, x, y, z] 四项单位四元数")
    quaternion = tuple(_sensor_number(item, "quaternion") for item in quaternion)
    position = _sensor_vector(data.get("position_enu"), "position_enu", optional=True)
    if data.get("world_frame") not in ("enu", "ned"):
        raise ValueError("world_frame 必须是 enu 或 ned")
    declination = data.get("magnetic_declination_deg")
    if declination is not None:
        declination = _sensor_number(declination, "magnetic_declination_deg")
    calibration = _sensor_calibration(data.get("calibration"))
    sample = PhonePoseSample(device.device_id, float(data["timestamp"]),
                             quaternion, data["axis_frame"],
                             data["world_frame"], position, declination)
    return sample, calibration


def _sensor_snapshot_public(snapshot) -> Dict[str, Any]:
    pose = snapshot.pose
    return {
        "device_id": snapshot.device_id,
        "role": snapshot.role,
        "fresh": snapshot.fresh,
        "age_s": snapshot.age_s,
        "calibration": {
            "accelerometer": snapshot.calibration.accelerometer,
            "gyroscope": snapshot.calibration.gyroscope,
            "magnetometer": snapshot.calibration.magnetometer,
        },
        "pose": None if pose is None else {
            "timestamp": pose.timestamp,
            "quaternion": pose.quaternion,
            "position_enu": pose.position_enu,
            "source": pose.source,
            "confidence": pose.confidence,
            "high_confidence": pose.high_confidence,
        },
        "notes": list(snapshot.notes),
    }


class DeviceGateway:
    """局域网设备网关：配对 + 角色只读 + 位姿。socket 与路由解耦，便于单测。"""

    def __init__(self, *, host: str = "127.0.0.1", port: int = 0,
                 allow_lan: bool = False,
                 registry: Optional[PairingRegistry] = None,
                 panorama_provider: Optional[Callable[[], Dict[str, Any]]] = None,
                 passes_provider: Optional[Callable[[], Dict[str, Any]]] = None,
                 status_provider: Optional[Callable[[], Dict[str, Any]]] = None,
                 sky_provider: Optional[Callable[[], Dict[str, Any]]] = None,
                 spectrum_provider: Optional[
                     Callable[[], Optional[Dict[str, Any]]]] = None,
                 sdr_lease: Optional[SdrLeaseRegistry] = None,
                 rtl_tcp_provider: Optional[Callable[[], Tuple[str, int]]] = None,
                 desktop_sdr_busy: Optional[Callable[[], bool]] = None,
                 sdr_arbitration_lock: Optional[threading.RLock] = None,
                 headset_commands: Optional[HeadsetCommandRegistry] = None,
                 command_operator_token: Optional[str] = None,
                 sensor_hub: Optional[Any] = None,
                 allow_live: bool = False,
                 discovery_port: Optional[int] = None,
                 discovery_name: str = "MBDSDR Desktop"):
        self.host = _validate_bind(host, allow_lan)
        self.port = int(port)
        self.allow_lan = bool(allow_lan)
        self.registry = registry or PairingRegistry()
        self._panorama_provider = panorama_provider
        self._passes_provider = passes_provider
        self._status_provider = status_provider
        #: 当前天空视图（GUI 线程刷新后的缓存副本）；HTTP 线程不碰 Qt。
        self._sky_provider = sky_provider
        #: 只读频谱快照（M2.6）：返回 None 表示桌面当前没有可读帧 → 503。
        self._spectrum_provider = spectrum_provider
        #: SDR 租约（M4.2）：只发「谁可以用」，不碰硬件；未配置 rtl_tcp 时 503。
        self.sdr_leases = sdr_lease or SdrLeaseRegistry()
        self._rtl_tcp_provider = rtl_tcp_provider
        self._desktop_sdr_busy = desktop_sdr_busy
        #: 桌面连接预留与租约签发共用同一把可重入锁，消除“两边都先看到
        #: 对方空闲”的检查/写入竞态。未注入时网关自身仍保证原子签发。
        self._sdr_arbitration_lock = sdr_arbitration_lock or threading.RLock()
        self._allow_live = bool(allow_live)
        #: 局域网 UDP 发现应答（allow_lan 时随 start() 启动；端口 None=默认 8772，0=临时端口）
        self._discovery_port = discovery_port
        self._discovery_name = str(discovery_name or "MBDSDR Desktop")
        self.discovery: Optional[Any] = None
        #: 电脑 Agent → 头显命令通道。operator token 与设备配对 token 分离，
        #: 但共用 Bearer 认证；token 不进健康检查、响应或日志。
        self.headset_commands = headset_commands or HeadsetCommandRegistry()
        self.command_operator_token = (str(command_operator_token).strip()
                                       if command_operator_token
                                       else secrets.token_urlsafe(24))
        if sensor_hub is None:
            from .sensor_hub import SensorHub
            sensor_hub = SensorHub()
        self.sensor_hub = sensor_hub
        self._poses: Dict[str, Dict[str, Any]] = {}
        self._poses_lock = threading.Lock()
        #: 相机观测帧字节（帧 id → {device_id, mime, bytes}），有界 FIFO。
        #: `/poses` 只回元数据；原图走 `GET /captures/<frame_id>`。
        self._captures: Dict[str, Dict[str, Any]] = {}
        self._captures_lock = threading.Lock()
        #: 头显最近一次指向结果（每台设备一条），只用于 Agent 读取与展示。
        self._pointings: Dict[str, Dict[str, Any]] = {}
        self._pointings_lock = threading.Lock()
        #: 主动值守规则引擎（/proactive 与对话框共用；只读，不自动执行）。
        self._proactive_engine: Optional[ProactiveBriefingEngine] = None
        self._server: Optional[ThreadingHTTPServer] = None
        self._thread: Optional[threading.Thread] = None

    # ------------------------------------------------------------------ 头显命令
    def _dispatch_headset_command(self, method: str, route: str, path: str,
                                  body: bytes, headers: Dict[str, str]
                                  ) -> Tuple[int, bytes, str]:
        """Fixed command contract: operator produces, paired headset consumes."""
        if route == "/command":
            if method != "POST":
                return 405, self._json({
                    "ok": False, "error": "method_not_allowed"}), "application/json"
            token = _bearer(headers)
            if not token or not hmac.compare_digest(token, self.command_operator_token):
                return 401, self._json({
                    "ok": False, "error": "operator_unauthorized",
                    "reason": "POST /command requires the desktop operator token",
                }), "application/json"
            try:
                payload = json.loads(body.decode("utf-8") or "{}")
            except (ValueError, UnicodeDecodeError):
                return 400, self._json({
                    "ok": False, "error": "bad_json"}), "application/json"
            status, result = self.headset_commands.submit(payload)
            return status, self._json(result), "application/json"

        if route in ("/command/status", "/command/history"):
            token = _bearer(headers)
            if not token or not hmac.compare_digest(token, self.command_operator_token):
                return 401, self._json({
                    "ok": False, "error": "operator_unauthorized",
                    "reason": "command status/history requires the desktop operator token",
                }), "application/json"
            if method != "GET":
                return 405, self._json({
                    "ok": False, "error": "method_not_allowed"}), "application/json"
            query = parse_qs(urlparse(path).query, keep_blank_values=True)
            if route == "/command/status":
                command_id = (query.get("command_id") or [None])[0]
                if not command_id:
                    return 400, self._json({
                        "ok": False, "error": "bad_command_id",
                        "reason": "command_id is required",
                    }), "application/json"
                try:
                    status, result = self.headset_commands.status(command_id)
                except CommandValidationError as exc:
                    return 400, self._json({
                        "ok": False, "error": "bad_command_id", "reason": str(exc),
                    }), "application/json"
                return status, self._json(result), "application/json"
            raw_limit = (query.get("limit") or ["50"])[0]
            try:
                limit = int(raw_limit)
            except (TypeError, ValueError):
                limit = 0
            if not 1 <= limit <= 200:
                return 400, self._json({
                    "ok": False, "error": "bad_history_limit",
                    "reason": "limit must be an integer in [1, 200]",
                }), "application/json"
            events = self.headset_commands.audit()[-limit:]
            return 200, self._json({
                "ok": True, "events": events, "count": len(events),
            }), "application/json"

        device = self.registry.authorize(_bearer(headers))
        if device is None:
            return 401, self._json({
                "ok": False, "error": "unauthorized",
                "reason": "缺少或无效的设备 token；先用配对码 POST /pair",
            }), "application/json"
        if device.role != "headset":
            return 403, self._json({
                "ok": False, "error": "command_role_denied",
                "reason": "只有已配对 headset 能轮询或回执命令",
            }), "application/json"

        if route == "/command/next":
            if method != "GET":
                return 405, self._json({
                    "ok": False, "error": "method_not_allowed"}), "application/json"
            query = parse_qs(urlparse(path).query, keep_blank_values=True)
            session_id = (query.get("session_id") or [None])[0]
            if not session_id:
                return 400, self._json({
                    "ok": False, "error": "session_required",
                    "reason": "session_id is required and must equal paired device.id",
                }), "application/json"
            if session_id != device.device_id:
                return 403, self._json({
                    "ok": False, "error": "session_mismatch",
                    "reason": "session_id must equal the paired headset device.id",
                }), "application/json"
            status, result = self.headset_commands.next(session_id)
            return status, self._json(result), "application/json"

        if route != "/command/ack":
            return 404, self._json({
                "ok": False, "error": "not_found"}), "application/json"
        if method != "POST":
            return 405, self._json({
                "ok": False, "error": "method_not_allowed"}), "application/json"
        try:
            payload = json.loads(body.decode("utf-8") or "{}")
        except (ValueError, UnicodeDecodeError):
            return 400, self._json({
                "ok": False, "error": "bad_json"}), "application/json"
        status, result = self.headset_commands.ack(device.device_id, payload)
        return status, self._json(result), "application/json"

    # ------------------------------------------------------------------ 位姿
    @property
    def sdr_lease_enabled(self) -> bool:
        """是否已配置 rtl_tcp（决定能否签发 SDR 授权）。"""
        return self._rtl_tcp_provider is not None

    @property
    def sdr_lease_endpoint(self) -> Optional[Tuple[str, int]]:
        """当前 rtl_tcp 地址（未配置/非法为 None）。"""
        return self._rtl_tcp_endpoint()

    def _store_capture(self, capture: Dict[str, Any],
                       device_id: str) -> None:
        """把一帧图像移入有界内存存储；pose 里只留元数据。"""
        image = capture.get("image") or {}
        raw = image.pop("_frame_bytes", None)
        image["stored"] = raw is not None
        if raw is None:
            return
        meta = {k: v for k, v in capture.items() if k != "image"}
        meta["image"] = {k: v for k, v in image.items() if k != "_frame_bytes"}
        meta["device_id"] = device_id
        meta["received_at"] = time.time()
        with self._captures_lock:
            self._captures[capture["frame_id"]] = {
                "device_id": device_id,
                "mime": image.get("mime"),
                "bytes": raw,
                "meta": meta,
            }
            while len(self._captures) > _CAPTURES_LIMIT:
                oldest = next(iter(self._captures))
                self._captures.pop(oldest, None)

    def capture_frame(self, frame_id: str) -> Optional[Dict[str, Any]]:
        """按帧 id 取回捕获（含 `mime`/`bytes`/`device_id`）；没有就是 None。"""
        with self._captures_lock:
            row = self._captures.get(str(frame_id))
            return None if row is None else dict(row)

    def recent_captures(self, limit: int = 8) -> List[Dict[str, Any]]:
        """最近捕获的元数据（绝不含图像字节），按拍摄时间倒序。"""
        with self._captures_lock:
            rows = [dict(row["meta"]) for row in self._captures.values()]
        rows.sort(key=lambda r: float(r.get("captured_at_utc") or 0.0),
                  reverse=True)
        return rows[:max(0, int(limit))]

    def recent_poses(self) -> List[Dict[str, Any]]:
        with self._poses_lock:
            rows = list(self._poses.values())
        rows.sort(key=lambda r: (r["role"], r["source"]))
        return [dict(r) for r in rows]

    def recent_pointings(self, now_utc: Optional[float] = None) -> List[Dict[str, Any]]:
        """头显最近一次指向结果（每台设备一条），附带读数时的陈旧判定。"""
        now = time.time() if now_utc is None else float(now_utc)
        with self._pointings_lock:
            rows = [dict(r) for r in self._pointings.values()]
        for row in rows:
            age = max(0.0, now - float(row.get("captured_at_unix") or 0.0))
            row["age_s"] = age
            row["fresh"] = age <= POINTING_MAX_AGE_S
        rows.sort(key=lambda r: float(r.get("captured_at_unix") or 0.0), reverse=True)
        return rows

    def fuse_now(self, now_utc: Optional[float] = None) -> Dict[str, Any]:
        """把 lens/eyepiece 的最近位姿喂给 `fuse_poses`，输出融合信封。

        与 `sky_pose_fuse` 工具共用同一份纯数值融合内核：精度加权、逐条
        报告丢弃原因；不可用时 `valid=False` 且朝向字段全为 None，
        绝不返回猜测朝向。默认陈旧阈值沿用 `fuse_poses` 的 2 s。
        """
        now = time.time() if now_utc is None else float(now_utc)
        try:
            from .sky_pointing import PoseObservation, fuse_poses
        except (ImportError, ModuleNotFoundError):
            return {
                "schema": "mbdsdr.pose-fusion/1",
                "now_utc": now,
                "observations": len(self.recent_poses()),
                "valid": False,
                "az_deg": None,
                "alt_deg": None,
                "roll_deg": None,
                "reason": "fusion_unavailable",
                "missing": ["sky_pointing"],
            }

        observations = []
        for row in self.recent_poses():
            if row.get("role") not in POSE_ROLES:
                continue
            fov = row.get("fov_deg")
            observations.append(PoseObservation(
                source=str(row.get("source") or ""),
                t_utc=float(row.get("t_utc") or 0.0),
                az_deg=float(row.get("az_deg") or 0.0),
                alt_deg=float(row.get("alt_deg") or 0.0),
                accuracy_deg=float(row.get("accuracy_deg") or 0.0),
                roll_deg=float(row.get("roll_deg") or 0.0),
                fov_deg=None if fov is None else float(fov),
            ))
        fused = fuse_poses(observations, now)
        return {
            "schema": "mbdsdr.pose-fusion/1",
            "now_utc": now,
            "observations": len(observations),
            **fused,
        }

    def proactive_snapshot(self, *, now_unix: Optional[float] = None
                           ) -> Dict[str, Any]:
        """主动值守（只读）：用当前真实 /status 与 /passes 快照刷新规则引擎。"""
        if self._proactive_engine is None:
            self._proactive_engine = ProactiveBriefingEngine()
        status = None
        if self._status_provider is not None:
            try:
                raw = self._status_provider()
                status = raw if isinstance(raw, dict) else None
            except Exception:  # noqa: BLE001 - 状态失败按缺站/未连接处理，不阻塞评估
                status = None
        passes = None
        if self._passes_provider is not None:
            try:
                raw_p = self._passes_provider()
                passes = raw_p if isinstance(raw_p, dict) else None
            except Exception:  # noqa: BLE001 - 过境失败不阻塞其余规则
                passes = None
        return build_proactive_payload(
            self._proactive_engine, status=status, passes=passes, now_unix=now_unix)

    # ------------------------------------------------------------------ 路由
    def dispatch(self, method: str, path: str, body: bytes = b"",
                 headers: Optional[Dict[str, str]] = None
                 ) -> Tuple[int, bytes, str]:
        route = urlparse(path).path
        method = str(method or "").upper()
        hs = {k.lower(): v for k, v in (headers or {}).items()}

        if route == "/health":
            if method != "GET":
                return 405, self._json({"ok": False, "error": "method_not_allowed"}), "application/json"
            return 200, self._json({
                "ok": True,
                "service": "mbdsdr-device-gateway",
                "schema": "mbdsdr.device-gateway/1",
                "pairing_required": True,
                "roles": list(ROLES),
                "lan": self.allow_lan,
                "sdr_lease": self.sdr_lease_enabled,
                "sky_view": self._sky_provider is not None,
                "camera_capture": {
                    "schema": CAPTURE_SCHEMA,
                    "upload": "/capture",
                    "list": "/captures",
                    "fetch": "/captures/<frame_id>",
                    "operator_read": True,
                },
                "headset_commands": {
                    "schema": COMMAND_SCHEMA,
                    "actions": list(COMMAND_ACTIONS),
                    "submit": "/command",
                    "next": "/command/next",
                    "ack": "/command/ack",
                    "recovery": "process_memory_only",
                },
                "headset_pointing": {
                    "schema": POINTING_SCHEMA,
                    "ingest": "/pointing",
                    "operator_read": True,
                },
                "proactive": {
                    "schema": PROACTIVE_SCHEMA,
                    "path": "/proactive",
                    "readonly": True,
                },
            }), "application/json"

        if route == "/pair":
            if method != "POST":
                return 405, self._json({"ok": False, "error": "method_not_allowed"}), "application/json"
            try:
                payload = json.loads(body.decode("utf-8") or "{}")
            except (ValueError, UnicodeDecodeError):
                return 400, self._json({"ok": False, "error": "bad_json"}), "application/json"
            if not isinstance(payload, dict):
                return 400, self._json({"ok": False, "error": "bad_json"}), "application/json"
            res = self.registry.pair(
                payload.get("code"), payload.get("device_name"), payload.get("role"))
            if res.get("ok"):
                return 200, self._json(res), "application/json"
            status = 429 if res.get("code") == "locked" else 401
            return status, self._json(res), "application/json"

        if route in ("/command", "/command/next", "/command/ack",
                     "/command/status", "/command/history"):
            return self._dispatch_headset_command(method, route, path, body, hs)

        bearer = _bearer(hs)
        operator_read = bool(bearer) and hmac.compare_digest(
            bearer, self.command_operator_token)
        # 桌面 Agent 用 operator token 只读查看手机传感器/相机帧；上传仍必须
        # 使用已配对设备 token，operator 不能冒充设备写数据。
        if operator_read and method == "GET" and route == "/sensors":
            devices = []
            for row in self.registry.roster()["devices"]:
                snapshot = self.sensor_hub.get_device(row["role"], row["id"])
                if snapshot is not None:
                    devices.append(_sensor_snapshot_public(snapshot))
            return 200, self._json({"schema": "mbdsdr.sensor-snapshots/1",
                                    "devices": devices}), "application/json"
        if operator_read and method == "GET" and route == "/captures":
            query = parse_qs(urlparse(path).query, keep_blank_values=True)
            raw_limit = (query.get("limit") or ["8"])[0]
            try:
                limit = int(raw_limit)
            except (TypeError, ValueError):
                limit = 0
            if not 1 <= limit <= 32:
                return 400, self._json({
                    "ok": False, "error": "bad_limit",
                    "reason": "limit 必须是 1..32 的整数"}), "application/json"
            rows = self.recent_captures(limit)
            return 200, self._json({
                "schema": "mbdsdr.camera-captures/1",
                "captures": rows, "count": len(rows),
            }), "application/json"
        if (operator_read and method == "GET"
                and route.startswith("/captures/")):
            row = self.capture_frame(route[len("/captures/"):])
            if row is None:
                return 404, self._json({
                    "ok": False, "error": "capture_not_found",
                    "reason": "没有该帧（未收到/已淘汰）"}), "application/json"
            return 200, row["bytes"], str(row.get("mime") or "image/jpeg")

        if route == "/pointing" and method == "GET":
            if not bearer or not hmac.compare_digest(bearer, self.command_operator_token):
                return 401, self._json({
                    "ok": False, "error": "operator_unauthorized",
                    "reason": "GET /pointing requires the desktop operator token",
                }), "application/json"
            return 200, self._json({
                "schema": "mbdsdr.headset-pointing-list/1",
                "pointings": self.recent_pointings(),
            }), "application/json"

        device = self.registry.authorize(bearer)
        if device is None:
            return 401, self._json({
                "ok": False, "error": "unauthorized",
                "reason": "缺少或无效的设备 token；先用配对码 POST /pair",
            }), "application/json"

        if route == "/pointing":
            if method != "POST":
                return 405, self._json({
                    "ok": False, "error": "method_not_allowed"}), "application/json"
            try:
                payload = json.loads(body.decode("utf-8") or "{}")
            except (ValueError, UnicodeDecodeError):
                return 400, self._json({
                    "ok": False, "error": "bad_json"}), "application/json"
            pointing, why = _validate_pointing(payload, device, time.time())
            if pointing is None:
                status = 403 if "角色" in why else 400
                return status, self._json({
                    "ok": False, "error": "bad_pointing", "reason": why,
                }), "application/json"
            pointing["device_id"] = device.device_id
            pointing["role"] = device.role
            pointing["received_at"] = _iso(_utc_now())
            with self._pointings_lock:
                self._pointings[device.device_id] = pointing
            return 200, self._json({"ok": True, "pointing": dict(pointing)}), "application/json"

        if route == "/sensor/imu":
            if method != "POST":
                return 405, self._json({"ok": False, "error": "method_not_allowed"}), "application/json"
            try:
                payload = json.loads(body.decode("utf-8") or "{}")
            except (ValueError, UnicodeDecodeError):
                return 400, self._json({"ok": False, "error": "bad_json"}), "application/json"
            try:
                sample, calibration = _sensor_imu_from_payload(payload, device, time.time())
                self.sensor_hub.ingest_imu(device.role, sample, calibration)
            except (TypeError, ValueError) as exc:
                return 400, self._json({"ok": False, "error": "bad_sensor_imu",
                                        "reason": str(exc)}), "application/json"
            snapshot = self.sensor_hub.get_device(device.role, device.device_id)
            return 200, self._json({"ok": True, "accepted": True,
                                    "device": _sensor_snapshot_public(snapshot)}), "application/json"

        if route == "/sensor/pose":
            if method != "POST":
                return 405, self._json({"ok": False, "error": "method_not_allowed"}), "application/json"
            try:
                payload = json.loads(body.decode("utf-8") or "{}")
            except (ValueError, UnicodeDecodeError):
                return 400, self._json({"ok": False, "error": "bad_json"}), "application/json"
            try:
                sample, calibration = _sensor_pose_from_payload(payload, device, time.time())
                self.sensor_hub.ingest_phone_pose(device.role, sample, calibration)
            except (TypeError, ValueError) as exc:
                return 400, self._json({"ok": False, "error": "bad_sensor_pose",
                                        "reason": str(exc)}), "application/json"
            snapshot = self.sensor_hub.get_device(device.role, device.device_id)
            return 200, self._json({"ok": True, "accepted": True,
                                    "device": _sensor_snapshot_public(snapshot)}), "application/json"

        if route == "/capture":
            if method != "POST":
                return 405, self._json({"ok": False, "error": "method_not_allowed"}), "application/json"
            try:
                payload = json.loads(body.decode("utf-8") or "{}")
            except (ValueError, UnicodeDecodeError):
                return 400, self._json({"ok": False, "error": "bad_json"}), "application/json"
            if not isinstance(payload, dict):
                return 400, self._json({"ok": False, "error": "bad_json"}), "application/json"
            if str(payload.get("schema") or "") != CAPTURE_SCHEMA:
                return 400, self._json({
                    "ok": False, "error": "bad_capture_schema",
                    "reason": f"schema 必须是 {CAPTURE_SCHEMA}",
                }), "application/json"
            capture, why = _validate_capture(payload.get("capture"), time.time())
            if capture is None:
                return 400, self._json({
                    "ok": False, "error": "bad_capture", "reason": why,
                }), "application/json"
            self._store_capture(capture, device.device_id)
            image = {k: v for k, v in capture["image"].items()
                     if k != "_frame_bytes"}
            return 200, self._json({
                "ok": True, "schema": CAPTURE_SCHEMA,
                "frame_id": capture["frame_id"],
                "device_id": device.device_id,
                "captured_at_utc": capture["captured_at_utc"],
                "image": image,
            }), "application/json"

        if route == "/captures":
            if method != "GET":
                return 405, self._json({"ok": False, "error": "method_not_allowed"}), "application/json"
            query = parse_qs(urlparse(path).query, keep_blank_values=True)
            raw_limit = (query.get("limit") or ["8"])[0]
            try:
                limit = int(raw_limit)
            except (TypeError, ValueError):
                limit = 0
            if not 1 <= limit <= 32:
                return 400, self._json({
                    "ok": False, "error": "bad_limit",
                    "reason": "limit 必须是 1..32 的整数"}), "application/json"
            rows = self.recent_captures(limit)
            return 200, self._json({
                "schema": "mbdsdr.camera-captures/1",
                "captures": rows, "count": len(rows),
            }), "application/json"

        if route == "/sensors":
            if method != "GET":
                return 405, self._json({"ok": False, "error": "method_not_allowed"}), "application/json"
            devices = []
            for row in self.registry.roster()["devices"]:
                snapshot = self.sensor_hub.get_device(row["role"], row["id"])
                if snapshot is not None:
                    devices.append(_sensor_snapshot_public(snapshot))
            return 200, self._json({"schema": "mbdsdr.sensor-snapshots/1",
                                    "devices": devices}), "application/json"

        if route == "/roster":
            if method != "GET":
                return 405, self._json({"ok": False, "error": "method_not_allowed"}), "application/json"
            return 200, self._json(self.registry.roster()), "application/json"

        if route == "/panorama":
            if method != "GET":
                return 405, self._json({"ok": False, "error": "method_not_allowed"}), "application/json"
            if self._panorama_provider is None:
                return 503, self._json({
                    "ok": False, "error": "panorama_unavailable",
                    "reason": "权威端尚未接入全景数据提供者",
                }), "application/json"
            try:
                data = self._panorama_provider()
            except Exception as exc:  # noqa: BLE001 - 失败要可见
                logger.warning("/panorama 数据提供者失败（返回 500）: %s", exc)
                return 500, self._json({
                    "ok": False, "error": "panorama_failed",
                    "reason": f"{type(exc).__name__}: {exc}",
                }), "application/json"
            if not isinstance(data, dict):
                return 500, self._json({
                    "ok": False, "error": "panorama_bad_shape",
                    "reason": "provider 必须返回对象",
                }), "application/json"
            return 200, self._json(data), "application/json"

        if route == "/sky":
            if method != "GET":
                return 405, self._json({"ok": False, "error": "method_not_allowed"}), "application/json"
            if self._sky_provider is None:
                return 503, self._json({
                    "ok": False, "error": "sky_unavailable",
                    "reason": "权威端尚未接入当前天空视图",
                }), "application/json"
            try:
                data = self._sky_provider()
            except Exception as exc:  # noqa: BLE001 - 失败要可见
                logger.warning("/sky 数据提供者失败（返回 500）: %s", exc)
                return 500, self._json({
                    "ok": False, "error": "sky_failed",
                    "reason": f"{type(exc).__name__}: {exc}",
                }), "application/json"
            if data is None:
                return 503, self._json({
                    "ok": False, "error": "sky_unavailable",
                    "reason": "权威端当前没有新鲜天空快照",
                }), "application/json"
            if not isinstance(data, dict):
                return 500, self._json({
                    "ok": False, "error": "sky_bad_shape",
                    "reason": "provider 必须返回对象",
                }), "application/json"
            return 200, self._json(data), "application/json"

        if route == "/pose":
            if method != "POST":
                return 405, self._json({"ok": False, "error": "method_not_allowed"}), "application/json"
            try:
                payload = json.loads(body.decode("utf-8") or "{}")
            except (ValueError, UnicodeDecodeError):
                return 400, self._json({"ok": False, "error": "bad_json"}), "application/json"
            pose, why = _validate_pose(payload, device, time.time())
            if pose is None:
                status = 403 if "角色" in why or "source" in why else 400
                return status, self._json({
                    "ok": False, "error": "bad_pose", "reason": why,
                }), "application/json"
            capture = pose.get("capture")
            if capture is not None:
                self._store_capture(capture, device.device_id)
            pose["received_at"] = _iso(_utc_now())
            with self._poses_lock:
                self._poses[device.device_id] = pose
                if len(self._poses) > _POSES_LIMIT:
                    oldest = sorted(self._poses,
                                    key=lambda k: self._poses[k]["received_at"])
                    for key in oldest[:len(self._poses) - _POSES_LIMIT]:
                        self._poses.pop(key, None)
            return 200, self._json({"ok": True, "pose": pose}), "application/json"

        if route == "/poses":
            if method != "GET":
                return 405, self._json({"ok": False, "error": "method_not_allowed"}), "application/json"
            return 200, self._json({
                "schema": "mbdsdr.sky-poses/1",
                "poses": self.recent_poses(),
            }), "application/json"

        if route.startswith("/captures/"):
            if method != "GET":
                return 405, self._json({"ok": False, "error": "method_not_allowed"}), "application/json"
            frame_id = route[len("/captures/"):]
            row = self.capture_frame(frame_id)
            if row is None:
                return 404, self._json({
                    "ok": False, "error": "capture_not_found",
                    "reason": "没有该帧（未收到/已淘汰）；先 POST /pose 带 capture",
                }), "application/json"
            return 200, row["bytes"], str(row.get("mime") or "image/jpeg")

        if route == "/passes":
            if method != "GET":
                return 405, self._json({"ok": False, "error": "method_not_allowed"}), "application/json"
            if self._passes_provider is None:
                return 503, self._json({
                    "ok": False, "error": "passes_unavailable",
                    "reason": "权威端尚未接入过境数据提供者",
                }), "application/json"
            try:
                data = self._passes_provider()
            except Exception as exc:  # noqa: BLE001 - 失败要可见
                logger.warning("/passes 数据提供者失败（返回 500）: %s", exc)
                return 500, self._json({
                    "ok": False, "error": "passes_failed",
                    "reason": f"{type(exc).__name__}: {exc}",
                }), "application/json"
            if not isinstance(data, dict):
                return 500, self._json({
                    "ok": False, "error": "passes_bad_shape",
                    "reason": "provider 必须返回对象",
                }), "application/json"
            return 200, self._json(data), "application/json"

        if route == "/status":
            if method != "GET":
                return 405, self._json({"ok": False, "error": "method_not_allowed"}), "application/json"
            if self._status_provider is None:
                return 503, self._json({
                    "ok": False, "error": "status_unavailable",
                    "reason": "权威端尚未接入状态提供者",
                }), "application/json"
            try:
                data = self._status_provider()
            except Exception as exc:  # noqa: BLE001 - 失败要可见
                logger.warning("/status 数据提供者失败（返回 500）: %s", exc)
                return 500, self._json({
                    "ok": False, "error": "status_failed",
                    "reason": f"{type(exc).__name__}: {exc}",
                }), "application/json"
            if not isinstance(data, dict):
                return 500, self._json({
                    "ok": False, "error": "status_bad_shape",
                    "reason": "provider 必须返回对象",
                }), "application/json"
            return 200, self._json(data), "application/json"

        if route == "/proactive":
            if method != "GET":
                return 405, self._json({"ok": False, "error": "method_not_allowed"}), "application/json"
            try:
                data = self.proactive_snapshot()
            except Exception as exc:  # noqa: BLE001 - 失败要可见
                return 500, self._json({
                    "ok": False, "error": "proactive_failed",
                    "reason": f"{type(exc).__name__}: {exc}",
                }), "application/json"
            return 200, self._json(data), "application/json"

        if route == "/spectrum":
            if method != "GET":
                return 405, self._json({"ok": False, "error": "method_not_allowed"}), "application/json"
            if self._spectrum_provider is None:
                return 503, self._json({
                    "ok": False, "error": "spectrum_unavailable",
                    "reason": "权威端尚未接入频谱快照提供者",
                }), "application/json"
            try:
                data = self._spectrum_provider()
            except Exception as exc:  # noqa: BLE001 - 失败要可见
                logger.warning("/spectrum 数据提供者失败（返回 500）: %s", exc)
                return 500, self._json({
                    "ok": False, "error": "spectrum_failed",
                    "reason": f"{type(exc).__name__}: {exc}",
                }), "application/json"
            if data is None:
                return 503, self._json({
                    "ok": False, "error": "spectrum_unavailable",
                    "reason": "桌面当前没有可读的频谱帧（未连接 SDR 或已停止）",
                }), "application/json"
            if not isinstance(data, dict):
                return 500, self._json({
                    "ok": False, "error": "spectrum_bad_shape",
                    "reason": "provider 必须返回对象或 None",
                }), "application/json"
            return 200, self._json(data), "application/json"

        if route == "/fuse":
            if method != "GET":
                return 405, self._json({"ok": False, "error": "method_not_allowed"}), "application/json"
            return 200, self._json(self.fuse_now()), "application/json"

        # ------------------------------------------------------------ SDR 租约
        if route == "/sdr/lease/v2":
            if method != "POST":
                return 405, self._json({"ok": False, "error": "method_not_allowed"}), "application/json"
            if device.role not in SDR_LEASE_ROLES:
                return 403, self._json({
                    "ok": False, "error": "sdr_lease_role_denied",
                    "reason": (f"角色 {device.role} 不能直连 SDR；只有 "
                               f"{'/'.join(SDR_LEASE_ROLES)} 可申请一次性授权"),
                }), "application/json"
            renew_lease_id = None
            purpose = None
            if body:
                try:
                    payload = json.loads(body.decode("utf-8") or "{}")
                except (ValueError, UnicodeDecodeError):
                    return 400, self._json({
                        "ok": False, "error": "bad_json"}), "application/json"
                if not isinstance(payload, dict):
                    return 400, self._json({
                        "ok": False, "error": "bad_json"}), "application/json"
                if "renew_lease_id" in payload:
                    renew_lease_id = _normalize_lease_id(
                        payload["renew_lease_id"])
                    if renew_lease_id is None:
                        return 400, self._json({
                            "ok": False, "error": "bad_lease_id",
                            "reason": "renew_lease_id 必须非空且 ≤128 字符（或省略）",
                        }), "application/json"
                raw_purpose = payload.get("purpose")
                if raw_purpose is not None:
                    if not isinstance(raw_purpose, str):
                        return 400, self._json({
                            "ok": False, "error": "bad_purpose",
                            "reason": "purpose 必须是非空且 ≤128 字符的字符串（或省略）",
                        }), "application/json"
                    purpose = raw_purpose.strip()
                    if not purpose or len(purpose) > 128:
                        return 400, self._json({
                            "ok": False, "error": "bad_purpose",
                            "reason": "purpose 必须非空且 ≤128 字符（或省略）",
                        }), "application/json"
            endpoint = self._rtl_tcp_endpoint()
            if endpoint is None:
                return 503, self._json({
                    "ok": False, "error": "sdr_not_configured",
                    "reason": "权威端未配置 rtl_tcp 地址；不能签发 SDR 授权",
                }), "application/json"
            host, port = endpoint
            with self._sdr_arbitration_lock:
                desktop_busy = False
                if self._desktop_sdr_busy is not None:
                    try:
                        desktop_busy = bool(self._desktop_sdr_busy())
                    except Exception as exc:  # noqa: BLE001 - 状态未知就不授权
                        logger.warning("无法确认桌面是否占用 SDR（不授权）: %s", exc)
                        return 503, self._json({
                            "ok": False, "error": "sdr_busy_unknown",
                            "reason": f"无法确认桌面是否占用 SDR：{type(exc).__name__}: {exc}",
                        }), "application/json"
                code, data = self.sdr_leases.acquire_v2(
                    device, rtl_tcp_host=host, rtl_tcp_port=port,
                    desktop_busy=desktop_busy, renew_lease_id=renew_lease_id,
                    purpose=purpose)
            return code, self._json(data), "application/json"

        if route == "/sdr/release/v2":
            if method != "POST":
                return 405, self._json({"ok": False, "error": "method_not_allowed"}), "application/json"
            try:
                payload = json.loads(body.decode("utf-8") or "{}")
            except (ValueError, UnicodeDecodeError):
                return 400, self._json({
                    "ok": False, "error": "bad_json"}), "application/json"
            if not isinstance(payload, dict):
                return 400, self._json({
                    "ok": False, "error": "bad_json"}), "application/json"
            lease_id = _normalize_lease_id(payload.get("lease_id"))
            if lease_id is None:
                return 400, self._json({
                    "ok": False, "error": "bad_lease_id",
                    "reason": "lease_id 必须非空且 ≤128 字符",
                }), "application/json"
            code, data = self.sdr_leases.release_v2(device, lease_id=lease_id)
            return code, self._json(data), "application/json"

        if route == "/sdr/lease":
            if method == "GET":
                return 200, self._json(self._sdr_status(device)), "application/json"
            if method != "POST":
                return 405, self._json({"ok": False, "error": "method_not_allowed"}), "application/json"
            if device.role not in SDR_LEASE_ROLES:
                return 403, self._json({
                    "ok": False, "error": "sdr_lease_role_denied",
                    "reason": (f"角色 {device.role} 不能直连 SDR；只有 "
                               f"{'/'.join(SDR_LEASE_ROLES)} 可申请一次性授权"),
                }), "application/json"
            purpose = None
            if body:
                try:
                    payload = json.loads(body.decode("utf-8") or "{}")
                except (ValueError, UnicodeDecodeError):
                    return 400, self._json({
                        "ok": False, "error": "bad_json"}), "application/json"
                if not isinstance(payload, dict):
                    return 400, self._json({
                        "ok": False, "error": "bad_json"}), "application/json"
                raw_purpose = payload.get("purpose")
                if raw_purpose is not None:
                    purpose = str(raw_purpose).strip()
                    if not purpose or len(purpose) > 128:
                        return 400, self._json({
                            "ok": False, "error": "bad_purpose",
                            "reason": "purpose 必须非空且 ≤128 字符（或省略）",
                        }), "application/json"
            endpoint = self._rtl_tcp_endpoint()
            if endpoint is None:
                return 503, self._json({
                    "ok": False, "error": "sdr_not_configured",
                    "reason": "权威端未配置 rtl_tcp 地址；不能签发 SDR 授权",
                }), "application/json"
            host, port = endpoint
            with self._sdr_arbitration_lock:
                desktop_busy = False
                if self._desktop_sdr_busy is not None:
                    try:
                        desktop_busy = bool(self._desktop_sdr_busy())
                    except Exception as exc:  # noqa: BLE001 - 状态未知就不授权
                        logger.warning("无法确认桌面是否占用 SDR（v1 接口不授权）: %s", exc)
                        return 503, self._json({
                            "ok": False, "error": "sdr_busy_unknown",
                            "reason": f"无法确认桌面是否占用 SDR：{type(exc).__name__}: {exc}",
                        }), "application/json"
                code, data = self.sdr_leases.acquire(
                    device, rtl_tcp_host=host, rtl_tcp_port=port,
                    desktop_busy=desktop_busy, purpose=purpose)
            return code, self._json(data), "application/json"

        if route == "/sdr/release":
            if method != "POST":
                return 405, self._json({"ok": False, "error": "method_not_allowed"}), "application/json"
            code, data = self.sdr_leases.release(device)
            return code, self._json(data), "application/json"

        return 404, self._json({"ok": False, "error": "not_found"}), "application/json"

    def _rtl_tcp_endpoint(self) -> Optional[Tuple[str, int]]:
        """取 rtl_tcp 地址；未配置/非法都返回 None（不外抛、不猜端口）。"""
        if self._rtl_tcp_provider is None:
            return None
        try:
            host, port = self._rtl_tcp_provider()
        except Exception as e:  # noqa: BLE001 - 配置失败按「未配置」处理
            logger.debug("rtl_tcp 地址提供者失败（按未配置处理）: %s", e)
            return None
        host_s = str(host or "").strip()
        try:
            port_i = int(port)
        except (TypeError, ValueError):
            return None
        if not host_s or not (1 <= port_i <= 65535):
            return None
        return host_s, port_i

    def _sdr_status(self, device: Device) -> Dict[str, Any]:
        """租约状态：所有人可见「谁占着」；rtl_tcp 地址只回给当前持有者。"""
        data = self.sdr_leases.status()
        lease = data.get("lease")
        if lease is not None and lease.get("device_id") == device.device_id:
            endpoint = self._rtl_tcp_endpoint()
            if endpoint is not None:
                data["rtl_tcp"] = {"host": endpoint[0], "port": endpoint[1]}
            else:
                data["rtl_tcp"] = None
                data["note"] = "权威端未配置 rtl_tcp 地址"
        return data

    @staticmethod
    def _json(payload: Dict[str, Any]) -> bytes:
        return json.dumps(payload, ensure_ascii=False).encode("utf-8")

    # ------------------------------------------------------------------ 服务
    def start(self) -> str:
        if self._server is not None:
            return f"http://{self.host}:{self.port}/"
        gateway = self

        class Handler(BaseHTTPRequestHandler):
            server_version = "MBDSDRDeviceGateway/1"

            def log_message(self, *_args):  # 不把 token/查询串写日志
                return

            def _handle(self, method: str):
                length = int(self.headers.get("Content-Length") or 0)
                if length > _MAX_REQUEST_BYTES:
                    status, raw, ctype = 413, gateway._json({
                        "ok": False,
                        "error": "payload_too_large",
                        "reason": f"请求体超过 {_MAX_REQUEST_BYTES} 字节",
                    }), "application/json"
                else:
                    body = self.rfile.read(length) if length > 0 else b""
                    status, raw, ctype = gateway.dispatch(
                        method, self.path, body, dict(self.headers))
                self.send_response(status)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(raw)))
                self.send_header("Access-Control-Allow-Origin", "*")
                self.send_header("Access-Control-Allow-Headers",
                                 "Authorization, Content-Type")
                self.send_header("Access-Control-Allow-Methods",
                                 "GET, POST, OPTIONS")
                self.end_headers()
                self.wfile.write(raw)

            def do_OPTIONS(self):  # noqa: N802
                # 浏览器只读查看器的预检；OPTIONS 不进入 dispatch，也不获取数据。
                self.send_response(204)
                self.send_header("Access-Control-Allow-Origin", "*")
                self.send_header("Access-Control-Allow-Headers",
                                 "Authorization, Content-Type")
                self.send_header("Access-Control-Allow-Methods",
                                 "GET, POST, OPTIONS")
                self.send_header("Content-Length", "0")
                self.end_headers()

            def do_GET(self):  # noqa: N802
                self._handle("GET")

            def do_POST(self):  # noqa: N802
                self._handle("POST")

        self._server = ThreadingHTTPServer((self.host, self.port), Handler)
        self.port = int(self._server.server_address[1])
        self._thread = threading.Thread(target=self._server.serve_forever,
                                        daemon=True)
        self._thread.start()
        if self.allow_lan:
            try:
                from .lan_discovery import (DEFAULT_DISCOVERY_PORT,
                                            GatewayDiscoveryResponder)
                port = (DEFAULT_DISCOVERY_PORT if self._discovery_port is None
                        else int(self._discovery_port))
                responder = GatewayDiscoveryResponder(
                    http_port=self.port, name=self._discovery_name,
                    bind_host="0.0.0.0", port=port)
                responder.start()
                self.discovery = responder
            except Exception:
                # 发现端口被占/无网络权限不得拖垮 HTTP 网关：手机仍可手动填地址。
                self.discovery = None
        return f"http://{self.host}:{self.port}/"

    def stop(self) -> bool:
        """停止监听并等待服务线程退出；未完全停止时返回 False。

        不能在 shutdown/join 成功前清空引用：shutdown 抛错或 join 超时后，
        调用方必须还能对同一个 server/thread 重试，否则会留下无句柄的监听。
        """
        discovery = self.discovery
        if discovery is not None:
            try:
                discovery.stop()
            except Exception:
                pass
            self.discovery = None
        server = self._server
        thread = self._thread
        if server is not None:
            server.shutdown()
            server.server_close()
        if thread is not None:
            thread.join(timeout=1.5)
            if thread.is_alive():
                return False
        self._server = None
        self._thread = None
        return True


#: `site.source_kind` 的合法三态；与观测包 `site.source` 同一口径。
SITE_SOURCE_KINDS = ("gnss", "manual", "none")


def _normalize_site_source_kind(kind: Optional[str]) -> str:
    """把任意来源标签收敛成 gnss/manual/none，未知一律 none（不冒充 GNSS）。"""
    value = (kind or "").strip().lower()
    return value if value in SITE_SOURCE_KINDS else "none"


def _panorama_now(lat: float, lon: float, alt_m: Optional[float],
                  allow_live: bool, *, site_note: str,
                  site_source: str = "none") -> Dict[str, Any]:
    """按给定站址构造一次全景（时钟/时基在这里统一处理）。"""
    from datetime import datetime, timezone

    from .new_spacetime import get_time_engine, jd_to_utc, utc_to_jd
    from .sky_tools import build_panorama

    try:
        engine = get_time_engine()
        engine.tick()
        jd = float(engine.now_jd())
        time_source = "time_engine"
    except Exception as e:
        # 时基不可用时按墙钟算（全景仍要能出），但必须留痕：墙钟=未校时口径。
        logger.debug("时基引擎不可用，全景按墙钟时间计算: %s", e)
        jd = utc_to_jd(datetime.now(timezone.utc))
        time_source = "wall_clock"
    data = build_panorama(
        float(lat), float(lon), jd=jd, allow_live=allow_live,
        at=jd_to_utc(jd), time_source=time_source,
        site_note=site_note, alt_m=alt_m)

    # `/panorama` 的设备客户端仍读 source/旧缺测名/visible；保留这些兼容
    # 字段，同时不退回旧实现（天气/空间天气/月光仍以 build_panorama 为准）。
    site = data.setdefault("site", {})
    # source 保持旧语义（说明文字，兼容老客户端）；source_kind 是新客户端的
    # 严格三态，HUD 只认这一个，不会把「桌面权威端」这类说明当成 GNSS。
    site["source"] = site_note
    site["source_kind"] = _normalize_site_source_kind(site_source)
    missing = data.setdefault("missing", [])
    for legacy_key, modern_prefix in (
            ("cloud_cover", "weather.cloud_cover_pct"),
            ("kp_index", "space_weather.kp")):
        weather_absent = legacy_key == "cloud_cover" and "weather" in missing
        if (weather_absent or any(
                item == modern_prefix or str(item).startswith(modern_prefix + ".")
                for item in missing)) and legacy_key not in missing:
            missing.append(legacy_key)

    from . import sky_resolver
    when_unix = jd_to_utc(jd).timestamp()
    visible = sky_resolver.visible_objects(
        float(lat), float(lon), altitude_m=float(alt_m or 0.0),
        when_unix=when_unix, max_count=60, include_dso=False)
    data["visible"] = {
        "total": int(visible.get("total", 0)),
        "counts": visible.get("counts", {}),
        "objects": visible.get("objects", [])[:12],
        "notes": visible.get("notes", []),
    }
    return data


def build_serial_gnss_runtime(port: str, baudrate: int = 9600) -> Dict[str, Any]:
    """把真实串口 GNSS 接入站址与状态；无 fix 时不提供坐标。"""
    reader = SerialGNSSReader()
    started = reader.start(port, baudrate)
    if started is False:
        raise RuntimeError(f"无法打开 GNSS 串口 {port} @ {baudrate}")

    def station() -> Tuple[Optional[float], Optional[float], Optional[float]]:
        fix = reader.get_fix()
        if fix.get("source") != "real" or fix.get("latitude") is None \
                or fix.get("longitude") is None:
            return None, None, None
        return (
            float(fix["latitude"]),
            float(fix["longitude"]),
            None if fix.get("altitude_m") is None else float(fix["altitude_m"]),
        )

    def status_sources() -> Dict[str, Any]:
        fix = reader.get_fix()
        timestamp = fix.get("timestamp")
        last_update = None
        if timestamp is not None:
            last_update = _iso(datetime.fromtimestamp(float(timestamp), timezone.utc))
        return {
            "sdr": {"connected": False, "reason": "未接入实时 SDR 帧"},
            "gnss": {
                "connected": bool(reader.is_connected()),
                "port": port,
                "fix": bool(fix.get("latitude") is not None
                            and fix.get("longitude") is not None),
                "satellites": fix.get("satellites"),
                "hdop": fix.get("hdop"),
                "last_update_utc": last_update,
                "time_source": "serial_nmea",
                "site_source": "gnss",
            },
        }

    return {
        "reader": reader,
        "station": station,
        "runtime_sources_provider": status_sources,
    }


def _resolve_site_source(source: Union[str, Callable[[], str]]) -> str:
    """把「常量或现读提供者」收敛成严格三态。

    提供者抛错一律按 ``none``：读不到来源时宁可让客户端写「来源未知」，
    也不能把没证明的来源说成 GNSS。
    """
    if callable(source):
        try:
            return _normalize_site_source_kind(source())
        except Exception as e:  # noqa: BLE001 - 来源读取失败必须可见但不得冒充
            logger.debug("站址来源读取失败（按 none 上报）: %s", e)
            return "none"
    return _normalize_site_source_kind(source)


def build_station_panorama_provider(
        station_provider: Callable[[], Tuple[Optional[float], Optional[float],
                                             Optional[float]]],
        *, allow_live: bool = False,
        site_note: str = "设备网关（权威端）",
        site_source: Union[str, Callable[[], str]] = "none",
) -> Callable[[], Dict[str, Any]]:
    """每次调用都重新取站址：桌面换站/GNSS fix 后立刻反映到 `/panorama`。

    ``station_provider`` 返回 ``(lat, lon, alt_m)``；缺经纬度即抛错（500 带原因），
    不拿示例站或上一次的坐标顶替。``site_source`` 是严格三态
    （gnss/manual/none），可以是常量，也可以是**每次现读的提供者**——桌面
    运行中换站址来源（GNSS/手填）时，来源标签不能停在网关启动那一刻。
    """

    def provider() -> Dict[str, Any]:
        la, lo, alt = station_provider()
        if la is None or lo is None:
            raise RuntimeError(
                "权威端未配置站址：先设置观测位置（GNSS/手填）后再取全景")
        return _panorama_now(
            la, lo, alt, allow_live, site_note=site_note,
            site_source=_resolve_site_source(site_source))

    return provider


def build_default_panorama_provider(
        *, lat: Optional[float] = None, lon: Optional[float] = None,
        allow_live: bool = False,
        site_source: str = "none",
) -> Callable[[], Dict[str, Any]]:
    """构造 `/panorama` 的默认 provider：复用 `build_panorama` 单一实现。

    站址优先用显式参数；没有则读 ``~/.mbdsdr/config.json`` 的地面站坐标。
    都拿不到就抛错（网关回 500 并带原因），绝不拿示例站顶替。
    ``allow_live=False`` 时只读 15 分钟内缓存快照，不联网。
    """

    def station():
        from . import space_weather as sw

        la, lo = lat, lon
        if la is None or lo is None:
            la, lo = sw.default_station()
        return la, lo, None

    return build_station_panorama_provider(
        station, allow_live=allow_live, site_source=site_source)


def parse_tle_groups(text: str) -> List[List[str]]:
    """把 TLE 文本切成「可交给 SGP4 的组」：3 行（标题+1+2）或 2 行（1+2）。

    空行与注释（``#``/``//`` 开头）忽略；不完整/无法识别的行跳过而不是
    硬凑——凑出来的 TLE 只会让预报出错且看不出原因。保持文件内原始顺序。
    """
    groups: List[List[str]] = []
    lines: List[str] = []
    for raw in str(text or "").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or line.startswith("//"):
            continue
        lines.append(line)
    i = 0
    while i < len(lines):
        cur = lines[i]
        nxt = lines[i + 1] if i + 1 < len(lines) else ""
        nxt2 = lines[i + 2] if i + 2 < len(lines) else ""
        if cur.startswith("1 ") and nxt.startswith("2 "):
            groups.append([cur, nxt])
            i += 2
        elif nxt.startswith("1 ") and nxt2.startswith("2 "):
            groups.append([cur, nxt, nxt2])
            i += 3
        else:
            i += 1
    return groups


def _link_line(link: Dict[str, Any]) -> str:
    """一条下行链路的一行摘要（模式 + 频点）；频点缺测就只写模式。"""
    mode = str(link.get("mode") or "").strip() or "?"
    freq = link.get("freq_hz")
    if isinstance(freq, (int, float)) and math.isfinite(float(freq)):
        return f"{mode} {float(freq) / 1e6:.3f} MHz"
    return mode


def _pass_downlink(name: str) -> Dict[str, Any]:
    """按卫星名查公开下行频点；**多下行不替用户选**。

    `find_tuning_for` 是给老调用方的「取第一条」兼容壳；对多链路卫星
    （ISS 话音/分组/SSTV、QO-100 窄带/宽带）它会把其中一条当成唯一答案，
    下游据此预填频点、算多普勒，等于替用户拍板一条可能不对的链路。这里改用
    `find_tuning_options`：

    - 恰好 1 条 → 照旧给 `downlink_hz`/`downlink_mode`，`downlink_count=1`；
    - 查不到或 0 条 → 三项 null、`downlink_count=0`，不猜最近频点；
    - 多条 → 频点与模式都给 null、`downlink_count=N`，`downlink_note` 里列出
      候选，让调用方去桌面显式选 `link_mode` 后再收听。

    频点缺失/越界时同样是 null（不编一个能调的数字）。

    另给 `downlink_options`：每条下行一项 `{mode, freq_hz}`（频点缺测为 null）。
    单链路时只有一项，查不到时为空表。客户端要在没有唯一频点时把候选列出来，
    光有 `downlink_count` 只能说「有几条」，说不出「是哪几条」。
    """
    count = 0
    try:
        from .sat_links import find_tuning_options
        found = find_tuning_options(name) or {}
        links = [l for l in (found.get("downlinks") or []) if isinstance(l, dict)]
        count = len(links)

        def _option(link: Dict[str, Any]) -> Dict[str, Any]:
            freq = link.get("freq_hz")
            usable = isinstance(freq, (int, float)) and math.isfinite(float(freq)) \
                and 1e5 <= float(freq) <= 1e11
            return {
                "mode": link.get("mode"),
                "freq_hz": float(freq) if usable else None,
            }

        options = [_option(link) for link in links]
        if count == 1:
            link = links[0]
            return {
                "downlink_hz": options[0]["freq_hz"],
                "downlink_mode": link.get("mode"),
                "downlink_note": link.get("note"),
                "downlink_count": 1,
                "downlink_options": options,
            }
        if count > 1:
            candidates = " / ".join(_link_line(link) for link in links)
            return {
                "downlink_hz": None,
                "downlink_mode": None,
                "downlink_note": (
                    f"该星有 {count} 条公开下行（{candidates}），没有替你选定链路；"
                    "请先在桌面明确 link_mode 再收听"),
                "downlink_count": count,
                "downlink_options": options,
            }
    except (ImportError, OSError, ValueError, TypeError, KeyError):
        count = 0
    return {"downlink_hz": None, "downlink_mode": None,
            "downlink_note": None, "downlink_count": count,
            "downlink_options": []}


def _pass_to_dict(p) -> Dict[str, Any]:
    """`SatellitePass` → JSON 友好字典（ISO 与 Unix 秒都给，消费端自选）。"""
    def _stamp(t) -> Tuple[str, float]:
        dt = t.utc_datetime()
        if dt.tzinfo is None:      # 兜底：视为 UTC，不按本机时区解释
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.isoformat(), float(dt.timestamp())

    rise_iso, rise_unix = _stamp(p.rise_time)
    set_iso, set_unix = _stamp(p.set_time)
    peak_iso, peak_unix = _stamp(p.max_alt_time)
    return {
        "name": p.sat_name,
        "rise_utc": rise_iso,
        "set_utc": set_iso,
        "peak_utc": peak_iso,
        "rise_unix": rise_unix,
        "set_unix": set_unix,
        "peak_unix": peak_unix,
        "max_alt_deg": float(p.max_alt),
        "rise_az_deg": float(p.rise_az),
        "set_az_deg": float(p.set_az),
        "duration_s": float(p.duration),
        "sunlit": p.sunlit,
        **_pass_downlink(p.sat_name),
    }


def _compute_passes_payload(
        tle_file: str, *, lat: float, lon: float, alt_m: float,
        hours_v: float, min_alt_v: float,
        max_sats: Optional[int] = None,
        max_items: Optional[int] = 3,
        max_track_points: int = 64) -> Dict[str, Any]:
    """读本地 TLE 现算 SGP4 并序列化（`/passes` 的单一实现）。"""
    with open(tle_file, "r", encoding="utf-8", errors="replace") as fh:
        groups = parse_tle_groups(fh.read())
    if not groups:
        raise ValueError(f"TLE 文件里没有可解析的 TLE：{tle_file}")
    from .sat_passes import (PASS_TRACK_MAX_STEP_DEG, GroundStation,
                             predict_upcoming_passes, sample_pass_track)

    station = GroundStation(float(lat), float(lon), float(alt_m))
    # max_sats 若指定，仍由预测器按峰值仰角筛选；默认不筛选，随后按 AOS
    # 排序并只给最早的一批计算轨迹，避免慢请求和过大响应。
    entries = predict_upcoming_passes(
        groups, station, hours=hours_v, min_alt=min_alt_v,
        max_sats=max_sats)
    entries.sort(key=lambda item: item["pass"].rise_time.tt)
    # count 报「窗口内一共有多少次过境」，returned 才是这次真正带回来的条数。
    # 二者必须在截断**之前**分开算：拿截断后的长度当 count 会让
    # 「过境 3 条」把后面那些过境吞掉（客户端据此以为今晚只有 3 次）。
    total_count = len(entries)
    if max_items is not None and max_items > 0:
        entries = entries[:int(max_items)]
    passes = []
    for item in entries:
        row = _pass_to_dict(item["pass"])
        # TLE 历元（来自这份 TLE 自己的第 1 行）：过境精度随历元变旧而下降，
        # 头显要能说「这份 TLE 有多旧」。解析不出就写 null，绝不猜一个历元。
        line1 = next((ln for ln in item["tle_lines"] if ln.startswith("1 ")), "")
        epoch = parse_tle_epoch(line1)
        row["tle_epoch_utc"] = epoch.isoformat() if epoch is not None else None
        # 连续指向的采样轨：与过境预报同一条 SGP4/站心变换；失败给空表，
        # 头显退回「只对 AOS」，不补点、不外推。
        # 按角步长自适应采样（而非固定 24 点）：过顶自动加密，低仰角稀疏；
        # 整秒时间戳避免 App 侧 Long 截断的时标误差。
        try:
            row["track"] = sample_pass_track(
                item["tle_lines"], station, item["pass"],
                max_step_deg=PASS_TRACK_MAX_STEP_DEG,
                freq_hz=row.get("downlink_hz"), max_points=max_track_points)
        except Exception as e:
            # 单条过境取不到轨迹就留空数组（其余过境照常返回），但留痕区分
            # 「没有轨迹」与「轨迹算炸了」。
            logger.debug("过境轨迹采样失败（该条 track 置空）: %s", e)
            row["track"] = []
        passes.append(row)
    passes.sort(key=lambda item: item["rise_unix"])
    if max_items is not None and max_items > 0:
        passes = passes[:int(max_items)]
    # 返回的这几条过境里**最旧**的历元（不是平均值）：只要有一条 TLE 很旧，
    # 预报精度就按最旧那条算。全部解析不出就两个字段都给 null，不拿「现在」冒充。
    known_epochs: List[datetime] = []
    for row in passes:
        raw_epoch = row.get("tle_epoch_utc")
        if not raw_epoch:
            continue
        try:
            known_epochs.append(datetime.fromisoformat(str(raw_epoch)))
        except ValueError:
            continue
    oldest_epoch = min(known_epochs) if known_epochs else None
    tle_age_hours: Optional[float] = None
    if oldest_epoch is not None:
        # 历元在未来（负龄）也原样给出：那是本机/网关时钟可疑的证据，不夹成 0。
        tle_age_hours = round(
            (datetime.now(timezone.utc) - oldest_epoch).total_seconds() / 3600.0,
            3)
    return {
        "schema": PASSES_SCHEMA,
        "source": "sgp4",
        "count": total_count,
        "returned": len(passes),
        "hours": hours_v,
        "min_alt_deg": min_alt_v,
        "station": {"lat_deg": float(lat), "lon_deg": float(lon),
                    "alt_m": float(alt_m)},
        "tle_epoch_oldest_utc": (
            oldest_epoch.isoformat() if oldest_epoch is not None else None),
        "tle_age_hours": tle_age_hours,
        "passes": passes,
    }


def _validate_passes_args(hours: float, min_alt: float) -> Tuple[float, float]:
    hours_v = float(hours)
    min_alt_v = float(min_alt)
    if not math.isfinite(hours_v) or hours_v <= 0.0:
        raise ValueError(f"hours 必须是 > 0 的有限数，收到 {hours!r}")
    if not math.isfinite(min_alt_v) or not (0.0 <= min_alt_v < 90.0):
        raise ValueError(f"min_alt 必须在 [0, 90) 度，收到 {min_alt!r}")
    return hours_v, min_alt_v


def build_tle_passes_provider(
        tle_file: str, *, lat: float, lon: float, alt_m: float = 0.0,
        hours: float = 24.0, min_alt: float = 10.0,
        max_sats: Optional[int] = None,
) -> Callable[[], Dict[str, Any]]:
    """用本地 TLE 文件构造 `/passes` provider（不联网，站址固定）。

    每次请求重新读文件并现算：用户换了 TLE 文件内容，下一次请求即生效。
    文件缺失/无有效 TLE 都抛错（网关回 500 带原因），返回空列表也不伪造。
    """
    hours_v, min_alt_v = _validate_passes_args(hours, min_alt)

    def provider() -> Dict[str, Any]:
        return _compute_passes_payload(
            tle_file, lat=lat, lon=lon, alt_m=alt_m,
            hours_v=hours_v, min_alt_v=min_alt_v, max_sats=max_sats)

    return provider


def build_station_passes_provider(
        tle_file: str,
        station_provider: Callable[[], Tuple[Optional[float], Optional[float],
                                             Optional[float]]],
        *, hours: float = 24.0, min_alt: float = 10.0,
        max_sats: Optional[int] = None,
) -> Callable[[], Dict[str, Any]]:
    """同 [build_tle_passes_provider]，但**每次调用重取站址**（桌面权威端用）。

    桌面换站/GNSS fix 后 `/passes` 立刻用新坐标；缺站址抛 RuntimeError
    （网关回 500 带原因），不拿示例站或旧坐标顶替。
    """
    hours_v, min_alt_v = _validate_passes_args(hours, min_alt)

    def provider() -> Dict[str, Any]:
        la, lo, alt = station_provider()
        if la is None or lo is None:
            raise RuntimeError(
                "权威端未配置站址：先设置观测位置（GNSS/手填）后再取过境")
        return _compute_passes_payload(
            tle_file, lat=float(la), lon=float(lo),
            alt_m=float(alt or 0.0), hours_v=hours_v,
            min_alt_v=min_alt_v, max_sats=max_sats)

    return provider


def build_desktop_status_provider(
        station_provider: Callable[[], Tuple[Optional[float], Optional[float],
                                             Optional[float]]],
        *, sdr_status_provider: Optional[Callable[[], Dict[str, Any]]] = None,
        runtime_sources_provider: Optional[Callable[[], Dict[str, Any]]] = None,
        site_source: Union[str, Callable[[], str]] = "none",
) -> Callable[[], Dict[str, Any]]:
    """`/status`：站址 + SDR/GNSS 实时状态 + 缺项。

    ``sdr_status_provider`` 只提供 rtl_tcp/租约等配置；``runtime_sources_provider``
    提供桌面当前真实硬件快照。两者都有时实时字段覆盖配置字段，且不再返回
    ``dongle_probed``——``connected`` 才是连接事实。GNSS 只投影端口、定位、
    卫星/HDOP、天线与更新时间，绝不把经纬度/海拔带进状态信封。

    ``site_source`` 与 ``/panorama`` 同一严格三态（gnss/manual/none），
    写进 ``station.source_kind``；可传常量或每次现读的提供者——桌面运行中
    换来源时，手机端不能还在看启动那一刻的标签。
    """

    def provider() -> Dict[str, Any]:
        missing: List[str] = []
        station = None
        try:
            lat, lon, alt = station_provider()
        except Exception as exc:  # noqa: BLE001 - 状态失败要可见
            lat = lon = alt = None
            missing.append(f"station: {type(exc).__name__}: {exc}")
            # 原因已进 missing（客户端可见）；服务端再留一条便于按时间对齐排障。
            logger.debug("/status 站址读取失败: %s", exc)
        if lat is None or lon is None:
            if not missing:
                missing.append("station")
        else:
            station = {
                "lat_deg": float(lat),
                "lon_deg": float(lon),
                "alt_m": None if alt is None else float(alt),
                "source_kind": _resolve_site_source(site_source),
            }

        configured_sdr = None
        if sdr_status_provider is not None:
            try:
                raw = sdr_status_provider()
            except Exception as exc:  # noqa: BLE001
                # 配置态 SDR 取不到：missing 里已有「sdr: 异常」证据行，日志补同一份
                logger.debug("device_gateway 配置态 SDR 状态读取失败: %s", exc)
                missing.append(f"sdr: {type(exc).__name__}: {exc}")
            else:
                if raw is None:
                    pass
                elif isinstance(raw, dict):
                    configured_sdr = dict(raw)
                else:
                    missing.append("sdr: provider 必须返回对象")

        live_sdr = None
        gnss = None
        if runtime_sources_provider is None:
            missing.extend(["sdr.live", "gnss"])
        else:
            try:
                snapshot = runtime_sources_provider()
            except Exception as exc:  # noqa: BLE001
                # 运行时快照整体取不到 → sdr.live 与 gnss 同时记缺失（不许猜成「没插」）
                logger.debug("device_gateway 运行时快照读取失败（sdr.live/gnss 记缺失）: %s", exc)
                missing.extend([
                    f"sdr.live: {type(exc).__name__}: {exc}",
                    f"gnss: {type(exc).__name__}: {exc}",
                ])
            else:
                if not isinstance(snapshot, dict):
                    missing.extend([
                        "sdr.live: provider 必须返回对象",
                        "gnss: provider 必须返回对象",
                    ])
                else:
                    raw_sdr = snapshot.get("sdr")
                    if isinstance(raw_sdr, dict):
                        live_sdr = {
                            key: raw_sdr[key]
                            for key in (
                                "connected", "device", "stalled",
                                "last_read_reason", "last_update_utc",
                                "data_age_s", "reconnect", "reason",
                            )
                            if key in raw_sdr
                        }
                        reconnect = live_sdr.get("reconnect")
                        if isinstance(reconnect, dict):
                            live_sdr["reconnect"] = {
                                key: reconnect[key]
                                for key in (
                                    "enabled", "attempts", "max_attempts",
                                    "next_retry_in_s", "last_error",
                                    "stopped_reason", "source",
                                )
                                if key in reconnect
                            }
                    else:
                        missing.append("sdr.live: 快照缺 sdr 对象")

                    raw_gnss = snapshot.get("gnss")
                    if isinstance(raw_gnss, dict):
                        gnss = {
                            key: raw_gnss[key]
                            for key in (
                                "connected", "port", "fix", "satellites",
                                "hdop", "antenna", "last_update_utc",
                                "fix_age_s",
                                "time_source", "precision", "site_source",
                                "reason",
                                # 串口/重连原因：客户端据此把「未连接」细分成
                                # 「口开着但没数据」。缺省不写（不猜）。
                                "port_error",
                            )
                            if key in raw_gnss
                        }
                    else:
                        missing.append("gnss: 快照缺 gnss 对象")

        if live_sdr is not None:
            sdr = dict(configured_sdr or {})
            sdr.pop("dongle_probed", None)
            sdr.pop("reason", None)
            sdr.update(live_sdr)
        else:
            sdr = configured_sdr
            if sdr is None and "sdr" not in missing and not any(
                    item.startswith("sdr:") for item in missing):
                missing.append("sdr")

        return {
            "schema": STATUS_SCHEMA,
            "at_utc": _iso(_utc_now()),
            "authority": "desktop",
            "station": station,
            "sdr": sdr,
            "gnss": gnss,
            "missing": missing,
        }

    return provider


def build_desktop_spectrum_provider(
        frame_provider: Callable[[], Optional[Dict[str, Any]]],
        *, max_age_s: float = 5.0,
) -> Callable[[], Optional[Dict[str, Any]]]:
    """`/spectrum` 的默认实现：把桌面「当前一帧」幅度谱转成只读快照。

    ``frame_provider`` 返回 ``None``（未连接/已停止）或一个帧对象：

    ``center_freq_hz``、``sample_rate_hz``、``powers_db``（必填）；
    ``fft_size``、``source``、``captured_monotonic``（可选，最后一项目的是
    进程内单调时钟，用于算 ``age_s``/``stale``）。

    这里**不造数据**：没有帧就返回 ``None``（网关回 503），全为 NaN/非有限值
    也按没有帧处理；绝不把旧谱线说成实时。非有限 bin 输出 ``null``，
    消费端不得当 0 dB 处理。
    """
    import statistics

    def provider() -> Optional[Dict[str, Any]]:
        frame = frame_provider()
        if frame is None:
            return None
        if not isinstance(frame, dict):
            raise RuntimeError("频谱帧必须是对象或 None")
        try:
            center_hz = float(frame["center_freq_hz"])
            sample_hz = float(frame["sample_rate_hz"])
            raw_obj = frame.get("powers_db")
            # 不用 `raw_obj or []`：numpy 数组的真值判断会抛异常。
            raw = [] if raw_obj is None else list(raw_obj)
        except (KeyError, TypeError, ValueError) as exc:
            raise RuntimeError(f"频谱帧字段非法：{exc}") from exc
        if not (math.isfinite(center_hz) and math.isfinite(sample_hz)
                and sample_hz > 0.0):
            raise RuntimeError("频谱帧的中心频率/采样率非法")

        powers: List[Optional[float]] = []
        finite: List[Tuple[int, float]] = []
        for idx, value in enumerate(raw):
            try:
                val = float(value)
            except (TypeError, ValueError):
                powers.append(None)
                continue
            if not math.isfinite(val):
                powers.append(None)
                continue
            powers.append(round(val, 2))
            finite.append((idx, val))
        if not finite:
            return None

        bins = len(powers)
        peak_idx, peak_db = max(finite, key=lambda pair: pair[1])
        span = sample_hz
        step = span / bins
        freq_start = center_hz - span / 2.0
        age_s: Optional[float] = None
        stale: Optional[bool] = None
        captured = frame.get("captured_monotonic")
        if captured is not None:
            try:
                age_s = max(0.0, time.monotonic() - float(captured))
                stale = age_s > float(max_age_s)
            except (TypeError, ValueError):
                age_s = None
        return {
            "schema": SPECTRUM_SCHEMA,
            "at_utc": _iso(_utc_now()),
            "authority": "desktop",
            "readonly": True,
            "realtime": False,
            "source": str(frame.get("source") or "unknown"),
            "center_freq_hz": center_hz,
            "sample_rate_hz": sample_hz,
            "span_hz": span,
            "fft_size": int(frame.get("fft_size") or bins),
            "bins": bins,
            "freq_start_hz": freq_start,
            "freq_step_hz": step,
            "powers_db": powers,
            "finite_bins": len(finite),
            "peak_freq_hz": freq_start + (peak_idx + 0.5) * step,
            "peak_power_db": round(peak_db, 2),
            "noise_floor_db": round(statistics.median(
                [v for _, v in finite]), 2),
            "age_s": None if age_s is None else round(age_s, 3),
            "stale": stale,
            "note": ("只读快照：桌面某一帧的幅度谱（相对 dBFS），"
                     "不是实时流；不调谐、不写回。"),
        }

    return provider


def _main(argv: Optional[List[str]] = None) -> int:
    import argparse

    ap = argparse.ArgumentParser(description="MBDSDR 多设备网关（配对 + 只读）")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8771)
    ap.add_argument("--allow-lan", action="store_true",
                    help="允许绑私有网段地址（默认只绑回环）")
    ap.add_argument("--lat", type=float, default=None,
                    help="可选：权威端纬度（缺省读 ~/.mbdsdr/config.json）")
    ap.add_argument("--lon", type=float, default=None,
                    help="可选：权威端经度")
    ap.add_argument("--gnss-port", default=None,
                    help="可选：真实 GNSS 串口（如 COM3）；无 fix 时不回退默认站")
    ap.add_argument("--gnss-baud", type=int, default=9600,
                    help="GNSS 波特率，默认 9600")
    ap.add_argument("--allow-live", action="store_true",
                    help="允许 /panorama 现采网络数据（默认只读缓存快照）")
    ap.add_argument("--tle-file", default=None,
                    help="可选：本地 TLE 文件；提供则启用 GET /passes（离线 SGP4）")
    ap.add_argument("--rtl-tcp", default=None, metavar="HOST:PORT",
                    help="可选：rtl_tcp 地址；提供则允许头显申请 SDR 一次性授权")
    ap.add_argument("--operator-token", default=None,
                    help="可选：桌面 Agent 命令 token；缺省进程内生成")
    args = ap.parse_args(argv)
    gnss_runtime = None
    if args.gnss_port:
        try:
            gnss_runtime = build_serial_gnss_runtime(
                args.gnss_port, args.gnss_baud)
        except RuntimeError as exc:
            print(str(exc))
            return 2
        station_provider = gnss_runtime["station"]
        provider = build_station_panorama_provider(
            station_provider, allow_live=args.allow_live,
            site_note=f"GNSS {args.gnss_port}", site_source="gnss")
        status_site_source = "gnss"
    else:
        station_provider = None
        # 显式给了经纬度就是手填；只读配置文件时无法证明来源，保持 none。
        status_site_source = (
            "manual" if (args.lat is not None and args.lon is not None)
            else "none")
        provider = build_default_panorama_provider(
            lat=args.lat, lon=args.lon, allow_live=args.allow_live,
            site_source=status_site_source)
    passes_provider = None
    if args.tle_file:
        if station_provider is not None:
            passes_provider = build_station_passes_provider(
                args.tle_file, station_provider)
        else:
            la, lo = args.lat, args.lon
            if la is None or lo is None:
                from . import space_weather as sw
                la, lo = sw.default_station()
            if la is None or lo is None:
                print("启用 /passes 需要站址：请给 --lat/--lon、--gnss-port "
                      "或配置 ~/.mbdsdr/config.json")
                return 2
            passes_provider = build_tle_passes_provider(
                args.tle_file, lat=la, lon=lo)
    rtl_tcp_provider = None
    if args.rtl_tcp:
        raw_host, _, raw_port = str(args.rtl_tcp).rpartition(":")
        try:
            rtl_port = int(raw_port)
        except ValueError:
            rtl_port = 0
        rtl_host = raw_host.strip()
        if not rtl_host or not (1 <= rtl_port <= 65535):
            print(f"--rtl-tcp 必须是 HOST:PORT（1–65535），收到 {args.rtl_tcp!r}")
            return 2

        def _rtl_provider(host_fixed: str = rtl_host,
                          port_fixed: int = rtl_port
                          ) -> Tuple[str, int]:
            return host_fixed, port_fixed

        rtl_tcp_provider = _rtl_provider

    def _status_station():
        if station_provider is not None:
            return station_provider()
        la, lo = args.lat, args.lon
        if la is None or lo is None:
            from . import space_weather as sw
            la, lo = sw.default_station()
        return la, lo, None

    sdr_status_provider = None
    if rtl_tcp_provider is not None:
        def sdr_status_provider() -> Dict[str, Any]:
            host_v, port_v = rtl_tcp_provider()
            return {
                "rtl_tcp": {"host": host_v, "port": port_v},
                "dongle_probed": False,
                "reason": "仅配置了 rtl_tcp 地址，未探测 dongle",
            }

    status_provider = build_desktop_status_provider(
        _status_station,
        sdr_status_provider=sdr_status_provider,
        runtime_sources_provider=(
            None if gnss_runtime is None
            else gnss_runtime["runtime_sources_provider"]),
        site_source=status_site_source,
    )
    try:
        gw = DeviceGateway(host=args.host, port=args.port,
                           allow_lan=args.allow_lan,
                           panorama_provider=provider,
                           passes_provider=passes_provider,
                           status_provider=status_provider,
                           rtl_tcp_provider=rtl_tcp_provider,
                           command_operator_token=args.operator_token)
    except ValueError as exc:
        print(f"绑定被拒绝：{exc}")
        return 2
    url = gw.start()
    print(f"设备网关已启动：{url}")
    print(f"配对码：{gw.registry.code}（只给权威端看，不进 API 回执）")
    print("可用端点：GET /health、POST /pair、GET /roster、GET /panorama、"
          "GET /passes、GET /status、GET /spectrum、POST /pose、GET /poses、"
          "POST /sensor/imu、POST /sensor/pose、GET /sensors、POST /capture、"
          "GET /captures、GET /fuse、GET/POST /sdr/lease、POST /sdr/release；"
          "头显命令 POST /command、GET /command/next、POST /command/ack；"
          "没有直接写硬件端点。")
    print("头显命令：" + ("已配置 operator token" if args.operator_token
                        else "进程内生成（Agent 读 gw.command_operator_token）"))
    print("频谱快照：CLI 无实时频谱帧，/spectrum 回 503；"
          "桌面 UI 启动网关且 SDR 在收时可读。")
    print("全景数据：" + ("允许联网现采" if args.allow_live
                        else "只读 15 分钟内缓存快照（--allow-live 可现采）"))
    print("过境数据：" + (f"本地 TLE 离线 SGP4（{args.tle_file}）"
                        if args.tle_file else "未启用（给 --tle-file 开启 /passes）"))
    print("SDR 授权：" + (f"可签发给 headset（rtl_tcp {args.rtl_tcp}，"
                          f"独占 {DEFAULT_SDR_LEASE_TTL_S:g}s）"
                        if args.rtl_tcp
                        else "未启用（给 --rtl-tcp HOST:PORT 开启 /sdr/lease）"))
    print("Ctrl+C 结束。")
    try:
        while True:
            time.sleep(1.0)
    except KeyboardInterrupt:
        pass
    finally:
        gw.stop()
        if gnss_runtime is not None:
            gnss_runtime["reader"].stop()
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(_main())
