# -*- coding: utf-8 -*-
"""code_editor 的 git 子进程返回码回归（2026-12-15）。

背景：``git_commit`` 里 ``git add`` 的返回值原先被丢弃。add 失败（点名的路径
不存在 / 被忽略 / 索引被锁）时，后面的 ``git commit`` 仍会把索引里**别处**
已有的暂存提交掉并返回 0，于是点名要提交的文件根本没进去，回执却写「已提交」
——把失败当成成功。``git_status`` 同理：命令失败时 stdout 是空的，再按空串
往下拼就成了「工作树干净」，读不到被说成没问题。

本文件钉死三件事：
  1. add 失败 → ``git_commit`` 必须 False，且不产生新提交、不吞掉别处的暂存；
  2. 非 git 目录 → ``git_status`` 必须报读不到，不得回报空文件表；
  3. 正常路径仍能提交成功（防这次检查把功能拦死）。

需要本机 git；没有 git 时诚实 skip，不伪造结论。
"""
from __future__ import annotations

import os
import subprocess
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from mbdsdr_ai.code_editor import CodeEditor  # noqa: E402


def _git(cwd, *args):
    return subprocess.run(["git", *args], cwd=str(cwd), capture_output=True,
                          text=True, timeout=60)


def _editor(tmp_path, root):
    ce = CodeEditor(project_root=str(root), backup_dir=str(tmp_path / "bak"),
                    git_enabled=False)
    if not ce.git_available:
        pytest.skip("本机没有 git：这条 git 返回码回归无法验证")
    return ce


@pytest.fixture
def repo(tmp_path):
    """一个最小真实仓库：一次基线提交 + 一份本地身份配置。"""
    root = tmp_path / "proj"
    root.mkdir()
    assert _git(root, "init", "-q").returncode == 0
    _git(root, "config", "user.name", "MBDSDR CI")
    _git(root, "config", "user.email", "mbdsdr-ci@example.com")
    _git(root, "config", "commit.gpgsign", "false")
    (root / "tracked.txt").write_text("base\n", encoding="utf-8")
    assert _git(root, "add", "-A").returncode == 0
    assert _git(root, "commit", "-q", "-m", "base").returncode == 0
    return root, _editor(tmp_path, root)


def _head(root):
    r = _git(root, "rev-parse", "HEAD")
    assert r.returncode == 0, r.stderr
    return r.stdout.strip()


def _staged(root):
    r = _git(root, "diff", "--cached", "--name-only")
    assert r.returncode == 0, r.stderr
    return [x.strip() for x in r.stdout.splitlines() if x.strip()]


def test_add_failure_is_not_reported_as_committed(repo):
    """点名一个不存在的文件：add 失败必须当场拦住，不许拿别处的暂存充数。

    这是原缺陷的最小复现——索引里先放一份**别的**改动，再点名一个不存在的
    路径。旧实现里 add 报错被丢掉，随后的 commit 把那份额外改动提交成功并
    返回 0，回执写「已提交」，而点名文件从未进入版本库。
    """
    root, ce = repo
    (root / "other.txt").write_text("别处的改动\n", encoding="utf-8")
    assert _git(root, "add", "other.txt").returncode == 0
    assert _staged(root) == ["other.txt"]
    head_before = _head(root)

    ok, msg = ce.git_commit("probe", files=["missing_file.txt"])

    assert ok is False, "add 失败却被报成已提交"
    assert "添加失败" in msg
    assert _head(root) == head_before, "add 失败后不得产生新提交"
    assert _staged(root) == ["other.txt"], "别处已有的暂存不得被顺带提交掉"


def test_git_status_without_repo_reports_unreadable(tmp_path):
    """非仓库目录：读不到就说读不到，不许回报「工作树干净」。"""
    plain = tmp_path / "not_a_repo"
    plain.mkdir()
    if _git(plain, "rev-parse", "--show-toplevel").returncode == 0:
        pytest.skip("该临时目录落在某个已有仓库内，构造不出非仓库场景")
    ce = _editor(tmp_path, plain)

    res = ce.git_status()

    assert res.get("error"), f"非仓库目录必须带 error，实得 {res!r}"
    assert "git status" in res["error"]
    assert "modified_files" not in res, "读不到时不得给出空文件表冒充干净"


def test_successful_commit_still_returns_true(repo):
    """正常路径不许被上面的检查拦死：真改真提交仍要成功。"""
    root, ce = repo
    (root / "tracked.txt").write_text("base\nmore\n", encoding="utf-8")

    ok, msg = ce.git_commit("正常提交", files=["tracked.txt"])

    assert ok is True, msg
    assert "已提交" in msg
    assert _staged(root) == []
    shown = _git(root, "show", "--name-only", "--format=%s", "HEAD").stdout
    assert [x for x in shown.splitlines() if x.strip()] == ["正常提交", "tracked.txt"]
