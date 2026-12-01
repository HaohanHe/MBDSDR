# SPDX-License-Identifier: MIT
"""观测站角色策略：角色决定「能不能报位姿、给多大融合权重、信不信」。

为什么单独一层
==============
「一张桌子就是一座观测站」里，手机可能被绑到望远镜上、天线上，也可能只是
手持/拿在手里。角色不是 UI 标签，而是融合前的硬件事实：它决定

* 是否允许上报位姿（执行器身份）；
* 自报精度要按什么下限/上限体检（信不信）；
* 进入 `fuse_poses` 时乘多大的权重（1/accuracy² 的系数）。

缺角色/旧版客户端不能默认成「镜头」，否则会把不可信的朝向当精密测量。
这里的口径是：**缺角色 → `unspecified`，姿态能力关闭、权重 0、标记 degraded**；
未知角色同理。调用方必须把 `degraded`/`reason` 如实透传，不得静默补成已知角色。

本模块是纯函数/纯数据，不导入网关、不碰硬件，便于手机/桌面/测试共用同一口径。
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Dict, Optional, Tuple

__all__ = [
    "UNSPECIFIED_ROLE",
    "ROLES",
    "POSE_ROLES",
    "RoleProfile",
    "profile_for",
    "effective_accuracy",
    "role_policy_summary",
]

#: 缺省/旧版客户端没有角色时的占位。不是可配对角色，只在降级路径出现。
UNSPECIFIED_ROLE = "unspecified"

#: 正常可配对角色（与网关 `/health` 的 roles 一致）。
ROLES = (
    "lens",
    "eyepiece",
    "telescope-mount",
    "antenna-mount",
    "handheld",
    "headset",
)

#: 允许上报位姿的角色（执行器/指向器）。
POSE_ROLES = ("lens", "eyepiece", "telescope-mount", "antenna-mount")

#: 能直连 SDR 租约的角色仍只有头显。
SDR_LEASE_ROLES = ("headset",)


@dataclass(frozen=True)
class RoleProfile:
    """一个角色的能力与信任口径（不可变，直接进回执）。"""

    role: str
    label: str
    pose: bool
    fusion_weight: float
    trust: str
    mount: str
    max_trusted_accuracy_deg: float
    accuracy_floor_deg: float
    identification: bool = False
    degraded: bool = False
    reason: str = ""

    def public(self) -> Dict[str, Any]:
        return {
            "role": self.role,
            "label": self.label,
            "pose": self.pose,
            "fusion_weight": self.fusion_weight,
            "trust": self.trust,
            "mount": self.mount,
            "max_trusted_accuracy_deg": self.max_trusted_accuracy_deg,
            "accuracy_floor_deg": self.accuracy_floor_deg,
            "identification": self.identification,
            "degraded": self.degraded,
            "reason": self.reason,
        }


_PROFILES: Dict[str, RoleProfile] = {
    # 镜头机：拿在手上粗指向，精度自报通常 2~10°，权重低于刚性夹具。
    "lens": RoleProfile(
        role="lens", label="镜头粗指向", pose=True, fusion_weight=0.8,
        trust="coarse", mount="handheld", max_trusted_accuracy_deg=10.0,
        accuracy_floor_deg=1.5,
    ),
    # 目镜机：贴着目镜认星，可携带 identification；精度最高。
    "eyepiece": RoleProfile(
        role="eyepiece", label="目镜认星", pose=True, fusion_weight=1.0,
        trust="high", mount="telescope-eyepiece",
        max_trusted_accuracy_deg=5.0, accuracy_floor_deg=0.5,
        identification=True,
    ),
    # 望远镜夹具：手机刚性绑在镜筒上，IMU 与光轴近似同轴，权重略高于目镜机。
    "telescope-mount": RoleProfile(
        role="telescope-mount", label="望远镜夹具", pose=True,
        fusion_weight=1.15, trust="high", mount="telescope",
        max_trusted_accuracy_deg=5.0, accuracy_floor_deg=0.5,
    ),
    # 天线夹具：手机给出指向 + IMU；机械回差比光学夹具大，信任中等。
    "antenna-mount": RoleProfile(
        role="antenna-mount", label="天线夹具", pose=True,
        fusion_weight=1.0, trust="medium", mount="antenna",
        max_trusted_accuracy_deg=8.0, accuracy_floor_deg=1.0,
    ),
    # 只读角色：可读 /status /fuse，不参与融合。
    "handheld": RoleProfile(
        role="handheld", label="手持只读", pose=False, fusion_weight=0.0,
        trust="none", mount="handheld", max_trusted_accuracy_deg=0.0,
        accuracy_floor_deg=0.0,
    ),
    "headset": RoleProfile(
        role="headset", label="头显视口", pose=False, fusion_weight=0.0,
        trust="none", mount="headset", max_trusted_accuracy_deg=0.0,
        accuracy_floor_deg=0.0,
    ),
}

_UNSPECIFIED = RoleProfile(
    role=UNSPECIFIED_ROLE, label="未声明角色（降级）", pose=False,
    fusion_weight=0.0, trust="unknown", mount="unknown",
    max_trusted_accuracy_deg=0.0, accuracy_floor_deg=0.0,
    degraded=True,
    reason="角色缺失：按只读处理，不参与融合；请在配对时声明角色",
)


def profile_for(role: Any) -> RoleProfile:
    """角色 → 策略；空/未知都返回 degraded 档案，绝不猜成已知角色。"""
    key = str(role or "").strip()
    if not key or key == UNSPECIFIED_ROLE:
        return _UNSPECIFIED
    profile = _PROFILES.get(key)
    if profile is not None:
        return profile
    return RoleProfile(
        role=key, label=f"未知角色 {key}", pose=False, fusion_weight=0.0,
        trust="unknown", mount="unknown", max_trusted_accuracy_deg=0.0,
        accuracy_floor_deg=0.0, degraded=True,
        reason=f"未知角色 {key!r}：按只读降级，不参与融合",
    )


def effective_accuracy(role: Any, accuracy_deg: Any
                       ) -> Tuple[Optional[float], RoleProfile, str]:
    """按角色信任口径把自报精度换成融合用精度。

    Returns:
        ``(effective_accuracy, profile, reason)``。不可信/不参与融合时
        ``effective_accuracy=None`` 且 ``reason`` 给出稳定原因；
        ``profile`` 始终可用于如实回执。
    """
    profile = profile_for(role)
    if not profile.pose:
        return None, profile, profile.reason or (
            f"角色 {profile.role!r} 只读，不参与融合")
    try:
        acc = float(accuracy_deg)
    except (TypeError, ValueError):
        return None, profile, f"accuracy_deg 非法（{accuracy_deg!r}）"
    if not math.isfinite(acc) or acc <= 0.0:
        return None, profile, f"accuracy_deg 非正或非有限（{accuracy_deg!r}）"
    if acc > profile.max_trusted_accuracy_deg:
        return None, profile, (
            f"角色 {profile.role} 的自报精度 {acc:g}° 超过信任上限 "
            f"{profile.max_trusted_accuracy_deg:g}°，不参与融合")
    # 自报精度不能好于角色物理下限；权重 >1 的角色把等效精度再收紧。
    floored = max(acc, profile.accuracy_floor_deg)
    weight = profile.fusion_weight
    if weight <= 0.0:
        return None, profile, f"角色 {profile.role} 融合权重为 0"
    return floored / math.sqrt(weight), profile, ""


def role_policy_summary(rows: Any) -> Dict[str, Any]:
    """把近年 `{"role", "accuracy_deg"}` 汇总成可回执的降级摘要。

    仅用于状态展示；融合主路径仍逐条调用 `effective_accuracy`。
    """
    degraded = []
    trusted = []
    for row in rows if isinstance(rows, (list, tuple)) else ():
        if not isinstance(row, dict):
            continue
        role = row.get("role")
        acc, profile, why = effective_accuracy(role, row.get("accuracy_deg"))
        item = {
            "role": profile.role,
            "trust": profile.trust,
            "used": acc is not None,
            "effective_accuracy_deg": acc,
        }
        (trusted if acc is not None else degraded).append(item)
        if why:
            item["reason"] = why
    return {
        "trusted": trusted,
        "degraded": degraded,
        "degraded_any": bool(degraded),
    }
