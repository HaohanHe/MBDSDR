# SPDX-License-Identifier: MIT
"""
Xiegu G106C（CI-V 子集，走 ICOM CI-V 协议路径）CAT 行为测试
==========================================================

背景（G106C 手册 V1.4）：
  - 后置 3.5mm COMM 口输出 CI-V 子集；也可经 DE-19 USB 适配器连接
    （内置声卡，音频输入/输出需分别选 DE-19 设备）；
  - 数字模式选 MODE U-D/L-D，电台静音手咪并从 ACC AF IN 取发射音频；
  - 第三方控制软件中型号选 "XIEGU G90"；不支持的 CI-V 命令不应答；
  - 手册附录未给出 CI-V 地址/完整命令表；本实现按 XIEGU CI-V Reference
    Guide 候选地址 (0x88, 0xE0) 探测，并允许 civ_addr 显式覆盖。
  - 注意：本实现为协议兼容实现，当前无真实 G106C 硬件，所有验证均基于
    串口替身（仅校验发出帧字节与失败路径诚实返回 False）。

运行：
    python -m pytest mbdsdr_ai/tests/test_xiegu_g106c_cat.py -q
"""
from __future__ import annotations

import logging
import os
import sys

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, ROOT)

from mbdsdr_ai.radio_control import RadioCAT  # noqa: E402

# 罐装 CI-V 读频应答: FE FE <ctrl E0> <rig 88> 03 <00 40 07 14 00> FD
READ_FREQ_REPLY_88 = bytes([
    0xFE, 0xFE, 0xE0, 0x88, 0x03,
    0x00, 0x40, 0x07, 0x14, 0x00, 0xFD,
])
READ_FREQ_14074000 = 14074000


def _civ_responder(rig_addr: int):
    """按 CI-V 帧回罐装应答：0x03 回频率，写命令回 ACK，其余不应答。"""
    def respond(frame: bytes) -> bytes:
        if len(frame) < 5 or frame[:2] != b"\xfe\xfe" or frame[-1] != 0xFD:
            return b""
        if frame[2] != rig_addr:
            return b""  # 地址不匹配：Xiegu 对不支持的帧不应答
        cmd = frame[4]
        if cmd == 0x03:
            return bytes([0xFE, 0xFE, 0xE0, rig_addr, 0x03,
                          0x00, 0x40, 0x07, 0x14, 0x00, 0xFD])
        if cmd in (0x05, 0x06, 0x1C):
            return bytes([0xFE, 0xFE, 0xE0, rig_addr, 0xFB, 0xFD])  # ACK
        return b""

    return respond


class FakeSerial:
    """最小串口替身：记录写入字节，写入时把应答放入读缓冲。"""

    def __init__(self, responder):
        self.responder = responder
        self.written = []
        self._buf = bytearray()
        self.closed = False
        self.rts = False
        self.dtr = False

    @property
    def in_waiting(self):
        return len(self._buf)

    def reset_input_buffer(self):
        self._buf.clear()

    def write(self, data):
        data = bytes(data)
        self.written.append(data)
        self._buf.extend(self.responder(data) or b"")
        return len(data)

    def read(self, n=1):
        out = bytes(self._buf[:n])
        del self._buf[:n]
        return out

    def close(self):
        self.closed = True


@pytest.fixture
def install_fake_serial(monkeypatch):
    """替换 serial.Serial 为 FakeSerial 工厂；返回已创建实例列表。"""
    import serial

    created = []

    def install(responder):
        def factory(*args, **kwargs):
            fake = FakeSerial(responder)
            created.append(fake)
            return fake

        monkeypatch.setattr(serial, "Serial", factory)
        return created

    return install


def _connect_fake(install, responder=None, *, civ_addr=None, model="g106c",
                  ptt_method="cat"):
    holder = install(responder if responder is not None else _civ_responder(0x88))
    r = RadioCAT(model=model, civ_addr=civ_addr, ptt_method=ptt_method)
    r._timeout = 0.02  # 无应答候选快速超时
    ok = r.connect("COM-FAKE-G106C", 19200)
    return r, holder[0], ok


# ----------------------------------------------------------------------
# (a) 候选探测 0x88，解析 14.074 MHz 并记录解析出的 CI-V 地址
# ----------------------------------------------------------------------
def test_g106c_probes_candidate_0x88_parses_freq(install_fake_serial):
    r, fake, ok = _connect_fake(install_fake_serial)
    assert ok is True
    assert r._connected is True
    assert r._brand == "icom"
    # 首个探测帧发往候选地址 0x88，命令 0x03（读频率）
    assert fake.written == [bytes([0xFE, 0xFE, 0x88, 0xE0, 0x03, 0xFD])]
    assert r._civ_addr == 0x88
    assert r._freq == READ_FREQ_14074000
    assert r._resolve_civ_addr() == 0x88
    st = r.get_status()
    assert st["connected"] is True
    assert st["frequency_mhz"] == pytest.approx(14.074)


def test_g106c_candidate_falls_through_to_0xe0(install_fake_serial):
    # 电台地址为 0xE0 时：先试 0x88（不应答），再试 0xE0 成功
    r, fake, ok = _connect_fake(install_fake_serial, _civ_responder(0xE0))
    assert ok is True
    assert fake.written == [
        bytes([0xFE, 0xFE, 0x88, 0xE0, 0x03, 0xFD]),
        bytes([0xFE, 0xFE, 0xE0, 0xE0, 0x03, 0xFD]),
    ]
    assert r._civ_addr == 0xE0
    assert r._freq == READ_FREQ_14074000
    # 后续写频帧发往解析出的 0xE0
    fake.written.clear()
    assert r.set_frequency(READ_FREQ_14074000) is True
    assert fake.written == [bytes([
        0xFE, 0xFE, 0xE0, 0xE0, 0x05,
        0x00, 0x40, 0x07, 0x14, 0x00, 0xFD,
    ])]


# ----------------------------------------------------------------------
# (b) 显式 civ_addr 覆盖：跳过候选、帧使用覆盖地址
# ----------------------------------------------------------------------
def test_g106c_explicit_civ_addr_override_skips_candidates(install_fake_serial):
    r, fake, ok = _connect_fake(
        install_fake_serial, _civ_responder(0x94), civ_addr=0x94)
    assert ok is True
    assert r._civ_addr == 0x94
    # 显式覆盖优先：只探测 0x94，不尝试候选 0x88/0xE0
    assert fake.written == [bytes([0xFE, 0xFE, 0x94, 0xE0, 0x03, 0xFD])]
    assert r._civ_candidates() == (0x94,)
    fake.written.clear()
    assert r.set_frequency(READ_FREQ_14074000) is True
    assert fake.written == [bytes([
        0xFE, 0xFE, 0x94, 0xE0, 0x05,
        0x00, 0x40, 0x07, 0x14, 0x00, 0xFD,
    ])]


def test_g106c_explicit_override_does_not_fall_back_to_candidates(install_fake_serial):
    # 电台实际在 0x88，但用户显式指定 0x94：只试 0x94，失败即 False
    r, fake, ok = _connect_fake(
        install_fake_serial, _civ_responder(0x88), civ_addr=0x94)
    assert ok is False
    assert r._connected is False
    assert fake.written == [bytes([0xFE, 0xFE, 0x94, 0xE0, 0x03, 0xFD])]


# ----------------------------------------------------------------------
# (c) 所有候选均无应答 => connect 返回 False 且 _connected 保持 False
# ----------------------------------------------------------------------
def test_g106c_no_reply_on_all_candidates_fails_honestly(
        install_fake_serial, caplog):
    holder = install_fake_serial(lambda frame: b"")
    r = RadioCAT(model="g106c")
    r._timeout = 0.02
    with caplog.at_level(logging.WARNING, logger="mbdsdr_ai.radio_control"):
        ok = r.connect("COM-FAKE-G106C", 19200)
    fake = holder[0]
    assert ok is False
    assert r._connected is False
    assert r.get_status()["connected"] is False
    assert r._civ_addr is None
    assert r._freq == READ_FREQ_14074000  # 默认缓存值，未被伪造成回读值
    assert fake.written == [
        bytes([0xFE, 0xFE, 0x88, 0xE0, 0x03, 0xFD]),
        bytes([0xFE, 0xFE, 0xE0, 0xE0, 0x03, 0xFD]),
    ]
    # 警告必须给出尝试过的候选地址，便于用户设置电台 CI-V 地址
    assert "0x88" in caplog.text and "0xE0" in caplog.text
    # 未连接时所有 set_* 诚实返回 False 且不再写串口
    fake.written.clear()
    assert r.set_frequency(READ_FREQ_14074000) is False
    assert r.set_mode("USB") is False
    assert r.set_ptt(True) is False
    assert fake.written == []


# ----------------------------------------------------------------------
# (d) set_frequency(14074000) 发出合法 0x05 帧，地址为解析出的 0x88
# ----------------------------------------------------------------------
def test_g106c_set_frequency_emits_0x05_frame_to_resolved_addr(install_fake_serial):
    r, fake, ok = _connect_fake(install_fake_serial)
    assert ok is True
    fake.written.clear()
    assert r.set_frequency(READ_FREQ_14074000) is True
    assert fake.written == [bytes([
        0xFE, 0xFE, 0x88, 0xE0, 0x05,
        0x00, 0x40, 0x07, 0x14, 0x00, 0xFD,
    ])]
    assert r._freq == READ_FREQ_14074000


def test_g106c_set_frequency_nak_returns_false(install_fake_serial):
    def responder(frame):
        if len(frame) >= 5 and frame[4] == 0x03:
            return READ_FREQ_REPLY_88
        return bytes([0xFE, 0xFE, 0xE0, 0x88, 0xFA, 0xFD])  # NAK

    r, fake, ok = _connect_fake(install_fake_serial, responder)
    assert ok is True
    assert r.set_frequency(7074000) is False
    assert r._freq == READ_FREQ_14074000  # NAK 不得更新频率缓存


def test_g106c_get_frequency_uses_resolved_addr(install_fake_serial):
    r, fake, ok = _connect_fake(install_fake_serial)
    assert ok is True
    fake.written.clear()
    assert r.get_frequency() == READ_FREQ_14074000
    assert fake.written == [bytes([0xFE, 0xFE, 0x88, 0xE0, 0x03, 0xFD])]


# ----------------------------------------------------------------------
# (e) set_mode("USB") 发出 0x06 帧，模式字节 0x01
# ----------------------------------------------------------------------
def test_g106c_set_mode_usb_emits_0x06_with_mode_0x01(install_fake_serial):
    r, fake, ok = _connect_fake(install_fake_serial)
    assert ok is True
    fake.written.clear()
    assert r.set_mode("USB") is True
    assert fake.written == [bytes([0xFE, 0xFE, 0x88, 0xE0, 0x06, 0x01, 0x00, 0xFD])]
    assert r.get_mode() == "USB"


@pytest.mark.parametrize("mode, mode_byte", [
    ("LSB", 0x00),
    ("USB", 0x01),
    ("AM", 0x02),
    ("CW", 0x03),
    ("RTTY", 0x04),
    ("FM", 0x05),
])
def test_g106c_standard_icom_mode_bytes(install_fake_serial, mode, mode_byte):
    r, fake, ok = _connect_fake(install_fake_serial)
    assert ok is True
    fake.written.clear()
    assert r.set_mode(mode) is True
    assert fake.written == [
        bytes([0xFE, 0xFE, 0x88, 0xE0, 0x06, mode_byte, 0x00, 0xFD])]


# ----------------------------------------------------------------------
# (f) set_ptt 发出 CI-V 0x1C 0x00 0x01/0x00 帧
# ----------------------------------------------------------------------
def test_g106c_set_ptt_emits_0x1c_frames(install_fake_serial):
    r, fake, ok = _connect_fake(install_fake_serial)
    assert ok is True
    fake.written.clear()
    assert r.set_ptt(True) is True
    assert fake.written == [bytes([0xFE, 0xFE, 0x88, 0xE0, 0x1C, 0x00, 0x01, 0xFD])]
    assert r.get_ptt() is True
    fake.written.clear()
    assert r.set_ptt(False) is True
    assert fake.written == [bytes([0xFE, 0xFE, 0x88, 0xE0, 0x1C, 0x00, 0x00, 0xFD])]
    assert r.get_ptt() is False


# ----------------------------------------------------------------------
# (g) 未知模式诚实返回 False，不写串口
# ----------------------------------------------------------------------
def test_g106c_unknown_mode_returns_false_without_writing(install_fake_serial):
    r, fake, ok = _connect_fake(install_fake_serial)
    assert ok is True
    fake.written.clear()
    assert r.set_mode("PSK31") is False
    assert fake.written == []
    assert r.get_mode() == "USB"  # 缓存模式未被改写


def test_g106c_unknown_mode_frame_builder_returns_none():
    assert RadioCAT.build_icom_set_mode_frame("PSK31", rig_addr=0x88) is None
    frame = RadioCAT.build_icom_set_mode_frame("usb", rig_addr=0x88)
    assert frame == bytes([0xFE, 0xFE, 0x88, 0xE0, 0x06, 0x01, 0x00, 0xFD])


# ----------------------------------------------------------------------
# 型号别名 / 品牌推断 / 现有固定地址 ICOM 型号行为不变
# ----------------------------------------------------------------------
def test_g106c_alias_and_brand_inference():
    cfg = RadioCAT.RADIO_MODELS["g106c"]
    assert cfg["brand"] == "icom"
    assert cfg["civ"] is None
    assert cfg["civ_candidates"] == (0x88, 0xE0)
    r = RadioCAT(model="xiegu_g106c")
    assert r._civ_candidates() == (0x88, 0xE0)
    assert r._infer_brand("g106c") == "icom"
    assert r._infer_brand("g106") == "icom"
    assert r._infer_brand("xiegu_g106c") == "icom"
    assert r._infer_brand("xiegu g106c") == "icom"


def test_xiegu_g106c_alias_connects_via_candidate_0x88(install_fake_serial):
    r, fake, ok = _connect_fake(install_fake_serial, model="xiegu_g106c")
    assert ok is True
    assert r._civ_addr == 0x88
    assert r._freq == READ_FREQ_14074000


def test_fixed_civ_icom_model_behavior_unchanged(install_fake_serial):
    # IC-7300 固定 0x94：无候选探测，行为与改动前一致
    r, fake, ok = _connect_fake(
        install_fake_serial, _civ_responder(0x94), model="ic7300")
    assert ok is True
    assert fake.written == [bytes([0xFE, 0xFE, 0x94, 0xE0, 0x03, 0xFD])]
    assert r._resolve_civ_addr() == 0x94
    fake.written.clear()
    assert r.set_frequency(READ_FREQ_14074000) is True
    assert fake.written == [bytes([
        0xFE, 0xFE, 0x94, 0xE0, 0x05,
        0x00, 0x40, 0x07, 0x14, 0x00, 0xFD,
    ])]


# ----------------------------------------------------------------------
# PTT 方式：默认 cat 不变；rts/dtr 置串口控制线（不写协议帧）
# ----------------------------------------------------------------------
def test_g106c_default_ptt_method_cat_writes_0x1c_frame(install_fake_serial):
    r, fake, ok = _connect_fake(install_fake_serial)
    assert ok is True
    assert r.ptt_method == "cat"
    fake.written.clear()
    assert r.set_ptt(True) is True
    assert fake.written == [bytes([0xFE, 0xFE, 0x88, 0xE0, 0x1C, 0x00, 0x01, 0xFD])]
    assert fake.rts is False and fake.dtr is False


@pytest.mark.parametrize("method", ["rts", "dtr"])
def test_g106c_rts_dtr_ptt_sets_line_without_writing_bytes(
        install_fake_serial, method):
    r, fake, ok = _connect_fake(install_fake_serial, ptt_method=method)
    assert ok is True
    assert r.ptt_method == method
    fake.written.clear()
    assert r.set_ptt(True) is True
    assert getattr(fake, method) is True
    other = "dtr" if method == "rts" else "rts"
    assert getattr(fake, other) is False
    assert fake.written == []  # 不写 CI-V 帧
    assert r.get_ptt() is True
    assert r.set_ptt(False) is True
    assert getattr(fake, method) is False
    assert r.get_ptt() is False
    assert fake.written == []


@pytest.mark.parametrize("method", ["rts", "dtr"])
def test_g106c_disconnect_releases_keyed_rts_dtr_line(
        install_fake_serial, method):
    r, fake, ok = _connect_fake(install_fake_serial, ptt_method=method)
    assert ok is True
    assert r.set_ptt(True) is True
    assert getattr(fake, method) is True
    r.disconnect()
    assert getattr(fake, method) is False
    assert fake.closed is True
    assert r._connected is False
    assert r._serial is None


@pytest.mark.parametrize("method", ["rts", "dtr"])
def test_g106c_rts_dtr_set_ptt_exception_returns_false(
        install_fake_serial, method, caplog):
    r, fake, ok = _connect_fake(install_fake_serial, ptt_method=method)
    assert ok is True

    # 用只读属性模拟不支持 RTS/DTR 的串口
    class _ReadOnlySerial:
        @property
        def rts(self):
            return False

        @rts.setter
        def rts(self, value):
            raise OSError("rts not supported")

        @property
        def dtr(self):
            return False

        @dtr.setter
        def dtr(self, value):
            raise OSError("dtr not supported")

    r._serial = _ReadOnlySerial()
    with caplog.at_level(logging.WARNING, logger="mbdsdr_ai.radio_control"):
        assert r.set_ptt(True) is False
    assert r._ptt is False  # 失败不得改写 PTT 状态
    assert "发射未建立" in caplog.text
    assert method.upper() in caplog.text


def test_g106c_invalid_ptt_method_falls_back_to_cat(
        install_fake_serial, caplog):
    r = RadioCAT(model="g106c", ptt_method="foo")
    assert r.ptt_method == "cat"
    assert "foo" in caplog.text
    holder = install_fake_serial(_civ_responder(0x88))
    r._timeout = 0.02
    assert r.connect("COM-FAKE-G106C", 19200) is True
    fake = holder[0]
    fake.written.clear()
    assert r.set_ptt(True) is True
    assert fake.written == [bytes([0xFE, 0xFE, 0x88, 0xE0, 0x1C, 0x00, 0x01, 0xFD])]


def test_radio_connect_passes_ptt_method(monkeypatch):
    from mbdsdr_ai import radio_control, sdr_tools

    captured = {}

    class DummyRadio:
        def __init__(self, **kwargs):
            captured.update(kwargs)
            self.ptt_method = kwargs.get("ptt_method", "cat")

        def connect(self):
            return False

    monkeypatch.setattr(radio_control, "RadioCAT", DummyRadio)
    monkeypatch.setattr(sdr_tools, "_radio_instance", None)
    out = sdr_tools._radio_connect(
        {"port": "COM-FAKE", "model": "g106c", "ptt_method": "rts"})
    assert captured["ptt_method"] == "rts"
    assert captured["port"] == "COM-FAKE"
    assert "PTT 方式: rts" in out
    out_default = sdr_tools._radio_connect({"port": "COM-FAKE"})
    assert captured["ptt_method"] == "cat"
    assert "PTT 方式: cat" in out_default
    assert "默认 cat" in out_default
