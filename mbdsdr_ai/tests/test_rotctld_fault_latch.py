# SPDX-License-Identifier: MIT
"""T4 rotctld 连续损坏应答闭锁测试（不连接真实设备）。"""
from __future__ import annotations

import pytest

from mbdsdr_ai.gimbal import MAX_CORRUPTED_COMMANDS, RotctldClient


def _client_with(responses):
    client = RotctldClient()
    calls = []

    def fake(cmd, n_lines=1):
        calls.append((cmd, n_lines))
        return responses.pop(0)

    client._command = fake
    return client, calls


def test_three_corrupted_rprt_replies_latch_and_block_further_commands():
    client, calls = _client_with([["RPRT 20"]] * MAX_CORRUPTED_COMMANDS)
    assert client.set_position(10.0, 20.0) is False
    assert client.set_position(10.0, 20.0) is False
    assert client.set_position(10.0, 20.0) is False
    assert client.faulted is True
    assert "闭锁" in client.last_error

    before = len(calls)
    assert client.set_position(10.0, 20.0) is False
    assert client.stop() is False
    assert len(calls) == before
    with pytest.raises(RuntimeError, match="闭锁"):
        client.get_position()


def test_malformed_nonempty_reply_counts_as_corrupted():
    client, _calls = _client_with([["garbage"]] * MAX_CORRUPTED_COMMANDS)
    for _ in range(MAX_CORRUPTED_COMMANDS):
        assert client.stop() is False
    assert client.faulted is True


def test_empty_network_reply_does_not_fake_corruption_streak():
    client, _calls = _client_with([[], [], []])
    for _ in range(3):
        assert client.set_position(10.0, 20.0) is False
    assert client.faulted is False
    assert client._corrupted_streak == 0


def test_success_resets_streak_and_explicit_reset_unlatches():
    client, _calls = _client_with([
        ["RPRT 20"], ["RPRT 0"], ["RPRT 20"], ["RPRT 20"],
    ])
    assert client.set_position(10.0, 20.0) is False
    assert client._corrupted_streak == 1
    assert client.set_position(10.0, 20.0) is True
    assert client._corrupted_streak == 0
    assert client.set_position(10.0, 20.0) is False
    assert client.set_position(10.0, 20.0) is False
    assert client.faulted is False

    client, _calls = _client_with([["RPRT 20"]] * MAX_CORRUPTED_COMMANDS)
    for _ in range(MAX_CORRUPTED_COMMANDS):
        client.set_position(10.0, 20.0)
    assert client.faulted is True
    client.reset_fault()
    assert client.faulted is False
    assert client._corrupted_streak == 0
    assert client.last_error == ""
