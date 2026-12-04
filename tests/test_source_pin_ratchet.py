#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""源码文本 pin 棘轮闸门：基线只许减，新增即红。

口径与 `scripts/audit_source_text_pins.py` 一致（作用域感知，不做跨函数
变量名传染）。基线 `docs/source-pin-ratchet-baseline.json` 建表于
2026-11-06，2026-11-13 K19 收口后为 58 条 = 存量 56 + 2 条人工验收卡
文档判据（逐条带 `reason`，见基线末尾两条）。2026-11-22 追加 14 条：
`test_pass_time_single_source.py` 的 TimelineEngine 台账行与三处消费方
文本守卫（数值由 `grid_manifest` 拼出、定性语义与「整文件无旧文案」只能
文本断言），基线 72 条，逐条带 owner/reason。2026-11-30 登记 1 条
SHA-pinned 数据的 CRLF 负向守卫，基线 73 条。2026-12-05 将桌面 Python
菜单/工厂 pin 改为 AST 语义断言，仅新增 7 条无法由 Python 行为测试替代的
远程浏览器跨语言安全契约，基线 80 条。

* 每条必须带 `owner` + `reason`（新增/保留条目必须写明归属与理由）；
* 当前扫描命中集 `-` 基线非空 → 红（新增源码 pin 必须先改成行为断言）；
* 基线条目数必须与 `BUILT_AT` 相等：删条目后不同步下调上限 → 红；
  例外只允许「确实只能文本断言」的条目带理由登记，且必须同步上调；
* 删除基线条目（pin 已被改成行为断言）是允许的，删后仍绿。
"""
from __future__ import annotations

import json
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import audit_source_text_pins as scanner  # noqa: E402

BASELINE = ROOT / "docs" / "source-pin-ratchet-baseline.json"
BUILT_AT = 80
KEY_FIELDS = ("path", "func", "pinned")


def _entries() -> list[dict]:
    data = json.loads(BASELINE.read_text(encoding="utf-8"))
    assert data.get("scanner") == "scripts/audit_source_text_pins.py", \
        "基线不是由当前扫描器生成的"
    assert data.get("built_count") == len(data.get("entries") or []), \
        "baseline built_count 与条目数不一致"
    return data["entries"]


def _key(item: dict) -> tuple:
    return tuple(item[field] for field in KEY_FIELDS)


def _current_hits() -> list[dict]:
    hits: list[dict] = []
    for path in sorted((ROOT / "tests").rglob("*.py")):
        for hit in scanner.scan_file(path):
            if "error" in hit:
                raise AssertionError(f"扫描器解析失败，闸门不能带病放行：{hit}")
            # 读回测试自己写在 tmp_path 下的运行期数据（报告/临时仓库/生成物）
            # 属于行为断言，不是源码文本 pin；扫描器按 origin 明确区分。
            if hit.get("origin") == "tmp":
                continue
            hits.append(hit)
    return hits


def test_tmp_path_reads_are_not_source_pins(tmp_path, monkeypatch):
    """读回测试自己写到 tmp_path 的运行期数据 → origin=tmp，棘轮不计。"""
    monkeypatch.setattr(scanner, "ROOT", tmp_path)
    target = tmp_path / "test_sample.py"
    target.write_text(
        "def test_x(tmp_path):\n"
        "    p = tmp_path / 'a.md'\n"
        "    p.write_text('hi', encoding='utf-8')\n"
        "    raw = p.read_text(encoding='utf-8')\n"
        "    assert 'hi' in raw\n",
        encoding="utf-8",
    )
    hits = scanner.scan_file(target)
    assert hits, "扫描器应仍逐条报告（不静默）"
    assert all(hit["origin"] == "tmp" for hit in hits), hits


def test_source_file_reads_stay_pins(tmp_path, monkeypatch):
    """读仓库内源码文本 → origin=source，棘轮仍按源码 pin 计。"""
    monkeypatch.setattr(scanner, "ROOT", tmp_path)
    (tmp_path / "mod.py").write_text("FOO = 1\n", encoding="utf-8")
    target = tmp_path / "test_sample.py"
    target.write_text(
        "from pathlib import Path\n"
        "ROOT = Path(__file__).parent\n"
        "def test_x():\n"
        "    src = (ROOT / 'mod.py').read_text(encoding='utf-8')\n"
        "    assert 'FOO = 1' in src\n",
        encoding="utf-8",
    )
    hits = scanner.scan_file(target)
    assert hits, "真源码 pin 不能被 tmp 规则漏掉"
    assert all(hit["origin"] == "source" for hit in hits), hits


def test_baseline_is_well_formed():
    entries = _entries()
    assert entries, "基线为空：闸门没有可比的存量清单"
    for index, entry in enumerate(entries, 1):
        for field in ("path", "func", "pinned", "owner", "reason"):
            assert entry.get(field), (
                f"基线第 {index} 条缺 {field}：新增/保留条目必须带 owner + 理由")
        assert entry["path"].startswith("tests/"), entry["path"]


def test_baseline_count_matches_ceiling():
    entries = _entries()
    assert len(entries) == BUILT_AT, (
        f"基线条数与 BUILT_AT 不一致：entries={len(entries)}，BUILT_AT={BUILT_AT}。"
        " 删条目（pin 已改行为断言）后必须同步下调 BUILT_AT（只减不增）；"
        " 只删条目不改 BUILT_AT 会让闸门失去上限，必须红。")


def test_no_new_source_text_pins():
    baseline = Counter(_key(e) for e in _entries())
    current = Counter(_key(h) for h in _current_hits())
    new = current - baseline
    if new:
        detail = "\n".join(
            f"  {path}::{func}  钉 {pinned!r}  ×{count}"
            for (path, func, pinned), count in sorted(new.items())
        )
        raise AssertionError(
            "新增源码文本 pin（必须改成行为断言，或由 owner 在基线写明理由）：\n"
            + detail)
