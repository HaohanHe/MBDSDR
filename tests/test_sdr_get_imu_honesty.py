# SPDX-License-Identifier: MIT
"""`sdr_get_imu` 必须把「这一版没接入驱动」与「设备没装 IMU」分开。

背景：本仓库没有任何 IMU 驱动/数据通道（web 的能力表也写着「无串口/IMU 驱动」），
`mgr` 上也没有 `imu` 属性。旧文案「未连接（未检测到九轴硬件）」会让模型断言
「设备没有 IMU」，用户会去翻硬件手册——真因是软件还没接。本文件钉住：
  - 无通道 → 「不可用（当前版本还没接入九轴驱动…这不等于设备上没有 IMU）」；
  - 通道在但没读数 → 「无数据（通道在…）」，不冒充未连接；
  - 读取抛错 → 读取失败并带原因；
  - 有读数 → 照实给航向/加速度。
"""
from __future__ import annotations

from mbdsdr_ai.sdr_tools import _get_imu


class _MgrNoImu:
    pass


class _MgrWithImu:
    def __init__(self, status_fn):
        self.imu = type("_Imu", (), {"status": staticmethod(status_fn)})()


def test_no_channel_says_unavailable_not_missing_hardware():
    text = _get_imu(_MgrNoImu())
    assert "不可用" in text
    assert "还没接入九轴驱动" in text
    assert "这不等于设备上没有 IMU" in text
    assert "未检测到九轴硬件" not in text


def test_channel_without_readings_is_no_data_not_disconnected():
    text = _get_imu(_MgrWithImu(lambda: {}))
    assert "无数据" in text
    assert "未连接" not in text


def test_read_error_carries_reason():
    def _boom():
        raise OSError("tty 打不开")

    text = _get_imu(_MgrWithImu(_boom))
    assert "读取失败" in text
    assert "tty 打不开" in text


def test_real_readings_are_shown():
    text = _get_imu(_MgrWithImu(
        lambda: {"heading_deg": 123.4, "ax": 0.1, "ay": -0.2, "az": 0.98}))
    assert "航向 123.4°" in text
    assert "0.10" in text and "-0.20" in text and "0.98" in text
