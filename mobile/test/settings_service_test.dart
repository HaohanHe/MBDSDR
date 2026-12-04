import 'dart:async';
import 'dart:convert';

import 'package:flutter_test/flutter_test.dart';
import 'package:mbdsdr_mobile/astro/sky_calibration.dart';
import 'package:mbdsdr_mobile/models/radio_state.dart';
import 'package:mbdsdr_mobile/services/device_gateway_client.dart';
import 'package:mbdsdr_mobile/services/settings_service.dart';

/// 测试用内存 KV 存储。
class InMemoryKvStore implements KvStore {
  final Map<String, Object?> data = <String, Object?>{};

  @override
  String? getString(String key) => data[key] as String?;

  @override
  Future<void> setString(String key, String value) async {
    data[key] = value;
  }

  @override
  double? getDouble(String key) => data[key] as double?;

  @override
  Future<void> setDouble(String key, double value) async {
    data[key] = value;
  }

  @override
  int? getInt(String key) => data[key] as int?;

  @override
  Future<void> setInt(String key, int value) async {
    data[key] = value;
  }

  @override
  bool? getBool(String key) => data[key] as bool?;

  @override
  Future<void> setBool(String key, bool value) async {
    data[key] = value;
  }

  @override
  Future<void> remove(String key) async {
    data.remove(key);
  }
}

/// 测试用内存安全存储。
class InMemorySecureStore implements SecureStore {
  final Map<String, String> data = <String, String>{};

  @override
  Future<String?> get(String key) async => data[key];

  @override
  Future<void> set(String key, String value) async {
    data[key] = value;
  }

  @override
  Future<void> delete(String key) async {
    data.remove(key);
  }
}

/// 暂停一次确认标记删除，用来确定性验证端点变化与异步落盘的竞态。
class _PausedConfirmationKvStore extends InMemoryKvStore {
  final Completer<void> resume = Completer<void>();
  bool _pauseNextRemove = true;

  @override
  Future<void> remove(String key) async {
    if (key == 'deviceGatewayRoleConfirmed' && _pauseNextRemove) {
      _pauseNextRemove = false;
      await resume.future;
    }
    await super.remove(key);
  }
}

class _FailingWriteKvStore extends InMemoryKvStore {
  @override
  Future<void> setString(String key, String value) async {
    if (key == 'skyCalibrationProfile') throw StateError('模拟写入失败');
    await super.setString(key, value);
  }

  @override
  Future<void> remove(String key) async {
    if (key == 'skyCalibrationProfile') throw StateError('模拟删除失败');
    await super.remove(key);
  }
}

SkyCalibration _calibrationProfile() => SkyCalibration(
  deviceId: '示例设备',
  fovDeg: 2.3,
  boresightAzDeg: 1,
  boresightAltDeg: 0.5,
  rollZeroDeg: 20,
  createdUtc: '2026-11-17T00:00:00Z',
  verifiedUtc: '2026-11-17T00:00:00Z',
  source: 'two_star',
  extraFields: const <String, Object?>{'future_note': 'keep'},
);

void main() {
  test('空存储下 load() 读回全部默认值', () async {
    final SettingsService s = SettingsService(
      kv: InMemoryKvStore(),
      secure: InMemorySecureStore(),
    );
    await s.load();
    expect(s.rtlHost, '');
    expect(s.rtlPort, 1234);
    expect(s.apiKey, '');
    expect(s.apiModel, 'Qwen/Qwen2.5-7B-Instruct');
    expect(s.stationLat, isNull);
    expect(s.stationLon, isNull);
    expect(s.stationAlt, isNull);
    expect(s.themeName, '默认');
    expect(s.hasManualStation, isFalse);
    expect(s.lastFreqHz, 144000000);
    expect(s.demodMode, 'nfm');
    expect(s.demodModeEnum, DemodMode.nfm);
    expect(s.volume, 1.0);
    expect(s.muted, isFalse);
  });

  test('校准档案保存后重新加载并保留未知字段', () async {
    final InMemoryKvStore kv = InMemoryKvStore();
    final SettingsService s = SettingsService(
      kv: kv,
      secure: InMemorySecureStore(),
    );
    await s.load();
    expect(s.skyCalibration, isNull);
    expect(s.skyCalibrationError, isEmpty);

    final SkyCalibration profile = _calibrationProfile();
    await s.saveSkyCalibration(profile);
    expect(s.skyCalibration!.toJson(), profile.toJson());
    expect(jsonDecode(kv.data['skyCalibrationProfile']! as String),
        profile.toJson());

    final SettingsService restored = SettingsService(
      kv: kv,
      secure: InMemorySecureStore(),
    );
    await restored.load();
    expect(restored.skyCalibration!.toJson(), profile.toJson());
    expect(restored.skyCalibrationError, isEmpty);
  });

  test('损坏校准档案只标记错误且不覆盖原文', () async {
    const String raw = '{"schema_version":1,"device_id":"half';
    final InMemoryKvStore kv = InMemoryKvStore();
    kv.data['skyCalibrationProfile'] = raw;
    final SettingsService s = SettingsService(
      kv: kv,
      secure: InMemorySecureStore(),
    );
    await s.load();
    expect(s.skyCalibration, isNull);
    expect(s.skyCalibrationError, isNotEmpty);
    expect(kv.data['skyCalibrationProfile'], raw);

    kv.data['skyCalibrationProfile'] = '';
    await s.load();
    expect(s.skyCalibration, isNull);
    expect(s.skyCalibrationError, isNotEmpty);
    expect(kv.data['skyCalibrationProfile'], '');

    await s.clearSkyCalibration();
    expect(kv.data.containsKey('skyCalibrationProfile'), isFalse);
    expect(s.skyCalibration, isNull);
    expect(s.skyCalibrationError, isEmpty);
  });

  test('校准写入失败保留内存旧档案和存储旧内容', () async {
    final InMemoryKvStore kv = InMemoryKvStore();
    final SettingsService s = SettingsService(
      kv: kv,
      secure: InMemorySecureStore(),
    );
    await s.load();
    await s.saveSkyCalibration(_calibrationProfile());
    final String before = kv.data['skyCalibrationProfile']! as String;
    final SkyCalibration replacement = SkyCalibration.fromJson(
      <String, Object?>{..._calibrationProfile().toJson(), 'fov_deg': 3.0},
    );
    final InMemoryKvStore failing = _FailingWriteKvStore()
      ..data.addAll(kv.data);
    final SettingsService other = SettingsService(
      kv: failing,
      secure: InMemorySecureStore(),
    );
    await other.load();
    await expectLater(other.saveSkyCalibration(replacement), throwsStateError);
    expect(other.skyCalibration!.toJson(), _calibrationProfile().toJson());
    expect(failing.data['skyCalibrationProfile'], before);

    await expectLater(other.clearSkyCalibration(), throwsStateError);
    expect(other.skyCalibration!.toJson(), _calibrationProfile().toJson());
    expect(failing.data['skyCalibrationProfile'], before);
  });

  test('各字段保存后可重新 load 往返', () async {
    final InMemoryKvStore kv = InMemoryKvStore();
    final InMemorySecureStore secure = InMemorySecureStore();
    final SettingsService s = SettingsService(kv: kv, secure: secure);
    await s.load();

    s.rtlHost = '  192.168.1.10  ';
    s.rtlPort = 8080;
    s.apiModel = 'deepseek-chat';
    s.apiKey = 'sk-abcdef123456';
    s.stationLat = 45.0;
    s.stationLon = 120.0;
    s.stationAlt = 230.5;

    // host 落盘前已 trim
    expect(kv.data['rtlHost'], '192.168.1.10');
    expect(kv.data['rtlPort'], 8080);
    expect(kv.data['apiModel'], 'deepseek-chat');
    expect(kv.data['stationLat'], 45.0);
    expect(kv.data['stationLon'], 120.0);
    expect(kv.data['stationAlt'], 230.5);

    final SettingsService s2 = SettingsService(kv: kv, secure: secure);
    await s2.load();
    expect(s2.rtlHost, '192.168.1.10');
    expect(s2.rtlPort, 8080);
    expect(s2.apiModel, 'deepseek-chat');
    expect(s2.apiKey, 'sk-abcdef123456');
    expect(s2.stationLat, 45.0);
    expect(s2.stationLon, 120.0);
    expect(s2.stationAlt, 230.5);
    expect(s2.hasManualStation, isTrue);
  });

  test('apiKey 只进安全存储，普通 KV 中不出现该键', () async {
    final InMemoryKvStore kv = InMemoryKvStore();
    final InMemorySecureStore secure = InMemorySecureStore();
    final SettingsService s = SettingsService(kv: kv, secure: secure);
    await s.load();

    s.apiKey = 'sk-secret-987654321';
    expect(secure.data['apiKey'], 'sk-secret-987654321');
    expect(kv.data.containsKey('apiKey'), isFalse);

    // 清空时安全存储也一并删除
    s.apiKey = '';
    expect(secure.data.containsKey('apiKey'), isFalse);
    expect(kv.data.containsKey('apiKey'), isFalse);
  });

  test('非法端口抛 FormatException，合法端口正常', () {
    final SettingsService s = SettingsService(
      kv: InMemoryKvStore(),
      secure: InMemorySecureStore(),
    );
    expect(() => s.rtlPort = 0, throwsFormatException);
    expect(() => s.rtlPort = 65536, throwsFormatException);
    expect(() => s.rtlPort = 70000, throwsFormatException);
    s.rtlPort = 1;
    expect(s.rtlPort, 1);
    s.rtlPort = 65535;
    expect(s.rtlPort, 65535);
  });

  test('清空坐标后存储中对应键被移除', () async {
    final InMemoryKvStore kv = InMemoryKvStore();
    final SettingsService s = SettingsService(
      kv: kv,
      secure: InMemorySecureStore(),
    );
    await s.load();
    s.stationLat = 1.0;
    s.stationLon = 2.0;
    expect(kv.data.containsKey('stationLat'), isTrue);
    s.stationLat = null;
    expect(kv.data.containsKey('stationLat'), isFalse);
    expect(s.stationLat, isNull);
    expect(s.hasManualStation, isFalse);
  });

  test('音频/解调/频率四字段 round-trip：写入后新实例 load 读回一致', () async {
    final InMemoryKvStore kv = InMemoryKvStore();
    final InMemorySecureStore secure = InMemorySecureStore();
    final SettingsService s = SettingsService(kv: kv, secure: secure);
    await s.load();

    s.lastFreqHz = 1090000000;
    s.demodMode = 'wfm';
    s.volume = 0.6;
    s.muted = true;

    // 直接落盘到普通 KV（不进安全存储）。
    expect(kv.data['lastFreqHz'], 1090000000);
    expect(kv.data['demodMode'], 'wfm');
    expect(kv.data['volume'], 0.6);
    expect(kv.data['muted'], true);
    expect(secure.data.containsKey('lastFreqHz'), isFalse);
    expect(secure.data.containsKey('demodMode'), isFalse);
    expect(secure.data.containsKey('volume'), isFalse);
    expect(secure.data.containsKey('muted'), isFalse);

    final SettingsService s2 = SettingsService(kv: kv, secure: secure);
    await s2.load();
    expect(s2.lastFreqHz, 1090000000);
    expect(s2.demodMode, 'wfm');
    expect(s2.demodModeEnum, DemodMode.wfm);
    expect(s2.volume, closeTo(0.6, 1e-9));
    expect(s2.muted, isTrue);
  });

  test('volume setter 与 load 都把值 clamp 到 [0,1]', () {
    final SettingsService s = SettingsService(
      kv: InMemoryKvStore(),
      secure: InMemorySecureStore(),
    );
    s.volume = 1.7;
    expect(s.volume, 1.0);
    s.volume = -0.3;
    expect(s.volume, 0.0);
    s.volume = 0.25;
    expect(s.volume, 0.25);
  });

  test('load 时 KV 中越界的 volume 被 clamp 回 [0,1]', () async {
    final InMemoryKvStore kv = InMemoryKvStore();
    kv.data['volume'] = 2.5;
    final SettingsService s = SettingsService(
      kv: kv,
      secure: InMemorySecureStore(),
    );
    await s.load();
    expect(s.volume, 1.0);

    kv.data['volume'] = -1.0;
    final SettingsService s2 = SettingsService(
      kv: kv,
      secure: InMemorySecureStore(),
    );
    await s2.load();
    expect(s2.volume, 0.0);
  });

  test('未知 demodMode 字符串回退为 nfm，wfm 正常识别', () async {
    final InMemoryKvStore kv = InMemoryKvStore();
    kv.data['demodMode'] = 'am'; // 未知写法
    SettingsService s = SettingsService(kv: kv, secure: InMemorySecureStore());
    await s.load();
    expect(s.demodMode, 'nfm');
    expect(s.demodModeEnum, DemodMode.nfm);

    kv.data['demodMode'] = 'WFM'; // 大小写容忍
    s = SettingsService(kv: kv, secure: InMemorySecureStore());
    await s.load();
    expect(s.demodMode, 'wfm');
    expect(s.demodModeEnum, DemodMode.wfm);
  });

  test('demodMode setter 对未知写法归一为 nfm 而不是落盘脏值', () {
    final SettingsService s = SettingsService(
      kv: InMemoryKvStore(),
      secure: InMemorySecureStore(),
    );
    s.demodMode = 'ssb';
    expect(s.demodMode, 'nfm');
    expect(s.demodModeEnum, DemodMode.nfm);
    s.demodMode = ' wfm ';
    expect(s.demodMode, 'wfm');
  });

  test('lastFreqHz 缺失或非正数时回退默认 144 MHz', () async {
    final InMemoryKvStore kv = InMemoryKvStore();
    kv.data['lastFreqHz'] = -1;
    final SettingsService s = SettingsService(
      kv: kv,
      secure: InMemorySecureStore(),
    );
    await s.load();
    expect(s.lastFreqHz, 144000000);
  });

  group('频点书签（名称/频率/模式/带宽）', () {
    test('默认空列表，不预存任何台', () async {
      final SettingsService s = SettingsService(
        kv: InMemoryKvStore(),
        secure: InMemorySecureStore(),
      );
      await s.load();
      expect(s.bookmarks, isEmpty);
      expect(s.bookmarksHz, isEmpty);
    });

    test('addBookmark 完整结构 round-trip：名称/频率/模式/带宽都读回', () async {
      final InMemoryKvStore kv = InMemoryKvStore();
      final SettingsService s = SettingsService(
        kv: kv,
        secure: InMemorySecureStore(),
      );
      await s.load();

      s.addBookmark(
        name: '测试台',
        frequencyHz: 146520000,
        mode: 'wfm',
        bandwidthHz: 200000,
      );
      expect(s.bookmarks, hasLength(1));
      final b = s.bookmarks.single;
      expect(b.name, '测试台');
      expect(b.frequencyHz, 146520000);
      expect(b.mode, 'wfm');
      expect(b.bandwidthHz, 200000);
      expect(b.modeEnum, DemodMode.wfm);

      // 落盘是对象数组（不是纯数字）。
      final raw = kv.data['bookmarksHz'] as String;
      expect(raw, contains('"name"'));
      expect(raw, contains('"frequencyHz"'));

      final SettingsService s2 = SettingsService(
        kv: kv,
        secure: InMemorySecureStore(),
      );
      await s2.load();
      expect(s2.bookmarks.single.name, '测试台');
      expect(s2.bookmarks.single.bandwidthHz, 200000);
    });

    test('同频率去重，removeBookmark 按频率删除', () async {
      final SettingsService s = SettingsService(
        kv: InMemoryKvStore(),
        secure: InMemorySecureStore(),
      );
      await s.load();
      expect(s.addBookmark(name: 'A', frequencyHz: 144000000), isTrue);
      // 同频率再次加入被忽略（不覆盖）。
      expect(s.addBookmark(name: 'B', frequencyHz: 144000000), isFalse);
      expect(s.bookmarks, hasLength(1));
      expect(s.bookmarks.single.name, 'A');

      s.removeBookmark(144000000);
      expect(s.bookmarks, isEmpty);
    });

    test('旧纯数字频率数组被只读迁移为无名书签', () async {
      final InMemoryKvStore kv = InMemoryKvStore();
      // 旧版只存频率数字数组。
      kv.data['bookmarksHz'] = '[144000000, 145000000]';
      final SettingsService s = SettingsService(
        kv: kv,
        secure: InMemorySecureStore(),
      );
      await s.load();
      expect(s.bookmarks, hasLength(2));
      expect(s.bookmarks[0].frequencyHz, 144000000);
      expect(s.bookmarks[1].frequencyHz, 145000000);
      // 迁移后名称/模式/带宽为空。
      expect(s.bookmarks.every((b) => b.name.isEmpty), isTrue);
      expect(s.bookmarks.every((b) => b.mode.isEmpty), isTrue);
      expect(s.bookmarks.every((b) => b.bandwidthHz == 0), isTrue);
      // bookmarksHz 便捷视图仍给纯频率。
      expect(s.bookmarksHz, <int>[144000000, 145000000]);
    });

    test('新对象格式解析 + 非法项静默丢弃', () async {
      final InMemoryKvStore kv = InMemoryKvStore();
      kv.data['bookmarksHz'] = jsonEncode(<Object?>[
        <String, Object?>{
          'name': 'X',
          'frequencyHz': 98500000,
          'mode': 'nfm',
          'bandwidthHz': 12500,
        },
        'not-an-object',
        <String, Object?>{'name': 'bad', 'frequencyHz': -5},
      ]);
      final SettingsService s = SettingsService(
        kv: kv,
        secure: InMemorySecureStore(),
      );
      await s.load();
      // 非法两项被丢弃，只剩合法的一个。
      expect(s.bookmarks, hasLength(1));
      expect(s.bookmarks.single.frequencyHz, 98500000);
      expect(s.bookmarks.single.modeEnum, DemodMode.nfm);
    });

    test('兼容旧 addBookmarkHz / removeBookmarkHz', () async {
      final SettingsService s = SettingsService(
        kv: InMemoryKvStore(),
        secure: InMemorySecureStore(),
      );
      await s.load();
      s.addBookmarkHz(146000000);
      expect(s.bookmarks.single.frequencyHz, 146000000);
      expect(s.bookmarks.single.name, isEmpty);
      s.removeBookmarkHz(146000000);
      expect(s.bookmarks, isEmpty);
    });
  });

  group('频谱固定频率标记（Hz，持久化默认空）', () {
    test('默认空列表，不预存任何频点', () async {
      final SettingsService s = SettingsService(
        kv: InMemoryKvStore(),
        secure: InMemorySecureStore(),
      );
      await s.load();
      expect(s.fixedMarksHz, isEmpty);
    });

    test('add 后新实例 load 读回一致（真实落盘）', () async {
      final InMemoryKvStore kv = InMemoryKvStore();
      final SettingsService s = SettingsService(
        kv: kv,
        secure: InMemorySecureStore(),
      );
      await s.load();
      expect(s.addFixedMarkHz(145000000), isTrue);
      expect(s.addFixedMarkHz(98500000), isTrue);
      expect(s.fixedMarksHz, <double>[145000000, 98500000]);
      // 落盘为数字数组字符串。
      expect(kv.data['fixedMarksHz'], isA<String>());
      expect(kv.data['fixedMarksHz'] as String, contains('145'));

      final SettingsService s2 = SettingsService(
        kv: kv,
        secure: InMemorySecureStore(),
      );
      await s2.load();
      expect(s2.fixedMarksHz, <double>[145000000, 98500000]);
    });

    test('同频率去重；非法频率拒绝；返回不可变视图', () {
      final SettingsService s = SettingsService(
        kv: InMemoryKvStore(),
        secure: InMemorySecureStore(),
      );
      expect(s.addFixedMarkHz(-1), isFalse);
      expect(s.addFixedMarkHz(0), isFalse);
      expect(s.fixedMarksHz, isEmpty);
      expect(s.addFixedMarkHz(100e6), isTrue);
      expect(s.addFixedMarkHz(100e6), isFalse); // 容差内去重
      expect(s.fixedMarksHz, hasLength(1));
      expect(() => s.fixedMarksHz.add(1.0), throwsUnsupportedError);
    });

    test('remove 按频率删除；clear 清空并落盘', () async {
      final InMemoryKvStore kv = InMemoryKvStore();
      final SettingsService s = SettingsService(
        kv: kv,
        secure: InMemorySecureStore(),
      );
      await s.load();
      s.addFixedMarkHz(100e6);
      s.addFixedMarkHz(200e6);
      s.removeFixedMarkHz(100e6);
      expect(s.fixedMarksHz, <double>[200000000.0]);
      s.clearFixedMarks();
      expect(s.fixedMarksHz, isEmpty);

      final SettingsService s2 = SettingsService(
        kv: kv,
        secure: InMemorySecureStore(),
      );
      await s2.load();
      expect(s2.fixedMarksHz, isEmpty);
    });

    test('损坏 JSON 静默回退空列表，不抛异常', () async {
      final InMemoryKvStore kv = InMemoryKvStore()
        ..data['fixedMarksHz'] = 'not-json';
      final SettingsService s = SettingsService(
        kv: kv,
        secure: InMemorySecureStore(),
      );
      await s.load();
      expect(s.fixedMarksHz, isEmpty);
    });
  });

  group('UI 语言（locale 持久化，默认 zh 源语言）', () {
    test('空存储下默认 zh，与现行为一致', () async {
      final SettingsService s = SettingsService(
        kv: InMemoryKvStore(),
        secure: InMemorySecureStore(),
      );
      await s.load();
      expect(s.uiLocaleCode, 'zh');
    });

    test('en/ja 写入即落盘，新实例 load 往返读回一致', () async {
      final InMemoryKvStore kv = InMemoryKvStore();
      final InMemorySecureStore secure = InMemorySecureStore();
      final SettingsService s = SettingsService(kv: kv, secure: secure);
      await s.load();

      s.uiLocaleCode = 'en';
      expect(kv.data['uiLocale'], 'en');
      final SettingsService s2 = SettingsService(kv: kv, secure: secure);
      await s2.load();
      expect(s2.uiLocaleCode, 'en');

      s2.uiLocaleCode = 'ja';
      expect(kv.data['uiLocale'], 'ja');
      final SettingsService s3 = SettingsService(kv: kv, secure: secure);
      await s3.load();
      expect(s3.uiLocaleCode, 'ja');
    });

    test('setter 归一：大小写/空白容忍，未知写法回退 zh，不落脏值', () {
      final InMemoryKvStore kv = InMemoryKvStore();
      final SettingsService s = SettingsService(
        kv: kv,
        secure: InMemorySecureStore(),
      );
      s.uiLocaleCode = ' EN ';
      expect(s.uiLocaleCode, 'en');
      expect(kv.data['uiLocale'], 'en');
      s.uiLocaleCode = 'fr';
      expect(s.uiLocaleCode, 'zh');
      expect(kv.data['uiLocale'], 'zh');
    });

    test('load 时 KV 中未知语言代码静默回退 zh，不抛异常', () async {
      final InMemoryKvStore kv = InMemoryKvStore();
      kv.data['uiLocale'] = 'klingon';
      final SettingsService s = SettingsService(
        kv: kv,
        secure: InMemorySecureStore(),
      );
      await s.load();
      expect(s.uiLocaleCode, 'zh');
    });

    test('支持列表钉扎：zh/en/ja 三语，zh 打头为源语言', () {
      expect(kSupportedUiLocales, <String>['zh', 'en', 'ja']);
      expect(kDefaultUiLocale, 'zh');
    });
  });

  group('多设备网关（M2.2 配对持久化）', () {
    test('配对回执确认后，token/id/服务器角色作为一份凭据持久化', () async {
      final InMemoryKvStore kv = InMemoryKvStore();
      final InMemorySecureStore secure = InMemorySecureStore();
      final SettingsService s = SettingsService(kv: kv, secure: secure);
      await s.load();

      var notifications = 0;
      s.addListener(() => notifications++);
      await s.confirmDeviceGatewayPairing(
        token: ' tok-confirmed ',
        deviceId: ' dev-confirmed ',
        deviceName: ' 目镜机 ',
        role: 'eyepiece',
      );

      expect(notifications, 1, reason: '整份凭据只能一次提交到监听者');
      expect(s.deviceGatewayToken, 'tok-confirmed');
      expect(s.deviceGatewayDeviceId, 'dev-confirmed');
      expect(s.deviceGatewayName, '目镜机');
      expect(s.deviceGatewayRole, 'eyepiece');
      expect(s.deviceGatewayPairingConfirmed, isTrue);
      expect(secure.data['deviceGatewayToken'], 'tok-confirmed');
      expect(kv.data['deviceGatewayDeviceId'], 'dev-confirmed');
      expect(kv.data['deviceGatewayName'], '目镜机');
      expect(kv.data['deviceGatewayRole'], 'eyepiece');
      expect(kv.data['deviceGatewayRoleConfirmed'], isTrue);

      final SettingsService restored = SettingsService(kv: kv, secure: secure);
      await restored.load();
      expect(restored.deviceGatewayToken, 'tok-confirmed');
      expect(restored.deviceGatewayDeviceId, 'dev-confirmed');
      expect(restored.deviceGatewayName, '目镜机');
      expect(restored.deviceGatewayRole, 'eyepiece');
      expect(restored.deviceGatewayPairingConfirmed, isTrue);
    });

    test('不完整或不受支持的确认凭据不写存储也不覆盖现有配对', () async {
      final InMemoryKvStore kv = InMemoryKvStore();
      final InMemorySecureStore secure = InMemorySecureStore();
      final SettingsService s = SettingsService(kv: kv, secure: secure);
      await s.confirmDeviceGatewayPairing(
        token: 'tok-old',
        deviceId: 'dev-old',
        deviceName: '手机A',
        role: 'lens',
      );
      final Map<String, Object?> kvBefore = Map<String, Object?>.of(kv.data);
      final Map<String, String> secureBefore = Map<String, String>.of(
        secure.data,
      );

      for (final ({
            String token,
            String deviceId,
            String deviceName,
            String role,
          })
          invalid
          in <
            ({String token, String deviceId, String deviceName, String role})
          >[
            (token: ' ', deviceId: 'dev-new', deviceName: '手机B', role: 'lens'),
            (token: 'tok-new', deviceId: ' ', deviceName: '手机B', role: 'lens'),
            (
              token: 'tok-new',
              deviceId: 'dev-new',
              deviceName: ' ',
              role: 'lens',
            ),
            (
              token: 'tok-new',
              deviceId: 'dev-new',
              deviceName: '手机B',
              role: 'camera',
            ),
          ]) {
        await expectLater(
          s.confirmDeviceGatewayPairing(
            token: invalid.token,
            deviceId: invalid.deviceId,
            deviceName: invalid.deviceName,
            role: invalid.role,
          ),
          throwsA(isA<DeviceGatewayException>()),
        );
      }

      expect(kv.data, kvBefore);
      expect(secure.data, secureBefore);
      expect(s.deviceGatewayToken, 'tok-old');
      expect(s.deviceGatewayDeviceId, 'dev-old');
      expect(s.deviceGatewayRole, 'lens');
      expect(s.deviceGatewayPairingConfirmed, isTrue);
    });

    test('已配对后不能直接改角色；旧逐字段凭据不算服务端确认', () async {
      final InMemoryKvStore kv = InMemoryKvStore();
      final InMemorySecureStore secure = InMemorySecureStore();
      final SettingsService s = SettingsService(kv: kv, secure: secure);
      await s.load();
      s.deviceGatewayRole = 'lens';
      s.deviceGatewayToken = 'tok-legacy';
      s.deviceGatewayDeviceId = 'dev-legacy';
      expect(s.deviceGatewayPairingConfirmed, isFalse);
      expect(() => s.deviceGatewayRole = 'eyepiece', throwsStateError);
      expect(s.deviceGatewayRole, 'lens');
      expect(kv.data['deviceGatewayRole'], 'lens');

      final SettingsService restored = SettingsService(kv: kv, secure: secure);
      await restored.load();
      expect(restored.deviceGatewayToken, 'tok-legacy');
      expect(restored.deviceGatewayPairingConfirmed, isFalse);
    });

    test('端点变化或清 token 会清除服务端角色确认标记', () async {
      final InMemoryKvStore kv = InMemoryKvStore();
      final InMemorySecureStore secure = InMemorySecureStore();
      final SettingsService s = SettingsService(kv: kv, secure: secure);
      await s.load();
      await s.confirmDeviceGatewayPairing(
        token: 'tok-confirmed',
        deviceId: 'dev-confirmed',
        deviceName: '手机A',
        role: 'lens',
      );
      expect(s.deviceGatewayPairingConfirmed, isTrue);

      s.deviceGatewayPort = 9001;
      expect(s.deviceGatewayPairingConfirmed, isFalse);
      expect(kv.data.containsKey('deviceGatewayRoleConfirmed'), isFalse);
      expect(s.deviceGatewayToken, 'tok-confirmed');

      await s.confirmDeviceGatewayPairing(
        token: 'tok-confirmed',
        deviceId: 'dev-confirmed',
        deviceName: '手机A',
        role: 'lens',
      );
      s.controlHubHost = '192.168.1.21';
      expect(s.deviceGatewayPairingConfirmed, isFalse);
      expect(kv.data.containsKey('deviceGatewayRoleConfirmed'), isFalse);

      await s.confirmDeviceGatewayPairing(
        token: 'tok-confirmed',
        deviceId: 'dev-confirmed',
        deviceName: '手机A',
        role: 'lens',
      );
      s.deviceGatewayToken = '';
      expect(kv.data.containsKey('deviceGatewayRoleConfirmed'), isFalse);
      final SettingsService restored = SettingsService(kv: kv, secure: secure);
      await restored.load();
      expect(restored.deviceGatewayPairingConfirmed, isFalse);
    });

    test('确认写入期间端点变化不会留下旧回执的确认标记', () async {
      final _PausedConfirmationKvStore kv = _PausedConfirmationKvStore();
      final InMemorySecureStore secure = InMemorySecureStore();
      final SettingsService s = SettingsService(kv: kv, secure: secure);
      await s.load();
      final Future<void> confirmation = s.confirmDeviceGatewayPairing(
        token: 'tok-pending',
        deviceId: 'dev-pending',
        deviceName: '手机A',
        role: 'lens',
      );
      final Future<void> failure = expectLater(
        confirmation,
        throwsA(isA<StateError>()),
      );

      s.deviceGatewayPort = 9001;
      kv.resume.complete();
      await failure;

      expect(s.deviceGatewayPairingConfirmed, isFalse);
      expect(kv.data.containsKey('deviceGatewayRoleConfirmed'), isFalse);
      expect(kv.data.containsKey('deviceGatewayRole'), isFalse);
      expect(kv.data.containsKey('deviceGatewayDeviceId'), isFalse);
      expect(secure.data.containsKey('deviceGatewayToken'), isFalse);
    });

    test('空存储下默认：8771 / handheld / 未配对', () async {
      final SettingsService s = SettingsService(
        kv: InMemoryKvStore(),
        secure: InMemorySecureStore(),
      );
      await s.load();
      expect(s.deviceGatewayPort, kDefaultDeviceGatewayPort);
      expect(s.deviceGatewayPort, 8771);
      expect(s.deviceGatewayRole, 'handheld');
      expect(s.deviceGatewayName, '');
      expect(s.deviceGatewayToken, '');
      expect(s.deviceGatewayPaired, isFalse);
    });

    test('端口/角色/名字/令牌保存后可 load 读回，token 只进安全存储', () async {
      final InMemoryKvStore kv = InMemoryKvStore();
      final InMemorySecureStore secure = InMemorySecureStore();
      final SettingsService s = SettingsService(kv: kv, secure: secure);
      await s.load();

      s.deviceGatewayPort = 9000;
      s.deviceGatewayRole = 'eyepiece';
      s.deviceGatewayName = ' 目镜机 ';
      s.deviceGatewayToken = 'tok-secret';
      s.deviceGatewayDeviceId = 'dev-eye-1';

      expect(kv.data['deviceGatewayPort'], 9000);
      expect(kv.data['deviceGatewayRole'], 'eyepiece');
      expect(kv.data['deviceGatewayName'], '目镜机');
      expect(kv.data['deviceGatewayDeviceId'], 'dev-eye-1');
      expect(
        kv.data.containsKey('deviceGatewayToken'),
        isFalse,
        reason: '令牌绝不进普通 KV',
      );
      expect(secure.data['deviceGatewayToken'], 'tok-secret');

      final SettingsService s2 = SettingsService(kv: kv, secure: secure);
      await s2.load();
      expect(s2.deviceGatewayPort, 9000);
      expect(s2.deviceGatewayRole, 'eyepiece');
      expect(s2.deviceGatewayName, '目镜机');
      expect(s2.deviceGatewayToken, 'tok-secret');
      expect(s2.deviceGatewayDeviceId, 'dev-eye-1');
      expect(s2.deviceGatewayPaired, isTrue);
    });

    test('非法端口/角色抛 FormatException，且不覆盖原值', () async {
      final SettingsService s = SettingsService(
        kv: InMemoryKvStore(),
        secure: InMemorySecureStore(),
      );
      await s.load();
      expect(() => s.deviceGatewayPort = 0, throwsFormatException);
      expect(() => s.deviceGatewayPort = 65536, throwsFormatException);
      expect(s.deviceGatewayPort, kDefaultDeviceGatewayPort);
      expect(() => s.deviceGatewayRole = 'camera', throwsFormatException);
      expect(s.deviceGatewayRole, 'handheld');
    });

    test('清空 token = 解除配对，安全存储条目一并删除', () async {
      final InMemoryKvStore kv = InMemoryKvStore();
      final InMemorySecureStore secure = InMemorySecureStore();
      final SettingsService s = SettingsService(kv: kv, secure: secure);
      await s.load();
      await s.confirmDeviceGatewayPairing(
        token: 'tok-secret',
        deviceId: 'dev-1',
        deviceName: '手机A',
        role: 'handheld',
      );
      expect(secure.data['deviceGatewayToken'], 'tok-secret');
      expect(kv.data['deviceGatewayDeviceId'], 'dev-1');
      expect(kv.data['deviceGatewayRoleConfirmed'], isTrue);

      s.deviceGatewayToken = '';
      expect(s.deviceGatewayPaired, isFalse);
      expect(s.deviceGatewayPairingConfirmed, isFalse);
      expect(secure.data.containsKey('deviceGatewayToken'), isFalse);
      // 解除配对同时清设备 id，避免用旧 id 上报位姿。
      expect(s.deviceGatewayDeviceId, '');
      expect(kv.data.containsKey('deviceGatewayDeviceId'), isFalse);
      expect(kv.data.containsKey('deviceGatewayRoleConfirmed'), isFalse);

      final SettingsService s2 = SettingsService(kv: kv, secure: secure);
      await s2.load();
      expect(s2.deviceGatewayToken, '');
    });

    test('load 时越界端口/未知角色静默回退默认，不抛异常', () async {
      final InMemoryKvStore kv = InMemoryKvStore()
        ..data['deviceGatewayPort'] = 70000
        ..data['deviceGatewayRole'] = 'klingon';
      final SettingsService s = SettingsService(
        kv: kv,
        secure: InMemorySecureStore(),
      );
      await s.load();
      expect(s.deviceGatewayPort, kDefaultDeviceGatewayPort);
      expect(s.deviceGatewayRole, kDefaultDeviceGatewayRole);
    });
  });
}
