# SPDX-License-Identifier: MIT
"""Timeout must release the whole execution process tree, not only the parent."""
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from mbdsdr_ai import sandbox as sandbox_module
from mbdsdr_ai.sandbox import Sandbox


def _linux_pid_running(pid: int) -> bool:
    try:
        stat = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8")
    except FileNotFoundError:
        return False
    state = stat.rsplit(")", 1)[1].split()[0]
    return state != "Z"


def _linux_process_start_time(pid: int):
    try:
        stat = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8")
        return stat.rsplit(")", 1)[1].split()[19]
    except (OSError, IndexError):
        return None


def _linux_process_ppid(pid: int):
    try:
        stat = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8")
        return int(stat.rsplit(")", 1)[1].split()[1])
    except (OSError, IndexError, ValueError):
        return None


def _wait_until_start_tick_after(start_time: str) -> None:
    ticks_per_second = os.sysconf("SC_CLK_TCK")
    start_tick = int(start_time)

    def tick_advanced() -> bool:
        try:
            uptime = float(Path("/proc/uptime").read_text(encoding="utf-8").split()[0])
        except (OSError, ValueError, IndexError):
            return True
        return int(uptime * ticks_per_second) > start_tick

    assert _wait_until(tick_advanced), "无法构造不同的 Linux starttime 前提"


def _wait_until(predicate, timeout: float = 3.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return predicate()


def _kill_if_same_process(pid: int, start_time) -> None:
    if start_time is None or _linux_process_start_time(pid) != start_time:
        return
    try:
        os.kill(pid, 9)
    except ProcessLookupError:
        pass


def _allow_process_spawn(monkeypatch) -> None:
    monkeypatch.setattr(Sandbox, "_scan_dangerous_code", lambda self, code: None)
    monkeypatch.setattr(
        sandbox_module,
        "SAFE_EXEC_TEMPLATE",
        "exec(compile(USER_CODE, '<sandbox-process-test>', 'exec'))",
    )


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux /proc process-state check")
def test_memory_limit_is_enforced_on_linux(tmp_path):
    """max_memory_mb 不是展示字段：超额分配必须失败，正常代码仍可运行。"""
    sb = Sandbox(work_dir=str(tmp_path), timeout_seconds=10, max_memory_mb=64)

    allowed = sb.execute("print('within-limit')")
    assert allowed.success is True, allowed.error

    rejected = sb.execute("[0] * (128 * 1024 * 1024)")
    assert rejected.success is False
    assert "MemoryError" in rejected.error


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux /proc process-state check")
@pytest.mark.parametrize("ignore_term,escape_session", [(False, False), (True, False), (False, True)])
def test_timeout_terminates_descendant_process(tmp_path, monkeypatch, ignore_term, escape_session):
    pid_file = tmp_path / f"grandchild-{ignore_term}-{escape_session}.pid"
    child_code = (
        "import os, signal, time\n"
        + ("os.setsid()\n" if escape_session else "")
        + ("signal.signal(signal.SIGTERM, signal.SIG_IGN)\n" if ignore_term else "")
        + f"with open({str(pid_file)!r}, 'w', encoding='utf-8') as f:\n"
        "    f.write(str(os.getpid()))\n"
        "time.sleep(60)\n"
    )
    parent_code = (
        "import subprocess\n"
        "import sys\n"
        "import time\n"
        f"subprocess.Popen([sys.executable, '-c', {child_code!r}])\n"
        "time.sleep(60)\n"
    )

    # This test exercises process cleanup, not the static scanner or the
    # restricted builtins. Keep the bypass local to this fixture.
    monkeypatch.setattr(Sandbox, "_scan_dangerous_code", lambda self, code: None)
    monkeypatch.setattr(
        sandbox_module,
        "SAFE_EXEC_TEMPLATE",
        "exec(compile(USER_CODE, '<sandbox-process-test>', 'exec'))",
    )
    sb = Sandbox(work_dir=str(tmp_path), timeout_seconds=0.3)
    grandchild = None
    try:
        result = sb.execute(parent_code)
        assert result.timed_out is True
        deadline = time.monotonic() + 2.0
        while not pid_file.exists() and time.monotonic() < deadline:
            time.sleep(0.01)
        grandchild = int(pid_file.read_text(encoding="utf-8"))

        deadline = time.monotonic() + 2.0
        while _linux_pid_running(grandchild) and time.monotonic() < deadline:
            time.sleep(0.01)
        assert not _linux_pid_running(grandchild), "超时后孙进程不得继续运行"
    finally:
        if grandchild is not None and _linux_pid_running(grandchild):
            os.kill(grandchild, 9)


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux /proc process-state check")
def test_non_timeout_exception_also_cleans_descendants(tmp_path, monkeypatch):
    """解码等通用异常返回时，不能留下已启动的后台进程。"""
    pid_file = tmp_path / "exception-grandchild.pid"
    child_code = (
        "import os, time\n"
        f"with open({str(pid_file)!r}, 'w', encoding='utf-8') as f:\n"
        "    f.write(str(os.getpid()))\n"
        "time.sleep(60)\n"
    )
    parent_code = (
        "import subprocess, sys\n"
        f"subprocess.Popen([sys.executable, '-c', {child_code!r}])\n"
        "print('parent-ready')\n"
    )
    monkeypatch.setattr(Sandbox, "_scan_dangerous_code", lambda self, code: None)
    monkeypatch.setattr(
        sandbox_module,
        "SAFE_EXEC_TEMPLATE",
        "exec(compile(USER_CODE, '<sandbox-process-test>', 'exec'))",
    )
    sb = Sandbox(work_dir=str(tmp_path), timeout_seconds=5)
    original_popen = sandbox_module.subprocess.Popen
    grandchild = None

    def fail_after_start(*args, **kwargs):
        proc = original_popen(*args, **kwargs)

        def raise_decode_after_grandchild(timeout=None):
            deadline = time.monotonic() + 2.0
            while not pid_file.exists() and time.monotonic() < deadline:
                time.sleep(0.01)
            raise UnicodeDecodeError("utf-8", b"\xff", 0, 1, "forced test error")

        proc.communicate = raise_decode_after_grandchild
        return proc

    monkeypatch.setattr(sandbox_module.subprocess, "Popen", fail_after_start)
    try:
        result = sb.execute(parent_code)
        assert result.success is False
        assert "UnicodeDecodeError" in result.error
        deadline = time.monotonic() + 2.0
        while not pid_file.exists() and time.monotonic() < deadline:
            time.sleep(0.01)
        grandchild = int(pid_file.read_text(encoding="utf-8"))
        deadline = time.monotonic() + 2.0
        while _linux_pid_running(grandchild) and time.monotonic() < deadline:
            time.sleep(0.01)
        assert not _linux_pid_running(grandchild)
    finally:
        if grandchild is not None and _linux_pid_running(grandchild):
            os.kill(grandchild, 9)


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux /proc start-time identity")
def test_post_reap_exception_with_reused_pid_does_not_signal_unrelated_group(
    tmp_path, monkeypatch
):
    """communicate 回收 root 后异常，不能按可能复用的 proc.pid 杀新进程组。"""
    _allow_process_spawn(monkeypatch)
    victim = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(60)"],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    victim_start = _linux_process_start_time(victim.pid)
    assert victim_start is not None
    _wait_until_start_tick_after(victim_start)
    killpg_calls = []
    kill_calls = []
    root_identity = []
    real_killpg = sandbox_module.os.killpg
    real_kill = sandbox_module.os.kill

    def recording_killpg(pgid, sig):
        killpg_calls.append((pgid, sig))
        return real_killpg(pgid, sig)

    def recording_kill(pid, sig):
        kill_calls.append((pid, sig))
        return real_kill(pid, sig)

    monkeypatch.setattr(sandbox_module.os, "killpg", recording_killpg)
    monkeypatch.setattr(sandbox_module.os, "kill", recording_kill)
    original_popen = sandbox_module.subprocess.Popen

    def popen_with_post_reap_failure(*args, **kwargs):
        proc = original_popen(*args, **kwargs)
        original_communicate = proc.communicate

        def communicate_and_fail_after_reap(timeout=None):
            stdout_text, stderr_text = original_communicate(timeout=timeout)
            assert proc.returncode is not None
            root_identity.append((proc.pid, proc._mbdsdr_root_start_time, victim_start))
            # Model the dangerous stale number at cleanup: the old root PID
            # has been reaped and now belongs to an unrelated session leader.
            proc.pid = victim.pid
            raise RuntimeError("forced failure after communicate reaped root")

        proc.communicate = communicate_and_fail_after_reap
        return proc

    monkeypatch.setattr(sandbox_module.subprocess, "Popen", popen_with_post_reap_failure)
    sb = Sandbox(work_dir=str(tmp_path), timeout_seconds=5)
    try:
        result = sb.execute("print('root exits before cleanup')")
        assert "forced failure after communicate reaped root" in result.error
        assert not any(pgid == victim.pid for pgid, _sig in killpg_calls), (
            "root starttime 不匹配时不得向复用 PID 的进程组发送信号"
        )
        assert victim.poll() is None, (
            f"不得通过复用 PID 误杀无关进程；identity={root_identity}, "
            f"kill={kill_calls}, killpg={killpg_calls}"
        )
        assert _linux_process_start_time(victim.pid) == victim_start
        assert "starttime" in result.error, "无法确认 root 身份时必须在 warning 中说明"
    finally:
        if victim.poll() is None:
            victim.kill()
        victim.wait(timeout=2.0)


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux /proc start-time identity")
def test_reaped_unknown_root_does_not_enumerate_unverified_pgid(monkeypatch):
    """root 不存在且无启动 starttime 时，不得枚举未锚定的原 PGID。"""
    reaped = subprocess.Popen(
        [sys.executable, "-c", "pass"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    reaped.wait(timeout=2.0)
    assert reaped.returncode is not None
    kill_calls = []

    def recording_kill(pid, sig):
        kill_calls.append((pid, sig))

    def forbidden_table_scan():
        raise AssertionError("root 身份未知时不应按数字 PGID 枚举")

    monkeypatch.setattr(sandbox_module.os, "kill", recording_kill)
    monkeypatch.setattr(Sandbox, "_linux_process_table", forbidden_table_scan)
    warning = Sandbox._terminate_process_tree(reaped)
    assert "starttime" in warning
    assert kill_calls == []


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux /proc process-state check")
@pytest.mark.parametrize("post_reap_error", [False, True])
def test_exited_parent_adopted_term_ignoring_group_child_is_killed(
    tmp_path, monkeypatch, post_reap_error
):
    """父进程先退出后，同 PGID 且忽略 TERM 的过继后代仍须在 TERM 后被 KILL。"""
    label = "post-reap" if post_reap_error else "pipe-timeout"
    root_pid_file = tmp_path / f"root-{label}.pid"
    child_pid_file = tmp_path / f"child-{label}.pid"
    child_pgid_file = tmp_path / f"child-{label}.pgid"
    child_code = (
        "import os, signal, time\n"
        "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
        f"with open({str(child_pid_file)!r}, 'w', encoding='utf-8') as f:\n"
        "    f.write(str(os.getpid()))\n"
        f"with open({str(child_pgid_file)!r}, 'w', encoding='utf-8') as f:\n"
        "    f.write(str(os.getpgid(0)))\n"
        "time.sleep(60)\n"
    )
    child_options = (
        "stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL"
        if post_reap_error
        else ""
    )
    parent_code = (
        "import os, subprocess, sys, time\n"
        f"with open({str(root_pid_file)!r}, 'w', encoding='utf-8') as f:\n"
        "    f.write(str(os.getpid()))\n"
        f"subprocess.Popen([sys.executable, '-c', {child_code!r}], {child_options})\n"
        f"while not os.path.exists({str(child_pgid_file)!r}):\n"
        "    time.sleep(0.01)\n"
    )
    _allow_process_spawn(monkeypatch)
    original_popen = sandbox_module.subprocess.Popen
    cleanup_snapshot = {}
    original_terminate = Sandbox._terminate_process_tree

    def capture_ppid_at_cleanup(self, proc):
        try:
            observed_child = int(child_pid_file.read_text(encoding="utf-8"))
            cleanup_snapshot["child_pid"] = observed_child
            cleanup_snapshot["child_start"] = _linux_process_start_time(observed_child)
            cleanup_snapshot["child_ppid"] = _linux_process_ppid(observed_child)
            cleanup_snapshot["root_pid"] = int(root_pid_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            pass
        return original_terminate(proc)

    monkeypatch.setattr(Sandbox, "_terminate_process_tree", capture_ppid_at_cleanup)
    if post_reap_error:
        def popen_with_post_reap_failure(*args, **kwargs):
            proc = original_popen(*args, **kwargs)
            original_communicate = proc.communicate

            def communicate_and_fail_after_reap(timeout=None):
                original_communicate(timeout=timeout)
                raise RuntimeError("forced failure after early parent exit")

            proc.communicate = communicate_and_fail_after_reap
            return proc

        monkeypatch.setattr(sandbox_module.subprocess, "Popen", popen_with_post_reap_failure)

    sb = Sandbox(work_dir=str(tmp_path), timeout_seconds=0.5)
    child_pid = None
    child_start = None
    try:
        result = sb.execute(parent_code)
        assert _wait_until(child_pid_file.exists)
        child_pid = int(child_pid_file.read_text(encoding="utf-8"))
        root_pid = int(root_pid_file.read_text(encoding="utf-8"))
        assert _wait_until(lambda: "child_ppid" in cleanup_snapshot)
        child_start = cleanup_snapshot["child_start"]
        assert child_start is not None
        assert cleanup_snapshot["child_pid"] == child_pid
        assert cleanup_snapshot["root_pid"] == root_pid
        assert cleanup_snapshot["child_ppid"] != root_pid, (
            "回归前提：清理入口处后代应已被过继，PPID 链无法再从 root 找到它"
        )
        assert int(child_pgid_file.read_text(encoding="utf-8")) == root_pid

        if post_reap_error:
            assert "forced failure after early parent exit" in result.error
            assert "root 已回收且 /proc 无此 PID" in result.error
            assert "双 fork 后过继且离组" in result.error
        else:
            assert result.timed_out is True
        assert _wait_until(lambda: not _linux_pid_running(child_pid)), (
            "父进程先退出且 wait 立即成功，也不能跳过对忽略 TERM 后代的 SIGKILL"
        )
    finally:
        if child_pid is not None:
            _kill_if_same_process(child_pid, child_start)
