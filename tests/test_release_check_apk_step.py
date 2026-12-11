# SPDX-License-Identifier: MIT
"""头显 APK 判据接进根仓发版闸门（M6.12）：三态与 SKIP 口径。

不变量：
1. 没有产物 → ``SKIP(no_apk)``，绝不拿旧包或假 PASS 顶替；
2. 脚本退出 2（缺 aapt2 等判据没跑全）→ ``SKIP(incomplete_apk)``，
   与脚本自身「未检查不算通过」同一口径；
3. 退出 1 → FAIL，且 detail 带 ``[FAIL]`` 行，不能只说「失败」；
4. ``apk`` 只进 ``--release``（``ALL_STEPS``），不进日常闸（``DAILY_STEPS``）。
"""
from __future__ import annotations

import importlib.util
import os

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_SCRIPT = os.path.join(_ROOT, "scripts", "release_check.py")


def _load():
    spec = importlib.util.spec_from_file_location(
        "release_check_apk_step", _SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _fake_script(tmp_path, name: str, body: str) -> str:
    path = tmp_path / name
    path.write_text(body, encoding="utf-8")
    return str(path)


def _apk(tmp_path) -> str:
    path = tmp_path / "app-release.apk"
    path.write_bytes(b"PK\x03\x04fake")
    return str(path)


def test_apk_step_only_in_release_gate(tmp_path):
    mod = _load()
    assert "apk" in mod.ALL_STEPS
    assert "apk" not in mod.DAILY_STEPS, (
        "日常闸没有头显包是常态，挂进去只会把 exit 2 变成噪声")


def test_missing_apk_is_skip_not_pass(tmp_path):
    mod = _load()
    status, reason, detail = mod.apk_release_verdict(
        str(tmp_path / "absent.apk"))
    assert (status, reason) == ("SKIP", "no_apk")
    assert "assembleRelease" in detail


def test_pass_comes_from_script_verdict_and_passes_the_apk_path(tmp_path):
    mod = _load()
    apk = _apk(tmp_path)
    script = _fake_script(tmp_path, "fake_pass.py", (
        "import sys\n"
        "rest = sys.argv[1:]\n"
        f"if rest != ['--apk', {apk!r}]:\n"
        "    print('[FAIL] argv ' + repr(rest))\n"
        "    raise SystemExit(1)\n"
        "print('[ OK ] apk_exists  同路径')\n"
        "print('结论：PASS（检查 14 项，未检查 0 项）')\n"
    ))
    status, reason, detail = mod.apk_release_verdict(apk, script=script)
    assert (status, reason) == ("PASS", "")
    assert "14 项" in detail


def test_incomplete_is_skip_with_reason_not_pass(tmp_path):
    mod = _load()
    script = _fake_script(tmp_path, "fake_incomplete.py", (
        "print('[ OK ] glb_stored  ok')\n"
        "print('[SKIP] badging / launcher / permissions（缺 aapt2）')\n"
        "print('结论：INCOMPLETE（检查 6 项，未检查 3 项）')\n"
        "raise SystemExit(2)\n"
    ))
    status, reason, detail = mod.apk_release_verdict(
        _apk(tmp_path), script=script)
    assert (status, reason) == ("SKIP", "incomplete_apk")
    assert "缺 aapt2" in detail


def test_red_criteria_fail_with_the_failing_lines(tmp_path):
    mod = _load()
    script = _fake_script(tmp_path, "fake_fail.py", (
        "print('[FAIL] permissions  ['com.picovr.permission.HAND_TRACKING']'\n"
        "print('结论：FAIL（检查 14 项，未检查 0 项）')\n"
        "raise SystemExit(1)\n"
    ))
    status, reason, detail = mod.apk_release_verdict(
        _apk(tmp_path), script=script)
    assert (status, reason) == ("FAIL", "")
    assert "[FAIL] permissions" in detail


def test_script_crash_is_fail_not_skip(tmp_path):
    """脚本自己崩了（非 0/1/2）不能被读成「未检查」。"""
    mod = _load()
    script = _fake_script(tmp_path, "fake_crash.py", (
        "raise SystemExit(7)\n"))
    status, reason, detail = mod.apk_release_verdict(
        _apk(tmp_path), script=script)
    assert (status, reason) == ("FAIL", "")
    assert "7" in detail
