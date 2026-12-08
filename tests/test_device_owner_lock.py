# SPDX-License-Identifier: MIT
"""设备占用登记：pid + 进程启动时间判活，失效持有者立即让位。

要锁死的是「方向反过来的那类失效」：桌面端/AI 进程崩溃或被杀后，占用记录
留在登记表里，后来者被永久拒绝，还会收到一句「设备当前由桌面端占用」，
用户怎么点都没用。

判活口径：**pid + 进程启动时间**，两者都对上才算持有者活着（启动时间同时
防 pid 复用）。判占用之前先清失效记录——不靠 TTL，不做「第一次失败、过期
后才成功」。

反证核心：写一条持有者进程已不存在的记录 → 下一次 claim / 开流必须**立即**
成功（< 1s），而不是等 TTL。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
import types

import pytest

import mbdsdr_ai.device_owner as own

import mbdsdr_ai.sdr_backend as sb


@pytest.fixture(autouse=True)
def _registry(tmp_path, monkeypatch):
    path = tmp_path / "device_owner.json"
    monkeypatch.setenv(own.OWNER_REGISTRY_ENV, str(path))
    own._OWNED_HERE.clear()
    own._PENDING_RELEASES.clear()
    own.set_process_owner("desktop")      # 进程级 owner 不跨用例泄漏
    yield path
    own._OWNED_HERE.clear()
    own._PENDING_RELEASES.clear()
    own.set_process_owner("desktop")


def _seed(path, device_id: str, pid: int, proc_start, owner: str = "desktop",
          aliases=None) -> None:
    """直接写登记文件，模拟「另一个进程」留下的占用记录。"""
    rec = {
        "owner": owner, "pid": pid, "proc_start": proc_start,
        "device_id": device_id, "claimed_at": time.time(),
    }
    if aliases:
        rec["aliases"] = list(aliases)
    path.write_text(json.dumps({
        "version": 1,
        "owners": {device_id: rec},
    }), encoding="utf-8")


def _spawn_child() -> subprocess.Popen:
    return subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])


def _kill(child: subprocess.Popen) -> None:
    if child.poll() is None:
        child.kill()
    child.wait(timeout=10)


# ------------------------------------------------------------ 登记表基本行为
def test_claim_get_release_roundtrip():
    ok, rec = own.claim_active_owner("desktop", "rtl_0")
    assert ok is True
    assert rec["pid"] == os.getpid()
    assert own.get_active_owner("rtl_0")["owner"] == "desktop"

    assert own.release_active_owner("desktop", "rtl_0") is True
    assert own.get_active_owner("rtl_0") is None


def test_claim_write_failure_is_not_reported_as_success(monkeypatch):
    """登记表没有落盘时不能放行硬件：进程内成功不等于跨进程互斥成立。"""
    monkeypatch.setattr(own, "_write_registry", lambda _owners: False)

    ok, holder = own.claim_active_owner("cli", "rtlsdr|serial:WRITE-FAIL")

    assert ok is False, "写盘失败必须按占用状态未知拒绝打开"
    assert own.owner_conflict_untrusted(holder) is True
    assert "写入" in holder["reason"]
    assert ("cli", "rtlsdr|serial:WRITE-FAIL") not in own._OWNED_HERE


def test_release_without_device_id_still_releases_all_owner_claims():
    own.claim_active_owner("desktop", "rtl_all_1", claim_id="h1")
    own.claim_active_owner("desktop", "rtl_all_2", claim_id="h2")
    assert own.release_active_owner("desktop") is True
    assert own.get_active_owner("rtl_all_1") is None
    assert own.get_active_owner("rtl_all_2") is None


def test_hardware_claim_release_binds_owner_per_handle():
    """关闭时重读进程默认身份会漏掉另一入口的记录，必须绑定 claim 身份。"""
    ok, _, _ = own.acquire_hardware_owner("rtl_cli", owner="cli")
    assert ok is True
    assert own.get_active_owner("rtl_cli")["owner"] == "cli"

    own.set_process_owner(own.AI_OWNER)
    ok, _, _ = own.acquire_hardware_owner("rtl_ai")
    assert ok is True

    own.release_hardware_owner("rtl_cli", owner="cli")
    assert own.get_active_owner("rtl_cli") is None
    assert own.get_active_owner("rtl_ai")["owner"] == own.AI_OWNER

    own.release_hardware_owner("rtl_ai", owner=own.AI_OWNER)
    assert own.get_active_owner("rtl_ai") is None


def test_release_does_not_drop_other_owners_record():
    own.claim_active_owner("desktop", "rtl_0")
    assert own.release_active_owner(own.AI_OWNER, "rtl_0") is False
    assert own.get_active_owner("rtl_0")["owner"] == "desktop"


def test_same_process_can_hand_over_ownership():
    own.claim_active_owner("desktop", "rtl_0")
    ok, _ = own.claim_active_owner(own.AI_OWNER, "rtl_0")
    assert ok is True
    assert own.get_active_owner("rtl_0")["owner"] == own.AI_OWNER


def test_exit_hook_releases_this_process_claims():
    own.claim_active_owner(own.AI_OWNER, "rtl_0")
    assert own.get_active_owner("rtl_0") is not None
    own._release_owned_here_at_exit()
    assert own.get_active_owner("rtl_0") is None


def test_exit_hook_preserves_other_owner_and_legacy_replacement(
        _registry):
    own.claim_active_owner(own.AI_OWNER, "rtl_shared", claim_id="mine")
    # desktop 与本进程 PID 相同，但不加入本进程退出集合，模拟同机另一
    # owner 的活跃句柄；退出时只能按 owner+PID 精确筛选。
    own.claim_active_owner("desktop", "rtl_shared", claim_id="other")
    own._OWNED_HERE = {(own.AI_OWNER, "rtl_shared")}
    own._release_owned_here_at_exit()
    rec = own._read_registry(strict=True)["rtl_shared"]
    assert [item["claim_id"] for item in rec["claims"]] == ["other"]

    # 模拟旧格式记录已被另一进程替换：退出钩子不能按 device_id 盲删。
    own._write_registry({"rtl_legacy": {
        "owner": "desktop", "pid": 999999, "proc_start": None,
        "device_id": "rtl_legacy"}})
    own._OWNED_HERE.add((own.AI_OWNER, "rtl_legacy"))
    own._release_owned_here_at_exit()
    assert "rtl_legacy" in own._read_registry(strict=True)


# ------------------------------------------------------- 判活：死进程必须让位
def test_dead_holder_is_released_immediately_without_ttl(_registry):
    child = _spawn_child()
    try:
        start = own._proc_start_time(child.pid)
        assert start is not None, "拿不到子进程启动时间，判活口径不成立"
        _seed(_registry, "rtl_0", child.pid, start)
    finally:
        _kill(child)

    t0 = time.monotonic()
    ok, rec = own.claim_active_owner(own.AI_OWNER, "rtl_0")
    elapsed = time.monotonic() - t0
    assert ok is True, f"持有者已死仍被拒: {rec}"
    assert elapsed < 1.0, f"不应依赖 TTL 过期（实际等待 {elapsed:.2f}s）"
    assert own.get_active_owner("rtl_0")["owner"] == own.AI_OWNER


def test_live_holder_is_refused_then_released_after_death(_registry):
    child = _spawn_child()
    try:
        start = own._proc_start_time(child.pid)
        assert start is not None
        _seed(_registry, "rtl_0", child.pid, start)

        ok, holder = own.claim_active_owner(own.AI_OWNER, "rtl_0")
        assert ok is False
        text = own.owner_conflict_text(holder)
        assert "桌面端" in text and "释放" in text, text
        assert "pid" in text
    finally:
        _kill(child)

    ok, _ = own.claim_active_owner(own.AI_OWNER, "rtl_0")
    assert ok is True, "持有者进程消失后必须立即能占用"


def test_pid_reuse_is_not_mistaken_for_same_holder(_registry):
    # 同一个 pid（本进程）但启动时间对不上：典型 pid 复用，必须判失效
    _seed(_registry, "rtl_0", os.getpid(), (own._self_start() or 0.0) - 10_000.0)
    ok, rec = own.claim_active_owner(own.AI_OWNER, "rtl_0")
    assert ok is True, f"pid 复用被误判为活持有者: {rec}"


def test_same_owner_name_from_another_process_is_still_refused(_registry):
    """owner 名相同 ≠ 同一进程：另一个桌面实例活着时也必须拒绝。

    2026-11-12 实测：旧实现只要 owner 字符串相等就跳过判活，两个桌面进程
    同时打开同一根 USB 棒而不报错。放行条件只能是「同 pid」。
    """
    child = _spawn_child()
    try:
        _seed(_registry, "rtl_0", child.pid,
              own._proc_start_time(child.pid), owner="desktop")
        ok, holder = own.claim_active_owner("desktop", "rtl_0")
        assert ok is False, f"另一个桌面进程还活着却让位了: {holder}"
        assert holder["pid"] == child.pid
    finally:
        _kill(child)


# ------------------------------------------ 判活：没权限查 ≠ 进程不存在
def test_open_process_error_classification():
    """只有 ERROR_INVALID_PARAMETER(87) 说明「进程不存在」。

    ACCESS_DENIED(5) 是「没权限查」——低完整性进程查高完整性持有者就是这一种;
    其余失败码同样「查不到」。把这些判死会清掉活着的持有者记录。
    """
    assert own._open_process_failure_means_dead(87) is True
    for err in (5, 0, None, 6, 87_000):
        assert own._open_process_failure_means_dead(err) is False, err


@pytest.mark.skipif(os.name != "nt", reason="错误码分流走的是 Windows 探活路径")
def test_access_denied_keeps_live_holder_record(_registry, monkeypatch):
    """反证：没权限查（ACCESS_DENIED）时记录不被清，claim 必须被拒。"""
    _seed(_registry, "rtl_0", 424242, None)
    monkeypatch.setattr(own, "open_process_query", lambda pid: (0, 5))

    assert own._proc_probe(424242) == (own.PROC_UNKNOWN, None)
    assert own.release_stale_owners() == [], "没权限查不能当成持有者已死"
    assert own.get_active_owner("rtl_0") is not None
    ok, holder = own.claim_active_owner(own.AI_OWNER, "rtl_0")
    assert ok is False, "查不到 ≠ 不存在：不能让第二个进程抢进同一根棒"
    assert holder["pid"] == 424242


@pytest.mark.skipif(os.name != "nt", reason="错误码分流走的是 Windows 探活路径")
def test_invalid_parameter_still_releases_dead_holder(_registry, monkeypatch):
    """反证的另一半（别为了安全把功能锁死）：确证进程不存在时仍必须让位。"""
    _seed(_registry, "rtl_0", 424242, None)
    monkeypatch.setattr(own, "open_process_query", lambda pid: (0, 87))

    assert own._proc_probe(424242) == (own.PROC_DEAD, None)
    ok, _ = own.claim_active_owner(own.AI_OWNER, "rtl_0")
    assert ok is True, "ERROR_INVALID_PARAMETER 已证明进程不存在，记录必须清掉"


# ------------------------------------------ 登记表损坏：留证据，不静默丢
def test_corrupt_registry_is_backed_up_with_reason(_registry):
    """损坏 → ``.corrupt-<时间戳>`` + 成对的 ``.reason.txt``（复用统一模板）。"""
    _registry.write_text("{not json", encoding="utf-8")

    # 读不出来就是「不知道」，不能报成 None（= 设备空闲）。损坏原件已
    # 备份移走，下一次读会变成 free，但这一次不能替它宣布空闲。
    state = own.get_owner_state()
    assert state.state == own.OWNER_STATE_UNKNOWN
    assert bool(state) is True
    backups = [p for p in _registry.parent.glob("device_owner.json.corrupt-*")
               if not p.name.endswith(".reason.txt")]
    assert len(backups) == 1, backups
    reason = backups[0].with_name(backups[0].name + ".reason.txt")
    assert reason.exists(), "损坏备份必须与理由文件成对"
    lines = reason.read_text(encoding="utf-8").splitlines()
    assert any(line.strip() for line in lines), "理由不能为空"
    # 理由文本必须自带登记文件路径：其余四类（配置/书签/布局/AI 记忆）
    # 都有，单独看理由或以后加导出时才能定位到是哪一份文件坏了。
    assert any(str(_registry) in line for line in lines), (
        f"理由缺少登记文件路径：{lines!r}")
    assert any("JSON 读取/解析失败" in line for line in lines), lines


def test_non_object_registry_is_also_treated_as_corrupt(_registry):
    """JSON 合法但顶层不是对象，同样算损坏（不能静默当成「无占用」）。"""
    _registry.write_text("[]", encoding="utf-8")

    assert own.get_owner_state().state == own.OWNER_STATE_UNKNOWN
    assert list(_registry.parent.glob("device_owner.json.corrupt-*"))


def test_missing_registry_is_not_corruption(_registry):
    """首次运行/用户手动删除 ≠ 损坏：不留备份，否则每次首启都多一个文件。"""
    assert own.get_active_owner() is None
    assert not list(_registry.parent.glob("*.corrupt-*"))


def test_corrupt_registry_shows_up_in_evidence_scan(_registry):
    """统一模板的验收：备份能被 ``corrupt_evidence`` 清点到（诊断页可见）。"""
    from mbdsdr_ai.corrupt_evidence import scan_corruption_evidence

    _registry.write_text("{not json", encoding="utf-8")
    own.get_active_owner()

    report = scan_corruption_evidence([str(_registry.parent)])
    assert report["total"] == 1, report
    assert report["recent"], report


# ------------------------------------------------------------ manager 接线
class _StubBackend(sb.SDRBackend):
    """真后端同构的假后端：占用判据走基类 ``connect()``，不碰任何硬件。

    ``open_calls`` 只在通过占用判据之后才自增——「不许碰硬件」由此可断言，
    而不是靠「connect 一次都没被调用」（判据已经下移到 connect 里面了）。
    """

    def __init__(self, device_id: str, connect_ok: bool = True) -> None:
        super().__init__(sb.SDRDevice(
            device_type="stub",
            device_id=device_id,
            name=device_id,
            frequency_range=(1.0e6, 6.0e9),
            sample_rate_range=(1.0e5, 3.2e6),
            max_gain=0.0,
        ))
        self._connect_ok = connect_ok
        self.connect_calls = 0
        self.open_calls = 0

    def _open_hardware(self) -> bool:
        self.open_calls += 1
        if not self._connect_ok:
            self.status.error = "模拟连接失败"
            return False
        self.status.connected = True
        return True

    def connect(self) -> bool:
        self.connect_calls += 1
        return super().connect()

    def readback_hw_state(self) -> None:
        return None


def _manager_with(*backends: _StubBackend) -> sb.SDRBackendManager:
    """不经 _discover（避免真开 USB），只装好切换所需的最小状态。"""
    own.set_process_owner(own.AI_OWNER)
    mgr = sb.SDRBackendManager.__new__(sb.SDRBackendManager)
    mgr.backends = {b.device.device_id: b for b in backends}
    mgr.active_backend = None
    mgr.vfos = {}
    mgr._vfo_counter = 0
    mgr.active_vfo_id = None
    mgr._switch_lock = threading.RLock()
    mgr._switch_in_progress = False
    mgr.switch_generation = 0
    mgr.last_conflict = ""
    mgr.last_connect_notice = ""
    mgr._cfg_store = None
    mgr._discover_lock = threading.Lock()
    mgr._last_discover_ts = time.monotonic()   # TTL 内不重探
    return mgr


def test_open_hardware_claims_and_disconnect_releases():
    mgr = _manager_with(_StubBackend("rtl_0"))
    assert mgr.connect("rtl_0") is True
    owner = own.get_active_owner("rtl_0")
    assert owner and owner["owner"] == own.AI_OWNER

    mgr.disconnect()
    assert own.get_active_owner("rtl_0") is None


def test_connect_refused_when_live_holder_exists(_registry):
    child = _spawn_child()
    try:
        start = own._proc_start_time(child.pid)
        assert start is not None
        _seed(_registry, "rtl_0", child.pid, start)

        be = _StubBackend("rtl_0")
        mgr = _manager_with(be)
        assert mgr.connect("rtl_0") is False
        assert be.connect_calls == 1
        assert be.open_calls == 0, "被占用时不许碰硬件"
        assert "持有" in mgr.last_connect_notice
        assert "桌面端" in mgr.last_connect_notice
    finally:
        _kill(child)

    be2 = _StubBackend("rtl_0")
    mgr2 = _manager_with(be2)
    assert mgr2.connect("rtl_0") is True, "持有者已死，开流必须立即成功"
    assert be2.connect_calls == 1
    assert be2.open_calls == 1


def test_failed_connect_leaves_no_claim():
    mgr = _manager_with(_StubBackend("rtl_0", connect_ok=False))
    assert mgr.connect("rtl_0") is False
    assert own.get_active_owner("rtl_0") is None, "失败路径不能留占用记录"


def test_switch_moves_claim_to_new_device():
    a, b = _StubBackend("usb"), _StubBackend("rtl_tcp")
    mgr = _manager_with(a, b)
    assert mgr.connect("usb") is True
    assert mgr.switch_device("rtl_tcp") is True
    assert own.get_active_owner("usb") is None
    owner = own.get_active_owner("rtl_tcp")
    assert owner and owner["owner"] == own.AI_OWNER
    mgr.disconnect()
    assert own.get_active_owner("rtl_tcp") is None


# ------------------------------------------------ 别名键：设备被占用时读不到序列号
# 实测依据（2026-11-12 真机端到端）：桌面端占着 RTL-SDR 时，AI 进程枚举拿不到
# serial（libusb 打不开设备），只能算出 ``rtlsdr|index:0``；持有者却登记在
# ``rtlsdr|serial:...``。只比对主键 → 漏掉活着的持有者 → AI 直接去 open，
# 拿到 LIBUSB_ERROR_ACCESS。登记必须带上别名，任一命中即同一台设备。
def test_alias_key_finds_live_holder(_registry):
    child = _spawn_child()
    try:
        start = own._proc_start_time(child.pid)
        _seed(_registry, "rtlsdr|serial:777", child.pid, start,
              aliases=["rtlsdr|index:0"])

        holder = own.get_active_owner("rtlsdr|index:0")
        assert holder and holder["owner"] == "desktop", "别名键必须能查到持有者"

        ok, holder = own.claim_active_owner(own.AI_OWNER, "rtlsdr|index:0")
        assert ok is False, "只算出序号键的竞争者仍必须被拒"
        assert "桌面端" in own.owner_conflict_text(holder)
    finally:
        _kill(child)


def test_release_by_alias_key(_registry):
    """持有者按序列号登记、释放时只拿到序号键（换进程后重算不出 serial）。"""
    start = own._self_start()
    _seed(_registry, "rtlsdr|serial:777", os.getpid(), start,
          aliases=["rtlsdr|index:0"])
    assert own.release_active_owner("desktop", "rtlsdr|index:0") is True
    assert own.get_active_owner("rtlsdr|serial:777") is None


def test_aliases_include_serial_index_and_label():
    dev = {"driver": "rtlsdr", "serial": "777", "label": "RTL-SDR #0",
           "device_args": {"index": 0}}
    keys = sb.device_identity_aliases(dev)
    assert keys[0] == "rtlsdr|serial:777"
    assert "rtlsdr|index:0" in keys
    assert "rtlsdr|label:RTL-SDR #0" in keys


def test_aliases_include_usb_bus_port_when_available():
    """bus/port 被占用时也读得到（不需要 open），是 serial 读不到时的替代依据。"""
    dev = {"driver": "rtlsdr", "serial": "777", "label": "RTL-SDR #0",
           "bus": 1, "port": 3, "device_args": {"index": 0}}
    keys = sb.device_identity_aliases(dev)
    assert "rtlsdr|bus:1|port:3" in keys


def _seed_many(path, records) -> None:
    """一次写多条占用记录（模拟两台设备同时被别的进程占着）。"""
    path.write_text(json.dumps({
        "version": 1,
        "owners": {dev: rec for dev, rec in records},
    }), encoding="utf-8")


def _live_record(child, device_id, aliases):
    return {"owner": "desktop", "pid": child.pid,
            "proc_start": own._proc_start_time(child.pid),
            "device_id": device_id, "aliases": list(aliases),
            "claimed_at": time.time()}


def test_ambiguous_alias_refuses_instead_of_guessing(_registry):
    """两条登记共用同一组备用标识 → 必须拒绝，不许取第一条。

    猜错比拒绝坏得多：拒绝只要用户换一台设备，猜错会让两个进程分同一条流。
    """
    child = _spawn_child()
    try:
        aliases = ["rtlsdr|index:0", "rtlsdr|bus:1|port:2"]
        _seed_many(_registry, [
            ("rtlsdr|serial:AAA", _live_record(child, "rtlsdr|serial:AAA", aliases)),
            ("rtlsdr|serial:BBB", _live_record(child, "rtlsdr|serial:BBB", aliases)),
        ])
        ok, holder = own.claim_active_owner(own.AI_OWNER, "rtlsdr|index:0")
        assert ok is False
        assert isinstance(holder, own.AmbiguousOwners)
        assert len(holder.candidates) == 2
        # 它不是一条占用记录：当 holder 用必须当场炸，而不是显示假的
        # 「owner 空、pid 0」。类型上就堵住，不靠文档提醒。
        assert not hasattr(holder, "get")
        with pytest.raises(AttributeError):
            holder.get("owner")
        with pytest.raises((AttributeError, TypeError)):
            holder["owner"]

        text = own.owner_conflict_text(holder)
        assert "无法唯一确定设备" in text
        # 正文不嵌登记键：键是任意字符串（Pluto 的 ``uri:usb:...``、序列号里
        # 可能带 ``timeout``），撞上桌面分类表的关键词会被改写成相反的补救。
        # 完整键在日志与登记表里，正文只放结论与动作。
        assert "AAA" not in text and "BBB" not in text
        assert "2 条" in text
        # 拒绝之外必须给出路，不能只说「无法唯一确定」让用户卡死。
        assert "释放其中一台" in text and "拔掉另一根" in text

        # 读侧同样不猜：返回同一类标记（真值），调用方一律按被占用处理。
        seen = own.get_active_owner("rtlsdr|index:0")
        assert isinstance(seen, own.AmbiguousOwners)
        assert bool(seen) is True

        # 别名有歧义时也不许释放任何一条（避免放错人）。
        assert own.release_active_owner("desktop", "rtlsdr|index:0") is False
    finally:
        _kill(child)


def test_serial_identity_survives_usb_port_change(_registry):
    """同一根棒子换 USB 口、serial 仍可读 → 仍是同一台设备（serial 优先）。"""
    child = _spawn_child()
    try:
        old = {"driver": "rtlsdr", "serial": "777", "label": "RTL-SDR #0",
               "bus": 1, "port": 2, "device_args": {"index": 0}}
        moved = dict(old, port=6)
        # 换口不改变身份键本身（bus/port 不进主键）。
        assert sb.device_identity_key(old)[0] == sb.device_identity_key(moved)[0]
        assert "rtlsdr|bus:1|port:6" in sb.device_identity_aliases(moved)

        _seed(_registry, "rtlsdr|serial:777", child.pid,
              own._proc_start_time(child.pid),
              aliases=sb.device_identity_aliases(old)[1:])

        # serial 可得：只按主键认，换口后仍命中原记录。
        holder = own.get_active_owner("rtlsdr|serial:777",
                                     allow_alias_match=False)
        assert holder and holder["owner"] == "desktop"

        ok, holder = own.claim_active_owner(
            own.AI_OWNER, "rtlsdr|serial:777",
            aliases=sb.device_identity_aliases(moved),
            allow_alias_match=False)
        assert ok is False, "换 USB 口不能把同一台设备变成第二台（否则会双开）"
        assert holder.get("device_id") == "rtlsdr|serial:777"
    finally:
        _kill(child)


def test_stable_identity_does_not_fall_back_to_aliases(_registry):
    """serial 可得时序列号就是身份，别名（序号/标签/端口）一律不参与匹配。

    与上一条互补：上一条证明「换口不换身份」，这一条证明「身份稳定时不去
    翻别名」。别名是给读不到 serial 的竞争者用的替代依据，不是让 stable
    身份绕开序列号去撞别人记录的后门——真被绕过去，两个进程就会分同一条流。
    """
    child = _spawn_child()
    try:
        # 故意让旧记录的别名里出现另一个 stable 键（登记内容异常/旧版本遗留
        # 都可能是这种形状）：stable 查询若回落去翻别名，就会误拦这台设备。
        _seed(_registry, "rtlsdr|serial:777", child.pid,
              own._proc_start_time(child.pid),
              aliases=["rtlsdr|serial:999", "rtlsdr|index:0"])

        # 对照：默认（允许别名回落）确实会撞上——说明下面那条不是空过。
        assert own.get_active_owner("rtlsdr|serial:999")["owner"] == "desktop"

        ok, holder = own.claim_active_owner(
            own.AI_OWNER, "rtlsdr|serial:999", allow_alias_match=False)
        assert ok is True, "serial 可得时不该靠别名去撞别人的记录"
        assert holder.get("device_id") == "rtlsdr|serial:999"
    finally:
        _kill(child)


# ----------------------------------------------------------------------
# A04：登记不可信时，绝不能写回一个「看起来正常」的空表
# ----------------------------------------------------------------------

def test_claim_id_fences_stale_handle_release():
    """同设备新旧句柄交错时，旧句柄不得删掉新句柄的占用登记。"""
    key = "rtlsdr|serial:FENCE"
    assert own.claim_active_owner("cli", key, claim_id="old")[0] is True
    assert own.claim_active_owner("cli", key, claim_id="new")[0] is True

    assert own.release_active_owner(
        "cli", key, claim_id="old") is False
    current = own.get_active_owner(key)
    assert current and current["claim_id"] == "new"

    assert own.release_active_owner(
        "cli", key, claim_id="new") is True
    assert own.get_active_owner(key) is None


def test_device_manager_open_wires_claim_fence_per_handle(_registry):
    """DeviceManager 必须把每次 open 的唯一 id 交到对应 OpenDevice 上。"""
    import mbdsdr_ai.device_manager as dm

    class _Hardware:
        def __init__(self):
            self.close_calls = 0

        def read_bytes(self, _count):
            return b""

        def close(self):
            self.close_calls += 1

    class _DM(dm.DeviceManager):
        def __init__(self):
            super().__init__(owner_channel=own.OWNER_CHANNEL_CLI,
                             owner_name=own.CLI_OWNER)
            self.hardware = []

        def _open_checked(self, info):
            hardware = _Hardware()
            self.hardware.append(hardware)
            return dm.OpenDevice(info, hardware)

    info = dm.DeviceInfo(
        name="fake", driver="rtlsdr", serial="SN-TWO-HANDLES",
        identity={"driver": "rtlsdr", "serial": "SN-TWO-HANDLES"})
    manager = _DM()
    first = manager.open(info)
    second = manager.open(info)
    assert first._claim_id and second._claim_id
    assert first._claim_id != second._claim_id
    assert own.get_active_owner(first._claim_key)["claim_id"] == second._claim_id

    second.close()
    assert manager.hardware[1].close_calls == 1
    current = own.get_active_owner(first._claim_key)
    assert current is not None, "first 仍打开时，关闭 second 不得释放整设备登记"
    assert manager.hardware[0].close_calls == 0

    first.close()
    assert manager.hardware[0].close_calls == 1
    assert own.get_active_owner(first._claim_key) is None


def test_legacy_and_fenced_claims_share_reference_count(_registry):
    """旧 SDRBackend 入口与新 OpenDevice 共存时，两类句柄都不能误删对方。"""
    key = "rtlsdr|serial:MIXED"
    assert own.claim_active_owner("cli", key)[0] is True
    assert own.claim_active_owner("cli", key, claim_id="fenced")[0] is True
    rec = own.get_active_owner(key)
    assert {item["claim_id"] for item in rec["claims"]} == {
        own._PROCESS_LEGACY_CLAIM_ID, "fenced"}

    assert own._release_active_owner_result("cli", key) == "held"
    assert own.get_active_owner(key) is not None
    assert own._release_active_owner_result(
        "cli", key, claim_id="fenced") == "released"
    assert own.get_active_owner(key) is None


def test_cross_owner_claims_are_counted_independently(_registry):
    """同 PID 的 CLI/AI 是不同 owner，但关闭任一者都不能删掉另一者。"""
    key = "rtlsdr|serial:CROSS-OWNER"
    assert own.claim_active_owner("cli", key, claim_id="cli-handle")[0] is True
    assert own.claim_active_owner("mbdsdr-ai", key, claim_id="ai-handle")[0] is True

    assert own._release_active_owner_result(
        "mbdsdr-ai", key, claim_id="ai-handle") == "held"
    current = own.get_active_owner(key)
    assert current is not None
    assert [(x["owner"], x["claim_id"]) for x in current["claims"]] == [
        ("cli", "cli-handle")]
    assert own._release_active_owner_result(
        "cli", key, claim_id="cli-handle") == "released"
    assert own.get_active_owner(key) is None


def test_two_sdr_backend_instances_release_only_their_own_claim(_registry):
    """真实 SDRBackend 实例各有 claim id；第二个失败释放不得删第一个。"""
    from mbdsdr_ai.sdr_backend import SDRBackend, SDRDevice

    device = SDRDevice(
        device_type="rtl_sdr", device_id="rtl-virtual", name="virtual",
        frequency_range=(24_000_000, 1_766_000_000),
        sample_rate_range=(225_001, 3_200_000), max_gain=49.6)
    first = SDRBackend(device)
    second = SDRBackend(device)
    for backend in (first, second):
        backend._owner_device_id = "rtlsdr|serial:BACKEND-TWO"
        assert backend._claim_hardware() is True
    first._release_hardware()
    current = own.get_active_owner("rtlsdr|serial:BACKEND-TWO")
    assert current is not None
    assert any(item["claim_id"] == second._claim_id
               for item in current["claims"])
    second._release_hardware()
    assert own.get_active_owner("rtlsdr|serial:BACKEND-TWO") is None


def test_failed_second_open_keeps_first_claim(_registry):
    """第二次硬件初始化失败只回滚自己的 id，不得释放第一个活动句柄。"""
    import mbdsdr_ai.device_manager as dm

    class _Hardware:
        def read_bytes(self, _count):
            return b""

        def close(self):
            pass

    class _DM(dm.DeviceManager):
        def __init__(self):
            super().__init__(owner_channel=own.OWNER_CHANNEL_CLI,
                             owner_name=own.CLI_OWNER)
            self.opens = 0

        def _open_checked(self, info):
            self.opens += 1
            if self.opens == 2:
                raise OSError("second open failed")
            return dm.OpenDevice(info, _Hardware())

    info = dm.DeviceInfo(
        name="fake", driver="rtlsdr", serial="SN-OPEN-FAIL",
        identity={"driver": "rtlsdr", "serial": "SN-OPEN-FAIL"})
    manager = _DM()
    first = manager.open(info)
    with pytest.raises(OSError, match="second open failed"):
        manager.open(info)

    current = own.get_active_owner(first._claim_key)
    assert current is not None
    assert [item["claim_id"] for item in current["claims"]] == [first._claim_id]
    first.close()
    assert own.get_active_owner(first._claim_key) is None


def test_faulted_open_device_close_still_releases_backend_and_claim(monkeypatch):
    """_closed 表示不可读写，不等于资源已释放；故障后 close 仍须归还 claim。"""
    import mbdsdr_ai.device_manager as dm

    class _Hardware:
        def __init__(self):
            self.close_calls = 0

        def read_bytes(self, _count):
            return b""

        @property
        def sample_rate(self):
            return 2_400_000.0

        @sample_rate.setter
        def sample_rate(self, _value):
            raise OSError("broken handle")

        def close(self):
            self.close_calls += 1

    hardware = _Hardware()
    info = dm.DeviceInfo(name="fake", driver="rtlsdr", serial="SN-FAULT")
    opened = dm.OpenDevice(info, hardware)
    opened._claim_key = "rtlsdr|serial:SN-FAULT"
    opened._claim_owner = own.CLI_OWNER
    released = []
    monkeypatch.setattr(
        dm, "_release_owner_claim",
        lambda key, owner=None, claim_id=None: released.append(
            (key, owner, claim_id)))

    with pytest.raises(dm.DeviceDisconnectedError):
        opened.set_sample_rate(1_024_000.0)
    assert opened._closed is True
    opened.close()

    assert hardware.close_calls == 1
    assert released == [("rtlsdr|serial:SN-FAULT", own.CLI_OWNER, None)]
    assert opened._claim_key == ""
    opened.close()
    assert hardware.close_calls == 1, "重复 close 必须幂等，不能重复释放"
    assert released == [("rtlsdr|serial:SN-FAULT", own.CLI_OWNER, None)]


def test_close_backend_failure_keeps_claim_and_allows_retry(monkeypatch):
    """驱动关闭结果未知时不得释放占用；恢复后重试必须真正完成清理。"""
    import mbdsdr_ai.device_manager as dm

    class _Hardware:
        def __init__(self):
            self.close_calls = 0

        def read_bytes(self, _count):
            return b""

        def close(self):
            self.close_calls += 1
            if self.close_calls == 1:
                raise OSError("USB close unconfirmed")

    hardware = _Hardware()
    info = dm.DeviceInfo(name="fake", driver="rtlsdr", serial="SN-RETRY")
    opened = dm.OpenDevice(info, hardware)
    opened._claim_key = "rtlsdr|serial:SN-RETRY"
    opened._claim_owner = own.CLI_OWNER
    opened._claim_id = "claim-retry"
    released = []
    monkeypatch.setattr(
        dm, "_release_owner_claim",
        lambda key, owner=None, claim_id=None: released.append(
            (key, owner, claim_id)))

    with pytest.raises(RuntimeError, match="占用尚未释放"):
        opened.close()
    assert hardware.close_calls == 1
    assert opened._claim_key == "rtlsdr|serial:SN-RETRY"
    assert released == [], "后端可能仍持设备时不能归还占用"

    opened.close()
    assert hardware.close_calls == 2
    assert released == [("rtlsdr|serial:SN-RETRY", own.CLI_OWNER,
                         "claim-retry")]
    assert opened._claim_key == ""
    opened.close()
    assert hardware.close_calls == 2
    assert len(released) == 1


def test_failed_open_release_write_failure_is_retryable(
        _registry, monkeypatch):
    """打开失败且释放写盘失败：保留精确凭证，恢复后重试，不留无主锁。"""
    import mbdsdr_ai.device_manager as dm

    info = dm.DeviceInfo(
        name="fake", driver="rtlsdr", serial="SN-ORPHAN-RELEASE",
        identity={"driver": "rtlsdr", "serial": "SN-ORPHAN-RELEASE"})
    manager = dm.DeviceManager(owner_name=own.CLI_OWNER)
    monkeypatch.setattr(manager, "_open_checked",
                        lambda _info: (_ for _ in ()).throw(OSError("open failed")))
    real_write = own._write_registry
    writes = {"count": 0}

    def _write(owners):
        writes["count"] += 1
        if writes["count"] > 1:
            return False
        return real_write(owners)

    monkeypatch.setattr(own, "_write_registry", _write)
    with pytest.raises(OSError, match="open failed") as ei:
        manager.open(info)

    # 第一次写盘是 claim；之后每次都失败，故登记文件中仍有本次句柄。
    assert "占用" in str(ei.value) and "重试" in str(ei.value), (
        "不能只用原始打开异常掩盖未完成的占用清理")
    current = own.get_active_owner("rtlsdr|serial:SN-ORPHAN-RELEASE")
    assert current is not None
    claim_id = current["claims"][-1]["claim_id"]
    pending = own.pending_owner_releases()
    assert pending == [{
        "owner": own.CLI_OWNER,
        "device_id": "rtlsdr|serial:SN-ORPHAN-RELEASE",
        "claim_id": claim_id,
    }]

    writes["count"] = 0
    monkeypatch.setattr(own, "_write_registry", real_write)
    assert own.retry_pending_owner_releases() == []
    assert own.get_active_owner("rtlsdr|serial:SN-ORPHAN-RELEASE") is None
    assert own.pending_owner_releases() == []


def test_retry_pending_release_does_not_delete_replacement_claim(
        _registry, monkeypatch):
    real_write = own._write_registry
    own.claim_active_owner(own.CLI_OWNER, "rtl_retry", claim_id="old")
    monkeypatch.setattr(own, "_write_registry", lambda _owners: False)
    assert own._release_active_owner_result(
        own.CLI_OWNER, "rtl_retry", claim_id="old") == "failed"
    monkeypatch.setattr(own, "_write_registry", real_write)

    # 旧 id 仍在时，让新句柄与其共存（暂缓 claim 前自动重试），再执行重试：
    # 只能删 old，不能连带删 new。
    real_retry = own.retry_pending_owner_releases
    monkeypatch.setattr(own, "retry_pending_owner_releases", lambda: [])
    own.claim_active_owner(own.CLI_OWNER, "rtl_retry", claim_id="new")
    monkeypatch.setattr(own, "retry_pending_owner_releases", real_retry)
    assert own.retry_pending_owner_releases() == []
    rec = own._read_registry(strict=True)["rtl_retry"]
    assert [item["claim_id"] for item in rec["claims"]] == ["new"]


def test_sdr_backend_release_failure_keeps_claim_for_retry(monkeypatch):
    """标准后端释放失败不能先清空 key；再次 disconnect 必须精确重试。"""
    device = sb.SDRDevice(
        device_type="rtl_sdr", device_id="rtl-virtual", name="virtual",
        frequency_range=(24_000_000, 1_766_000_000),
        sample_rate_range=(225_001, 3_200_000), max_gain=49.6)
    backend = sb.SDRBackend(device)
    backend._claimed_device_id = "rtlsdr|serial:BACKEND-RETRY"
    backend._claimed_owner = own.AI_OWNER
    results = iter(["failed", "released"])
    calls = []

    def _release(key, owner=None, claim_id=None):
        calls.append((key, owner, claim_id))
        return next(results)

    monkeypatch.setattr(sb, "release_hardware_owner", _release)
    backend._release_hardware()
    assert backend._claimed_device_id == "rtlsdr|serial:BACKEND-RETRY"
    backend._release_hardware()
    assert backend._claimed_device_id == ""
    assert len(calls) == 2 and all(call[2] == backend._claim_id
                                   for call in calls)


def test_sdr_disconnect_reports_unconfirmed_owner_release(monkeypatch):
    """硬件/接收链停止后，登记未释放不能被当成一次成功 disconnect。"""
    device = sb.SDRDevice(
        device_type="rtl_sdr", device_id="rtl-virtual", name="virtual",
        frequency_range=(24_000_000, 1_766_000_000),
        sample_rate_range=(225_001, 3_200_000), max_gain=49.6)
    backend = sb.SDRBackend(device)
    backend._claimed_device_id = "rtlsdr|serial:DISCONNECT-RETRY"
    backend._claimed_owner = own.AI_OWNER
    monkeypatch.setattr(backend, "stop_audio", lambda: None)
    monkeypatch.setattr(sb, "release_hardware_owner",
                        lambda *a, **k: "failed")

    with pytest.raises(RuntimeError, match="占用登记尚未确认释放"):
        backend.disconnect()
    assert backend.status.connected is False
    assert backend._receive_chain is None
    assert backend._claimed_device_id == "rtlsdr|serial:DISCONNECT-RETRY"


def test_manager_retains_backend_when_only_claim_release_is_unconfirmed(
        monkeypatch):
    """句柄已清空但 claim 写盘失败，也不能丢失管理器里的重试入口。"""
    backend = _StubBackend("rtl_0")
    backend._claimed_device_id = "rtlsdr|serial:CLAIM-ONLY-RETRY"
    backend._claimed_owner = own.AI_OWNER
    mgr = _manager_with(backend)
    mgr.active_backend = backend
    monkeypatch.setattr(backend, "stop_audio", lambda: None)
    releases = iter(["failed", "released"])
    monkeypatch.setattr(sb, "release_hardware_owner",
                        lambda *a, **k: next(releases))

    assert mgr.disconnect() is False
    assert mgr.active_backend is backend
    assert backend._claimed_device_id == "rtlsdr|serial:CLAIM-ONLY-RETRY"
    assert "占用登记" in mgr.last_conflict

    assert mgr.disconnect() is True
    assert mgr.active_backend is None
    assert backend._claimed_device_id == ""


@pytest.mark.parametrize("kind", ["rtl", "hackrf"])
def test_native_close_failure_keeps_handle_and_claim(
        _registry, monkeypatch, kind):
    if kind == "rtl":
        backend = sb.RTLSDRBackend(device_index=0)
        attr, close_name = "_sdr", "close"
        backend._ring_reader = None
        backend._direct_reader = None
        backend._rtl_tcp_proc = None
    else:
        backend = sb.HackRFBackend(device_index=0)
        attr, close_name = "_hackrf", "disconnect"

    class _Native:
        fail = True
        calls = 0

    native = _Native()

    def _close():
        native.calls += 1
        if native.fail:
            raise OSError("USB close unconfirmed")

    setattr(native, close_name, _close)
    setattr(backend, attr, native)
    monkeypatch.setattr(backend, "stop_audio", lambda: None)
    key = f"{kind}|serial:CLOSE-RETRY"
    owner = own.AI_OWNER
    assert own.claim_active_owner(
        owner, key, claim_id=backend._claim_id)[0] is True
    backend._claimed_device_id, backend._claimed_owner = key, owner

    with pytest.raises(RuntimeError, match="close 结果未知"):
        backend.disconnect()
    assert native.calls == 1
    assert getattr(backend, attr) is native
    assert own.get_active_owner(key) is not None

    native.fail = False
    backend.disconnect()
    assert native.calls == 2
    assert getattr(backend, attr) is None
    assert own.get_active_owner(key) is None


def test_rtl_open_init_failure_with_close_error_keeps_claim(
        _registry, monkeypatch):
    backend = sb.RTLSDRBackend(device_index=0)
    backend._ring_reader = None
    backend._direct_reader = None
    backend._rtl_tcp_proc = None
    native = _NativeRtl(close_error=OSError("USB close unconfirmed"))
    fake_rtlsdr = types.ModuleType("rtlsdr")
    fake_rtlsdr.RtlSdr = lambda index: native
    monkeypatch.setitem(sys.modules, "rtlsdr", fake_rtlsdr)
    monkeypatch.setattr(backend, "_probe_tuner_type", lambda index: 0)
    monkeypatch.setattr(backend, "_open_rtlsdr_with_retry",
                        lambda opener: opener())
    def _init_failure(rate):
        raise OSError("init failed")

    monkeypatch.setattr(backend, "set_sample_rate", _init_failure)
    monkeypatch.setattr(backend, "readback_hw_state", lambda: None)

    with pytest.raises(RuntimeError, match="close 结果未知"):
        backend.connect()
    assert native.close_calls == 1
    assert backend._sdr is native
    assert backend._hardware_close_error is not None
    assert own.get_active_owner("rtlsdr|index:0") is not None

    native.close_error = None
    backend.disconnect()
    assert native.close_calls == 2
    assert backend._sdr is None
    assert own.get_active_owner("rtlsdr|index:0") is None


class _NativeRtl:
    def __init__(self, close_error=None):
        self.close_error = close_error
        self.close_calls = 0

    def close(self):
        self.close_calls += 1
        if self.close_error is not None:
            raise self.close_error


def test_connect_refuses_to_overwrite_unconfirmed_old_handle(
        _registry, monkeypatch):
    backend = sb.SoapySDRBackend(
        device_args={"driver": "rtlsdr", "serial": "RECONNECT-GUARD"},
        device_info={"driver": "rtlsdr", "serial": "RECONNECT-GUARD"})
    backend._hardware_close_error = OSError("old close unknown")
    monkeypatch.setattr(backend, "_claim_hardware",
                        lambda: pytest.fail("close 未知时不得重新 claim/open"))
    assert backend.connect() is False
    assert "请先断开" in backend.status.error


def _rtl_reconnect_backend(monkeypatch, native):
    """构造只注入 RTL opener 的后端；不加载真实驱动、不启动接收线程。"""
    backend = sb.RTLSDRBackend(device_index=0)
    backend._ring_reader = None
    backend._direct_reader = None
    backend._rtl_tcp_proc = None
    fake_rtlsdr = types.ModuleType("rtlsdr")
    fake_rtlsdr.RtlSdr = lambda index: native
    monkeypatch.setitem(sys.modules, "rtlsdr", fake_rtlsdr)
    monkeypatch.setattr(backend, "_probe_tuner_type", lambda index: 0)
    monkeypatch.setattr(backend, "_open_rtlsdr_with_retry",
                        lambda opener: opener())
    monkeypatch.setattr(backend, "set_sample_rate", lambda rate: True)
    monkeypatch.setattr(backend, "set_frequency", lambda freq: True)
    monkeypatch.setattr(backend, "set_ppm", lambda ppm: True)
    monkeypatch.setattr(backend, "set_bandwidth", lambda bw: True)
    monkeypatch.setattr(backend, "set_direct_sampling", lambda mode: True)
    monkeypatch.setattr(backend, "set_bias_tee", lambda enabled: True)
    monkeypatch.setattr(backend, "set_agc", lambda enabled: True)
    monkeypatch.setattr(backend, "set_offset_tuning", lambda enabled: True)
    monkeypatch.setattr(backend, "_maybe_apply_first_gain_midpoint",
                        lambda: None)
    monkeypatch.setattr(backend, "readback_hw_state", lambda: True)

    class _NoRing:
        def start(self):
            return None

        def stop(self):
            return None

    monkeypatch.setattr(sb, "_ThreadedRingReader", lambda **kw: _NoRing())
    return backend


def test_rtl_link_lost_old_handle_is_closed_before_successful_reconnect(
        _registry, monkeypatch):
    """普通掉线不是 close 未知：先可验证清理，再允许打开新句柄。"""
    old = _NativeRtl()
    new = _NativeRtl()
    backend = _rtl_reconnect_backend(monkeypatch, new)
    backend._sdr = old
    backend.status.connected = False
    backend.status.link_state = "disconnected"
    assert own.claim_active_owner(
        own.AI_OWNER, "rtlsdr|index:0", claim_id=backend._claim_id)[0] is True
    backend._claimed_device_id = "rtlsdr|index:0"
    backend._claimed_owner = own.AI_OWNER

    assert backend.connect() is True, backend.status.error
    assert old.close_calls == 1, "重连必须先关闭旧句柄"
    assert new.close_calls == 0
    assert backend._sdr is new
    assert backend._hardware_close_error is None
    assert own.get_active_owner("rtlsdr|index:0") is not None

    backend.disconnect()
    assert new.close_calls == 1
    assert own.get_active_owner("rtlsdr|index:0") is None


def test_rtl_reconnect_close_failure_blocks_new_open_and_preserves_retry(
        _registry, monkeypatch):
    """旧 close 失败时不得覆盖旧句柄/claim；恢复后管理器可再次断开。"""
    old = _NativeRtl(close_error=OSError("USB close unconfirmed"))
    new = _NativeRtl()
    backend = _rtl_reconnect_backend(monkeypatch, new)
    backend._sdr = old
    assert own.claim_active_owner(
        own.AI_OWNER, "rtlsdr|index:0", claim_id=backend._claim_id)[0] is True
    backend._claimed_device_id = "rtlsdr|index:0"
    backend._claimed_owner = own.AI_OWNER
    mgr = _manager_with(backend)

    assert mgr.connect("rtl_0") is False
    assert old.close_calls == 1
    assert new.close_calls == 0, "旧 close 未知时绝不能打开/覆盖新句柄"
    assert backend._sdr is old
    assert backend._hardware_close_error is not None
    assert own.get_active_owner("rtlsdr|index:0") is not None
    assert mgr.active_backend is backend

    old.close_error = None
    assert mgr.disconnect() is True
    assert old.close_calls == 2
    assert backend._sdr is None
    assert own.get_active_owner("rtlsdr|index:0") is None
    assert mgr.active_backend is None


def test_rtl_tcp_process_that_will_not_exit_keeps_claim_for_retry(
        _registry, monkeypatch):
    backend = sb.RTLSDRBackend(device_index=0)
    backend._sdr = None
    backend._ring_reader = None
    backend._direct_reader = None

    class _Proc:
        def __init__(self):
            self.kill_calls = 0
            self.wait_calls = 0

        def poll(self):
            return None

        def terminate(self):
            return None

        def kill(self):
            self.kill_calls += 1

        def wait(self, timeout=None):
            self.wait_calls += 1
            raise TimeoutError("still running")

    proc = _Proc()
    backend._rtl_tcp_proc = proc
    assert own.claim_active_owner(
        own.AI_OWNER, "rtlsdr|index:0", claim_id=backend._claim_id)[0] is True
    backend._claimed_device_id = "rtlsdr|index:0"
    backend._claimed_owner = own.AI_OWNER

    with pytest.raises(RuntimeError, match="close 结果未知"):
        backend.disconnect()
    assert proc.kill_calls == 1
    assert backend._rtl_tcp_proc is proc
    assert own.get_active_owner("rtlsdr|index:0") is not None

    proc.poll = lambda: 0
    proc.wait = lambda timeout=None: 0
    backend.disconnect()
    assert backend._rtl_tcp_proc is None
    assert own.get_active_owner("rtlsdr|index:0") is None


def test_rtl_live_producer_keeps_ring_and_claim_until_retry(
        _registry, monkeypatch):
    class _Thread:
        alive = True

        def is_alive(self):
            return self.alive

    class _Ring:
        def __init__(self):
            self._thread = _Thread()
            self.stop_calls = 0

        def stop(self):
            self.stop_calls += 1

    backend = sb.RTLSDRBackend(device_index=0)
    backend._direct_reader = None
    backend._rtl_tcp_proc = None
    backend._sdr = _NativeRtl()
    ring = _Ring()
    backend._ring_reader = ring
    assert own.claim_active_owner(
        own.AI_OWNER, "rtlsdr|index:0", claim_id=backend._claim_id)[0] is True
    backend._claimed_device_id = "rtlsdr|index:0"
    backend._claimed_owner = own.AI_OWNER

    with pytest.raises(RuntimeError, match="close 结果未知"):
        backend.disconnect()
    assert ring.stop_calls == 1
    assert backend._ring_reader is ring
    assert backend._sdr is None, "USB close 已确认成功，不应假装它仍需重关"
    assert own.get_active_owner("rtlsdr|index:0") is not None

    ring._thread.alive = False
    backend.disconnect()
    assert backend._ring_reader is None
    assert own.get_active_owner("rtlsdr|index:0") is None


def test_reconnect_rechecks_residue_even_if_disconnect_did_not_raise(
        _registry, monkeypatch):
    """disconnect 静默空转/残留句柄时，connect 也不得继续 open。"""
    old = _NativeRtl()
    new = _NativeRtl()
    backend = _rtl_reconnect_backend(monkeypatch, new)
    backend._sdr = old
    assert own.claim_active_owner(
        own.AI_OWNER, "rtlsdr|index:0", claim_id=backend._claim_id)[0] is True
    backend._claimed_device_id = "rtlsdr|index:0"
    backend._claimed_owner = own.AI_OWNER
    monkeypatch.setattr(backend, "disconnect", lambda: None)
    monkeypatch.setattr(backend, "_claim_hardware",
                        lambda: pytest.fail("仍有残留句柄时不得重新 claim"))

    assert backend.connect() is False
    assert backend._sdr is old
    assert new.close_calls == 0
    assert "仍有句柄或占用登记未确认释放" in backend.status.error


def test_manager_catches_connect_cleanup_error_and_retains_backend(
        _registry, monkeypatch):
    """connect 因 close 未知抛出时，管理器也不能弄丢新后端的清理入口。"""
    native = _NativeRtl(close_error=OSError("init cleanup close unknown"))
    backend = _rtl_reconnect_backend(monkeypatch, native)
    monkeypatch.setattr(backend, "set_sample_rate",
                        lambda rate: (_ for _ in ()).throw(OSError("init failed")))
    mgr = _manager_with(backend)

    assert mgr.connect("rtl_0") is False
    assert native.close_calls == 1
    assert backend._sdr is native
    assert mgr.active_backend is backend
    assert "清理结果未确认" in mgr.last_conflict
    assert own.get_active_owner("rtlsdr|index:0") is not None

    native.close_error = None
    assert mgr.disconnect() is True
    assert native.close_calls == 2
    assert mgr.active_backend is None
    assert own.get_active_owner("rtlsdr|index:0") is None


def test_corrupt_registry_backup_failure_refuses_claim(_registry, monkeypatch):
    """反证：备份失败 → claim 直接失败，登记文件逐字节不变。"""
    bad = b'{"owners": '
    _registry.write_bytes(bad)
    monkeypatch.setattr(own, "backup_corrupt_registry", lambda reason: None)

    ok, rec = own.claim_active_owner(own.AI_OWNER, "rtl_0")

    assert ok is False, "不可信登记不能写回成「只有我」的正常表"
    assert "拒绝写入" in rec["reason"]
    assert _registry.read_bytes() == bad, "唯一原件不得被覆盖"


def test_non_object_registry_backup_failure_refuses_claim(_registry,
                                                          monkeypatch):
    """结构损坏（顶层不是对象）与 JSON 损坏同等对待。"""
    bad = b'[1, 2, 3]'
    _registry.write_bytes(bad)
    monkeypatch.setattr(own, "backup_corrupt_registry", lambda reason: None)

    ok, rec = own.claim_active_owner(own.AI_OWNER, "rtl_0")

    assert ok is False
    assert "结构非法" in rec["reason"]
    assert _registry.read_bytes() == bad


def test_corrupt_registry_backup_success_preserves_evidence(_registry):
    """备份成功 → 留证后按新登记继续，claim 正常工作。"""
    bad = b'{"owners": '
    _registry.write_bytes(bad)

    ok, _rec = own.claim_active_owner(own.AI_OWNER, "rtl_0")

    assert ok is True
    backups = [p for p in _registry.parent.glob("device_owner.json.corrupt-*")
               if not p.name.endswith(".reason.txt")]
    assert len(backups) == 1
    assert backups[0].read_bytes() == bad
    assert list(_registry.parent.glob(
        "device_owner.json.corrupt-*.reason.txt"))
    assert "rtl_0" in json.loads(
        _registry.read_text(encoding="utf-8"))["owners"]


def test_untrusted_registry_is_not_permanently_locked(_registry, monkeypatch):
    """权衡验证：备份失败只锁「本次/当前坏文件」，不会永久锁死设备。"""
    _registry.write_bytes(b'{"owners": ')
    monkeypatch.setattr(own, "backup_corrupt_registry", lambda reason: None)
    ok, _ = own.claim_active_owner(own.AI_OWNER, "rtl_0")
    assert ok is False

    _registry.unlink()                    # 用户手动移除坏文件
    ok2, rec = own.claim_active_owner(own.AI_OWNER, "rtl_0")
    assert ok2 is True, "坏文件被处理后必须能恢复 claim，不能永久锁死"
    assert rec.get("owner") == own.AI_OWNER


def test_untrusted_registry_blocks_release_and_stale_cleanup(_registry,
                                                             monkeypatch):
    """释放/清失效也要写回：同样拒绝，避免写出误导性的空表。"""
    bad = b'{"owners": '
    _registry.write_bytes(bad)
    monkeypatch.setattr(own, "backup_corrupt_registry", lambda reason: None)

    assert own.release_active_owner(own.AI_OWNER, "rtl_0") is False
    assert own.release_stale_owners() == []
    assert _registry.read_bytes() == bad


def test_get_active_owner_degrades_without_raising(_registry, monkeypatch):
    """只读查询不能让界面崩，也不能把「读不了」说成「空着」。

    真正的拦截仍发生在 claim；但读侧必须能回答「不知道」——旧实现返回
    None，界面据此显示「设备空闲」，用户点连接才被拒，界面在说假话。
    """
    _registry.write_bytes(b'{ broken')
    monkeypatch.setattr(own, "backup_corrupt_registry", lambda reason: None)

    state = own.get_active_owner("rtl_0")
    assert isinstance(state, own.OwnerState), "「不知道」不能被压成 None"
    assert state.state == own.OWNER_STATE_UNKNOWN
    assert "无法读取设备占用登记" in own.owner_state_text(state)
    assert "空闲" not in own.owner_state_text(state)


def test_owner_state_three_values(_registry, monkeypatch):
    """free / owned(pid) / unknown 三态各走各的分支。"""
    free = own.get_owner_state("rtl_0")
    assert free.state == own.OWNER_STATE_FREE
    assert bool(free) is False
    assert own.get_active_owner("rtl_0") is None

    assert own.claim_active_owner("desktop", "rtl_0")[0] is True
    owned = own.get_owner_state("rtl_0")
    assert owned.state == own.OWNER_STATE_OWNED
    assert bool(owned) is True
    assert owned.record["pid"] == os.getpid()
    assert "pid" in own.owner_state_text(owned)

    _registry.write_bytes(b'{"owners": ')
    # 备份失败：坏文件留在原地，claim 会失败，所以状态必须是持久 unknown。
    monkeypatch.setattr(own, "backup_corrupt_registry", lambda reason: None)
    unknown = own.get_owner_state("rtl_0")
    assert unknown.state == own.OWNER_STATE_UNKNOWN
    assert unknown.reason and "拒绝写回" in unknown.reason


def test_unknown_state_has_no_holder_get(_registry, monkeypatch):
    """unknown 不能长得像一条 holder：否则会显示成「owner 空、pid 0」。"""
    _registry.write_bytes(b'{ broken')
    monkeypatch.setattr(own, "backup_corrupt_registry", lambda reason: None)

    state = own.get_active_owner("rtl_0")
    assert not hasattr(state, "get")
    assert not hasattr(state, "__getitem__")
