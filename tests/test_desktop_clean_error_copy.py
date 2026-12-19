# SPDX-License-Identifier: MIT
"""桌面面板失败文案守卫：用户可见错误不再直出异常类名/原文（原样只进日志）。"""
from __future__ import annotations

from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]


def _src(rel: str) -> str:
    return (_ROOT / "desktop" / rel).read_text(encoding="utf-8")


def test_device_panel_enum_failure_is_humanized():
    s = _src("device_panel.py")
    assert 'f"{type(exc).__name__}: {exc}"' not in s
    assert 'enum_err=f"{type(e).__name__}: {e}"' not in s
    assert s.count("_clean_enum_exc(") >= 3
    assert "def _clean_enum_exc" in s


def test_spacetime_pass_refresh_error_is_humanized():
    s = _src("new_spacetime_panel.py")
    assert '{"error": f"{type(e).__name__}: {e}"}' not in s
    assert '过境计算失败（原因见诊断日志）' in s


def test_ai_panel_local_error_and_confirm_failure_humanized():
    s = _src("ai_panel.py")
    assert '"本地能力协商出错：%s: %s" % (type(e).__name__, e)' not in s
    assert '"确认授权签发失败，本次未执行：%s: %s"' not in s
    assert "确认授权签发失败（审计不可写或内核异常），本次未执行。" in s
    assert "下一步：查看诊断日志后重试。" in s
    assert '"本地能力协商出错：%s" % _clean_exc(e)' in s


def test_pointing_preview_failure_is_humanized_and_logged():
    s = _src("pointing_dialog.py")
    assert 'self.failed.emit(f"{type(exc).__name__}: {exc}"' not in s
    assert "预览帧获取或星点检测出错（原因见诊断日志）。" in s
    assert "logger = logging.getLogger(__name__)" in s


def test_weather_real_chain_error_uses_clean_exc():
    s = _src("weather_panel.py")
    assert '真录链异常：{type(e).__name__}' not in s
    assert '真录链异常：{_clean_exc(e)}' in s

def test_location_search_error_uses_clean_exc():
    s = _src("location_panel.py")
    assert 'f"{type(exc).__name__}: {exc}"' not in s
    assert "_clean_search_exc(exc)" in s
    assert "def _clean_search_exc" in s

def test_main_window_user_errors_not_raw_exception():
    s = (_ROOT / "desktop" / "main_window.py").read_text(encoding="utf-8")
    assert 'f"错误: {error}"' not in s
    assert 'f"{action}未生效：{type(exc).__name__}: {exc}。"' not in s
    assert 'f"时间流速切换失败：{type(exc).__name__}: {exc}"' not in s
    assert 'f"时间流速不可用：时间引擎加载失败（{type(exc).__name__}）"' not in s
    assert 'f"采样率切换失败（保持原速率）: {e}"' not in s
    assert 'f"设备枚举失败：{e}"' not in s
    assert "f\"设备枚举失败：{payload['error']}\"" not in s
    assert "切换音频输出失败：请检查设备是否可用后重新选择（详情见日志）" in s
    assert "操作失败：请检查连接或参数后重试（详情见诊断日志）" in s

