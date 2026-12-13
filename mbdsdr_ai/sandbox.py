# SPDX-License-Identifier: MIT
"""
MBDSDR AI 内核 - 沙箱执行环境
==============================
隔离的代码执行环境，用于自进化时代码修改的安全执行。

核心能力：
- 子进程隔离执行
- 超时控制
- RLIMIT_AS 地址空间内存上限（Linux 已验；无该接口的 POSIX、CPU 时间与 Windows 尚未强制）
- 工作目录隔离与危险操作预扫描；**不是容器/chroot，不宣称抵御恶意 Python 逃逸**
- 危险操作拦截（网络、文件系统、系统调用）
- 执行结果捕获（stdout、stderr、返回值、异常）
- 结构化失败：结果损坏、超时、内存错误均不得报成成功
"""

import json
import logging
import os
import sys
import signal
import time

import tempfile
import subprocess
import traceback
from pathlib import Path
from dataclasses import dataclass
from typing import Any, Dict, Optional, List

logger = logging.getLogger(__name__)


@dataclass
class SandboxResult:
    """沙箱执行结果。"""
    success: bool
    stdout: str = ""
    stderr: str = ""
    return_code: int = 0
    execution_time_ms: float = 0.0
    output: Any = None  # 解析后的输出（如果是 JSON）
    error: str = ""
    timed_out: bool = False

    def to_dict(self) -> Dict[str, Any]:
        return {
            "success": self.success,
            "stdout": self.stdout[:2000],
            "stderr": self.stderr[:2000],
            "return_code": self.return_code,
            "execution_time_ms": self.execution_time_ms,
            "output": self.output,
            "error": self.error,
            "timed_out": self.timed_out,
        }


# 危险模块黑名单（禁止导入）
DANGEROUS_MODULES = {
    "os.system", "os.popen", "subprocess", "socket", "http", "urllib",
    "requests", "shutil.rmtree", "ctypes", "importlib", "pickle",
    "eval", "exec", "compile", "__import__", "open", "file",
}

# 安全代码模板（在子进程中执行）
SAFE_EXEC_TEMPLATE = '''
import sys
import json
import traceback

# 拦截危险操作
class SafeModule:
    def __getattr__(self, name):
        raise PermissionError(f"模块 {{name}} 在沙箱中被禁用")

# 限制内置函数
safe_builtins = {{
    "print": print,
    "len": len,
    "range": range,
    "str": str,
    "int": int,
    "float": float,
    "list": list,
    "dict": dict,
    "set": set,
    "tuple": tuple,
    "bool": bool,
    "abs": abs,
    "min": min,
    "max": max,
    "sum": sum,
    "sorted": sorted,
    "reversed": reversed,
    "enumerate": enumerate,
    "zip": zip,
    "map": map,
    "filter": filter,
    "isinstance": isinstance,
    "Exception": Exception,
    "ValueError": ValueError,
    "TypeError": TypeError,
    "KeyError": KeyError,
    "IndexError": IndexError,
    "json": json,
}}

# 执行用户代码
try:
    exec(compile(USER_CODE, "<sandbox>", "exec"), {{"__builtins__": safe_builtins}}, {{}})
    result = {{"success": True}}
except Exception as e:
    result = {{
        "success": False,
        "error": f"{{type(e).__name__}}: {{e}}" if str(e) else type(e).__name__,
        "traceback": traceback.format_exc()
    }}

print("===SANDBOX_RESULT===")
print(json.dumps(result))
'''


class Sandbox:
    """
    沙箱执行环境。

    使用独立子进程/进程组执行受信生成的代码，支持超时、POSIX 地址空间限制
    与危险操作预扫描。它不是对抗恶意逃逸的安全边界；不可信代码仍应在容器
    或专用虚拟机中运行。
    """

    def __init__(
        self,
        work_dir: str = None,
        timeout_seconds: int = 10,
        max_memory_mb: int = 256,
        max_output_chars: int = 10000,
    ):
        self.work_dir = work_dir or tempfile.mkdtemp(prefix="mbdsdr_sandbox_")
        self.timeout_seconds = timeout_seconds
        self.max_memory_mb = max_memory_mb
        self.max_output_chars = max_output_chars
        self._execution_count = 0
        os.makedirs(self.work_dir, exist_ok=True)

    def _child_preexec_fn(self):
        """Apply address-space limits where the platform provides RLIMIT_AS."""
        if os.name != "posix":
            return None
        import resource
        limit_id = getattr(resource, "RLIMIT_AS", None)
        if limit_id is None:
            return None

        def apply_limits() -> None:
            if self.max_memory_mb > 0:
                limit = self.max_memory_mb * 1024 * 1024
                resource.setrlimit(limit_id, (limit, limit))

        return apply_limits

    @staticmethod
    def _linux_process_stat(pid: int) -> List[str]:
        stat = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8")
        return stat.rsplit(")", 1)[1].split()

    @classmethod
    def _linux_process_identity(cls, pid: int) -> Optional[str]:
        try:
            return cls._linux_process_stat(pid)[19]  # starttime field
        except (OSError, IndexError, ValueError):
            return None

    @classmethod
    def _linux_process_table(cls):
        """Snapshot PPID, start-time and PGID identities from /proc."""
        children: Dict[int, List[int]] = {}
        identities: Dict[int, str] = {}
        groups: Dict[int, Dict[int, str]] = {}
        for entry in Path("/proc").iterdir():
            if not entry.name.isdigit():
                continue
            try:
                stat = (entry / "stat").read_text(encoding="utf-8")
                fields = stat.rsplit(")", 1)[1].split()
                pid = int(entry.name)
                ppid = int(fields[1])
                pgid = int(fields[2])
                start_time = fields[19]
            except (OSError, ValueError, IndexError):
                continue
            identities[pid] = start_time
            children.setdefault(ppid, []).append(pid)
            groups.setdefault(pgid, {})[pid] = start_time
        return children, identities, groups

    @classmethod
    def _linux_descendants(cls, root_pid: int) -> Dict[int, str]:
        """Return PID -> start-time identity for visible PPID descendants."""
        children, identities, _groups = cls._linux_process_table()
        found: Dict[int, str] = {}
        frontier = [root_pid]
        while frontier:
            parent = frontier.pop()
            for child in children.get(parent, []):
                if child not in found:
                    found[child] = identities[child]
                    frontier.append(child)
        return found

    @classmethod
    def _signal_pids(cls, identities: Dict[int, str], sig) -> None:
        for pid, start_time in identities.items():
            if cls._linux_process_identity(pid) != start_time:
                continue  # exited and PID reused; never signal a stranger
            try:
                os.kill(pid, sig)
            except ProcessLookupError:
                pass

    @classmethod
    def _linux_cleanup_targets(
        cls,
        root_pid: int,
        expected_start: Optional[str],
        expected_pgid: Optional[int] = None,
        known: Optional[Dict[int, str]] = None,
    ):
        """Locate only members whose /proc identity can be established.

        Returns ``(PID -> starttime, state, warning)``.  ``state`` is one of
        ``alive``, ``absent``, ``mismatch`` or ``unknown``.  A live root with a
        mismatching starttime means its PID was reused: its current group must
        not be touched.  Once the root is absent, the original PGID remains a
        safe group anchor while it has members; if the PID was reused as a new
        group leader, the live-root mismatch check wins instead.
        """
        residual_warning = (
            "；仍可能存在双 fork 后过继且离组的后代，无法安全定位"
        )
        mismatch_warning = (
            "；root PID 的 /proc starttime 与启动身份不一致或缺失，"
            "可能已回收并复用；未触碰该 PID 当前进程组，组外/过继后代状态未确认"
        )
        try:
            root_fields = cls._linux_process_stat(root_pid)
            actual_start = root_fields[19]
            current_pgid = int(root_fields[2])
            root_absent = False
        except FileNotFoundError:
            root_absent = True
            current_pgid = None
        except (OSError, IndexError, ValueError):
            return {}, "unknown", (
                "；无法确认 root PID 的 /proc starttime，未触碰其进程组；"
                "组外/过继后代状态未确认"
            )
        else:
            if expected_start is None or actual_start != expected_start:
                return {}, "mismatch", mismatch_warning
        if expected_start is None:
            # Without the root token, a numeric PGID whose leader has vanished
            # cannot be distinguished from a later unrelated group.
            return {}, "unknown", mismatch_warning
        if expected_pgid is not None:
            root_pgid = expected_pgid
        elif not root_absent:
            root_pgid = current_pgid
        else:
            return {}, "unknown", (
                "；root 已不存在且启动 PGID 未记录，无法安全按原进程组枚举；"
                "组外/过继后代状态未确认" + residual_warning
            )

        try:
            children, identities, groups = cls._linux_process_table()
        except OSError:
            if root_absent:
                return {}, "unknown", (
                    "；无法扫描 /proc 并按原 PGID 定位成员，"
                    "setsid/过继后代状态未确认" + residual_warning
                )
            return {root_pid: expected_start}, "alive", (
                "；无法扫描 /proc 完整进程表，setsid/过继后代状态未确认"
                + residual_warning
            )

        root_gone = root_absent and root_pid not in identities
        if not root_gone and identities.get(root_pid) != expected_start:
            return {}, "mismatch", mismatch_warning

        known = known or {}
        found: Dict[int, str] = {}
        frontier = []
        if not root_gone:
            found[root_pid] = expected_start
            frontier.append(root_pid)
        for pid, start_time in known.items():
            # Never traverse from a PID that exited and was reused.
            if identities.get(pid) == start_time:
                found.setdefault(pid, start_time)
                frontier.append(pid)

        while frontier:
            parent = frontier.pop()
            for child in children.get(parent, []):
                if child in known and identities[child] != known[child]:
                    continue
                if child not in found:
                    found[child] = identities[child]
                    frontier.append(child)

        for pid, start_time in groups.get(root_pgid, {}).items():
            if pid in known:
                # Do not let a fresh /proc snapshot replace an identity that
                # was recorded before SIGTERM: that would re-admit a reused PID.
                if identities.get(pid) == known[pid]:
                    found[pid] = known[pid]
                continue
            found.setdefault(pid, start_time)
        if root_gone:
            return found, "absent", (
                "；root 已回收且 /proc 无此 PID，PPID 祖先链不可用；"
                "已按原 PGID 和已确认身份的后代逐 PID 校验 starttime"
                + residual_warning
            )
        warning = residual_warning
        if current_pgid != root_pgid:
            warning += "；root 已离开启动时的进程组，原 PGID 与 PPID 链外状态未确认"
        return found, "alive", warning

    @classmethod
    def _terminate_process_tree(cls, proc: subprocess.Popen) -> str:
        """Terminate the child, its group and visible descendants.

        Linux anchors the root and every signalled PID with /proc starttime.
        Same-PGID and still-traceable PPID descendants receive SIGKILL after
        SIGTERM even when ``wait`` succeeds immediately.  A double-forked and
        reparented process that also left the group is no longer identifiable;
        callers receive a warning when its location cannot be established.
        Other platforms retain the process-group best effort.
        """
        warning = ""
        visible: Dict[int, str] = {}
        linux = sys.platform.startswith("linux")
        root_pid = proc.pid
        expected_start = getattr(proc, "_mbdsdr_root_start_time", None)
        expected_pgid = getattr(proc, "_mbdsdr_root_pgid", None)
        if linux and expected_start is None and proc.returncode is None:
            expected_start = cls._linux_process_identity(root_pid)

        try:
            if linux:
                visible, root_state, warning = cls._linux_cleanup_targets(
                    root_pid, expected_start, expected_pgid
                )
                if root_state in {"mismatch", "unknown"}:
                    return warning
                cls._signal_pids(visible, signal.SIGTERM)
            elif os.name == "posix":
                try:
                    os.killpg(root_pid, signal.SIGTERM)
                except ProcessLookupError:
                    pass
            else:
                proc.send_signal(signal.CTRL_BREAK_EVENT)

            try:
                proc.wait(timeout=1.0)
            except subprocess.TimeoutExpired:
                if linux:
                    refreshed, state, refresh_warning = cls._linux_cleanup_targets(
                        root_pid, expected_start, expected_pgid, visible
                    )
                    if refresh_warning and refresh_warning not in warning:
                        warning += refresh_warning
                    if state not in {"mismatch", "unknown"}:
                        visible.update(refreshed)
                    cls._signal_pids(visible, signal.SIGKILL)
                elif os.name == "posix":
                    try:
                        os.killpg(root_pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                else:
                    proc.kill()
                try:
                    proc.wait(timeout=1.0)
                except subprocess.TimeoutExpired:
                    warning += "；直接子进程在 SIGKILL 后仍未回收"

            if linux:
                # This must run after both immediate and timed-out waits: an
                # exited root says nothing about adopted group descendants.
                refreshed, state, refresh_warning = cls._linux_cleanup_targets(
                    root_pid, expected_start, expected_pgid, visible
                )
                if refresh_warning and refresh_warning not in warning:
                    warning += refresh_warning
                if state not in {"mismatch", "unknown"}:
                    visible.update(refreshed)
                cls._signal_pids(visible, signal.SIGKILL)
            return warning
        except (ProcessLookupError, PermissionError, OSError):
            try:
                if not linux:
                    proc.kill()
                    proc.wait(timeout=1.0)
                cls._signal_pids(visible, signal.SIGKILL)
                return warning + "；进程组清理出现异常，已按已确认身份强制清理可见后代，其余状态未确认"
            except (OSError, subprocess.TimeoutExpired):
                return warning + "；进程清理失败，可能仍有执行后代存活"

    def _scan_dangerous_code(self, code: str) -> Optional[str]:
        """预扫描代码，检测危险操作。返回危险描述或 None。"""
        import re
        # 危险导入模式
        dangerous_imports = [
            r'^\s*import\s+os\b', r'^\s*import\s+subprocess\b',
            r'^\s*import\s+socket\b', r'^\s*import\s+shutil\b',
            r'^\s*import\s+ctypes\b', r'^\s*import\s+pickle\b',
            r'^\s*import\s+importlib\b', r'^\s*import\s+sys\b',
            r'^\s*from\s+os\b', r'^\s*from\s+subprocess\b',
            r'^\s*from\s+socket\b', r'^\s*from\s+shutil\b',
            r'^\s*__import__\s*\(', r'^\s*eval\s*\(',
            r'^\s*exec\s*\(', r'^\s*compile\s*\(',
            r'^\s*open\s*\(', r'^\s*os\.system\b',
            r'^\s*os\.popen\b', r'^\s*subprocess\.(call|run|Popen|check_output)',
            r'^\s*shutil\.(rmtree|move|copy)', r'^\s*socket\.socket',
        ]
        for pattern in dangerous_imports:
            if re.search(pattern, code, re.MULTILINE):
                return f"检测到危险操作: {pattern.strip()}"
        return None

    def execute(self, code: str, inputs: Dict[str, Any] = None) -> SandboxResult:
        """
        在沙箱中执行 Python 代码。

        code: 要执行的代码
        inputs: 输入变量（会作为全局变量注入）
        """
        start_time = time.time()
        self._execution_count += 1

        # 预扫描危险代码
        danger = self._scan_dangerous_code(code)
        if danger:
            return SandboxResult(
                success=False,
                error=f"代码被沙箱拦截: {danger}",
                execution_time_ms=(time.time() - start_time) * 1000,
            )

        # 准备输入
        input_json = json.dumps(inputs or {}, ensure_ascii=False)

        # 使用安全执行模板包装用户代码
        # 把用户代码转义为 Python 字符串字面量，确保 compile() 收到字符串
        escaped_code = code.replace('\\', '\\\\').replace('"', '\\"').replace('\n', '\\n')
        safe_code = SAFE_EXEC_TEMPLATE.replace("USER_CODE", f'"{escaped_code}"')
        # 还原模板中的花括号转义（{{ -> {, }} -> }）
        safe_code = safe_code.replace("{{", "{").replace("}}", "}")
        safe_code = f"INPUT_DATA = {input_json}\n" + safe_code

        # 写入临时文件
        code_file = os.path.join(self.work_dir, f"code_{self._execution_count}.py")
        with open(code_file, "w", encoding="utf-8") as f:
            f.write(safe_code)

        proc = None
        try:
            # 每次执行独立进程组；超时才能回收用户代码派生的整棵进程树。
            popen_options = {}
            if os.name == "posix":
                popen_options["start_new_session"] = True
            else:
                popen_options["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
            proc = subprocess.Popen(
                [sys.executable, code_file],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                cwd=self.work_dir,
                env={
                    "PATH": "/usr/bin:/bin",
                    "PYTHONPATH": "",
                    "PYTHONDONTWRITEBYTECODE": "1",
                },
                preexec_fn=self._child_preexec_fn(),
                **popen_options,
            )
            if sys.platform.startswith("linux"):
                # start_new_session makes the original PGID equal to root PID.
                # Do not replace it with a later, possibly setsid-changed PGID.
                proc._mbdsdr_root_pgid = proc.pid
                try:
                    root_fields = self._linux_process_stat(proc.pid)
                    proc._mbdsdr_root_start_time = root_fields[19]
                except (OSError, IndexError, ValueError):
                    proc._mbdsdr_root_start_time = None
            stdout_text, stderr_text = proc.communicate(timeout=self.timeout_seconds)

            stdout = stdout_text[:self.max_output_chars]
            stderr = stderr_text[:self.max_output_chars]

            # 解析结果
            output = None
            result_error = ""
            stdout_truncated = len(stdout_text) > self.max_output_chars
            if stdout_truncated:
                # A prefix may contain an earlier success marker while a later
                # failure result was cut off. No structured result from a
                # truncated stream is authoritative, even if JSON parses.
                result_error = (
                    "沙箱结果解析失败："
                    f"输出超过 {self.max_output_chars} 字符被截断，"
                    "最终结果不可信，已拒绝采用任何前缀结果"
                )
            elif "===SANDBOX_RESULT===" in stdout:
                parts = stdout.split("===SANDBOX_RESULT===")
                if len(parts) > 1:
                    try:
                        parsed = json.loads(parts[-1].strip())
                    except (ValueError, TypeError) as exc:
                        # 打了结果标记却给不出合法 JSON：不能当作「没有输出」
                        result_error = f"沙箱结果解析失败（{type(exc).__name__}: {exc}）"
                    else:
                        if isinstance(parsed, dict):
                            output = parsed
                        else:
                            result_error = (
                                f"沙箱结果不是 JSON 对象，而是 {type(parsed).__name__}")
            elif stdout_truncated:
                # 截断把结果标记连同载荷一起切掉：同样不能报成功
                result_error = (
                    f"沙箱输出超过 {self.max_output_chars} 字符被截断，结果载荷不完整")

            success = (
                proc.returncode == 0
                and not result_error
                and (output is None or output.get("success", True))
            )
            error = result_error
            if output and not output.get("success", True):
                error = output.get("error", "") or error

            return SandboxResult(
                success=success,
                stdout=stdout,
                stderr=stderr,
                return_code=proc.returncode,
                execution_time_ms=(time.time() - start_time) * 1000,
                output=output,
                error=error,
                timed_out=False,
            )

        except subprocess.TimeoutExpired:
            cleanup_warning = self._terminate_process_tree(proc) if proc is not None else ""
            return SandboxResult(
                success=False,
                error=f"执行超时 ({self.timeout_seconds}秒){cleanup_warning}",
                execution_time_ms=(time.time() - start_time) * 1000,
                timed_out=True,
            )
        except Exception as e:
            cleanup_warning = (
                self._terminate_process_tree(proc) if proc is not None else ""
            )
            return SandboxResult(
                success=False,
                error=f"{type(e).__name__}: {e}{cleanup_warning}",
                execution_time_ms=(time.time() - start_time) * 1000,
            )
        finally:
            # 清理临时文件
            try:
                os.remove(code_file)
            except Exception as e:
                # 临时文件删不掉不改变执行结果，但留下痕迹便于查泄漏
                logger.debug("沙箱临时文件删除失败: %s（%s）", code_file, e)

    def execute_function(self, func_code: str, func_name: str, args: list = None,
                         kwargs: dict = None) -> SandboxResult:
        """
        在沙箱中执行一个函数。

        func_code: 函数定义代码
        func_name: 函数名
        args/kwargs: 调用参数
        """
        call_code = f'\n\n_result = {func_name}(*{json.dumps(args or [])}, **{json.dumps(kwargs or {})})\nprint("===SANDBOX_RESULT===")\nprint(json.dumps({{"result": _result}}, default=str))'
        return self.execute(func_code + call_code)

    def validate_code(self, code: str) -> Dict[str, Any]:
        """
        静态检查代码安全性。

        返回：
        {
            "safe": bool,
            "warnings": [...],
            "dangerous_patterns": [...],
        }
        """
        warnings = []
        dangerous = []

        # 检查危险模式
        for pattern in DANGEROUS_MODULES:
            if pattern in code:
                dangerous.append(pattern)

        # 检查文件操作
        if "open(" in code and "open(" not in code.replace("open(", ""):
            warnings.append("检测到文件操作，沙箱中文件系统是隔离的")

        # 检查网络操作
        if any(kw in code for kw in ["socket", "http", "urllib", "requests"]):
            dangerous.append("network_operation")

        # 检查系统调用
        if any(kw in code for kw in ["system(", "popen(", "subprocess", "os.exec"]):
            dangerous.append("system_call")

        return {
            "safe": len(dangerous) == 0,
            "warnings": warnings,
            "dangerous_patterns": dangerous,
        }

    def cleanup(self):
        """清理沙箱工作目录。"""
        try:
            import shutil
            shutil.rmtree(self.work_dir, ignore_errors=True)
        except Exception as e:
            # ignore_errors 已吞掉删除错误；这里只剩导入/路径级异常
            logger.debug("沙箱工作目录清理失败: %s（%s）", self.work_dir, e)

    def get_stats(self) -> Dict[str, Any]:
        """获取沙箱统计。"""
        return {
            "execution_count": self._execution_count,
            "work_dir": self.work_dir,
            "timeout_seconds": self.timeout_seconds,
            "max_memory_mb": self.max_memory_mb,
        }
