# SPDX-License-Identifier: MIT
"""启动日志落点策略 / 运行库探测的断言（不依赖 Qt，不需要测试互斥锁）。

铁律：日志绝不落 C 盘用户目录；无 D 盘 + 安装根只读时必须落
``%PROGRAMDATA%\\MBDSDR\\logs``；全部不可写时进内存缓冲并如实说明。
"""
import os
import sys
import threading

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                "..", "desktop"))

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import startup_paths as sp  # noqa: E402
from mbdsdr_ai import corrupt_evidence as ce  # noqa: E402


def _only_c_drive(monkeypatch):
    """模拟「机器只有 C 盘」：盘符根只看 C，其余路径走真实判断。"""
    real_isdir = os.path.isdir

    def fake_isdir(path):
        if isinstance(path, str) and len(path) == 3 and path[1:3] == ":\\":
            return path[:1].upper() == "C"
        return real_isdir(path)

    monkeypatch.setattr(sp.os.path, "isdir", fake_isdir)


def _programdata_log():
    return os.path.join(os.path.expandvars("%PROGRAMDATA%"), "MBDSDR",
                        "logs", "mbdsdr_startup.log")


@pytest.mark.skipif(not sys.platform.startswith("win"),
                    reason="Windows 盘符/ProgramData 落点策略；POSIX 无对应路径语义")
def test_no_d_and_readonly_install_root_falls_to_programdata(monkeypatch, tmp_path):
    """无 D 盘 + 安装根不可写 → 落点必须是 ProgramData，不是用户目录。"""
    monkeypatch.delenv("MBDSDR_STARTUP_LOG", raising=False)
    _only_c_drive(monkeypatch)
    monkeypatch.setattr(sp, "program_dir", lambda: str(tmp_path / "install"))
    # 安装根（tmp 目录）写不进，只放行 ProgramData
    real_makedirs = os.makedirs
    blocked_root = os.path.normcase(str(tmp_path))

    def fake_makedirs(path, exist_ok=False):
        if os.path.normcase(str(path)).startswith(blocked_root):
            raise PermissionError(13, "拒绝访问", str(path))
        return real_makedirs(path, exist_ok=exist_ok)

    monkeypatch.setattr(sp.os, "makedirs", fake_makedirs)

    path = sp.startup_log_path()
    assert path == _programdata_log(), f"落点应为 ProgramData，实际 {path!r}"
    lowered = path.lower()
    assert "\\users\\" not in lowered
    assert "appdata" not in lowered
    assert "localappdata" not in lowered


def test_log_under_limit_is_not_rotated(tmp_path):
    """未达上限不滚：正常短日志必须原地保留，不许每次启动都搬一遍。"""
    log = tmp_path / "mbdsdr_startup.log"
    log.write_text("短日志\n", encoding="utf-8")

    assert sp.rotate_log_if_needed(str(log), max_bytes=1024) is False
    assert log.read_text(encoding="utf-8") == "短日志\n"
    assert not (tmp_path / "mbdsdr_startup.log.1").exists()


def test_log_over_limit_rotates_to_single_backup(tmp_path):
    """超限滚成 ``.1``；再滚一次必须**覆盖**上一代，不出现 ``.2``/``.3``。"""
    log = tmp_path / "mbdsdr_startup.log"
    backup = tmp_path / "mbdsdr_startup.log.1"
    log.write_text("第一代现场\n", encoding="utf-8")

    assert sp.rotate_log_if_needed(str(log), max_bytes=1) is True
    assert not log.exists(), "滚动后应只剩备份，新文件由下一次追加建立"
    assert "第一代现场" in backup.read_text(encoding="utf-8")

    log.write_text("第二代现场\n", encoding="utf-8")
    assert sp.rotate_log_if_needed(str(log), max_bytes=1) is True
    assert "第二代现场" in backup.read_text(encoding="utf-8")
    assert "第一代现场" not in backup.read_text(encoding="utf-8")
    assert sorted(p.name for p in tmp_path.iterdir()) == [
        "mbdsdr_startup.log.1"], "只许留一代备份"


def test_append_startup_log_rotates_before_writing(tmp_path, monkeypatch):
    """真阈值路径：文件已达 ``LOG_MAX_BYTES`` 时，追加前先滚，内容进新文件。"""
    log = tmp_path / "mbdsdr_startup.log"
    monkeypatch.setenv("MBDSDR_STARTUP_LOG", str(log))
    log.write_bytes(b"x" * (sp.LOG_MAX_BYTES + 1))

    written = sp.append_startup_log("到达上限后的第一条")

    assert written == str(log)
    backup = tmp_path / "mbdsdr_startup.log.1"
    assert backup.stat().st_size == sp.LOG_MAX_BYTES + 1
    assert "到达上限后的第一条" in log.read_text(encoding="utf-8")
    assert "到达上限后的第一条" not in backup.read_text(encoding="utf-8")


def test_rotation_failure_degrades_to_append(tmp_path, monkeypatch):
    """改名失败（被占用/只读）不许吞日志：落点不变，继续追加。"""
    log = tmp_path / "mbdsdr_startup.log"
    monkeypatch.setenv("MBDSDR_STARTUP_LOG", str(log))
    log.write_text("旧内容\n", encoding="utf-8")

    def deny_replace(src, dst):
        raise PermissionError(13, "拒绝访问", str(dst))

    monkeypatch.setattr(sp.os, "replace", deny_replace)
    assert sp.rotate_log_if_needed(str(log), max_bytes=1) is False
    assert sp.append_startup_log("崩溃前的最后一句话") == str(log)
    text = log.read_text(encoding="utf-8")
    assert "旧内容" in text and "崩溃前的最后一句话" in text
    assert not (tmp_path / "mbdsdr_startup.log.1").exists()


def test_open_log_append_is_line_buffered(tmp_path):
    """行缓冲：写完一行**不 close、不 flush**，内容就已在盘上。

    打包版 stderr 整个生命周期都指向这个句柄；块缓冲会把最后一段 traceback
    留在内存里，进程被硬杀就再也取不出来。
    """
    log = tmp_path / "mbdsdr_startup.log"
    fh = sp.open_log_append(str(log))
    try:
        assert fh.line_buffering is True
        fh.write("第一行\n")
        assert "第一行" in log.read_text(encoding="utf-8")
    finally:
        fh.close()


def test_all_unwritable_uses_memory_buffer(monkeypatch, tmp_path):
    """全部落点不可写 → 返回空串，内容进内存缓冲，并给出固定说明。"""
    monkeypatch.delenv("MBDSDR_STARTUP_LOG", raising=False)
    _only_c_drive(monkeypatch)
    monkeypatch.setattr(sp, "program_dir", lambda: str(tmp_path / "install"))

    def always_deny(path, exist_ok=False):
        raise PermissionError(13, "拒绝访问", str(path))

    monkeypatch.setattr(sp.os, "makedirs", always_deny)
    sp._LOG_BUFFER.clear()

    assert sp.startup_log_path() == ""
    assert sp.append_startup_log("缺件自检 A") == ""
    assert "缺件自检 A" in sp.buffered_log()
    assert "本次无持久日志" in sp.persistent_log_note()


@pytest.mark.skipif(not sys.platform.startswith("win"),
                    reason="「不落用户目录」约束针对 Windows %APPDATA%/~；POSIX 安装根可在 HOME 下")
def test_candidates_never_under_user_profile(monkeypatch):
    """候选路径里不允许出现用户目录（APPDATA/LOCALAPPDATA/~）。"""
    monkeypatch.delenv("MBDSDR_STARTUP_LOG", raising=False)
    candidates = [os.path.normcase(p) for p in sp.log_candidates()]
    banned = {
        os.path.normcase(os.path.expandvars("%APPDATA%")),
        os.path.normcase(os.path.expandvars("%LOCALAPPDATA%")),
        os.path.normcase(os.path.expanduser("~")),
    }
    banned = {b for b in banned if b and not b.startswith("%")}
    for candidate in candidates:
        for bad in banned:
            assert not candidate.startswith(bad), (
                f"候选落点 {candidate} 落在用户目录 {bad}")


def test_programdata_unwritable_keeps_user_appdata_untouched(monkeypatch, tmp_path):
    """ProgramData 也不可写时：不碰 %APPDATA%，且如实说明无持久日志。"""
    monkeypatch.delenv("MBDSDR_STARTUP_LOG", raising=False)
    _only_c_drive(monkeypatch)
    monkeypatch.setattr(sp, "program_dir", lambda: str(tmp_path / "install"))
    monkeypatch.setattr(sp.os, "makedirs",
                        lambda path, exist_ok=False: (_ for _ in ()).throw(
                            PermissionError(13, "拒绝访问", str(path))))

    appdata = os.path.expandvars("%APPDATA%")
    before = os.stat(appdata).st_mtime if os.path.isdir(appdata) else None

    assert sp.startup_log_path() == ""
    assert "本次无持久日志" in sp.persistent_log_note()

    after = os.stat(appdata).st_mtime if os.path.isdir(appdata) else None
    assert before == after, "%APPDATA% 被写入（mtime 变化）"


def test_runtime_dll_report_finds_and_misses(monkeypatch, tmp_path):
    monkeypatch.setattr(sp, "program_dir", lambda: str(tmp_path))
    monkeypatch.setenv("PATH", "")
    report = sp.runtime_dll_report()
    assert "librtlsdr.dll" in report["missing_packaged"]
    assert "libusb-1.0.dll" in report["missing_packaged"]

    for name in ("librtlsdr.dll", "libusb-1.0.dll"):
        (tmp_path / name).write_bytes(b"")

    report = sp.runtime_dll_report()
    assert report["missing_packaged"] == []
    assert "SoapySDR.dll" in report["missing_optional"]


def test_probe_dir_writable_async_writable(tmp_path):
    done = threading.Event()
    result = {}

    def _cb(error):
        result["error"] = error
        done.set()

    sp.probe_dir_writable_async(str(tmp_path), _cb)
    assert done.wait(10), "后台探测线程未回报"
    assert result["error"] == ""


def test_probe_dir_writable_async_denied(tmp_path):
    """目标路径是个文件 → makedirs 必失败，回调必须是可行动文案。"""
    target = tmp_path / "denied_dir"
    target.write_text("occupied", encoding="utf-8")
    done = threading.Event()
    result = {}

    def _cb(error):
        result["error"] = error
        done.set()

    sp.probe_dir_writable_async(str(target), _cb)
    assert done.wait(10), "后台探测线程未回报"
    assert "录音目录不可写" in result["error"]
    assert str(target) in result["error"]


# ---------------------------------------------------------------------------
# 与损坏证据的联调：启动日志落点全不可写 → 内存缓冲，不造文件
# ---------------------------------------------------------------------------
def test_corruption_report_falls_back_to_memory_buffer(tmp_path, monkeypatch):
    """理由写入走 ``startup_paths.append_startup_log`` 时不得额外造文件。

    原在 ``mbdsdr_ai/tests/test_corruption_evidence.py``；该用例要碰 desktop
    模块，迁到这里，避免 mbdsdr_ai 反向依赖 desktop（D1）。
    """
    backup = tmp_path / "fm_presets.json.corrupt-20261112-210000"
    backup.write_bytes(b"evidence")
    (tmp_path / (backup.name + ce.REASON_SUFFIX)).write_text(
        "boom\n", encoding="utf-8")
    before = sorted(os.listdir(tmp_path))

    monkeypatch.setattr(sp, "startup_log_path", lambda: "")
    report = ce.corruption_startup_report(
        [str(tmp_path)], append_line=sp.append_startup_log)

    assert report["message"]
    assert sp.buffered_log()[-1].startswith("[配置] ")
    assert "已备份" in sp.buffered_log()[-1]
    assert sorted(os.listdir(tmp_path)) == before, "无持久落点时仍造了文件"


def test_macos_uses_library_logs_candidate(monkeypatch):
    """macOS：日志候选包含 ~/Library/Logs/MBDSDR（打包成 .app 不往 bundle 写）。"""
    if sys.platform != "darwin":
        pytest.skip("macOS only")
    monkeypatch.delenv("MBDSDR_STARTUP_LOG", raising=False)
    candidate = os.path.join(
        os.path.expanduser("~/Library/Logs/MBDSDR"), "mbdsdr_startup.log")
    assert candidate in sp.log_candidates()
