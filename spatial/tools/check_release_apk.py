# SPDX-License-Identifier: MIT
"""头显 release APK 的安装面校验（离线、只读产物，不需要跑 Gradle）。

为什么需要它：`spatial/` 是独立 Gradle 工程，根仓的发版闸门看不到它。
权限被删、启动别名丢失、`.glb` 重新被压缩、包名/SDK 门槛漂移、资产改了源
却没重打包，这些都不会让 `assembleRelease` 失败，却会让「装到头显上」
这一步出问题。

用法：
  python spatial/tools/check_release_apk.py            # 校验默认产物
  python spatial/tools/check_release_apk.py --apk <path> --json

退出码：0 全部通过；1 有判据失败；2 环境/输入不足（未检查，不冒充通过）。
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]          # 仓根
SPATIAL = ROOT / "spatial"
DEFAULT_APK = SPATIAL / "app/build/outputs/apk/release/app-release.apk"

PACKAGE = "com.mbdsdr.planetarium"
EXPECTED_MIN_SDK = "34"
EXPECTED_TARGET_SDK = "35"
#: 业务权限必须恰好是这三个；框架自动注入的 DYNAMIC_RECEIVER_* 不参与判定。
EXPECTED_PERMISSIONS = {
    "android.permission.INTERNET",
    "com.picovr.permission.HAND_TRACKING",
    "com.picovr.permission.SPATIAL_ANCHOR",
}


def find_aapt2(explicit: str | None = None) -> Path | None:
    if explicit:
        p = Path(explicit)
        return p if p.is_file() else None
    for env in ("ANDROID_HOME", "ANDROID_SDK_ROOT"):
        base = os.environ.get(env)
        if not base:
            continue
        tools = sorted((Path(base) / "build-tools").glob("*/aapt2.exe"), reverse=True)
        tools += sorted((Path(base) / "build-tools").glob("*/aapt2"), reverse=True)
        if tools:
            return tools[0]
    return None


def parse_badging(text: str) -> dict:
    """从 `aapt2 dump badging` 文本里取安装面字段。"""
    out = {
        "package": "", "version_name": "",
        "min_sdk": "", "target_sdk": "",
        "permissions": [], "native_code": [],
    }
    m = re.search(r"^package: name='([^']+)' versionCode='[^']*' versionName='([^']*)'",
                  text, re.M)
    if m:
        out["package"], out["version_name"] = m.group(1), m.group(2)
    # aapt2 打 `minSdkVersion:`，旧 aapt 打 `sdkVersion:`；两个都认。
    m = re.search(r"^(?:minSdkVersion|sdkVersion):'([^']+)'", text, re.M)
    if m:
        out["min_sdk"] = m.group(1)
    m = re.search(r"^targetSdkVersion:'([^']+)'", text, re.M)
    if m:
        out["target_sdk"] = m.group(1)
    out["permissions"] = re.findall(r"^uses-permission: name='([^']+)'", text, re.M)
    m = re.search(r"^native-code: (.+)$", text, re.M)
    if m:
        out["native_code"] = re.findall(r"'([^']+)'", m.group(1))
    return out


def _children(lines: list[str], i: int) -> list[str]:
    """xmltree 按缩进表达层级：取第 i 行之后、缩进更深的那一段。

    不能用固定行数开窗：相邻兄弟节点的 intent-filter 会漏进来，把
    「某个 activity 之后碰巧出现 MAIN/LAUNCHER」误判成该 activity 可启动。
    """
    base = len(lines[i]) - len(lines[i].lstrip())
    out: list[str] = []
    for nxt in lines[i + 1:]:
        indent = len(nxt) - len(nxt.lstrip())
        if indent <= base:
            break
        out.append(nxt)
    return out


def check_launcher(xmltree: str) -> tuple[bool, str]:
    """合并清单里必须有带 MAIN+LAUNCHER 的 activity-alias/activity。

    aapt2 badging 对 activity-alias 不打印 launchable-activity，只能看 xmltree。
    """
    lines = [ln.rstrip() for ln in xmltree.splitlines() if ln.strip()]
    for i, ln in enumerate(lines):
        head = ln.strip()
        if not (head.startswith("E: activity") or head.startswith("E: activity-alias")):
            continue
        window = "\n".join([ln] + _children(lines, i))
        if ("android.intent.action.MAIN" in window
                and "android.intent.category.LAUNCHER" in window):
            name = re.search(r'name\(0x[0-9a-f]+\)="([^"]+)"', window)
            return True, name.group(1) if name else "(unnamed)"
    return False, ""


#: 代码按名字打开 asset 的两条写法；值里带 `$` 的是动态拼接，静态判不了。
_ASSET_OPEN = re.compile(r'assets\.open\(\s*"([^"$]+)"')
_ASSET_OPENFD = re.compile(r'assets\.openFd\(\s*"([^"$]+)"')
_ASSET_CONST = re.compile(r'const val [A-Z_]*ASSET[A-Z_]*\s*=\s*"([^"$]+)"')


def referenced_assets() -> dict[str, set[str]]:
    """扫 Kotlin 源码里按字面量打开的 asset → {包内相对路径: {open, openFd, const}}。

    用「代码要什么」对账「包里有什么」，而不是维护一份手写清单：清单会漂移，
    而 `assets.open("x")` 就是运行时真实的依赖。
    """
    refs: dict[str, set[str]] = {}
    src = SPATIAL / "app/src/main/java"
    for kt in src.rglob("*.kt"):
        try:
            text = kt.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for m in _ASSET_OPEN.finditer(text):
            refs.setdefault(m.group(1), set()).add("open")
        for m in _ASSET_OPENFD.finditer(text):
            refs.setdefault(m.group(1), set()).add("openFd")
        for m in _ASSET_CONST.finditer(text):
            refs.setdefault(m.group(1), set()).add("const")
    return refs


def check_required_assets(zf: zipfile.ZipFile, refs: dict[str, set[str]]) -> tuple[bool, str]:
    """代码按名字打开的 asset 必须都在包里。

    `sourceSets["main"].assets.srcDir("../mobile/assets/sky")` 这类跨目录共享，
    换个检出位置或清理一次就可能静默丢文件；丢了以后星空贴图/内置回看/夜色
    音效都是「功能悄悄没了」，而 `assembleRelease` 不会报错。
    """
    if not refs:
        return False, "没有扫到任何 assets.open 字面量（扫描失效，不能当通过）"
    names = set(zf.namelist())
    missing = sorted(p for p in refs if f"assets/{p}" not in names)
    if missing:
        return False, f"代码要用但包里没有：{missing}"
    return True, f"{len(refs)} 个代码引用的 asset 都在包内"


def check_openfd_stored(zf: zipfile.ZipFile, refs: dict[str, set[str]]) -> tuple[bool, str]:
    """`assets.openFd` 的资产必须 STORED；Android 对压缩资产不能 openFd。"""
    table = {i.filename: i.compress_type for i in zf.infolist()}
    users = sorted(p for p, modes in refs.items() if "openFd" in modes)
    if not users:
        return False, "没有扫到任何 assets.openFd 字面量（扫描失效，不能当通过）"
    bad = [p for p in users if table.get(f"assets/{p}") not in (None, 0)]
    if bad:
        return False, f"openFd 读取的资产被压缩了：{bad}"
    return True, f"{len(users)} 个 openFd 资产都是 STORED（{users}）"


def check_sky_catalog(zf: zipfile.ZipFile) -> tuple[bool, str]:
    """内置星表必须在包里且能解析出非空的星/具名星/星座线。"""
    try:
        raw = zf.read("assets/sky_base.json")
    except KeyError:
        return False, "包里没有 assets/sky_base.json（穿上头显就是一片空天）"
    try:
        root = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        return False, f"sky_base.json 解析失败：{exc}"
    try:
        stars = root.get("stars") or []
        named = root.get("named") or []
        lines = root.get("lines") or {}
        if not (isinstance(stars, list) and isinstance(named, list)
                and isinstance(lines, dict)):
            return False, ("sky_base.json 结构不符合 schema："
                           "stars/named 必须是数组、lines 必须是对象")
        if not stars or not named or not lines:
            return False, (f"sky_base.json 内容不全：stars={len(stars)} "
                           f"named={len(named)} lines={len(lines)}")
    except (AttributeError, TypeError, KeyError) as exc:
        # 结构不对（比如 stars 写成了字符串）不能抛栈冒充「判据失败」，要给出原因。
        return False, f"sky_base.json 结构不符合 schema：{exc}"
    return True, f"{len(stars)} 颗底图星 / {len(named)} 颗具名星 / {len(lines)} 个星座线组"


def check_glb_stored(zf: zipfile.ZipFile) -> tuple[bool, str]:
    """所有 assets 下的 .glb 必须 STORED（compress_type=0），且数量与源码一致。

    Spatial SDK 的 `Entity.load(AssetFileDescriptor)` 走 mmap、要求已知长度；
    Android 对压缩资产不能 openFd。这里把「不压缩」钉进产物检查。
    数量对账防另一种退化：资产整批没进包时，「没有被压缩的 .glb」会
    空集通过，而设备模型画廊直接空掉。
    """
    entries = [i for i in zf.infolist() if i.filename.lower().endswith(".glb")]
    bad = [i.filename for i in entries if i.compress_type != 0]
    source = list((SPATIAL / "app/src/main/assets").rglob("*.glb"))
    if not entries:
        return False, "APK 内没有任何 .glb（设备模型画廊会空）"
    if len(entries) != len(source):
        return False, f"APK 内 {len(entries)} 个 .glb，源码 assets 下 {len(source)} 个"
    if bad:
        return False, f"被压缩的 .glb: {bad}"
    return True, f"{len(entries)} 个 .glb 全部原样存储"


def check_assets_match_source(
        zf: zipfile.ZipFile,
        src_dir: Path | None = None) -> tuple[bool, str]:
    """APK 里的 assets 必须与 `app/src/main/assets` 源文件**逐字节**一致。

    只比「两边都有」的条目：`dexopt/baseline.prof` 与 `stars.bin`/`dso.json` 等
    由构建或数据管线生成，源目录里没有对应文件，不算缺失。不一致就是
    「改了源没重打包」——包能装上，但跑的是旧资产，比缺文件更难察觉。

    可比条目为 0 时判失败：那说明源目录路径已经变了，此判据形同虚设。
    """
    src = src_dir or (SPATIAL / "app" / "src" / "main" / "assets")
    if not src.is_dir():
        return False, f"源 assets 目录不存在：{src}（无法对账，不能算通过）"
    compared = 0
    diffs: list[str] = []
    for info in zf.infolist():
        if info.is_dir() or not info.filename.startswith("assets/"):
            continue
        rel = info.filename[len("assets/"):]
        candidate = src / rel
        if not candidate.is_file():
            continue
        compared += 1
        if zf.read(info) != candidate.read_bytes():
            diffs.append(rel)
    if compared == 0:
        return False, f"没有一个条目能与源对账（源目录 {src}）"
    if diffs:
        shown = "、".join(diffs[:5])
        more = f" 等 {len(diffs)} 个" if len(diffs) > 5 else ""
        return False, f"{compared} 个可比条目中 {len(diffs)} 个与源码不一致：{shown}{more}"
    return True, f"{compared} 个可比条目与源码逐字节一致"


#: 清单里声明的组件标签；activity-alias 不引入新类，要的是 targetActivity。
_COMPONENT_TAGS = ("activity", "activity-alias", "service", "receiver", "provider")


def manifest_component_classes(xmltree: str, package: str) -> list[str]:
    """合并清单里由框架按**类名**加载的类（application/组件/alias 目标）。

    这些名字写在二进制清单里，R8 看不到；一旦被洗掉或改名，装上去就是
    点开即崩——而 `assembleRelease` 照样成功。框架类（android./androidx.）
    不在本包 dex 里，剔除。
    """
    lines = [ln.rstrip() for ln in xmltree.splitlines() if ln.strip()]
    found: list[str] = []
    for i, ln in enumerate(lines):
        head = ln.strip()
        if not head.startswith("E: "):
            continue
        tag = head[3:].split(" ", 1)[0].strip()
        if tag != "application" and tag not in _COMPONENT_TAGS:
            continue
        window = "\n".join([ln] + _children(lines, i))
        attr = "targetActivity" if tag == "activity-alias" else "name"
        m = re.search(rf'(?:^|:){attr}\(0x[0-9a-f]+\)="([^"]+)"', window, re.M)
        if not m:
            continue
        name = m.group(1)
        if name.startswith("."):
            name = package + name
        elif "." not in name:
            name = f"{package}.{name}"
        if name.startswith(("android.", "androidx.")):
            continue
        if name not in found:
            found.append(name)
    return found


def check_dex_components(zf: zipfile.ZipFile, classes: list[str]) -> tuple[bool, str]:
    """清单声明的类必须能在 dex 字符串表里按原名找到。

    dex 的字符串表含类描述符 `Lcom/x/Y;`；R8 洗掉或改名后这个名字就消失。
    清单是二进制 XML，不参与 dex 字符串池，所以这里不会自我印证。
    """
    if not classes:
        return False, "清单里没有解析到任何组件类（清单或解析异常）"
    dex = [zf.read(i.filename) for i in zf.infolist()
           if re.fullmatch(r"classes\d*\.dex", i.filename)]
    if not dex:
        return False, "APK 内没有 classes*.dex"
    missing = [c for c in classes
               if not any(("L" + c.replace(".", "/") + ";").encode() in blob
                          for blob in dex)]
    if missing:
        return False, f"清单声明的类在 dex 里找不到（R8 可能洗掉/未打包）：{missing}"
    return True, f"{len(classes)} 个清单组件类都在 dex 里"


REPLAY_BUNDLE = "assets/replay/bundle.json"


def check_replay_bundle(zf: zipfile.ZipFile) -> tuple[bool, str]:
    """内置回放档案必须自洽：schema、时间轴、频谱帧、音频路径与 WAV 头都在。

    这是「没有硬件时评委戴上去能看到什么」的默认路径：档案缺失或半截时，
    Kotlin 侧的 `BuiltinReplayArchive` 只会静默不加载，界面上看不到默认回放。
    """
    try:
        raw = zf.read(REPLAY_BUNDLE)
    except KeyError:
        return False, f"包里没有 {REPLAY_BUNDLE}（无硬件时就没有默认回放）"
    try:
        root = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        return False, f"replay/bundle.json 解析失败：{exc}"
    try:
        schema = root.get("schema")
        if schema != "mbdsdr.spatial/1":
            return False, f"schema 不是 mbdsdr.spatial/1：{schema}"
        timeline = root.get("timeline") or []
        if not timeline:
            return False, "timeline 为空"
        frames = (root.get("spectrum") or {}).get("frames") or []
        if not frames:
            return False, "spectrum.frames 为空（回放没有频谱可看）"
        audio = root.get("audio") or []
        if not audio:
            return False, "audio 为空（回放没有声音）"
        names = set(zf.namelist())
        missing = [str(a.get("path") or "") for a in audio
                   if not a.get("path") or f"assets/replay/{a['path']}" not in names]
        if missing:
            return False, f"audio.path 在包里不存在：{missing}"
        wav = zf.read(f"assets/replay/{audio[0]['path']}")
    except (AttributeError, TypeError, KeyError, IndexError) as exc:
        # 结构不对不能抛栈，得说清是档案形状坏了。
        return False, f"replay/bundle.json 结构不符合 schema：{exc}"
    if len(wav) < 1024 or wav[:4] != b"RIFF" or wav[8:12] != b"WAVE":
        return False, "回放音频不是可用的 WAV（RIFF/WAVE 头或长度不对）"
    return True, (f"schema 通过 · 时间轴 {len(timeline)} 条 · 频谱 {len(frames)} 帧 · "
                  f"音频 {len(audio)} 条（{audio[0]['path']}，{len(wav)} B）")


def read_spatial_bom() -> str:
    toml = SPATIAL / "gradle/libs.versions.toml"
    try:
        text = toml.read_text(encoding="utf-8")
    except OSError:
        return ""
    m = re.search(r"^\s*spatialBom\s*=\s*\"([^\"]+)\"", text, re.M)
    return m.group(1) if m else ""


def run_check(apk: Path, aapt2: Path | None) -> dict:
    """返回 {"ok": bool, "checks": [...], "skipped": [...]}（不打印）。"""
    checks: list[dict] = []
    skipped: list[str] = []

    def add(name: str, ok: bool, detail: str) -> None:
        checks.append({"check": name, "ok": bool(ok), "detail": detail})

    if not apk.is_file():
        return {"ok": False, "checks": [{"check": "apk_exists", "ok": False,
                                         "detail": f"找不到 {apk}（先 assembleRelease）"}],
                "skipped": []}

    add("apk_exists", True, f"{apk}（{apk.stat().st_size} B）")

    refs = referenced_assets()
    with zipfile.ZipFile(apk) as zf:
        ok, detail = check_glb_stored(zf)
        add("glb_stored", ok, detail)
        ok, detail = check_required_assets(zf, refs)
        add("assets_present", ok, detail)
        ok, detail = check_openfd_stored(zf, refs)
        add("assets_openfd_stored", ok, detail)
        ok, detail = check_sky_catalog(zf)
        add("sky_catalog", ok, detail)
        ok, detail = check_assets_match_source(zf)
        add("assets_match_source", ok, detail)
        ok, detail = check_replay_bundle(zf)
        add("replay_bundle", ok, detail)

    if aapt2 is None:
        skipped.append("badging / launcher / permissions（缺 aapt2：设 ANDROID_HOME 或 --aapt2）")
        return {"ok": all(c["ok"] for c in checks), "checks": checks, "skipped": skipped}

    try:
        badging = subprocess.run([str(aapt2), "dump", "badging", str(apk)],
                                 capture_output=True, text=True, encoding="utf-8",
                                 errors="replace", timeout=120)
    except (OSError, subprocess.SubprocessError) as exc:
        skipped.append(f"badging（aapt2 调用失败：{exc}）")
        return {"ok": all(c["ok"] for c in checks), "checks": checks, "skipped": skipped}
    if badging.returncode != 0:
        skipped.append(f"badging（aapt2 退出 {badging.returncode}）")
        return {"ok": all(c["ok"] for c in checks), "checks": checks, "skipped": skipped}

    info = parse_badging(badging.stdout)
    add("package", info["package"] == PACKAGE,
        f"{info['package']}（期望 {PACKAGE}）")
    bom = read_spatial_bom()
    if bom:
        add("version_name", info["version_name"] == bom,
            f"{info['version_name']}（libs.versions.toml spatialBom={bom}）")
    else:
        skipped.append("version_name（读不到 gradle/libs.versions.toml）")
    add("min_sdk", info["min_sdk"] == EXPECTED_MIN_SDK,
        f"{info['min_sdk']}（期望 {EXPECTED_MIN_SDK}）")
    add("target_sdk", info["target_sdk"] == EXPECTED_TARGET_SDK,
        f"{info['target_sdk']}（期望 {EXPECTED_TARGET_SDK}）")

    declared = {p for p in info["permissions"]
                if not p.startswith("com.mbdsdr.planetarium.DYNAMIC_RECEIVER")}
    add("permissions", declared == EXPECTED_PERMISSIONS,
        f"{sorted(declared)}（期望 {sorted(EXPECTED_PERMISSIONS)}）")
    add("arm64", "arm64-v8a" in info["native_code"],
        f"{info['native_code']}")

    try:
        tree = subprocess.run([str(aapt2), "dump", "xmltree", str(apk),
                               "--file", "AndroidManifest.xml"],
                              capture_output=True, text=True, encoding="utf-8",
                              errors="replace", timeout=120)
    except (OSError, subprocess.SubprocessError) as exc:
        tree = None
        skipped.append(f"launcher（aapt2 xmltree 失败：{exc}）")
    if tree is not None and tree.returncode == 0:
        ok, name = check_launcher(tree.stdout)
        add("launcher", ok, name or "合并清单里没有 MAIN+LAUNCHER 入口")
        classes = manifest_component_classes(tree.stdout, info["package"] or PACKAGE)
        with zipfile.ZipFile(apk) as zf:
            ok, detail = check_dex_components(zf, classes)
        add("dex_components", ok, detail)
    elif tree is not None:
        skipped.append(f"launcher（aapt2 xmltree 退出 {tree.returncode}）")

    return {"ok": all(c["ok"] for c in checks), "checks": checks, "skipped": skipped}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="校验头显 release APK 的安装面")
    ap.add_argument("--apk", default=str(DEFAULT_APK))
    ap.add_argument("--aapt2", default=None, help="aapt2 路径（默认从 ANDROID_HOME 找）")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)

    aapt2 = find_aapt2(args.aapt2)
    report = run_check(Path(args.apk), aapt2)
    if not report["ok"]:
        verdict = "FAIL"
    elif report["skipped"]:
        verdict = "INCOMPLETE"          # 有判据没跑到，不冒充通过
    else:
        verdict = "PASS"
    if args.json:
        print(json.dumps(dict(report, verdict=verdict), ensure_ascii=False, indent=1))
    else:
        for c in report["checks"]:
            print(("[ OK ] " if c["ok"] else "[FAIL] ") + c["check"] + "  " + c["detail"])
        for s in report["skipped"]:
            print("[SKIP] " + s)
        print(f"结论：{verdict}"
              f"（检查 {len(report['checks'])} 项，未检查 {len(report['skipped'])} 项）")
    if not report["ok"]:
        return 1
    return 2 if report["skipped"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
