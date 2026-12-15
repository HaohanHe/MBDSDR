# SPDX-License-Identifier: MIT
"""
帮助条目的界面路径 ↔ 源码字面量守门
====================================

帮助文案里写了「设置 → 存储与日志」「顶栏点连接」这类路径。控件一改名、
面板一搬家，文案就变成假话，而用户照着做会一直找不到。

检查本身在 ``scripts/check_help_paths.py``（自动 ``git grep``，不再手维护
「词 → 文件」映射表）：
  * 每个「」里的界面词，必须在生产源码里作为**字符串字面量**出现；
  * ``→`` 链的每一段单独成立（一段找不到就红）；
  * 「设置 → X」的 X 必须真的是 ``settings_panel.PANEL_SECTIONS`` 里渲染的节，
    不能用 schema 侧 ``GROUP_ORDER`` 顶替（面板重排后旧名会假绿）；
  * 文档第三节引用的渲染点行号必须仍落在渲染字面量上（防行号漂移）；
  * 文案承诺的操作结果（采样率整数倍、最短一帧等）必须有代码机制支撑。

反证用例会临时把某个路径词改成源码里不存在的词，断言检查必须变红——
防止检查因为「文案自己就是字符串字面量」而自证通过。

只读源码文本，不启动 Qt、不改 UI。
"""
import os
import re
import subprocess
import sys

import pytest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _ROOT)
sys.path.insert(0, os.path.join(_ROOT, "desktop"))
sys.path.insert(0, os.path.join(_ROOT, "scripts"))

import troubleshooting as ts  # noqa: E402
import check_help_paths as chp  # noqa: E402


def _help_texts():
    """所有用户可见的帮助条目：精选 + 族级 + 逐码。"""
    texts = dict(ts.NEXT_STEPS)
    texts.update({"族:" + k: v for k, v in ts.VISIBLE_NEXT_STEPS.items()})
    texts.update({"码:" + k: v for k, v in ts.CODE_NEXT_STEPS.items()})
    return texts


def test_every_path_segment_is_a_real_ui_literal():
    """帮助里点名的每个控件/页签，都必须在生产源码里作为字面量存在。"""
    problems = chp.check_paths()
    assert not problems, "\n".join(problems)


def test_settings_path_depth_matches_real_groups():
    """「设置」→「X」：X 必须是设置面板真实渲染的节（PANEL_SECTIONS）。"""
    import re

    groups = set(chp.rendered_settings_sections())
    assert groups, "解析不到 settings_panel.PANEL_SECTIONS"
    problems = []
    for key, text in _help_texts().items():
        for group in re.findall(r"「设置」\s*→\s*「([^」]+)」", text):
            if group not in groups:
                problems.append(f"{key}: 设置面板里没有「{group}」这一节")
    assert not problems, "\n".join(problems)


def test_counterexample_stale_settings_page_turns_red(monkeypatch):
    """反证：旧节名「存储与日志」只活在 schema 分组里，必须报红。"""
    assert "存储与日志" not in chp.rendered_settings_sections()
    monkeypatch.setitem(
        ts.NEXT_STEPS, "disk_full",
        "在「设置」→「存储与日志」把「录音目录」`record_dir` 换盘。")
    problems = chp.check_paths()
    assert any("存储与日志" in p for p in problems), problems


def test_doc_render_points_still_exist():
    """文档里的渲染点行号必须仍落在真实渲染字面量上（行号漂了就红）。"""
    problems = chp.check_render_points()
    assert not problems, "\n".join(problems)


def test_advice_mechanisms_exist_in_code():
    """文案承诺「改了就会生效」的机制，代码里必须真的存在。"""
    problems = chp.check_mechanisms()
    assert not problems, "\n".join(problems)


def test_counterexample_nonexistent_word_turns_red(monkeypatch):
    """反证：把精选条目的路径词改成源码里不存在的词 → 必须报红。"""
    monkeypatch.setitem(
        ts.NEXT_STEPS, "empty_signal",
        "在「频谱」页签确认有信号，再把「控制」面板的「量子门限」往左调松。")
    problems = chp.check_paths()
    assert any("量子门限" in p for p in problems), problems


def test_counterexample_nonexistent_code_step_turns_red(monkeypatch):
    """反证：把逐码建议里的路径词改成不存在的词 → 必须报红。"""
    monkeypatch.setitem(
        ts.CODE_NEXT_STEPS, "crc_failed",
        "在「控制」页签降低「量子带宽」后重录。")
    problems = chp.check_paths()
    assert any("量子带宽" in p for p in problems), problems


def _git(cwd, *args):
    subprocess.run(["git", "-C", str(cwd), *args],
                   check=True, capture_output=True, text=True)


def test_render_points_read_head_not_worktree(tmp_path, monkeypatch):
    """口径反证：工作树有未提交改动、HEAD 干净时，默认绿、--worktree 红。"""
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    _git(repo, "config", "user.email", "ci@example.com")
    _git(repo, "config", "user.name", "ci")
    src = repo / "desktop" / "status_panel.py"
    src.parent.mkdir()
    src.write_text('A = 1\nB = 2\nDECODE_ERROR_LABELS = "错误码 "\nC = 4\n',
                   encoding="utf-8")
    doc = repo / "docs" / "error-code-visibility.md"
    doc.parent.mkdir()
    doc.write_text("## 三、通道\n\n- **P2** `desktop/status_panel.py:3`\n\n## 五、其它\n",
                   encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "fixture")
    # 工作树插一行把渲染点从 :3 推到 :4，不提交
    src.write_text('A = 1\nB = 2\nX = 3\nDECODE_ERROR_LABELS = "错误码 "\nC = 4\n',
                   encoding="utf-8")

    monkeypatch.setattr(chp, "_ROOT", str(repo))
    monkeypatch.setattr(chp, "_DOC", str(doc))
    try:
        chp.set_source("head")
        assert chp.check_render_points() == []
        chp.set_source("worktree")
        problems = chp.check_render_points()
        assert problems and "文档行号漂移" in problems[0], problems
    finally:
        chp.set_source("head")


def test_bare_path_line_out_of_range_turns_red(tmp_path, monkeypatch):
    """反证：不带 hash 的裸 `path:N` 也进池，且全文扫描（不再有章节窗口）。

    §九 在旧的「§三–§五」窗口之外；把它的行号写成越界值，必须报红。
    """
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    _git(repo, "config", "user.email", "ci@example.com")
    _git(repo, "config", "user.name", "ci")
    src = repo / "desktop" / "status_panel.py"
    src.parent.mkdir()
    src.write_text('A = 1\nB = 2\nC = 3\n', encoding="utf-8")
    doc = repo / "docs" / "error-code-visibility.md"
    doc.parent.mkdir()
    doc.write_text("## 三、通道\n\n- 说明 `desktop/status_panel.py:2`\n\n"
                   "## 九、历史账\n\n- 旧账 `desktop/status_panel.py:99`\n",
                   encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "fixture")

    monkeypatch.setattr(chp, "_ROOT", str(repo))
    monkeypatch.setattr(chp, "_DOC", str(doc))
    try:
        chp.set_source("head")
        problems = chp.check_render_points()
        assert any("越界" in p and ":99" in p for p in problems), problems
    finally:
        chp.set_source("head")


# ---------------------------------------------------------------------------
# 文案里的「设置 → X」导航路径：按结构解析，逐条核对设置页真实分组名
# ---------------------------------------------------------------------------
@pytest.fixture
def worktree_source():
    """扫工作树：反证要能在未提交的文案上生效。"""
    chp.set_source("worktree")
    try:
        yield
    finally:
        chp.set_source("head")


def test_settings_nav_paths_point_to_rendered_sections(worktree_source):
    """帮助/文案里的「设置 → X …」链，X 必须是设置页真实渲染的分组。

    分组名从 ``settings_panel.PANEL_SECTIONS`` 解析，不从这里手抄一份；
    路径按 ``→`` 分段后看**位置**（第一段是「设置」才校验第二段），
    不是「文案里出现过某个分组词」。
    """
    problems, deferred, rows = chp.check_settings_nav_paths()
    groups = " / ".join(sorted(chp.rendered_settings_sections()))
    origins = {row["origin"] for row in rows}
    assert "desktop/troubleshooting.py" in origins, (
        f"扫描器没覆盖帮助文案本体，实际来源：{sorted(origins)}")
    assert any(row["ok"] for row in rows), "没有任何一条路径通过，扫描器很可能失效"
    assert not problems, "\n".join(problems) + f"\n设置页现有分组：{groups}"
    assert all("未纳入闸门" in d for d in deferred), (
        f"被他人占用/禁改的过期路径必须显式标注原因：{deferred}")


def test_counterexample_unknown_settings_group_turns_red():
    """反证①：把某条文案的分组名改成不存在的名字 → 必须红并列出真实分组。"""
    problems, _deferred, rows = chp.check_settings_nav_paths([
        ("desktop/adsb_panel.py", 90,
         "请在「设置 → 子虚乌有 → 观测地点纬度/经度」填写")])
    assert len(rows) == 1 and rows[0]["group"] == "子虚乌有", rows
    assert problems and "子虚乌有" in problems[0], problems
    for real in ("外观与语言", "天文观测", "数据与操作"):
        assert real in problems[0], (
            f"报错必须列出设置页真实分组，实际：{problems[0]}")


def test_counterexample_renamed_settings_group_turns_red(
        worktree_source, monkeypatch):
    """反证②：设置页某分组改名、帮助不改 → 必须红。

    不改 ``desktop/settings_panel.py``（他线正在改），用等价的内存替换。
    """
    real = chp.rendered_settings_sections()
    renamed = {("星辰观测" if k == "天文观测" else k): v
               for k, v in real.items()}
    assert "天文观测" in real
    assert "天文观测" not in renamed and "星辰观测" in renamed
    monkeypatch.setattr(chp, "rendered_settings_sections", lambda: renamed)
    problems, _deferred, _rows = chp.check_settings_nav_paths()
    assert any("天文观测" in p for p in problems), problems


def test_settings_nav_paths_check_item_names_not_only_groups(worktree_source):
    """第三段（设置 → 分组 → 项）也必须对得上真实行标题，不能只看分组。

    反证力来自「不是空转」：现存三条三段路径（`adsb_panel.py:90`、
    `rf_sky_view.py:4539/7420`）里的项名必须真被核过并判 ok——若核验器把
    ``item_ok`` 恒置 True，下面的错别字反证就红不了。
    """
    _problems, _deferred, rows = chp.check_settings_nav_paths()
    deep = [r for r in rows if len(r["chain"]) >= 3]
    assert deep, "扫不到任何三段路径，项名核验等于空转"
    for r in deep:
        if r["ok"]:
            assert r["item_ok"], f"项名核不过：{r['origin']}:{r['line']} {r['chain']}"
    labels = chp.rendered_setting_labels()
    assert "观测地点纬度" in labels.get("天文观测", ()), (
        f"节→行标题解析失败：{labels}")


def test_counterexample_typo_in_settings_item_turns_red():
    """反证③：分组对、项名写错一个字 → 必须红并列出该组真实行标题。"""
    problems, _deferred, rows = chp.check_settings_nav_paths([
        ("desktop/adsb_panel.py", 90,
         "请在「设置 → 天文观测 → 观测地点纬经度」填写")])
    assert len(rows) == 1 and rows[0]["item"] == "观测地点纬经度", rows
    assert problems and "观测地点纬经度" in problems[0], problems
    assert "观测地点纬度" in problems[0], (
        f"报错必须列出该组真实行标题，实际：{problems[0]}")


def test_counterexample_item_under_wrong_group_turns_red():
    """反证④：项名真实但挂错分组 → 红，并指出去哪一组。"""
    problems, _deferred, _rows = chp.check_settings_nav_paths([
        ("desktop/adsb_panel.py", 90,
         "请在「设置 → 数据与操作 → 观测地点纬度」填写")])
    assert problems, "项名真实但分组错，必须红"
    assert "该项在「天文观测」下" in problems[0], problems[0]


def test_old_group_mentioned_outside_a_path_is_not_reported():
    """结构判据：不是「设置 → X」链的同名提及不算路径，不误报。

    例如「在『设置』页『卫星与多普勒』核对」只是说明文字，没有箭头链；
    把它按关键词报红，就是「扫到关键词就报」。
    """
    problems, _deferred, rows = chp.check_settings_nav_paths([
        ("mbdsdr_ai/error_catalog.py", 175,
         "在「设置」页「卫星与多普勒」核对「观测地点纬度」「观测地点经度」")])
    assert rows == [] and problems == [], (rows, problems)


def _row_is_clean(row):
    return bool(row["ok"]) and bool(row["item_ok"])


def test_deferred_list_self_invalidates(worktree_source):
    """延迟表不能变成静默白名单：原因要有据、条目要会过期。

    延迟（``_SCAN_DEFERRED``）的设计是「归他线/禁改，只报告不进闸门」，最怕
    的是：他线改完了、文案已经对得上，条目还挂在那里——那时它就退化成
    谁也不会再看的白名单。所以这条测试对每条延迟硬性要求两件事：
      1. 原因里指到一份**仍存在**的登记单（不是「反正别人在改」）；
      2. 该文件现在**确实还有**对不上的路径；全对上了就说明延迟过期，必须删。
    """
    _problems, _deferred, rows = chp.check_settings_nav_paths()
    assert chp._SCAN_DEFERRED, "延迟表被清空时应同步删掉本用例，别留空转断言"
    for origin, reason in chp._SCAN_DEFERRED.items():
        m = re.search(r"docs/pending-patches/[^\s）)]+\.md", reason)
        assert m, f"{origin} 的延迟原因没指向登记单：{reason}"
        assert os.path.exists(os.path.join(_ROOT, m.group(0))), (
            f"{origin} 的登记单不存在：{m.group(0)}")
        stale = [r for r in rows if r["origin"] == origin and not _row_is_clean(r)]
        assert stale, (
            f"{origin} 还在延迟表里，但它的设置路径现在全部对得上——"
            "请把该条从 _SCAN_DEFERRED 删掉（延迟表不是白名单）")
