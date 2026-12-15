#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""
MainWindow 用户自定义布局 offscreen 测试
=========================================

覆盖：
  1. 保存当前布局 -> 布局名出现在工具栏下拉中；
  2. 切换 splitter 后再恢复该用户布局 -> 三栏比例被还原；
  3. 删除用户布局 -> 从下拉消失；内置布局删除被拒；
  4. 「面板」菜单可勾选隐藏/显示右栏页签；
  5. 恢复出厂 -> 用户布局清空，回到内置。

布局仓库用临时目录注入，不污染真实用户配置。

运行:
    QT_QPA_PLATFORM=offscreen python3 -m pytest tests/test_user_layouts.py -v
"""
import logging
import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest  # noqa: E402

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _ROOT)
sys.path.insert(0, os.path.join(_ROOT, "desktop"))

from PySide6.QtWidgets import QApplication, QTabWidget  # noqa: E402

_log = logging.getLogger(__name__)


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance() or QApplication(sys.argv)
    yield app


@pytest.fixture(scope="module")
def main_window(qapp, tmp_path_factory, isolated_profile):
    """整文件共用一个窗口。

    存量挂起根因：原来每个用例都新建 MainWindow（且旧窗口只 close 不删），
    Qt 对象/定时器逐轮累积，跑到第 6~7 个用例就慢到像死锁；独立复现脚本
    连建 4 个窗口 18s 全跑通，证明产品链路正常、是 pytest 夹具的资源问题。
    这些用例只操作布局仓库与页签显隐，彼此不依赖「全新窗口」语义，
    共用窗口反而更接近真实用户连续操作的场景。
    """
    tmp = tmp_path_factory.mktemp("user_layouts")
    import dock_layout_manager
    from layout_store import LayoutStore
    old_store_factory = dock_layout_manager.layout_store
    temp_store = LayoutStore(path=str(tmp / "layouts.json"))
    dock_layout_manager.layout_store = lambda: temp_store

    from main_window import MainWindow
    w = MainWindow()
    w.show()
    w._refresh_layout_combo()
    yield w
    dock_layout_manager.layout_store = old_store_factory
    try:
        w._disconnect()
    except Exception as exc:
        _log.debug("收尾断开连接失败（共用窗口随后 close 释放，布局断言已完成）: %s", exc)
        pass
    w.close()


class TestLayoutComboDynamic:
    def test_combo_starts_with_builtins(self, main_window):
        texts = [main_window.layout_combo.itemText(i)
                 for i in range(main_window.layout_combo.count())]
        assert texts[:3] == ["专注", "分析", "网格"]

    def test_user_layout_appears_in_combo_after_save(self, main_window):
        dlm = main_window.dock_layout
        assert dlm.save_user_layout("我的测试布局") is True
        main_window._refresh_layout_combo()
        texts = [main_window.layout_combo.itemText(i)
                 for i in range(main_window.layout_combo.count())]
        assert "我的测试布局" in texts
        # 内置仍在前
        assert texts[:3] == ["专注", "分析", "网格"]

    def test_delete_btn_enabled_for_user_layout_only(self, main_window):
        dlm = main_window.dock_layout
        dlm.save_user_layout("临时布局")
        main_window._refresh_layout_combo()
        # 切到用户布局 -> 删除按钮可用
        idx = main_window.layout_combo.findData("临时布局")
        main_window.layout_combo.setCurrentIndex(idx)
        assert main_window.layout_delete_btn.isEnabled() is True
        # 切到内置 -> 删除按钮置灰
        main_window.layout_combo.setCurrentIndex(0)  # 专注
        assert main_window.layout_delete_btn.isEnabled() is False


class TestSaveAndRestore:
    def test_splitter_sizes_restored_after_save_and_apply(self, main_window):
        dlm = main_window.dock_layout
        sp = main_window._main_splitter
        # 1) 设定一个独特比例并存为布局
        sp.setSizes([280, 600, 420])
        saved = sp.sizes()
        assert dlm.save_user_layout("比例布局") is True
        # 2) 改乱比例
        sp.setSizes([200, 800, 200])
        # 3) 应用回去 -> 比例还原
        dlm.apply_preset("比例布局")
        after = sp.sizes()
        assert after[0] == saved[0]
        assert after[2] == saved[2]

    def test_capture_layout_roundtrip_keys(self, main_window):
        dlm = main_window.dock_layout
        data = dlm.capture_layout()
        for key in ("qmain_state", "splitter_sizes", "left_tab_order",
                    "left_tab_index", "right_tab_order", "right_tab_index",
                    "left_panel_visible", "right_panel_visible"):
            assert key in data, f"capture_layout 缺字段 {key}"
        assert isinstance(data["splitter_sizes"], list)
        assert len(data["splitter_sizes"]) == 3
        right = main_window.right_tab
        assert len(data["right_tab_order"]) == right.count()
        assert data["right_tab_order"][:2] == ["control", "status"]
        assert data["right_tab_index"] == right.currentIndex()
        assert set(data["right_panel_visible"]) == set(data["right_tab_order"])

    def test_right_column_order_index_and_visibility_roundtrip(
            self, main_window):
        """长列不是 QTabWidget，也必须保存并恢复真实顺序/当前节/显隐。"""
        dlm = main_window.dock_layout
        right = main_window.right_tab
        original_order = [right.tabData(i) or right.tabText(i)
                           for i in range(right.count())]
        original_index = right.currentIndex()
        hidden_index = 2
        hidden_key = right.tabData(hidden_index)
        right.setTabVisible(hidden_index, False)
        try:
            data = dlm.capture_layout()
            saved_order = data["right_tab_order"]
            assert saved_order == original_order
            assert data["right_panel_visible"][hidden_key] is False

            # 旧版布局存译文而非稳定 id；首项用译文，恢复时必须归一。
            legacy_data = dict(data)
            legacy_order = list(saved_order)
            legacy_order[0] = right.tabText(0)
            legacy_data["right_tab_order"] = legacy_order
            legacy_visible = dict(data["right_panel_visible"])
            legacy_visible[right.tabText(hidden_index)] = legacy_visible.pop(
                hidden_key)
            legacy_data["right_panel_visible"] = legacy_visible
            right.moveTab(0, 2)
            right.setCurrentIndex(4)
            dlm.apply_layout_data(legacy_data)

            restored = [right.tabData(i) or right.tabText(i)
                         for i in range(right.count())]
            assert restored == saved_order
            assert right.currentIndex() == data["right_tab_index"]
            assert right.isTabVisible(
                next(i for i, key in enumerate(restored)
                     if key == hidden_key)) is False
        finally:
            dlm._restore_tab_order(
                right, original_order, original_index,
                {key: True for key in original_order})
            right.setCurrentIndex(original_index)


class TestDelete:
    def test_delete_user_layout_removes_from_combo(self, main_window):
        dlm = main_window.dock_layout
        dlm.save_user_layout("要删掉")
        main_window._refresh_layout_combo()
        assert "要删掉" in [main_window.layout_combo.itemText(i)
                            for i in range(main_window.layout_combo.count())]
        assert dlm.delete_user_layout("要删掉") is True
        main_window._refresh_layout_combo()
        assert "要删掉" not in [main_window.layout_combo.itemText(i)
                               for i in range(main_window.layout_combo.count())]

    def test_builtin_delete_blocked(self, main_window):
        assert main_window.dock_layout.delete_user_layout("专注") is False


class TestPanelMenu:
    def test_panel_menu_lists_registered_panels(self, main_window):
        assert len(main_window._panel_actions) >= 10

    def test_toggle_panel_hides_and_shows_tab(self, main_window):
        from panel_registry import registry
        spec = registry().get("control")
        loc = main_window._find_panel_tab(spec)
        assert loc is not None
        tab, idx = loc
        # 隐藏
        main_window._toggle_panel(spec, False)
        assert tab.isTabVisible(idx) is False
        # 恢复
        main_window._toggle_panel(spec, True)
        assert tab.isTabVisible(idx) is True


class TestFactoryReset:
    def test_reset_clears_user_layouts(self, main_window):
        dlm = main_window.dock_layout
        dlm.save_user_layout("要清掉的")
        assert "要清掉的" in dlm.list_layouts()
        dlm.reset_to_factory()
        assert dlm.list_layouts() == ["专注", "分析", "网格"]
        assert dlm.current_preset == "专注"


if __name__ == "__main__":
    import unittest
    unittest.main(verbosity=2)
