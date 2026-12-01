# SPDX-License-Identifier: MIT
"""多设备网关（M2 内核）：配对角色的**只读**端点 + 位姿上报。

它解决什么
==========
用户要「两台手机挂望远镜、手机/电脑/头显同时互联」。在把任何东西暴露到
局域网之前，先把三件事做成可测的内核：

1. **配对**：权威端生成 6 位一次性配对码；设备用码换自己的 token；
   token 只在内存里，带 TTL，可吊销。
2. **角色**：`lens`（镜头粗指向）/ `eyepiece`（目镜认星）/ `handheld`（手持只读）
   / `headset`（空间化只读）。角色不符就拒绝对应动作。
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

安全边界（与 `web_bridge_host.py` 的本地桥分开）
================================================
* 默认只绑回环；绑非回环必须显式 ``allow_lan=True``，且只允许私有网段
  （拒绝公网地址与 ``0.0.0.0``/``::`` 通配）。
* 所有局域网端点都要 ``Authorization: Bearer <token>``；只有 `/health` 与
  `/pair` 免 token。
* 配对失败 5 次/60 秒即锁 60 秒，防 6 位码被无限试。
* 无 CORS 头；不带 cookie；不把 token 写日志。
* 本文档不宣称「已实现多机互联」：头显接入、桌面接线与真实局域网鉴权
  仍待后续（见 `.trae/specs/multi-device-interconnect/`）。
"""
from __future__ import annotations

import base64
import binascii
import copy
import hashlib
import hmac
import inspect
import ipaddress
import json
import math
import os
import re
import secrets
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable, Dict, List, Mapping, Optional, Tuple
from urllib.parse import parse_qs, urlparse

__all__ = [
    "ROLES",
    "POSE_ROLES",
    "CAPTURE_SCHEMA",
    "SDR_LEASE_SCHEMA",
    "SDR_LEASE_SCHEMA_V2",
    "SDR_LEASE_ROLES",
    "SPECTRUM_SCHEMA",
    "Device",
    "PairingRegistry",
    "SdrLeaseRegistry",
    "DeviceGateway",
    "build_default_panorama_provider",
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


class PassesQueryError(ValueError):
    """`/passes` 查询参数非法（HTTP 400）；与「服务端 TLE 坏了」（500）区分。"""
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
    if direction not in ("front", "back", "external"):
        return None, "capture.camera.lens_direction 必须是 front/back/external"
    lens_type = camera.get("lens_type")
    if lens_type not in ("wide", "telephoto", "ultraWide", "unknown"):
        return None, "capture.camera.lens_type 必须是 wide/telephoto/ultraWide/unknown"
    orientation = camera.get("sensor_orientation_deg")
    if (isinstance(orientation, bool) or not isinstance(orientation, int)
            or orientation not in (0, 90, 180, 270)):
        return None, "capture.camera.sensor_orientation_deg 必须是 0/90/180/270"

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
            "sensor_orientation_deg": int(orientation),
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


def _callable_accepts_params(fn: Optional[Callable[..., Any]]) -> bool:
    """判断 provider 是否接受至少一个位置/关键字参数（用于兼容旧无参接口）。"""
    if fn is None:
        return False
    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):
        return False
    for param in sig.parameters.values():
        if param.kind in (param.VAR_POSITIONAL, param.VAR_KEYWORD):
            return True
        if param.kind in (param.POSITIONAL_ONLY, param.POSITIONAL_OR_KEYWORD,
                          param.KEYWORD_ONLY):
            return True
    return False


class DeviceGateway:
    """局域网设备网关：配对 + 角色只读 + 位姿。socket 与路由解耦，便于单测。"""

    def __init__(self, *, host: str = "127.0.0.1", port: int = 0,
                 allow_lan: bool = False,
                 registry: Optional[PairingRegistry] = None,
                 panorama_provider: Optional[Callable[[], Dict[str, Any]]] = None,
                 passes_provider: Optional[Callable[[], Dict[str, Any]]] = None,
                 status_provider: Optional[Callable[[], Dict[str, Any]]] = None,
                 spectrum_provider: Optional[
                     Callable[[], Optional[Dict[str, Any]]]] = None,
                 sdr_lease: Optional[SdrLeaseRegistry] = None,
                 rtl_tcp_provider: Optional[Callable[[], Tuple[str, int]]] = None,
                 desktop_sdr_busy: Optional[Callable[[], bool]] = None,
                 sdr_arbitration_lock: Optional[threading.RLock] = None,
                 allow_live: bool = False):
        self.host = _validate_bind(host, allow_lan)
        self.port = int(port)
        self.allow_lan = bool(allow_lan)
        self.registry = registry or PairingRegistry()
        self._panorama_provider = panorama_provider
        self._passes_provider = passes_provider
        #: `/passes` provider 是否接受查询参数（分页/窗口覆盖）。旧的无参
        #: lambda 仍按原样调用，不破坏既有测试与桌面接线。
        self._passes_takes_params = _callable_accepts_params(passes_provider)
        self._status_provider = status_provider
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
        self._poses: Dict[str, Dict[str, Any]] = {}
        self._poses_lock = threading.Lock()
        #: 相机观测帧字节（帧 id → {device_id, mime, bytes}），有界 FIFO。
        #: `/poses` 只回元数据；原图走 `GET /captures/<frame_id>`。
        self._captures: Dict[str, Dict[str, Any]] = {}
        self._captures_lock = threading.Lock()
        self._server: Optional[ThreadingHTTPServer] = None
        self._thread: Optional[threading.Thread] = None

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
        with self._captures_lock:
            self._captures[capture["frame_id"]] = {
                "device_id": device_id,
                "mime": image.get("mime"),
                "bytes": raw,
            }
            while len(self._captures) > _CAPTURES_LIMIT:
                oldest = next(iter(self._captures))
                self._captures.pop(oldest, None)

    def capture_frame(self, frame_id: str) -> Optional[Dict[str, Any]]:
        """按帧 id 取回捕获（含 `mime`/`bytes`/`device_id`）；没有就是 None。"""
        with self._captures_lock:
            row = self._captures.get(str(frame_id))
            return None if row is None else dict(row)

    def recent_poses(self) -> List[Dict[str, Any]]:
        with self._poses_lock:
            rows = list(self._poses.values())
        rows.sort(key=lambda r: (r["role"], r["source"]))
        return [dict(r) for r in rows]

    def fuse_now(self, now_utc: Optional[float] = None) -> Dict[str, Any]:
        """把 lens/eyepiece 的最近位姿喂给 `fuse_poses`，输出融合信封。

        与 `sky_pose_fuse` 工具共用同一份纯数值融合内核：精度加权、逐条
        报告丢弃原因；不可用时 `valid=False` 且朝向字段全为 None，
        绝不返回猜测朝向。默认陈旧阈值沿用 `fuse_poses` 的 2 s。
        """
        from .sky_pointing import PoseObservation, fuse_poses

        now = time.time() if now_utc is None else float(now_utc)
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

    # ------------------------------------------------------------------ 路由
    def dispatch(self, method: str, path: str, body: bytes = b"",
                 headers: Optional[Dict[str, str]] = None
                 ) -> Tuple[int, bytes, str]:
        parsed_path = urlparse(path)
        route = parsed_path.path
        query = parse_qs(parsed_path.query, keep_blank_values=True)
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

        device = self.registry.authorize(_bearer(hs))
        if device is None:
            return 401, self._json({
                "ok": False, "error": "unauthorized",
                "reason": "缺少或无效的设备 token；先用配对码 POST /pair",
            }), "application/json"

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
                if self._passes_takes_params:
                    data = self._passes_provider(query)
                else:
                    data = self._passes_provider()
            except PassesQueryError as exc:
                return 400, self._json({
                    "ok": False, "error": "bad_passes_args",
                    "reason": str(exc),
                }), "application/json"
            except Exception as exc:  # noqa: BLE001 - 失败要可见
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
        except Exception:  # noqa: BLE001 - 配置失败按「未配置」处理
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
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self):  # noqa: N802
                self._handle("GET")

            def do_POST(self):  # noqa: N802
                self._handle("POST")

        self._server = ThreadingHTTPServer((self.host, self.port), Handler)
        self.port = int(self._server.server_address[1])
        self._thread = threading.Thread(target=self._server.serve_forever,
                                        daemon=True)
        self._thread.start()
        return f"http://{self.host}:{self.port}/"

    def stop(self) -> None:
        server = self._server
        self._server = None
        if server is not None:
            server.shutdown()
            server.server_close()
        if self._thread is not None:
            self._thread.join(timeout=1.5)
            self._thread = None


def _panorama_now(lat: float, lon: float, alt_m: Optional[float],
                  allow_live: bool, *, site_note: str) -> Dict[str, Any]:
    """按给定站址构造一次全景（时钟/时基在这里统一处理）。"""
    from datetime import datetime, timezone

    from .new_spacetime import get_time_engine, utc_to_jd
    from .sky_tools import build_panorama

    try:
        jd = float(get_time_engine().tick())
        time_source = "time_engine"
    except Exception:
        jd = utc_to_jd(datetime.now(timezone.utc))
        time_source = "wall_clock"
    return build_panorama(
        float(lat), float(lon), jd=jd, allow_live=allow_live,
        time_source=time_source, site_note=site_note, alt_m=alt_m)


def build_station_panorama_provider(
        station_provider: Callable[[], Tuple[Optional[float], Optional[float],
                                             Optional[float]]],
        *, allow_live: bool = False,
        site_note: str = "设备网关（权威端）"
) -> Callable[[], Dict[str, Any]]:
    """每次调用都重新取站址：桌面换站/GNSS fix 后立刻反映到 `/panorama`。

    ``station_provider`` 返回 ``(lat, lon, alt_m)``；缺经纬度即抛错（500 带原因），
    不拿示例站或上一次的坐标顶替。
    """

    def provider() -> Dict[str, Any]:
        la, lo, alt = station_provider()
        if la is None or lo is None:
            raise RuntimeError(
                "权威端未配置站址：先设置观测位置（GNSS/手填）后再取全景")
        return _panorama_now(la, lo, alt, allow_live, site_note=site_note)

    return provider


def build_default_panorama_provider(
        *, lat: Optional[float] = None, lon: Optional[float] = None,
        allow_live: bool = False) -> Callable[[], Dict[str, Any]]:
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

    return build_station_panorama_provider(station, allow_live=allow_live)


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


def _pass_downlink(name: str) -> Dict[str, Any]:
    """按卫星名查公开下行频点；查不到就三项 null，不猜最近频点。"""
    try:
        from .sat_links import find_tuning_for
        found = find_tuning_for(name) or {}
        link = found.get("downlink") or {}
        freq = link.get("freq_hz")
        if isinstance(freq, (int, float)) and math.isfinite(float(freq)) \
                and 1e5 <= float(freq) <= 1e11:
            return {
                "downlink_hz": float(freq),
                "downlink_mode": link.get("mode"),
                "downlink_note": link.get("note"),
            }
    except (ImportError, OSError, ValueError, TypeError, KeyError):
        pass
    return {"downlink_hz": None, "downlink_mode": None, "downlink_note": None}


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


def _passes_now_unix() -> float:
    """`/passes` 缺省起始时刻：与过境内核同一条时钟（模拟时刻优先）。"""
    try:
        from .new_spacetime import get_time_engine
        return float(get_time_engine().now_unix())
    except Exception:  # noqa: BLE001 - 时钟不可用时退回墙钟，不伪造时间
        return float(time.time())


def _passes_param_float(params: Mapping[str, Any], name: str,
                        default: Optional[float]) -> Optional[float]:
    """读取查询参数里的浮点数；空值回默认，非数值/NaN/inf 抛 ValueError。

    ``parse_qs`` 把重复参数收成列表，这里取最后一个，语义与「后写覆盖」一致。
    """
    raw = params.get(name)
    if isinstance(raw, (list, tuple)):
        raw = raw[-1] if raw else None
    if raw is None or raw == "":
        return default
    try:
        value = float(raw)
    except (TypeError, ValueError):
        raise PassesQueryError(f"{name} 必须是数字，收到 {raw!r}") from None
    if not math.isfinite(value):
        raise PassesQueryError(f"{name} 必须是有限数，收到 {raw!r}")
    return value


def _resolve_passes_request(
        params: Optional[Mapping[str, Any]], *,
        default_hours: float, default_min_alt: float,
        cfg, now_unix: Optional[Callable[[], float]] = None
) -> Dict[str, Any]:
    """把 `/passes` 查询参数合并成一次计算请求（含分页起始时刻）。"""
    from .sat_passes import clamp_pass_window_hours

    p = params or {}
    hours_raw = _passes_param_float(p, "hours", default_hours)
    min_alt_raw = _passes_param_float(p, "min_alt", default_min_alt)
    try:
        hours_v, min_alt_v = _validate_passes_args(hours_raw, min_alt_raw)
    except ValueError as exc:
        raise PassesQueryError(str(exc)) from exc
    # 与内核同一硬上界（1–72 h），不让查询参数绕过 clamp。
    hours_v = clamp_pass_window_hours(hours_v)

    start_raw = _passes_param_float(p, "start_unix", None)
    if start_raw is None:
        # 无显式游标时按时间桶取整：同一 TTL 内的轮询落在同一个键上，能命中缓存。
        now = float((now_unix or _passes_now_unix)())
        start = math.floor(now / cfg.start_bucket_s) * cfg.start_bucket_s
        explicit_start = False
    else:
        start = float(start_raw)
        explicit_start = True
    return {
        "hours": float(hours_v),
        "min_alt": float(min_alt_v),
        "start_unix": float(start),
        "explicit_start": bool(explicit_start),
    }


def _passes_cache_key(tle_fp: Tuple[Any, ...], *, lat: float, lon: float,
                      alt_m: float, request: Mapping[str, Any],
                      max_sats: Optional[int], cfg) -> Tuple[Any, ...]:
    """缓存键 = TLE 指纹 + 站址 + 时间窗/门限 + 分页与轨迹阈值 + schema 版本。

    站址按 5 位小数（≈1 m）取整，避免浮点尾差导致「同一站」永不命中；
    显式游标按毫秒取整，保证翻页参数可复现。
    """
    return (
        PASSES_SCHEMA,
        tle_fp,
        round(float(lat), 5),
        round(float(lon), 5),
        round(float(alt_m), 1),
        round(float(request["start_unix"]), 3),
        round(float(request["hours"]), 4),
        round(float(request["min_alt"]), 4),
        max_sats,
        round(float(cfg.page_hours), 4),
        int(cfg.max_items),
        int(cfg.max_track_points),
    )


def _tle_fingerprint(tle_file: str) -> Tuple[Any, ...]:
    """TLE 文件指纹：路径 + mtime_ns + size。内容一变，旧缓存键自然失效。"""
    path = os.path.abspath(tle_file)
    try:
        st = os.stat(path)
        return (path, int(st.st_mtime_ns), int(st.st_size))
    except OSError:
        return (path, None, None)


class PassesCache:
    """`/passes` 短时效缓存：TTL + 有界 LRU，时钟可注入（测试用假时钟）。

    失效策略：
    * TTL 到期（默认 45 s，配置项 ``cache_ttl_s``）；
    * TLE 文件指纹变化（键里带 mtime_ns/size，旧键不再被命中）；
    * 条目数超过 ``cache_max_entries`` 时淘汰最久未用；
    * ``clear()`` 显式清空（站址/GNSS 大跳变时调用方也可直接换 provider）。
    """

    def __init__(self, *, ttl_s: float = 45.0, max_entries: int = 16,
                 clock: Callable[[], float] = time.monotonic):
        self.ttl_s = float(ttl_s)
        self.max_entries = int(max_entries)
        self._clock = clock
        self._rows: "OrderedDict[Tuple[Any, ...], Tuple[float, Dict[str, Any]]]" = \
            OrderedDict()
        self._lock = threading.Lock()
        self.hits = 0
        self.misses = 0

    def get(self, key: Tuple[Any, ...]) -> Optional[Dict[str, Any]]:
        now = self._clock()
        with self._lock:
            row = self._rows.get(key)
            if row is None:
                self.misses += 1
                return None
            stored_at, payload = row
            if self.ttl_s >= 0 and now - stored_at > self.ttl_s:
                self._rows.pop(key, None)
                self.misses += 1
                return None
            self._rows.move_to_end(key)
            self.hits += 1
            return copy.deepcopy(payload)

    def put(self, key: Tuple[Any, ...], payload: Dict[str, Any]) -> None:
        with self._lock:
            self._rows[key] = (self._clock(), copy.deepcopy(payload))
            self._rows.move_to_end(key)
            while len(self._rows) > self.max_entries:
                self._rows.popitem(last=False)

    def clear(self) -> None:
        with self._lock:
            self._rows.clear()


def _compute_passes_payload(
        tle_file: str, *, lat: float, lon: float, alt_m: float,
        hours_v: float, min_alt_v: float,
        max_sats: Optional[int],
        start_unix: Optional[float] = None,
        page_hours: float = 2.0,
        max_items: int = 120,
        max_track_points: int = 160,
        budget_s: float = 4.5,
        include_in_progress: bool = True,
        clock: Callable[[], float] = time.monotonic) -> Dict[str, Any]:
    """读本地 TLE 现算 SGP4 并序列化（`/passes` 的单一实现）。

    单次调用只计算**一页**：``page_hours`` 决定时间跨度，``max_items`` /
    ``max_track_points`` 决定响应体，``budget_s`` 是墙钟软预算（卫星粒度 +
    过境粒度检查）。超出任一项都置 ``truncated`` 并给出 ``next`` 游标，
    保证任何查询都在 HTTP 超时前返回。

    ``include_in_progress``：是否返回「请求时刻已在地平线上」的过境。
    首帧取 True（它们仍在可追窗口内）；用 ``next`` 翻页时取 False，
    避免把同一批「已升起」过境在每页边界重复返回。
    """
    from .sat_passes import (PASS_TRACK_MAX_STEP_DEG, GroundStation,
                             clamp_pass_window_hours, predict_upcoming_passes,
                             sample_pass_track)

    with open(tle_file, "r", encoding="utf-8", errors="replace") as fh:
        groups = parse_tle_groups(fh.read())
    if not groups:
        raise ValueError(f"TLE 文件里没有可解析的 TLE：{tle_file}")

    requested_hours = clamp_pass_window_hours(hours_v)
    page_h = min(float(requested_hours), max(0.1, float(page_hours)))
    start = float(_passes_now_unix() if start_unix is None else start_unix)
    deadline = clock() + float(budget_s)

    station = GroundStation(float(lat), float(lon), float(alt_m))
    incomplete: Dict[str, Any] = {}
    entries = predict_upcoming_passes(
        groups, station, hours=page_h, min_alt=min_alt_v,
        max_sats=max_sats, start_unix=start,
        deadline_monotonic=deadline, incomplete=incomplete)

    if not include_in_progress:
        # predict_passes 会把「窗口起点已在地平线上」的过境 rise 钉在起点；
        # 翻页时剔除它们，防止每页边界重复返回同一批过境。
        entries = [item for item in entries
                   if item["pass"].rise_time.utc_datetime().timestamp()
                   > start + 1e-6]

    passes: List[Dict[str, Any]] = []
    cut_index: Optional[int] = None
    budget_hit = False
    for idx, item in enumerate(entries):
        if len(passes) >= int(max_items):
            cut_index = idx
            break
        row = _pass_to_dict(item["pass"])
        # 连续指向的采样轨：与过境预报同一条 SGP4/站心变换；失败给空表，
        # 头显退回「只对 AOS」，不补点、不外推。
        # 按角步长自适应采样（而非固定 24 点）：过顶自动加密，低仰角稀疏；
        # 整秒时间戳避免 App 侧 Long 截断的时标误差。
        # 预算用尽后不再采样轨迹（只给空表），但仍返回过境元数据——宁可
        # 少一条曲线，也不把这一页的过境悄悄丢掉、让翻页游标无路可走。
        if budget_hit or clock() >= deadline:
            budget_hit = True
            row["track"] = []
        else:
            try:
                row["track"] = sample_pass_track(
                    item["tle_lines"], station, item["pass"],
                    max_step_deg=PASS_TRACK_MAX_STEP_DEG,
                    freq_hz=row.get("downlink_hz"),
                    max_points=int(max_track_points))
            except Exception:
                row["track"] = []
        passes.append(row)
    passes.sort(key=lambda item: item["rise_unix"])

    page_end = start + page_h * 3600.0
    requested_end = start + requested_hours * 3600.0
    truncated = False
    next_info: Optional[Dict[str, Any]] = None
    if cut_index is not None:
        truncated = True
        # entries 已按 AOS 升序：被截断处是完整时间前缀，下一页从它的 AOS
        # 重新开始即可。病态目录里整页过境可能同一秒起飞（窗口起点已升起），
        # 至少推进 1 s，保证翻页不会原地踏步。
        cut_rise = entries[cut_index]["pass"].rise_time.utc_datetime().timestamp()
        next_start = max(float(cut_rise), start + 1.0)
    elif page_end < requested_end - 1e-6:
        truncated = True
        next_start = page_end + 1.0      # +1 s：避开边界那条过境被两页重复返回
    else:
        next_start = requested_end
    if truncated:
        # 游标里的 hours 是「到原请求窗口末尾还剩多少」，不是单页长度：
        # 客户端原样回灌即可继续向后翻，不会在第二页把剩余窗口截掉。
        remaining_h = max(0.0, (requested_end - next_start) / 3600.0)
        if remaining_h <= 1e-9:
            truncated = False
        else:
            next_info = {
                "start_unix": round(next_start, 3),
                "hours": round(remaining_h, 4),
                "min_alt_deg": float(min_alt_v),
            }

    payload = {
        "schema": PASSES_SCHEMA,
        "source": "sgp4",
        "count": len(passes),
        "hours": float(requested_hours),
        "min_alt_deg": float(min_alt_v),
        "station": {"lat_deg": float(lat), "lon_deg": float(lon),
                    "alt_m": float(alt_m)},
        "window_start_unix": float(start),
        "window_hours": float(page_h),
        "truncated": bool(truncated),
        "next": next_info,
        "passes": passes,
    }
    # 目录大到一页都算不完时，明确告诉消费端本页不完整（仍保证时间上界）。
    if incomplete.get("stopped"):
        payload["incomplete"] = True
    return payload


def _validate_passes_args(hours: float, min_alt: float) -> Tuple[float, float]:
    hours_v = float(hours)
    min_alt_v = float(min_alt)
    if not math.isfinite(hours_v) or hours_v <= 0.0:
        raise ValueError(f"hours 必须是 > 0 的有限数，收到 {hours!r}")
    if not math.isfinite(min_alt_v) or not (0.0 <= min_alt_v < 90.0):
        raise ValueError(f"min_alt 必须在 [0, 90) 度，收到 {min_alt!r}")
    return hours_v, min_alt_v


def _build_passes_provider(
        tle_file: str,
        station_provider: Callable[[], Tuple[Optional[float], Optional[float],
                                             Optional[float]]],
        *, hours: float, min_alt: float, max_sats: Optional[int],
        config, clock: Callable[[], float],
        now_unix: Callable[[], float]) -> Callable[..., Dict[str, Any]]:
    """固定站/动态站共用的 provider：参数解析 → 缓存 → 单页计算。"""
    hours_v, min_alt_v = _validate_passes_args(hours, min_alt)
    cache = PassesCache(ttl_s=config.cache_ttl_s,
                        max_entries=config.cache_max_entries, clock=clock)

    def provider(params: Optional[Mapping[str, Any]] = None) -> Dict[str, Any]:
        la, lo, alt = station_provider()
        if la is None or lo is None:
            raise RuntimeError(
                "权威端未配置站址：先设置观测位置（GNSS/手填）后再取过境")
        lat, lon, alt_m = float(la), float(lo), float(alt or 0.0)
        request = _resolve_passes_request(
            params, default_hours=hours_v, default_min_alt=min_alt_v,
            cfg=config, now_unix=now_unix)
        key = _passes_cache_key(
            _tle_fingerprint(tle_file), lat=lat, lon=lon, alt_m=alt_m,
            request=request, max_sats=max_sats, cfg=config)
        hit = cache.get(key)
        if hit is not None:
            hit["cached"] = True
            return hit
        payload = _compute_passes_payload(
            tle_file, lat=lat, lon=lon, alt_m=alt_m,
            hours_v=request["hours"], min_alt_v=request["min_alt"],
            max_sats=max_sats, start_unix=request["start_unix"],
            page_hours=config.page_hours, max_items=config.max_items,
            max_track_points=config.max_track_points,
            budget_s=config.compute_budget_s,
            include_in_progress=not request["explicit_start"])
        payload["cached"] = False
        cache.put(key, payload)
        return payload

    provider.cache = cache          # 测试/运维可读命中计数
    provider.config = config
    return provider


def build_tle_passes_provider(
        tle_file: str, *, lat: float, lon: float, alt_m: float = 0.0,
        hours: float = 24.0, min_alt: float = 10.0,
        max_sats: Optional[int] = None,
        config=None,
        clock: Callable[[], float] = time.monotonic,
        now_unix: Optional[Callable[[], float]] = None,
) -> Callable[..., Dict[str, Any]]:
    """用本地 TLE 文件构造 `/passes` provider（不联网，站址固定）。

    每次请求读 TLE 指纹并查短时效缓存；未命中才现算一页。用户换了 TLE
    文件内容（mtime/size 变）或缓存过期后，下一次请求自动重算。
    文件缺失/无有效 TLE 都抛错（网关回 500 带原因），返回空列表也不伪造。

    ``provider(params)`` 接受可选查询参数（``hours``/``min_alt``/
    ``start_unix``）；不传时用构造默认值。阈值全部来自
    :class:`mbdsdr_ai.sat_passes.PassesPageConfig`，不在这里另写常量。
    """
    if config is None:
        from .sat_passes import PassesPageConfig
        config = PassesPageConfig()
    hours_v, min_alt_v = _validate_passes_args(hours, min_alt)

    def _station():
        return lat, lon, alt_m

    return _build_passes_provider(
        tle_file, _station, hours=hours_v, min_alt=min_alt_v,
        max_sats=max_sats, config=config, clock=clock,
        now_unix=now_unix or _passes_now_unix)


def build_station_passes_provider(
        tle_file: str,
        station_provider: Callable[[], Tuple[Optional[float], Optional[float],
                                             Optional[float]]],
        *, hours: float = 24.0, min_alt: float = 10.0,
        max_sats: Optional[int] = None,
        config=None,
        clock: Callable[[], float] = time.monotonic,
        now_unix: Optional[Callable[[], float]] = None,
) -> Callable[..., Dict[str, Any]]:
    """同 [build_tle_passes_provider]，但**每次调用重取站址**（桌面权威端用）。

    桌面换站/GNSS fix 后 `/passes` 立刻用新坐标；缺站址抛 RuntimeError
    （网关回 500 带原因），不拿示例站或旧坐标顶替。缓存键带站址，
    换站不会误命中旧坐标的结果。
    """
    if config is None:
        from .sat_passes import PassesPageConfig
        config = PassesPageConfig()
    hours_v, min_alt_v = _validate_passes_args(hours, min_alt)

    def _station():
        return station_provider()

    return _build_passes_provider(
        tle_file, _station, hours=hours_v, min_alt=min_alt_v,
        max_sats=max_sats, config=config, clock=clock,
        now_unix=now_unix or _passes_now_unix)


def build_desktop_status_provider(
        station_provider: Callable[[], Tuple[Optional[float], Optional[float],
                                             Optional[float]]],
        *, sdr_status_provider: Optional[Callable[[], Dict[str, Any]]] = None,
        runtime_sources_provider: Optional[Callable[[], Dict[str, Any]]] = None,
) -> Callable[[], Dict[str, Any]]:
    """`/status`：站址 + SDR/GNSS 实时状态 + 缺项。

    ``sdr_status_provider`` 只提供 rtl_tcp/租约等配置；``runtime_sources_provider``
    提供桌面当前真实硬件快照。两者都有时实时字段覆盖配置字段，且不再返回
    ``dongle_probed``——``connected`` 才是连接事实。GNSS 只投影端口、定位、
    卫星/HDOP、天线与更新时间，绝不把经纬度/海拔带进状态信封。
    """

    def provider() -> Dict[str, Any]:
        missing: List[str] = []
        station = None
        try:
            lat, lon, alt = station_provider()
        except Exception as exc:  # noqa: BLE001 - 状态失败要可见
            lat = lon = alt = None
            missing.append(f"station: {type(exc).__name__}: {exc}")
        if lat is None or lon is None:
            if not missing:
                missing.append("station")
        else:
            station = {
                "lat_deg": float(lat),
                "lon_deg": float(lon),
                "alt_m": None if alt is None else float(alt),
            }

        configured_sdr = None
        if sdr_status_provider is not None:
            try:
                raw = sdr_status_provider()
            except Exception as exc:  # noqa: BLE001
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
                                "reconnect", "reason",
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
                                "time_source", "precision", "site_source",
                                "reason",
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


def _passes_config_from_args(args) -> Any:
    """把网关 CLI 的 `/passes` 阈值覆盖合并进 :class:`PassesPageConfig`。"""
    from .sat_passes import PassesPageConfig

    overrides = {
        "cache_ttl_s": args.passes_cache_ttl,
        "page_hours": args.passes_page_hours,
        "max_items": args.passes_max_items,
        "max_track_points": args.passes_max_track_points,
        "compute_budget_s": args.passes_budget_s,
    }
    kwargs = {k: v for k, v in overrides.items() if v is not None}
    return PassesPageConfig(**kwargs)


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
    ap.add_argument("--allow-live", action="store_true",
                    help="允许 /panorama 现采网络数据（默认只读缓存快照）")
    ap.add_argument("--tle-file", default=None,
                    help="可选：本地 TLE 文件；提供则启用 GET /passes（离线 SGP4）")
    ap.add_argument("--passes-cache-ttl", type=float, default=None,
                    metavar="S", help="过境缓存 TTL 秒（默认 45，建议 30–60）")
    ap.add_argument("--passes-page-hours", type=float, default=None,
                    metavar="H", help="单页时间跨度小时（默认 2）")
    ap.add_argument("--passes-max-items", type=int, default=None,
                    help="单页最多过境条数（默认 120）")
    ap.add_argument("--passes-max-track-points", type=int, default=None,
                    help="单条轨迹点上限（默认 160）")
    ap.add_argument("--passes-budget-s", type=float, default=None,
                    metavar="S", help="单页计算软预算秒（默认 4.5）")
    ap.add_argument("--rtl-tcp", default=None, metavar="HOST:PORT",
                    help="可选：rtl_tcp 地址；提供则允许头显申请 SDR 一次性授权")
    args = ap.parse_args(argv)
    provider = build_default_panorama_provider(
        lat=args.lat, lon=args.lon, allow_live=args.allow_live)
    passes_provider = None
    if args.tle_file:
        la, lo = args.lat, args.lon
        if la is None or lo is None:
            from . import space_weather as sw
            la, lo = sw.default_station()
        if la is None or lo is None:
            print("启用 /passes 需要站址：请给 --lat/--lon 或配置 "
                  "~/.mbdsdr/config.json")
            return 2
        passes_provider = build_tle_passes_provider(
            args.tle_file, lat=la, lon=lo, config=_passes_config_from_args(args))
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
        _status_station, sdr_status_provider=sdr_status_provider)
    try:
        gw = DeviceGateway(host=args.host, port=args.port,
                           allow_lan=args.allow_lan,
                           panorama_provider=provider,
                           passes_provider=passes_provider,
                           status_provider=status_provider,
                           rtl_tcp_provider=rtl_tcp_provider)
    except ValueError as exc:
        print(f"绑定被拒绝：{exc}")
        return 2
    url = gw.start()
    print(f"设备网关已启动：{url}")
    print(f"配对码：{gw.registry.code}（只给权威端看，不进 API 回执）")
    print("可用端点：GET /health、POST /pair、GET /roster、GET /panorama、"
          "GET /passes、GET /status、GET /spectrum、POST /pose、GET /poses、"
          "GET /fuse、GET/POST /sdr/lease、POST /sdr/release；没有写硬件端点。")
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
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(_main())
