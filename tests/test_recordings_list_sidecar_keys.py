# SPDX-License-Identifier: MIT
"""`sdr_recordings_list` 必须读得懂真实 sidecar，且单文件故障不拖垮整份列表。

背景（三条都是实测出来的）：
  1. 录制线程/`FileIQBackend` 写的 sidecar 键是 `center_freq` + `sample_rate`
     （另有 `center_hz`/`sample_rate_hz` 兼容键），旧实现只认 `frequency_hz`
     与 `sample_rate_hz` —— 于是**每一份真实录制**的「中心频率」都显示成 None，
     工具描述却承诺「中心频率」。
  2. `os.listdir` 抛 OSError（目录在但无权限）时异常直接逃出 handler；若改成
     「返回空列表」则等于告诉模型「你没有录制」，与事实相反。
  3. `os.stat` 对单个文件失败（列举后被删/坏链接）会让整份列表报错，好文件也看不到。

本文件按这四条钉住行为：真实键名可读、旧键名仍可读、单文件故障局部化、
目录不可读如实报错。
"""
from __future__ import annotations

import json

from mbdsdr_ai import sdr_tools as mod


def _list(monkeypatch, rec_dir, args=None):
    monkeypatch.setattr(mod.os.path, "expanduser", lambda p: str(rec_dir))
    return mod._recordings_list(args or {})


def test_reads_real_sidecar_keys(tmp_path, monkeypatch):
    rec = tmp_path / "recordings"
    rec.mkdir()
    (rec / "a.cu8").write_bytes(b"\x7f" * 128)
    (rec / "a.cu8.json").write_text(json.dumps({
        "format": "cu8", "sample_rate": 2_400_000.0, "center_freq": 98_000_000.0,
        "center_hz": 98_000_000.0, "sample_rate_hz": 2_400_000.0,
        "duration_s": 12.5, "samples": 30_000_000,
    }), encoding="utf-8")
    files = json.loads(_list(monkeypatch, rec))
    assert files[0]["frequency_mhz"] == 98.0
    assert files[0]["sample_rate_mhz"] == 2.4
    assert files[0]["format"] == "cu8"
    assert files[0]["duration_s"] == 12.5


def test_legacy_sidecar_keys_still_read(tmp_path, monkeypatch):
    rec = tmp_path / "recordings"
    rec.mkdir()
    (rec / "b.cf32").write_bytes(b"\x00" * 64)
    (rec / "b.cf32.json").write_text(json.dumps({
        "frequency_hz": 101_500_000, "sample_rate_hz": 1_024_000,
    }), encoding="utf-8")
    files = json.loads(_list(monkeypatch, rec))
    assert files[0]["frequency_mhz"] == 101.5
    assert files[0]["sample_rate_mhz"] == 1.024


def test_missing_sidecar_is_none_not_zero(tmp_path, monkeypatch):
    rec = tmp_path / "recordings"
    rec.mkdir()
    (rec / "c.cu8").write_bytes(b"\x00" * 32)
    files = json.loads(_list(monkeypatch, rec))
    assert files[0]["frequency_mhz"] is None
    assert files[0]["sample_rate_mhz"] is None
    assert files[0]["meta_error"] is None


def test_non_object_sidecar_degrades_with_reason(tmp_path, monkeypatch):
    rec = tmp_path / "recordings"
    rec.mkdir()
    (rec / "d.cu8").write_bytes(b"\x00" * 32)
    (rec / "d.cu8.json").write_text("[1, 2, 3]", encoding="utf-8")
    files = json.loads(_list(monkeypatch, rec))
    assert "sidecar 内容不是对象" in files[0]["meta_error"]


def test_unreadable_directory_is_an_error_not_empty_list(tmp_path, monkeypatch):
    rec = tmp_path / "recordings"
    rec.mkdir()
    monkeypatch.setattr(mod.os.path, "expanduser", lambda p: str(rec))
    monkeypatch.setattr(mod.os, "listdir",
                        lambda p: (_ for _ in ()).throw(PermissionError("拒绝访问")))
    text = mod._recordings_list({})
    assert text.startswith("错误: 录制目录无法读取")
    assert "PermissionError" in text
    assert "没有录制文件" not in text


def test_single_file_stat_failure_does_not_hide_others(tmp_path, monkeypatch):
    rec = tmp_path / "recordings"
    rec.mkdir()
    (rec / "good.cu8").write_bytes(b"\x00" * 32)
    (rec / "bad.cu8").write_bytes(b"\x00" * 32)
    (rec / "good.cu8.json").write_text(json.dumps(
        {"format": "cu8", "center_freq": 145_000_000.0}), encoding="utf-8")
    real_stat = mod.os.stat
    monkeypatch.setattr(mod.os.path, "expanduser", lambda p: str(rec))

    def _stat(path, *a, **k):
        if str(path).endswith("bad.cu8"):
            raise OSError("文件在列举后被删除")
        return real_stat(path, *a, **k)

    monkeypatch.setattr(mod.os, "stat", _stat)
    files = json.loads(mod._recordings_list({}))
    names = {f["filename"]: f for f in files}
    assert "good.cu8" in names and names["good.cu8"]["frequency_mhz"] == 145.0
    assert "bad.cu8" in names and "无法读取文件属性" in names["bad.cu8"]["error"]


def test_limit_still_applies(tmp_path, monkeypatch):
    rec = tmp_path / "recordings"
    rec.mkdir()
    for i in range(3):
        (rec / f"e{i}.cu8").write_bytes(b"\x00" * 8)
    files = json.loads(_list(monkeypatch, rec, {"limit": 2}))
    assert len(files) == 2
