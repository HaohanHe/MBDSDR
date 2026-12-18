#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""find_blob_reverts.py 的反证：两类已知回退必须命中，普通区间必须零命中。"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
SCRIPT = REPO / "scripts" / "find_blob_reverts.py"


def run(*args: str, timeout: float = 180.0) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(SCRIPT), *args],
        cwd=REPO,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=timeout,
    )


def test_detects_stale_index_writeback_f664638a() -> None:
    """`f664638a` 把 §6.10 前置规矩写回旧 blob：reflog 无 reset，但判据必须命中。"""
    out = run("--rev-range", "448d465f~1..4132d46f", "--paths", "docs/COORDINATION.md")
    assert out.returncode == 1, out.stdout + out.stderr
    assert "f664638a" in out.stdout
    assert "16f8cd09" in out.stdout
    assert "448d465f" in out.stdout
    assert "hits=1" in out.stdout


def test_detects_rolled_in_files_revert_09b53221() -> None:
    """`09b53221` 卷入的 4 个解码线文件被 `d8b40eb0` 退回：4 个路径各命中一次。"""
    out = run(
        "--rev-range",
        "09b53221~2..d8b40eb0",
        "--paths",
        "scripts/decode_sensitivity.py",
        "scripts/decoder_capability_report.py",
        "tests/test_decode_sensitivity.py",
        "docs/learn/decoder-capability-matrix.md",
    )
    assert out.returncode == 1, out.stdout + out.stderr
    assert "d8b40eb0" in out.stdout
    assert "09b53221" in out.stdout
    assert "hits=4" in out.stdout


def test_clean_range_has_zero_hits() -> None:
    """普通提交区间不得产生假阳性。"""
    out = run("--rev-range", "HEAD~20..HEAD")
    assert out.returncode == 0, out.stdout + out.stderr
    assert "hits=0" in out.stdout
    assert "REVERT" not in out.stdout


def test_json_output_is_machine_readable() -> None:
    out = run("--rev-range", "448d465f~1..4132d46f", "--paths", "docs/COORDINATION.md", "--json")
    assert out.returncode == 1, out.stderr
    data = json.loads(out.stdout)
    assert data["hits"][0]["restore_commit"].startswith("f664638a")
    assert data["hits"][0]["undone_commit"].startswith("16f8cd09")


def _write_allowlist(tmp_path: Path, entries: list) -> str:
    path = tmp_path / "allow.json"
    path.write_text(json.dumps({"version": 1, "entries": entries}, ensure_ascii=False),
                    encoding="utf-8")
    return str(path)


#: 已定性事件（`912cc6a1`→`b2d21c9c`→`03d1fd48`）所在的固定区间。
#: 不用 `HEAD~20..HEAD`：窗口会随时间滑走，用例就成了「今天红、下周绿」。
_KNOWN_RANGE = "912cc6a1^..03d1fd48"


def test_allowlist_is_what_suppresses_the_known_relocation_pair(tmp_path: Path) -> None:
    """反证：同区间换一张空放行表，那条命中必须回来。

    只证明「默认表在放行这一条」还不够——必须证明没有它就会红，否则放行表
    可能根本没生效（空转替身）。
    """
    out = run("--rev-range", _KNOWN_RANGE, "--allowlist",
              _write_allowlist(tmp_path, []))
    assert out.returncode == 1, out.stdout + out.stderr
    assert "REVERT docs/limitations-register.md" in out.stdout
    assert "hits=1" in out.stdout

    out2 = run("--rev-range", _KNOWN_RANGE)
    assert out2.returncode == 0, out2.stdout + out2.stderr
    assert "ALLOWED docs/limitations-register.md" in out2.stdout
    assert "REVERT" not in out2.stdout
    assert "hits=0 allowed=1" in out2.stdout


def test_allowlist_requires_exact_triple(tmp_path: Path) -> None:
    """放行条只按三哈希全等生效：把 restore 换成别的提交，命中必须仍算红。"""
    data = json.loads(
        (REPO / "docs" / "blob-revert-allowlist.json").read_text(encoding="utf-8"))
    entry = dict(data["entries"][0])
    assert entry["path"] == "docs/limitations-register.md"
    entry["restore_commit"] = "f664638a" + entry["restore_commit"][8:]
    out = run("--rev-range", _KNOWN_RANGE,
              "--allowlist", _write_allowlist(tmp_path, [entry]))
    assert out.returncode == 1, out.stdout + out.stderr
    assert "REVERT docs/limitations-register.md" in out.stdout
    assert "STALE_ALLOW" in out.stdout


def test_malformed_allowlist_fails_closed(tmp_path: Path) -> None:
    """放行表形状不合法 → 退出 2，绝不静默当成「没有命中」。"""
    bad = tmp_path / "bad.json"
    bad.write_text('{"entries": [{"path": "docs/x.md"}]}', encoding="utf-8")
    out = run("--rev-range", "HEAD~20..HEAD", "--allowlist", str(bad))
    assert out.returncode == 2, out.stdout + out.stderr
    assert "缺键" in out.stderr

    bad.write_text('{"entries": "oops"}', encoding="utf-8")
    out = run("--rev-range", "HEAD~20..HEAD", "--allowlist", str(bad))
    assert out.returncode == 2, out.stdout + out.stderr
    assert "entries" in out.stderr
