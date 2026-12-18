#!/usr/bin/env python3
# SPDX-License-Identifier MIT
"""
tools/hw_selfcheck/test_selfcheck.py — 离线确定性测试。

不访问真实硬件、不跑真实子进程；通过 monkeypatch 注入假命令输出 / 假 /sys 树，
验证解析逻辑与“全缺失环境不 traceback”。

运行：
    cd <repo_root>
    python3 -m pytest tools/hw_selfcheck/test_selfcheck.py -v
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

# 让本文件能 import 同目录的 selfcheck
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import selfcheck as sc  # noqa: E402


# ---------------------------------------------------------------------------
# 1. rtl_test 输出解析
# ---------------------------------------------------------------------------

FAKE_RTL_TEST_OUTPUT = """\
Found 1 device(s):
  0:  Realtek, RTL2838UHIDIR, SN: 00000001

Using device 0: Generic RTL2832U OEM
Found Rafael Micro R820T tuner
Supported gain values (29): 0.0 0.9 1.4 2.7 3.7 7.7 8.7 12.5 14.4 15.7 16.6 19.7 20.7 22.9 25.4 28.0 29.7 32.8 33.8 36.4 37.2 38.6 40.2 42.1 46.4 48.8 49.6 52.9 55.8
[R82XX] PLL not locked!
No E4000 tuner found, aborting.
"""


def test_parse_rtl_test_tuner_and_gains():
    p = sc.parse_rtl_test_output(FAKE_RTL_TEST_OUTPUT)
    assert p["tuner"] == "Rafael Micro R820T"
    assert p["gain_count"] == 29
    assert p["gain_list_db"][0] == "0.0"
    assert p["gain_list_db"][-1] == "55.8"
    assert len(p["devices"]) == 1
    assert p["devices"][0]["vendor"] == "Realtek"
    assert p["devices"][0]["product"] == "RTL2838UHIDIR"
    assert p["devices"][0]["serial"] == "00000001"


def test_parse_rtl_test_no_device():
    p = sc.parse_rtl_test_output("No supported devices found.\n")
    assert p.get("no_supported_devices") is True
    assert "tuner" not in p
    assert "gain_count" not in p


def test_parse_rtl_test_r828d_v4():
    out = (
        "Found 1 device(s):\n"
        "  0:  Realtek, RTL2838UHIDIR, SN: 00000001\n"
        "Using device 0: Generic RTL2832U OEM\n"
        "Found Rafael Micro R828D tuner\n"
        "RTL-SDR Blog V4 Detected\n"
        "Supported gain values (2): 0.0 49.6 \n"
    )
    p = sc.parse_rtl_test_output(out)
    assert p["tuner"] == "Rafael Micro R828D"
    assert p["gain_count"] == 2


# ---------------------------------------------------------------------------
# 2. rtl_sdr 丢包正则
# ---------------------------------------------------------------------------

def test_lost_bytes_regex_sum():
    blob = (
        "Reading samples in async mode...\n"
        "lost at least 128 bytes\n"
        "lost at least 256 bytes\n"
        "lost at least 0 bytes\n"  # 0 也会被捕获，但求和=384
        "User cancel, exiting...\n"
    )
    hits = sc._LOST_RE.findall(blob)
    total = sum(int(x) for x in hits)
    assert hits == ["128", "256", "0"]
    assert total == 384


def test_lost_bytes_regex_no_match():
    blob = "Reading samples in async mode...\nUser cancel, exiting...\n"
    assert sc._LOST_RE.findall(blob) == []


# ---------------------------------------------------------------------------
# 3. /sys USB 扫描（假树）
# ---------------------------------------------------------------------------

def test_scan_usb_via_sys_fake_tree(tmp_path):
    fake_root = tmp_path / "sys" / "bus" / "usb" / "devices"
    fake_root.mkdir(parents=True)

    d1 = fake_root / "1-1"
    d1.mkdir()
    (d1 / "idVendor").write_text("0bda\n")
    (d1 / "idProduct").write_text("2838\n")
    (d1 / "product").write_text("RTL2838UHIDIR\n")

    d2 = fake_root / "1-1.1"
    d2.mkdir()
    (d2 / "idVendor").write_text("046d\n")
    (d2 / "idProduct").write_text("c534\n")

    # d3 只有 idVendor 没有 idProduct，应被跳过
    d3 = fake_root / "usb1"
    d3.mkdir()
    (d3 / "idVendor").write_text("1d6b\n")

    found = sc.scan_usb_via_sys(str(fake_root))
    pairs = {(d["vid"], d["pid"]) for d in found}
    assert ("0bda", "2838") in pairs
    assert ("046d", "c534") in pairs
    assert ("1d6b", None) not in pairs
    # 命中目标设备时带 product 串
    rtl = next(d for d in found if d["vid"] == "0bda")
    assert "RTL2838UHIDIR" in rtl["product"]


def test_scan_usb_via_sys_missing_dir(monkeypatch):
    # /sys/bus/usb/devices 不存在时应返回空列表，不抛
    monkeypatch.setattr(sc.Path, "is_dir", lambda self: False)
    assert sc.scan_usb_via_sys() == []


# ---------------------------------------------------------------------------
# 4. 声卡解析
# ---------------------------------------------------------------------------

def test_parse_aplay_cards():
    sample = """\
**** List of PLAYBACK Hardware Devices ****
card 0: Intel [HDA Intel PCH], device 0: ALC256 Analog [ALC256 Analog]
  Subdevices: 1/1
  Subdevice #0: subdevice #0
card 1: AOA [HDMI], device 3: HDMI 0 [HDMI 0]
  Subdevices: 1/1
"""
    cards = sc._parse_cards(sample)
    assert len(cards) == 2
    assert cards[0]["index"] == "0"
    assert cards[0]["short"] == "Intel"
    assert cards[0]["name"] == "HDA Intel PCH"
    assert cards[1]["short"] == "AOA"


# ---------------------------------------------------------------------------
# 5. NMEA 判定
# ---------------------------------------------------------------------------

def test_nmea_prefix_match():
    # 模拟 _try_read_nmea 的判定逻辑
    samples = [
        b"$GPGGA,123519,4807.038,N,01131.000,E,1,08,0.9,545.4,M,46.9,M,,*47\r\n",
        b"$GNRMC,...",
        b"$GNGSA,A,3,",
    ]
    for line in samples:
        assert line.startswith(sc.NMEA_PREFIXES), line[:20]


def test_nmea_rejects_garbage():
    garbage = [b"", b"NOISY DATA", b"AT+CGNSPWR=1\r\n", b"\x00\x01\x02"]
    for line in garbage:
        assert not line.startswith(sc.NMEA_PREFIXES)


# ---------------------------------------------------------------------------
# 6. 全缺失环境不 traceback（端到端 main()）
# ---------------------------------------------------------------------------

def test_main_no_hardware_no_traceback(monkeypatch, capsys):
    """模拟一台啥都没有的机器：所有命令缺失、无 /sys、无 /dev。"""
    # 所有 which 都返回 None
    monkeypatch.setattr(sc.shutil, "which", lambda name: None)
    # /sys/bus/usb/devices 不存在
    monkeypatch.setattr(sc.os.path, "isdir", lambda p: False)
    # glob 找不到任何 ttyUSB
    monkeypatch.setattr(sc.glob, "glob", lambda pat: [])
    # 用户组只有自己
    monkeypatch.setattr(sc, "current_user_groups", lambda: {"user"})
    # importlib 找不到 SDR 绑定
    monkeypatch.setattr(sc.importlib.util, "find_spec", lambda name: None)

    # 不抛异常即可
    rc = sc.main(["--json"])
    captured = capsys.readouterr()
    data = json.loads(captured.out)  # 必须是合法 JSON
    assert data["tool"] == "mbdsdr-hw-selfcheck"
    assert len(data["checks"]) == 6
    # 无硬件场景：第 2、3 项应为 SKIP
    statuses = {c["name"][:6]: c["status"] for c in data["checks"]}
    # 无 rtl_test/rtl_sdr 二进制的裸机（如 Windows）这两项为 WARN；有二进制但无
    # USB 设备的环境（如带工具的 Linux 云主机）为 SKIP——两种“无硬件”场景下
    # 都不允许出现 PASS/FAIL（不许假装测过）。
    for key, status in statuses.items():
        if key.startswith(("2.", "3.")):
            assert status in ("WARN", "SKIP"), (key, status)
    # 至少有一个 FAIL（USB 没设备）
    assert data["summary"]["counts"]["FAIL"] >= 1
    # 退出码应是非 0（有 FAIL）
    assert rc != 0


def test_main_human_output_no_crash(monkeypatch, capsys):
    monkeypatch.setattr(sc.shutil, "which", lambda name: None)
    monkeypatch.setattr(sc.os.path, "isdir", lambda p: False)
    monkeypatch.setattr(sc.glob, "glob", lambda pat: [])
    monkeypatch.setattr(sc, "current_user_groups", lambda: {"user"})
    monkeypatch.setattr(sc.importlib.util, "find_spec", lambda name: None)

    rc = sc.main([])  # 人类可读模式
    out = capsys.readouterr().out
    assert "MBDSDR 真机环境自检" in out
    assert "结论：" in out
    assert rc != 0


# ---------------------------------------------------------------------------
# 7. summarize 逻辑
# ---------------------------------------------------------------------------

def test_summary_no_device_lists_todo():
    usb = sc.CheckResult("1. USB/udev：RTL-SDR 枚举与权限", status=sc.FAIL,
                         evidence=["未在 lsusb / /sys/bus/usb 中找到 0bda:2838/2832"],
                         detail={"target_hits": []})
    other = sc.CheckResult("x", status=sc.WARN)
    s = sc.summarize([usb, other])
    assert "未检测到" in s["conclusion"]
    assert len(s["real_machine_todo"]) >= 3


def test_summary_all_pass():
    results = [sc.CheckResult(f"chk{i}", status=sc.PASS) for i in range(3)]
    s = sc.summarize(results)
    assert s["counts"]["PASS"] == 3
    assert s["counts"]["FAIL"] == 0
    assert s["real_machine_todo"] == []


# ---------------------------------------------------------------------------
# 5. --timeout 必须真的落到子进程调用上（历史形态：参数声明了没人读）
# ---------------------------------------------------------------------------

def test_timeout_flag_reaches_subprocess(monkeypatch):
    """`--timeout` 必须真的覆盖子进程超时（两半分开钉，避免受平台分支影响）。

    各检查点都写死自己的秒数（5/15/…），没有统一入口；`--timeout` 曾是死参数：
    帮助写着「子进程默认超时」，实际一次都没读过。Windows 上多数检查先看平台就
    返回、压根不调子进程，所以这里分两半验：`run_cmd` 认这个值，`main` 把这个
    值装进去。
    """
    seen: list = []

    class _FakeProc:
        returncode = 0
        stdout = ""
        stderr = ""

    def fake_run(cmd, **kw):
        seen.append(kw.get("timeout"))
        return _FakeProc()

    old = sc._CMD_TIMEOUT
    monkeypatch.setattr(sc.subprocess, "run", fake_run)
    try:
        sc._CMD_TIMEOUT = 7.0
        sc.run_cmd(["x"], timeout=5)
        assert seen == [7], f"显式秒数没有被 --timeout 覆盖：{seen}"

        sc._CMD_TIMEOUT = None
        rc = sc.main(["--timeout", "9", "--json"])
        assert rc in (0, 1)
        assert sc._CMD_TIMEOUT == 9.0, "main 没把 --timeout 装进去"
    finally:
        sc._CMD_TIMEOUT = old


def test_run_cmd_keeps_explicit_timeout_when_flag_absent():
    """没给 `--timeout` 时不许改各检查点自己的秒数。"""
    seen: list = []

    class _FakeProc:
        returncode = 0
        stdout = ""
        stderr = ""

    def fake_run(cmd, **kw):
        seen.append(kw.get("timeout"))
        return _FakeProc()

    old = sc._CMD_TIMEOUT
    old_run = sc.subprocess.run
    sc._CMD_TIMEOUT = None
    sc.subprocess.run = fake_run
    try:
        sc.run_cmd(["x"], timeout=5)
    finally:
        sc.subprocess.run = old_run
        sc._CMD_TIMEOUT = old
    assert seen == [5]


def test_gnss_no_nmea_reason_splits_zero_bytes_vs_garbage():
    """「没数据」要按字节数分成两种原因：零字节 ≠ 有字节但拼不出语句。

    这两种故障用户要做的事不同（换口/检查供电 vs 换波特率/确认是 NMEA 设备），
    写成同一句 "no NMEA" 等于让用户猜。纯函数，跨平台可测。
    """
    zero = sc._no_nmea_reason(0, 1.0)
    assert "no bytes at all" in zero and "1s" in zero
    garbage = sc._no_nmea_reason(37, 1.0)
    assert "read 37 bytes" in garbage
    assert "波特率不对" in garbage


def test_gnss_no_nmea_summary_splits_zero_bytes_vs_garbage():
    """第 5 项的总结也要分开说；零字节时不能说成「未读到」（像模块没接对）。"""
    zero = sc._gnss_no_nmea_summary(0)
    assert "一个字节都没有收到" in zero
    many = sc._gnss_no_nmea_summary(1234)
    assert "收到 1234 字节" in many and "波特率不对" in many


# ---------------------------------------------------------------------------
# macOS ioreg 枚举（不依赖真实硬件）
# ---------------------------------------------------------------------------

FAKE_IOREG_USB = """\
+-o AppleUSBXHCIPCI@00000000  <class AppleUSBXHCIPCI, id 0x1>
  +-o RTL2838UHIDIR@00100000  <class IOUSBHostDevice, id 0x2>
    {
      "USB Product Name" = "RTL2838UHIDIR"
      "idVendor" = 3034
      "idProduct" = 10296
    }
  +-o USB2.0 Hub@00110000  <class IOUSBHostDevice, id 0x3>
    {
      "USB Product Name" = "USB2.0 Hub"
      "idVendor" = 1507
      "idProduct" = 2306
    }
"""


def test_parse_ioreg_usb_devices_converts_decimal_vid_pid():
    devs = sc.parse_ioreg_usb_devices(FAKE_IOREG_USB)
    assert len(devs) == 2
    by_vid = {d["vid"]: d for d in devs}
    assert "0bda" in by_vid
    assert by_vid["0bda"]["pid"] == "2838"
    assert by_vid["0bda"]["product"] == "RTL2838UHIDIR"


def test_check_usb_udev_macos_pass_and_no_udev(monkeypatch):
    monkeypatch.setattr(sc.platform, "system", lambda: "Darwin")
    monkeypatch.setattr(sc, "scan_usb_via_ioreg",
                        lambda: (sc.parse_ioreg_usb_devices(FAKE_IOREG_USB), None))
    r = sc.check_usb_udev()
    assert r.status == sc.PASS
    assert r.detail["macos_udev_not_applicable"] is True
    assert "udev_rules_hit" not in r.detail
    assert len(r.detail["target_hits"]) == 1


def test_check_usb_udev_macos_missing_has_brew_hint(monkeypatch):
    monkeypatch.setattr(sc.platform, "system", lambda: "Darwin")
    monkeypatch.setattr(sc, "scan_usb_via_ioreg", lambda: ([], None))
    r = sc.check_usb_udev()
    assert r.status == sc.FAIL
    joined = " ".join(r.fix)
    assert "brew install librtlsdr" in joined
    assert "ioreg" in joined
    assert "lsusb" not in joined


# ---------------------------------------------------------------------------
# macOS 声卡 / GNSS / 依赖提示
# ---------------------------------------------------------------------------

FAKE_SPAUDIO = """{
  "SPAudioDataType": [
    {"_items": [
      {"_name": "MacBook Air Speakers", "coreaudio_device_output": 2,
       "coreaudio_device_transport": "coreaudio_device_type_builtin",
       "coreaudio_default_audio_system_device": "spaudio_yes"},
      {"_name": "USB Mic", "coreaudio_device_input": 1,
       "coreaudio_device_transport": "coreaudio_device_type_usb"}
    ]}
  ]
}"""


def test_scan_macos_audio_devices_parses_output_and_input():
    playback, capture = sc.scan_macos_audio_devices(FAKE_SPAUDIO)
    assert len(playback) == 1 and playback[0]["name"] == "MacBook Air Speakers"
    assert playback[0]["default"] is True
    assert len(capture) == 1 and capture[0]["name"] == "USB Mic"
    assert sc.scan_macos_audio_devices("not json") == ([], [])


def test_check_soundcard_macos_uses_system_profiler(monkeypatch):
    monkeypatch.setattr(sc.platform, "system", lambda: "Darwin")
    monkeypatch.setattr(sc, "run_cmd",
                        lambda *a, **k: (0, FAKE_SPAUDIO, "", ""))
    r = sc.check_soundcard()
    assert r.status == sc.PASS
    assert len(r.detail["playback_devices"]) == 1
    assert "system_profiler" in r.name


def test_check_gnss_macos_missing_hints_cu(monkeypatch, tmp_path):
    monkeypatch.setattr(sc.platform, "system", lambda: "Darwin")
    # 让 glob 在临时空目录里找不到任何候选
    monkeypatch.setattr(sc.glob, "glob", lambda pat: [])
    r = sc.check_gnss_serial()
    assert r.status == sc.WARN
    joined = " ".join(r.fix)
    assert "ls /dev/cu.*" in joined
    assert "usermod" not in joined


def test_check_dependencies_macos_uses_brew_hints(monkeypatch):
    monkeypatch.setattr(sc.platform, "system", lambda: "Darwin")
    monkeypatch.setattr(sc.shutil, "which", lambda name: None)
    monkeypatch.setattr(sc.importlib.util, "find_spec", lambda name: None)
    r = sc.check_dependencies()
    joined = " ".join(r.fix)
    assert "brew install librtlsdr" in joined
    assert "brew install gpsd" in joined
    assert "apt install" not in joined


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-v"]))
