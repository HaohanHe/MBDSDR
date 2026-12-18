# SPDX-License-Identifier: MIT
"""`spatial/tools/check_release_apk.py` 的行为测试。

为什么值得钉：这个脚本是头显「装得上、点了能开」的唯一离线闸门，而它自己
的失败会很安静——判据写错时脚本照样打印 PASS。这里用合成 xmltree / 伪造 APK
把每条判据的正反两面都钉住，尤其是「相邻兄弟节点的 intent-filter 漏进窗口，
把不可启动的 activity 误判成启动入口」这一种（2026-12-11 修掉的形态）。
"""
from __future__ import annotations

import importlib.util
import os
import sys
import zipfile

import pytest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

_SCRIPT = os.path.join(_ROOT, "spatial", "tools", "check_release_apk.py")


def _load():
    spec = importlib.util.spec_from_file_location("check_release_apk", _SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


m = _load()

#: aapt2 36.x 的真实输出形态（缩略，字段顺序与实测一致）。
_BADGING_AAPT2 = """\
package: name='com.mbdsdr.spatial' versionCode='1' versionName='6.2.8' compileSdkVersion='35' compileSdkVersionCodename='15'
sdkVersion:'34'
targetSdkVersion:'35'
uses-permission: name='android.permission.INTERNET'
uses-permission: name='com.picovr.permission.HAND_TRACKING'
uses-permission: name='com.picovr.permission.SPATIAL_ANCHOR'
uses-permission: name='com.mbdsdr.spatial.DYNAMIC_RECEIVER_NOT_EXPORTED_PERMISSION'
application-label:'MBDSDR'
native-code: 'arm64-v8a' 'x86_64'
"""

#: 旧 aapt 用 `sdkVersion:` 而不是 `minSdkVersion:`，两个都得认。
_BADGING_LEGACY = """\
package: name='com.mbdsdr.spatial' versionCode='1' versionName='6.2.8'
sdkVersion:'24'
targetSdkVersion:'33'
native-code: 'arm64-v8a'
"""

#: 真实 xmltree 的结构：元素一行，属性逐行缩进；activity-alias 才是启动入口。
_XMLTREE = """\
N: android=http://schemas.android.com/apk/res/android (line=2)
  E: manifest (line=2)
        A: package="com.mbdsdr.spatial" (Raw: "com.mbdsdr.spatial")
          E: activity (line=34)
            A: http://schemas.android.com/apk/res/android:name(0x01010003)="com.mbdsdr.spatial.ImmersiveActivity" (Raw: "com.mbdsdr.spatial.ImmersiveActivity")
            A: http://schemas.android.com/apk/res/android:exported(0x01010010)=true
          E: activity-alias (line=67)
            A: http://schemas.android.com/apk/res/android:label(0x01010001)=@0x7f0c0003
            A: http://schemas.android.com/apk/res/android:name(0x01010003)="com.mbdsdr.spatial.SkyDemoLauncher" (Raw: "com.mbdsdr.spatial.SkyDemoLauncher")
            A: http://schemas.android.com/apk/res/android:targetActivity(0x01010202)="com.mbdsdr.spatial.ImmersiveActivity" (Raw: "com.mbdsdr.spatial.ImmersiveActivity")
              E: intent-filter (line=72)
                  E: action (line=73)
                    A: http://schemas.android.com/apk/res/android:name(0x01010003)="android.intent.action.MAIN" (Raw: "android.intent.action.MAIN")
                  E: category (line=75)
                    A: http://schemas.android.com/apk/res/android:name(0x01010003)="android.intent.category.LAUNCHER" (Raw: "android.intent.category.LAUNCHER")
"""

#: 退化形态：MAIN/LAUNCHER 只挂在与 activity 同级（兄弟）的节点上，
#: activity 本身不可启动——按固定行数开窗会误判。
_XMLTREE_SIBLING_FILTER = """\
  E: manifest (line=2)
          E: activity (line=34)
            A: http://schemas.android.com/apk/res/android:name(0x01010003)="com.mbdsdr.spatial.ImmersiveActivity"
          E: intent-filter (line=40)
              E: action (line=41)
                A: http://schemas.android.com/apk/res/android:name(0x01010003)="android.intent.action.MAIN"
              E: category (line=43)
                A: http://schemas.android.com/apk/res/android:name(0x01010003)="android.intent.category.LAUNCHER"
"""

_XMLTREE_NO_LAUNCHER = """\
  E: manifest (line=2)
          E: activity (line=34)
            A: http://schemas.android.com/apk/res/android:name(0x01010003)="com.mbdsdr.spatial.ImmersiveActivity"
          E: activity (line=85)
            A: http://schemas.android.com/apk/res/android:name(0x01010003)="com.mbdsdr.spatial.LaunchActivity"
"""

#: 清单组件类解析：application 用 name，alias 用 targetActivity，相对名补包名。
_XMLTREE_COMPONENTS = """\
  E: manifest (line=2)
    A: package="com.mbdsdr.spatial" (Raw: "com.mbdsdr.spatial")
      E: application (line=23)
        A: http://schemas.android.com/apk/res/android:name(0x01010003)=".SpatialApplication" (Raw: ".SpatialApplication")
          E: activity (line=34)
            A: http://schemas.android.com/apk/res/android:name(0x01010003)=".ImmersiveActivity" (Raw: ".ImmersiveActivity")
          E: activity-alias (line=67)
            A: http://schemas.android.com/apk/res/android:name(0x01010003)=".SkyDemoLauncher" (Raw: ".SkyDemoLauncher")
            A: http://schemas.android.com/apk/res/android:targetActivity(0x01010202)=".ImmersiveActivity" (Raw: ".ImmersiveActivity")
          E: provider (line=110)
            A: http://schemas.android.com/apk/res/android:name(0x01010003)="com.pico.spatial.ui.design.SpatialUIProvider" (Raw: "com.pico.spatial.ui.design.SpatialUIProvider")
          E: service (line=140)
            A: http://schemas.android.com/apk/res/android:name(0x01010003)="androidx.work.impl.background.systemjob.SystemJobService" (Raw: "androidx.work.impl.background.systemjob.SystemJobService")
"""


def test_manifest_component_classes_resolve_and_drop_framework():
    classes = m.manifest_component_classes(_XMLTREE_COMPONENTS, "com.mbdsdr.spatial")
    assert classes == [
        "com.mbdsdr.spatial.SpatialApplication",
        "com.mbdsdr.spatial.ImmersiveActivity",
        "com.pico.spatial.ui.design.SpatialUIProvider",
    ], classes


def _dex_zip(tmp_path, names: list[str], dex: bytes | None = None):
    """造一个带 classes.dex（字符串表等价物）的假 APK。"""
    apk = tmp_path / "dex.apk"
    if dex is None:
        dex = b"Dex\n" + b"".join(b"L" + n.replace(".", "/").encode() + b";\0"
                                  for n in names)
    with zipfile.ZipFile(apk, "w") as zf:
        zf.writestr("classes.dex", dex)
    return apk


def test_dex_components_all_present_passes(tmp_path):
    names = ["com.mbdsdr.spatial.SpatialApplication",
             "com.pico.spatial.ui.design.SpatialUIProvider"]
    apk = _dex_zip(tmp_path, names)
    with zipfile.ZipFile(apk) as zf:
        ok, detail = m.check_dex_components(zf, names)
    assert ok is True, detail
    assert "2 个" in detail


def test_dex_components_missing_class_fails(tmp_path):
    """R8 洗掉/改名后类描述符消失——这是「装上去点开即崩」的形态。"""
    apk = _dex_zip(tmp_path, ["com.mbdsdr.spatial.SpatialApplication"])
    with zipfile.ZipFile(apk) as zf:
        ok, detail = m.check_dex_components(
            zf, ["com.mbdsdr.spatial.SpatialApplication",
                 "com.mbdsdr.spatial.ImmersiveActivity"])
    assert ok is False
    assert "ImmersiveActivity" in detail


def test_dex_components_without_dex_fails(tmp_path):
    apk = tmp_path / "nodex.apk"
    with zipfile.ZipFile(apk, "w") as zf:
        zf.writestr("AndroidManifest.xml", b"\0")
    with zipfile.ZipFile(apk) as zf:
        ok, detail = m.check_dex_components(zf, ["com.mbdsdr.spatial.SpatialApplication"])
    assert ok is False
    assert "classes" in detail


def test_dex_components_empty_class_list_fails(tmp_path):
    """解析不到组件类不能当通过——那说明清单解析这两步已经坏了。"""
    apk = _dex_zip(tmp_path, ["com.mbdsdr.spatial.SpatialApplication"])
    with zipfile.ZipFile(apk) as zf:
        ok, detail = m.check_dex_components(zf, [])
    assert ok is False
    assert "组件类" in detail


def _asset_zip(tmp_path, files: dict[str, bytes | None], stored: set[str] | None = None):
    """按 {包内名: 内容} 造假 APK；stored 里的条目用 STORED，其余 DEFLATED。"""
    apk = tmp_path / "assets.apk"
    stored = stored or set()
    with zipfile.ZipFile(apk, "w") as zf:
        for name, data in files.items():
            zf.writestr(name, data if data is not None else b"x",
                        compress_type=zipfile.ZIP_STORED if name in stored
                        else zipfile.ZIP_DEFLATED)
    return apk


_SKY_OK = (b'{"stars":[[1,2,3]],"named":[{"n":"Sirius","ra":1,"dec":2}],'
           b'"lines":{"Ori": [["a","b"]]}}')


def test_required_assets_present_passes(tmp_path):
    refs = {"sky_base.json": {"open"}, "audio/night_wind.wav": {"openFd"}}
    apk = _asset_zip(tmp_path, {"assets/sky_base.json": _SKY_OK,
                                "assets/audio/night_wind.wav": b"RIFF"})
    with zipfile.ZipFile(apk) as zf:
        ok, detail = m.check_required_assets(zf, refs)
    assert ok is True, detail
    assert "2 个" in detail


def test_required_assets_missing_fails(tmp_path):
    """跨目录共享的 assets 目录丢了，功能会悄悄没了，而打包照样成功。"""
    refs = {"sky_base.json": {"open"}, "replay/bundle.json": {"const"}}
    apk = _asset_zip(tmp_path, {"assets/sky_base.json": _SKY_OK})
    with zipfile.ZipFile(apk) as zf:
        ok, detail = m.check_required_assets(zf, refs)
    assert ok is False
    assert "replay/bundle.json" in detail


def test_required_assets_empty_scan_fails(tmp_path):
    apk = _asset_zip(tmp_path, {"assets/sky_base.json": _SKY_OK})
    with zipfile.ZipFile(apk) as zf:
        ok, detail = m.check_required_assets(zf, {})
    assert ok is False
    assert "扫描失效" in detail


def test_openfd_asset_must_be_stored(tmp_path):
    refs = {"audio/night_wind.wav": {"openFd"}}
    good = _asset_zip(tmp_path, {"assets/audio/night_wind.wav": b"RIFF"},
                      stored={"assets/audio/night_wind.wav"})
    with zipfile.ZipFile(good) as zf:
        ok, detail = m.check_openfd_stored(zf, refs)
    assert ok is True, detail

    bad = _asset_zip(tmp_path, {"assets/audio/night_wind.wav": b"RIFF"})
    with zipfile.ZipFile(bad) as zf:
        ok, detail = m.check_openfd_stored(zf, refs)
    assert ok is False
    assert "被压缩" in detail


def test_openfd_check_ignores_plain_open_assets(tmp_path):
    """只对 `assets.openFd` 的资产要求 STORED；`assets.open` 压缩了也能读。"""
    refs = {"sky/milkyway.json": {"open"}}
    apk = _asset_zip(tmp_path, {"assets/sky/milkyway.json": b"{}"})
    with zipfile.ZipFile(apk) as zf:
        ok, _ = m.check_openfd_stored(zf, refs)
    assert ok is False          # 没有 openFd 引用 → 扫描/判定没跑，不能算通过


def test_sky_catalog_parses(tmp_path):
    apk = _asset_zip(tmp_path, {"assets/sky_base.json": _SKY_OK})
    with zipfile.ZipFile(apk) as zf:
        ok, detail = m.check_sky_catalog(zf)
    assert ok is True, detail
    assert "1 颗底图星" in detail


def test_sky_catalog_missing_or_broken_fails(tmp_path):
    no_file = _asset_zip(tmp_path, {"assets/other.json": b"{}"})
    with zipfile.ZipFile(no_file) as zf:
        ok, detail = m.check_sky_catalog(zf)
    assert ok is False
    assert "sky_base.json" in detail

    broken = _asset_zip(tmp_path, {"assets/sky_base.json": b"{not json"})
    with zipfile.ZipFile(broken) as zf:
        ok, detail = m.check_sky_catalog(zf)
    assert ok is False
    assert "解析失败" in detail

    empty = _asset_zip(tmp_path, {"assets/sky_base.json": b'{"stars":[]}'})
    with zipfile.ZipFile(empty) as zf:
        ok, detail = m.check_sky_catalog(zf)
    assert ok is False
    assert "内容不全" in detail


_WAV = b"RIFF" + (2000).to_bytes(4, "little") + b"WAVE" + b"\0" * 2048


def _replay_bundle(**over) -> bytes:
    import json as _json
    data = {
        "schema": "mbdsdr.spatial/1",
        "timeline": [{"at_s": 0}, {"at_s": 1}],
        "spectrum": {"frames": [[0.0]]},
        "audio": [{"path": "audio/demod.wav", "label": "demod:wfm"}],
    }
    data.update(over)
    return _json.dumps(data).encode()


def _replay_zip(tmp_path, bundle: bytes, wav: bytes = _WAV, name: str = "assets.apk"):
    apk = tmp_path / name
    with zipfile.ZipFile(apk, "w") as zf:
        zf.writestr("assets/replay/bundle.json", bundle)
        zf.writestr("assets/replay/audio/demod.wav", wav)
    return apk


def test_replay_bundle_self_consistent_passes(tmp_path):
    apk = _replay_zip(tmp_path, _replay_bundle())
    with zipfile.ZipFile(apk) as zf:
        ok, detail = m.check_replay_bundle(zf)
    assert ok is True, detail
    assert "时间轴 2 条" in detail and "频谱 1 帧" in detail


def test_replay_bundle_absent_fails(tmp_path):
    apk = _asset_zip(tmp_path, {"assets/other.json": b"{}"})
    with zipfile.ZipFile(apk) as zf:
        ok, detail = m.check_replay_bundle(zf)
    assert ok is False
    assert "bundle.json" in detail


def test_replay_bundle_wrong_schema_fails(tmp_path):
    apk = _replay_zip(tmp_path, _replay_bundle(schema="mbdsdr.spatial/2"))
    with zipfile.ZipFile(apk) as zf:
        ok, detail = m.check_replay_bundle(zf)
    assert ok is False
    assert "schema" in detail


def test_replay_bundle_empty_timeline_or_frames_fails(tmp_path):
    for over, needle in (({"timeline": []}, "timeline"),
                         ({"spectrum": {"frames": []}}, "frames"),
                         ({"audio": []}, "audio")):
        apk = _replay_zip(tmp_path, _replay_bundle(**over), name=f"b{needle}.apk")
        with zipfile.ZipFile(apk) as zf:
            ok, detail = m.check_replay_bundle(zf)
        assert ok is False
        assert needle in detail


def test_replay_bundle_missing_audio_path_fails(tmp_path):
    """档案里写了 audio/xxx.wav 却没打进去：Kotlin 侧静默无回放。"""
    apk = _replay_zip(
        tmp_path,
        _replay_bundle(audio=[{"path": "audio/nope.wav", "label": "demod:wfm"}]),
    )
    with zipfile.ZipFile(apk) as zf:
        ok, detail = m.check_replay_bundle(zf)
    assert ok is False
    assert "不存在" in detail


def test_replay_bundle_broken_wav_header_fails(tmp_path):
    apk = _replay_zip(tmp_path, _replay_bundle(), wav=b"NOTWAV" + b"\0" * 2048)
    with zipfile.ZipFile(apk) as zf:
        ok, detail = m.check_replay_bundle(zf)
    assert ok is False
    assert "WAV" in detail


def test_replay_bundle_malformed_shape_reports_reason(tmp_path):
    """结构不对（audio 是字符串、spectrum 是数组）不能抛栈，要给可读原因。"""
    for over in ({"audio": "oops"}, {"spectrum": [1, 2]}, {"audio": ["oops"]}):
        apk = _replay_zip(tmp_path, _replay_bundle(**over), name="malformed.apk")
        with zipfile.ZipFile(apk) as zf:
            ok, detail = m.check_replay_bundle(zf)
        assert ok is False
        assert "结构不符合 schema" in detail, (over, detail)


def test_sky_catalog_malformed_shape_reports_reason(tmp_path):
    apk = _asset_zip(tmp_path, {"assets/sky_base.json": b'{"stars": "oops"}'})
    with zipfile.ZipFile(apk) as zf:
        ok, detail = m.check_sky_catalog(zf)
    assert ok is False
    assert "结构不符合 schema" in detail


def test_parse_badging_aapt2_form():
    info = m.parse_badging(_BADGING_AAPT2)
    assert info["package"] == "com.mbdsdr.spatial"
    assert info["version_name"] == "6.2.8"
    assert info["min_sdk"] == "34"
    assert info["target_sdk"] == "35"
    assert info["native_code"] == ["arm64-v8a", "x86_64"]
    assert "android.permission.INTERNET" in info["permissions"]


def test_parse_badging_legacy_sdk_version_key():
    info = m.parse_badging(_BADGING_LEGACY)
    assert info["min_sdk"] == "24"
    assert info["target_sdk"] == "33"


def test_launcher_alias_is_detected_with_its_own_name():
    ok, name = m.check_launcher(_XMLTREE)
    assert ok is True
    assert name == "com.mbdsdr.spatial.SkyDemoLauncher"


def test_launcher_does_not_borrow_sibling_intent_filter():
    ok, _ = m.check_launcher(_XMLTREE_SIBLING_FILTER)
    assert ok is False


def test_launcher_absent_when_no_main_launcher():
    ok, name = m.check_launcher(_XMLTREE_NO_LAUNCHER)
    assert ok is False
    assert name == ""


def _fake_zip(tmp_path, glb_compress: int, count: int):
    """造一个只含 assets/*.glb 的假 APK。"""
    apk = tmp_path / "app-release.apk"
    with zipfile.ZipFile(apk, "w") as zf:
        for i in range(count):
            zf.writestr(zipfile.ZipInfo(f"assets/eq/part{i}.glb"), b"glTF" + b"\0" * 8,
                        compress_type=glb_compress)
    return apk


def _fake_sources(tmp_path, count: int):
    assets = tmp_path / "app" / "src" / "main" / "assets" / "eq"
    assets.mkdir(parents=True, exist_ok=True)
    for i in range(count):
        (assets / f"part{i}.glb").write_bytes(b"glTF")
    return tmp_path


def test_glb_all_stored_passes(tmp_path, monkeypatch):
    monkeypatch.setattr(m, "SPATIAL", _fake_sources(tmp_path, 2))
    apk = _fake_zip(tmp_path, zipfile.ZIP_STORED, 2)
    with zipfile.ZipFile(apk) as zf:
        ok, detail = m.check_glb_stored(zf)
    assert ok is True, detail
    assert "2 个" in detail


def test_glb_deflated_fails(tmp_path, monkeypatch):
    monkeypatch.setattr(m, "SPATIAL", _fake_sources(tmp_path, 2))
    apk = _fake_zip(tmp_path, zipfile.ZIP_DEFLATED, 2)
    with zipfile.ZipFile(apk) as zf:
        ok, detail = m.check_glb_stored(zf)
    assert ok is False
    assert "被压缩" in detail


def test_glb_count_mismatch_fails(tmp_path, monkeypatch):
    """源码有 3 个、包里只剩 2 个：空集通过不了这一关。"""
    monkeypatch.setattr(m, "SPATIAL", _fake_sources(tmp_path, 3))
    apk = _fake_zip(tmp_path, zipfile.ZIP_STORED, 2)
    with zipfile.ZipFile(apk) as zf:
        ok, detail = m.check_glb_stored(zf)
    assert ok is False
    assert "源码" in detail


def test_glb_absent_fails(tmp_path, monkeypatch):
    monkeypatch.setattr(m, "SPATIAL", _fake_sources(tmp_path, 2))
    apk = tmp_path / "empty.apk"
    with zipfile.ZipFile(apk, "w") as zf:
        zf.writestr("AndroidManifest.xml", b"\0")
    with zipfile.ZipFile(apk) as zf:
        ok, detail = m.check_glb_stored(zf)
    assert ok is False
    assert "没有" in detail


def test_assets_match_source_detects_stale_apk(tmp_path):
    """改了源没重打包：包能装、跑的是旧资产——这条判据必须红。"""
    src = tmp_path / "assets_src"
    (src / "audio").mkdir(parents=True)
    (src / "audio" / "night_wind.wav").write_bytes(b"RIFF-new")
    (src / "sky_base.json").write_bytes(_SKY_OK)

    same = _asset_zip(tmp_path, {"assets/audio/night_wind.wav": b"RIFF-new",
                                 "assets/sky_base.json": _SKY_OK})
    with zipfile.ZipFile(same) as zf:
        ok, detail = m.check_assets_match_source(zf, src)
    assert ok is True, detail
    assert "2 个" in detail

    stale = _asset_zip(tmp_path, {"assets/audio/night_wind.wav": b"RIFF-old",
                                  "assets/sky_base.json": _SKY_OK},
                       stored=None)
    with zipfile.ZipFile(stale) as zf:
        ok, detail = m.check_assets_match_source(zf, src)
    assert ok is False
    assert "night_wind.wav" in detail
    assert "sky_base.json" not in detail


def test_assets_match_source_ignores_generated_entries(tmp_path):
    """dexopt/星表这类构建期生成物没有源文件，不应算不一致。"""
    src = tmp_path / "assets_src"
    src.mkdir()
    (src / "sky_base.json").write_bytes(_SKY_OK)
    apk = _asset_zip(tmp_path, {"assets/sky_base.json": _SKY_OK,
                                "assets/dexopt/baseline.prof": b"\0",
                                "assets/stars.bin": b"\0"})
    with zipfile.ZipFile(apk) as zf:
        ok, detail = m.check_assets_match_source(zf, src)
    assert ok is True, detail
    assert "1 个" in detail


def test_assets_match_source_without_source_dir_or_overlap_fails(tmp_path):
    """源目录不在或一个条目都对不上：判据没跑，不能算通过。"""
    apk = _asset_zip(tmp_path, {"assets/sky_base.json": _SKY_OK})
    with zipfile.ZipFile(apk) as zf:
        ok, detail = m.check_assets_match_source(zf, tmp_path / "absent")
    assert ok is False
    assert "源 assets 目录不存在" in detail

    empty = tmp_path / "empty_src"
    empty.mkdir()
    with zipfile.ZipFile(apk) as zf:
        ok, detail = m.check_assets_match_source(zf, empty)
    assert ok is False
    assert "没有一个条目" in detail


def test_run_check_missing_apk_is_fail(tmp_path):
    report = m.run_check(tmp_path / "nope.apk", None)
    assert report["ok"] is False
    assert [c["check"] for c in report["checks"]] == ["apk_exists"]


def test_main_incomplete_when_no_aapt2(tmp_path, monkeypatch):
    """只有 zip 判据、没有 badging：结论必须是 INCOMPLETE（退出码 2），不是 PASS。"""
    monkeypatch.setattr(m, "SPATIAL", _fake_sources(tmp_path, 1))
    monkeypatch.setattr(m, "referenced_assets", lambda: {
        "sky_base.json": {"open"},
        "audio/night_wind.wav": {"openFd"},
    })
    apk = _asset_zip(
        tmp_path,
        {"assets/eq/part0.glb": b"glTF",
         "assets/sky_base.json": _SKY_OK,
         "assets/audio/night_wind.wav": b"RIFF",
         "assets/replay/bundle.json": _replay_bundle(),
         "assets/replay/audio/demod.wav": _WAV},
        stored={"assets/eq/part0.glb", "assets/audio/night_wind.wav"},
    )
    for env in ("ANDROID_HOME", "ANDROID_SDK_ROOT"):
        monkeypatch.delenv(env, raising=False)
    hidden = tmp_path / "no-such-aapt2.exe"
    assert m.main(["--apk", str(apk), "--aapt2", str(hidden)]) == 2


def test_main_missing_apk_exit_code_is_one(tmp_path, monkeypatch):
    for env in ("ANDROID_HOME", "ANDROID_SDK_ROOT"):
        monkeypatch.delenv(env, raising=False)
    assert m.main(["--apk", str(tmp_path / "nope.apk")]) == 1


def test_real_release_apk_passes_when_present():
    """本机构建过 release 包且找得到 aapt2 时，端到端跑一遍真产物。"""
    apk = m.DEFAULT_APK
    aapt2 = m.find_aapt2()
    if not apk.is_file() or aapt2 is None:
        pytest.skip("没有 release APK 或 aapt2（先 assembleRelease / 设 ANDROID_HOME）")
    report = m.run_check(apk, aapt2)
    failed = [c for c in report["checks"] if not c["ok"]]
    assert not failed, failed
    assert not report["skipped"], report["skipped"]
