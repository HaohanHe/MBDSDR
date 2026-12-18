# SPDX-License-Identifier: MIT
"""
MBDSDR 授时（纯 socket，无第三方依赖）
======================================
NTP 校时：查询 NTP 服务器，返回本地时钟偏差。
新时空主线的授时能力（与仰角/轨道配套）。

与 TimeEngine 的关系：
  - NTP 测量的是"真实世界系统时钟"的偏差（time.time() 域）。
  - TimeEngine（new_spacetime.TimeEngine）是"模拟时钟"，可被时间穿梭拖动。
  - 两者解耦：NTP 校时不影响模拟时间；但可通过 simulation_clock_offset()
    查看当前模拟时间相对真实时间的偏移，供 UI 显示"你穿越了多久"。
"""
from __future__ import annotations
import logging
import socket
import struct
import time
from typing import Dict

logger = logging.getLogger(__name__)


# NTP 时间戳：1900-01-01 到 1970-01-01 的秒数
_NTP_DELTA = 2208988800


def simulation_clock_offset() -> Dict:
    """
    当前模拟时间相对真实系统时间的偏移（秒）。
    正 = 模拟时间在未来；负 = 在过去。
    时间穿梭时 UI 可用此值显示"已穿越多久"。
    对应 Stellarium StelCore::getJD() 与系统 JD 的差。
    """
    try:
        # 包内相对导入优先：绝对导入在 sys.path 含 mbdsdr_ai/ 目录时会把
        # new_spacetime 再加载成顶层模块，造出第二个 TimeEngine 单例
        from .new_spacetime import get_time_engine
    except ImportError:  # 独立脚本运行
        from new_spacetime import get_time_engine
    eng = get_time_engine()
    sim_unix = eng.now_unix()
    real_unix = time.time()
    return {
        "simulation_unix": sim_unix,
        "real_unix": real_unix,
        "offset_seconds": round(sim_unix - real_unix, 3),
        "rate": eng.get_rate(),
        "following_system": eng.is_following_system(),
    }


def ntp_offset(server: str = "ntp.aliyun.com", port: int = 123, timeout: float = 3.0) -> Dict:
    """查询 NTP 服务器，返回本地时钟与 NTP 时间的偏差（秒，正=本地慢）。

    ``MBDSDR_OFFLINE=1`` 时不发起任何网络请求，返回诚实错误信封（离线时
    时间源保持系统时钟，不做假校时）。
    """
    try:
        from .net_policy import network_disabled
    except ImportError:  # 独立脚本运行
        from net_policy import network_disabled
    if network_disabled():
        return {
            "ntp_server": server, "reachable": False, "offline": True,
            "error": ("离线模式（MBDSDR_OFFLINE）：NTP 授时需要联网，已拒绝；"
                      "时间源保持系统时钟（未校准）"),
        }
    pkt = b"\x1b" + 47 * b"\0"
    t0 = time.time()  # 发送前本地时间
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.settimeout(timeout)
        s.sendto(pkt, (server, port))
        data, _ = s.recvfrom(1024)
        s.close()
        t1 = time.time()  # 收到后本地时间
    except Exception as e:
        # NTP 不可达照旧如实回 reachable=False，debug 留服务器与超时配置
        logger.debug("NTP 授时请求失败（%s:%s, timeout=%s）: %s",
                     server, port, timeout, e)
        return {"ntp_server": server, "reachable": False, "error": str(e)}

    # NTP 传输时间戳（Transmit Timestamp）在字节 40-47 = 32bit 字 #10/#11。
    # 注意：#8/#9 是服务器接收时刻（Receive Timestamp），不是发送时刻，
    # 用它会把服务器处理时延算进偏差。
    if len(data) < 48:
        return {"ntp_server": server, "reachable": False,
                "error": f"NTP 响应长度异常: {len(data)} 字节（应为 48 字节）"}
    recv_ts = struct.unpack("!12I", data)[10]
    recv_frac = struct.unpack("!12I", data)[11]
    ntp_sec = recv_ts - _NTP_DELTA + recv_frac / 2 ** 32
    local_now = (t0 + t1) / 2.0
    offset = ntp_sec - local_now
    return {
        "ntp_server": server,
        "reachable": True,
        "local_clock_skew_s": round(offset, 4),
        "round_trip_s": round(t1 - t0, 4),
        "ntp_time": time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(ntp_sec)),
    }


if __name__ == "__main__":
    r = ntp_offset()
    print(r)
