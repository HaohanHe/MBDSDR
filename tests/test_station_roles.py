# SPDX-License-Identifier: MIT
"""观测站角色：新角色、缺角色降级、融合权重与「信不信」。"""
import itertools
import json
import os
import sys
import time

import pytest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from mbdsdr_ai.device_gateway import DeviceGateway, PairingRegistry  # noqa: E402
from mbdsdr_ai.role_policy import (  # noqa: E402
    POSE_ROLES,
    ROLES,
    UNSPECIFIED_ROLE,
    effective_accuracy,
    profile_for,
)


def _gw():
    tokens = (f"tok-{i}" for i in itertools.count(1))
    registry = PairingRegistry(
        code_factory=lambda: "123456",
        token_factory=lambda: next(tokens),
    )
    return DeviceGateway(registry=registry)


def _pair(gw, role="lens", name=None):
    status, raw, _ = gw.dispatch(
        "POST", "/pair",
        json.dumps({"code": "123456", "device_name": name or role,
                    "role": role}).encode())
    return status, json.loads(raw)


def _pose(gw, token, device_id, *, role=None, **over):
    body = {
        "schema": "sky-pose/1",
        "source": device_id,
        "t_utc": time.time(),
        "az_deg": 123.4,
        "alt_deg": 45.6,
        "accuracy_deg": 2.5,
        "roll_deg": 0.0,
        "fov_deg": 60.0,
    }
    if role is not None:
        body["role"] = role
    body.update(over)
    status, raw, _ = gw.dispatch(
        "POST", "/pose", json.dumps(body).encode(),
        {"Authorization": f"Bearer {token}"})
    return status, json.loads(raw)


def _fuse(gw, token):
    status, raw, _ = gw.dispatch(
        "GET", "/fuse", b"", {"Authorization": f"Bearer {token}"})
    return status, json.loads(raw)


def test_role_set_and_profiles_are_explicit():
    assert "telescope-mount" in ROLES and "antenna-mount" in ROLES
    assert "telescope-mount" in POSE_ROLES and "antenna-mount" in POSE_ROLES
    assert profile_for("telescope-mount").fusion_weight > \
        profile_for("lens").fusion_weight
    assert profile_for("antenna-mount").fusion_weight == 1.0
    assert profile_for("eyepiece").identification is True
    assert profile_for("handheld").pose is False
    assert profile_for("headset").pose is False


@pytest.mark.parametrize("role", ["telescope-mount", "antenna-mount"])
def test_mount_roles_pair_and_can_report_pose(role):
    gw = _gw()
    status, paired = _pair(gw, role=role, name=role)
    assert status == 200 and paired["degraded"] is False
    assert paired["role_profile"]["role"] == role
    assert paired["role_profile"]["pose"] is True
    assert paired["role_profile"]["trust"] in ("high", "medium")
    status, d = _pose(gw, paired["token"], paired["device"]["id"], role=role)
    assert status == 200, d
    assert d["pose"]["role"] == role


def test_missing_role_degrades_and_is_labeled_not_guessed():
    gw = _gw()
    status, paired = _pair(gw, role="", name="旧版手机")
    assert status == 200
    assert paired["device"]["role"] == UNSPECIFIED_ROLE
    assert paired["degraded"] is True
    assert paired["role_profile"]["degraded"] is True
    assert "角色缺失" in paired["role_profile"]["reason"]

    status, d = _pose(gw, paired["token"], paired["device"]["id"])
    assert status == 403
    assert "角色缺失" in d["reason"] or "只读" in d["reason"]
    assert not any(p["used"] for p in _fuse(gw, paired["token"])[1]["role_policy"])


def test_pose_without_role_field_uses_paired_role_and_marks_source():
    gw = _gw()
    _, paired = _pair(gw, role="antenna-mount")
    status, d = _pose(gw, paired["token"], paired["device"]["id"], role=None)
    assert status == 200, d
    assert d["pose"]["role"] == "antenna-mount"
    assert d["pose"]["role_source"] == "paired"


def test_role_mismatch_is_still_rejected():
    gw = _gw()
    _, paired = _pair(gw, role="antenna-mount")
    status, d = _pose(gw, paired["token"], paired["device"]["id"],
                      role="telescope-mount")
    assert status == 403
    assert "不符" in d["reason"]


def test_unknown_role_still_rejected_at_pairing():
    gw = _gw()
    status, d = _pair(gw, role="camera")
    assert status == 401 and d["code"] == "bad_role"


def test_fusion_weight_moves_result_toward_higher_trust_role():
    gw = _gw()
    _, antenna = _pair(gw, role="antenna-mount", name="天线夹具")
    _, scope = _pair(gw, role="telescope-mount", name="望远镜夹具")
    now = time.time()
    assert _pose(gw, antenna["token"], antenna["device"]["id"],
                 role="antenna-mount", t_utc=now, az_deg=100.0,
                 alt_deg=40.0, accuracy_deg=2.0)[0] == 200
    assert _pose(gw, scope["token"], scope["device"]["id"],
                 role="telescope-mount", t_utc=now, az_deg=110.0,
                 alt_deg=44.0, accuracy_deg=2.0)[0] == 200

    status, fused = _fuse(gw, antenna["token"])
    assert status == 200 and fused["valid"] is True
    assert fused["level"] == "fused" and fused["degraded"] is False
    # 望远镜夹具权重 1.15 > 天线夹具 1.0，结果应被拉向 110°。
    assert 105.0 < fused["az_deg"] < 110.0
    policy = {row["role"]: row for row in fused["role_policy"]}
    assert policy["telescope-mount"]["fusion_weight"] == 1.15
    assert policy["antenna-mount"]["fusion_weight"] == 1.0
    assert policy["telescope-mount"]["effective_accuracy_deg"] < \
        policy["antenna-mount"]["effective_accuracy_deg"]


def test_role_trust_ceiling_drops_observation_with_reason():
    gw = _gw()
    _, paired = _pair(gw, role="antenna-mount")
    # 天线夹具信任上限 8°；9° 的位姿仍可上报（网关只限 30°），但融合不信。
    status, d = _pose(gw, paired["token"], paired["device"]["id"],
                      role="antenna-mount", accuracy_deg=9.0)
    assert status == 200, d
    status, fused = _fuse(gw, paired["token"])
    assert status == 200
    assert fused["observations"] == 0
    assert fused["valid"] is False
    assert fused["degraded"] is True
    assert any("信任上限" in reason for reason in fused["degraded_reasons"])
    assert fused["dropped"][0]["role"] == "antenna-mount"


def test_effective_accuracy_never_better_than_role_floor():
    acc, profile, why = effective_accuracy("lens", 0.1)
    assert why == "" and profile.role == "lens"
    assert acc == pytest.approx(1.5 / (0.8 ** 0.5))
    acc, profile, why = effective_accuracy("eyepiece", 10.0)
    assert acc is None and profile.role == "eyepiece"
    assert "信任上限" in why
    acc, profile, why = effective_accuracy("", 1.0)
    assert acc is None and profile.degraded is True
