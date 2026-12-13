# SPDX-License-Identifier: MIT
"""高频路径「同一种降级只记一次」的钉扎。

K06 剩余里有一批每帧/每次读都会经过的 catch-all：逐次 `logger.debug` 会刷屏，
所以用 `_log_once` 只在首次写一条、之后只累加计数。这里钉住三条行为：首次
记录、重复不再记录、不同 key 各自记录；计数器留给排障按需查看。
"""
from __future__ import annotations

import logging
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from mbdsdr_ai import sdr_backend  # noqa: E402


def test_log_once_logs_first_and_counts_repeats(caplog):
    sdr_backend._logged_once_keys.clear()
    caplog.set_level(logging.DEBUG, logger="mbdsdr_ai.sdr_backend")

    sdr_backend._log_once("k1", "读失败", RuntimeError("被拔线"))
    sdr_backend._log_once("k1", "读失败", RuntimeError("再次被拔线"))
    sdr_backend._log_once("k2", "写失败", RuntimeError("声卡坏了"))

    messages = [r.getMessage() for r in caplog.records]
    assert len(messages) == 2, f"同一 key 只许记一次，实际 {messages}"
    assert "读失败" in messages[0] and "被拔线" in messages[0]
    assert "写失败" in messages[1]
    assert sdr_backend._logged_once_keys["k1"] == 2
    assert sdr_backend._logged_once_keys["k2"] == 1
