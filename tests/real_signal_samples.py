# SPDX-License-Identifier: MIT
"""真实卫星信号样本下载器（样本不进仓库，缓存到本地目录）。

背景
----
仓内此前的 APT/LRPT fixture 全是 ``synthesize_*`` 合成向量，只能证明
「自编自解」。本模块负责抓取公开的真实录音/IQ，供
``tests/test_real_signal_samples.py`` 用**生产默认参数**复验解调链。

缓存目录
--------
``$MBDSDR_REAL_SAMPLES``，默认 ``/home/trae/work/mbdsdr-real-samples``；
目录不存在时退回 ``/tmp/mbdsdr-real-samples``。样本文件一律不提交仓库。

用法
----
    python3 tests/real_signal_samples.py --list
    python3 tests/real_signal_samples.py --fetch apt sigidwiki_iq
    python3 tests/real_signal_samples.py --fetch lrpt          # 需 pycryptodome
    python3 tests/real_signal_samples.py --fetch noaa_apt_bin  # 参考解码器

数据来源与许可
--------------
* ``apt``：noaa-apt 仓库测试录音 ``test/test_11025hz.wav``（GPL-3.0 仓库内的
  测试数据）。录制起点 2018-12-22T20:39:41Z，NOAA-19；录音与同目录
  ``test_tle.txt`` 中的 TLE 对应。仅本地缓存用于验证，不随本仓分发。
* ``sigidwiki_iq``：Signal Identification Wiki 的 ``File:APT_IQ.zip``
  （192 kHz IQ，4.1 s）。站点声明不拥有用户上传内容，未给出开放许可；
  仅本地验证，不随本仓分发。
* ``lrpt``：Signal Identification Wiki LRPT 页的 MEGA 链接（Meteor-M
  137.9 MHz 录制，ZIP 内含 IQ）。许可同上（未明确）；仅本地验证。
* ``noaa_apt_bin``：noaa-apt v1.4.1 官方 Linux nogui 可执行文件，GPL-3.0，
  只作为**独立参考解码器**跑同一输入，不拷贝其代码、不随本仓分发。
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import sys
import urllib.request
import zipfile

DEFAULT_CACHE = "/home/trae/work/mbdsdr-real-samples"
FALLBACK_CACHE = "/tmp/mbdsdr-real-samples"

APT_WAV_URL = ("https://raw.githubusercontent.com/martinber/noaa-apt/"
               "v1.4.1/test/test_11025hz.wav")
APT_TLE_URL = ("https://raw.githubusercontent.com/martinber/noaa-apt/"
               "v1.4.1/test/test_tle.txt")
SIGIDWIKI_APT_IQ_URL = "https://www.sigidwiki.com/images/0/0d/APT_IQ.zip"
NOAA_APT_BIN_URL = ("https://github.com/martinber/noaa-apt/releases/download/"
                    "v1.4.1/noaa-apt-1.4.1-x86_64-linux-gnu-nogui.zip")
LRPT_MEGA_URL = ("https://mega.nz/#!aMNSzayZ!"
                 "sIih7_kiSfFCP6eB-k7GS-k3K73mo36gMlBQ86d_0wk")
LRPT_SIZE = 58084247
LRPT_MEMBER = "LRPT_16-29-02_137900kHz.zip"


def cache_dir() -> str:
    """样本缓存目录（可写则用，不可写退回 /tmp）。"""
    d = os.environ.get("MBDSDR_REAL_SAMPLES", DEFAULT_CACHE)
    try:
        os.makedirs(d, exist_ok=True)
        return d
    except OSError:
        os.makedirs(FALLBACK_CACHE, exist_ok=True)
        return FALLBACK_CACHE


def _download(url: str, dest: str, expected_size: int | None = None,
              retries: int = 3) -> str:
    """流式下载（已存在且大小一致则跳过）。"""
    if os.path.exists(dest) and (expected_size is None
                                 or os.path.getsize(dest) == expected_size):
        return dest
    tmp = dest + ".part"
    last_err = None
    for _ in range(retries):
        try:
            req = urllib.request.Request(
                url, headers={"User-Agent": "mbdsdr-real-sample-fetch/1.0"})
            with urllib.request.urlopen(req, timeout=120) as r, open(tmp, "wb") as f:
                total = int(r.headers.get("Content-Length") or 0)
                got = 0
                while True:
                    chunk = r.read(1 << 20)
                    if not chunk:
                        break
                    f.write(chunk)
                    got += len(chunk)
                    if total:
                        pct = 100.0 * got / total
                        sys.stderr.write(f"\r  {os.path.basename(dest)} "
                                         f"{got}/{total} ({pct:.0f}%)")
                sys.stderr.write("\n")
            if expected_size and os.path.getsize(tmp) != expected_size:
                raise IOError(f"大小不符: {os.path.getsize(tmp)} != {expected_size}")
            os.replace(tmp, dest)
            return dest
        except Exception as e:  # noqa: BLE001 - 下载失败要带原因重试
            last_err = e
            sys.stderr.write(f"  下载失败({type(e).__name__}: {e})，重试\n")
    raise RuntimeError(f"下载失败 {url}: {last_err}")


def fetch_apt() -> str:
    """NOAA-19 真实 APT 录音（11025 Hz 单声道 16-bit，822 s）。"""
    d = os.path.join(cache_dir(), "apt")
    os.makedirs(d, exist_ok=True)
    wav = _download(APT_WAV_URL, os.path.join(d, "noaa19_20181222_11025.wav"),
                    18134078)
    try:
        _download(APT_TLE_URL, os.path.join(d, "test_tle.txt"))
    except Exception as e:  # noqa: BLE001 - TLE 只用于溯源，失败不阻断解码
        sys.stderr.write(f"  TLE 下载失败（不影响解码）: {e}\n")
    return wav


def fetch_sigidwiki_iq() -> str:
    """SigidWiki APT IQ（192 kHz 复数，4.1 s），ZIP 解出 WAV。"""
    d = os.path.join(cache_dir(), "sigidwiki")
    os.makedirs(d, exist_ok=True)
    zpath = _download(SIGIDWIKI_APT_IQ_URL, os.path.join(d, "APT_IQ.zip"))
    with zipfile.ZipFile(zpath) as z:
        member = next(n for n in z.namelist() if n.lower().endswith(".wav"))
        out = os.path.join(d, "apt_iq_192k.wav")
        if not os.path.exists(out):
            with z.open(member) as src, open(out, "wb") as dst:
                dst.write(src.read())
    return out


def fetch_noaa_apt_bin() -> str:
    """下载 noaa-apt v1.4.1 nogui 可执行文件（独立参考解码器）。"""
    d = os.path.join(cache_dir(), "noaa-apt-bin")
    os.makedirs(d, exist_ok=True)
    exe = os.path.join(d, "noaa-apt")
    if os.path.exists(exe):
        return exe
    zpath = _download(NOAA_APT_BIN_URL, os.path.join(d, "na.zip"))
    with zipfile.ZipFile(zpath) as z:
        z.extractall(d)
    os.chmod(exe, 0o755)
    return exe


def _mega_file_info(handle: str) -> dict:
    """MEGA 公共文件信息。g.api 在本沙箱被 TLS 重置，但 eu.api 可达。"""
    body = json.dumps([{"a": "g", "p": handle, "g": 1}]).encode()
    req = urllib.request.Request(
        "https://eu.api.mega.co.nz/cs?id=1", data=body,
        headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=60) as r:
        info = json.load(r)[0]
    if isinstance(info, int):
        raise RuntimeError(f"MEGA API 错误码 {info}")
    return info


def _mega_resume_download(url: str, dest: str, size: int,
                          rounds: int = 60) -> str:
    """MEGA 存储节点常被中间代理截断，用 Range 断点续传到完整大小。"""
    tmp = dest + ".part"
    # MEGA 返回的是 http 存储直链；本沙箱的 egress 对明文 http 会直接断开，
    # 统一升级为 https（同一存储节点同时支持）。
    url = url.replace("http://", "https://", 1)
    for _ in range(rounds):
        have = os.path.getsize(tmp) if os.path.exists(tmp) else 0
        if have >= size:
            break
        req = urllib.request.Request(
            url, headers={"User-Agent": "mbdsdr-real-sample-fetch/1.0"})
        if have:
            req.add_header("Range", f"bytes={have}-")
        try:
            with urllib.request.urlopen(req, timeout=60) as r, open(tmp, "ab") as f:
                while True:
                    chunk = r.read(1 << 20)
                    if not chunk:
                        break
                    f.write(chunk)
        except Exception as e:  # noqa: BLE001 - 代理截断是常态，续传即可
            sys.stderr.write(f"\r  MEGA 续传中断({type(e).__name__}) "
                             f"{os.path.getsize(tmp)}/{size}")
        sys.stderr.write(f"\r  MEGA {os.path.getsize(tmp)}/{size}")
    sys.stderr.write("\n")
    if os.path.getsize(tmp) != size:
        raise RuntimeError(f"MEGA 下载不完整: {os.path.getsize(tmp)} != {size}")
    os.replace(tmp, dest)
    return dest


def fetch_lrpt() -> str:
    """Meteor-M LRPT 真实 IQ（MEGA ZIP，约 55 MB）。"""
    try:
        from Crypto.Cipher import AES  # pycryptodome
    except ImportError as e:
        raise RuntimeError("需要 pycryptodome 解密 MEGA："
                           "python3 -m pip install pycryptodome") from e

    d = os.path.join(cache_dir(), "lrpt")
    os.makedirs(d, exist_ok=True)
    out_zip = os.path.join(d, "lrpt_iq.zip")
    if not os.path.exists(out_zip):
        handle = LRPT_MEGA_URL.split("!")[1]
        key_b64 = LRPT_MEGA_URL.rsplit("!", 1)[1]
        info = _mega_file_info(handle)
        size = int(info["s"])
        if size != LRPT_SIZE:
            sys.stderr.write(f"  警告: MEGA 文件大小 {size} != 记录 {LRPT_SIZE}\n")
        enc = _mega_resume_download(info["g"], os.path.join(d, "lrpt.enc"),
                                    size)
        key = base64.urlsafe_b64decode(key_b64 + "==")
        cipher = AES.new(key[:16], AES.MODE_CTR, nonce=key[16:24], initial_value=0)
        with open(enc, "rb") as f, open(out_zip, "wb") as o:
            o.write(cipher.decrypt(f.read()))
        os.remove(enc)
    with zipfile.ZipFile(out_zip) as z:
        names = z.namelist()
        sys.stderr.write("  ZIP: " + ", ".join(names) + "\n")
        z.extractall(d)
    return d


SPECS = {
    "apt": (fetch_apt, "NOAA-19 APT 真实录音 WAV（2018-12-22T20:39:41Z）"),
    "sigidwiki_iq": (fetch_sigidwiki_iq, "SigidWiki APT 192k IQ（4.1 s）"),
    "lrpt": (fetch_lrpt, "Meteor-M LRPT 真实 IQ（MEGA ZIP）"),
    "noaa_apt_bin": (fetch_noaa_apt_bin, "noaa-apt 1.4.1 参考解码器"),
}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="真实卫星样本下载器")
    ap.add_argument("--list", action="store_true", help="列出样本与缓存目录")
    ap.add_argument("--fetch", nargs="*", choices=sorted(SPECS),
                    help="下载指定样本（缺省=全部）")
    args = ap.parse_args(argv)
    print(f"缓存目录: {cache_dir()}")
    if args.list:
        for k, (_, desc) in SPECS.items():
            print(f"  {k:15s} {desc}")
        return 0
    names = args.fetch if args.fetch else list(SPECS)
    for name in names:
        print(f"== {name}: {SPECS[name][1]}")
        try:
            path = SPECS[name][0]()
            print(f"   -> {path}")
        except Exception as e:  # noqa: BLE001 - CLI 要逐项报告，不中断其余样本
            print(f"   !! 失败: {type(e).__name__}: {e}")
            return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
