import 'dart:convert';
import 'dart:io';

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:mbdsdr_mobile/l10n/gen/app_localizations.dart';
import 'package:mbdsdr_mobile/models/remote_sky.dart';
import 'package:mbdsdr_mobile/pages/remote_sky_page.dart';
import 'package:mbdsdr_mobile/services/device_gateway_client.dart';
import 'package:mbdsdr_mobile/services/device_gateway_status_controller.dart';
import 'package:mbdsdr_mobile/services/pass_alert_notifier.dart';
import 'package:mbdsdr_mobile/services/settings_service.dart';
import 'package:provider/provider.dart';
import 'package:provider/single_child_widget.dart';

class _MemKv implements KvStore {
  final Map<String, Object?> data = <String, Object?>{};
  @override
  String? getString(String key) => data[key] as String?;
  @override
  Future<void> setString(String key, String value) async => data[key] = value;
  @override
  double? getDouble(String key) => data[key] as double?;
  @override
  Future<void> setDouble(String key, double value) async => data[key] = value;
  @override
  int? getInt(String key) => data[key] as int?;
  @override
  Future<void> setInt(String key, int value) async => data[key] = value;
  @override
  bool? getBool(String key) => data[key] as bool?;
  @override
  Future<void> setBool(String key, bool value) async => data[key] = value;
  @override
  Future<void> remove(String key) async => data.remove(key);
}

class _MemSecure implements SecureStore {
  final Map<String, String> data = <String, String>{};
  @override
  Future<String?> get(String key) async => data[key];
  @override
  Future<void> set(String key, String value) async => data[key] = value;
  @override
  Future<void> delete(String key) async => data.remove(key);
}

const Map<String, dynamic> _sky = <String, dynamic>{
  'ok': true,
  'schema': 'mbdsdr.sky-view/1',
  'at_unix': 1796000000.0,
  'view': <String, dynamic>{
    'center_az': 110.0,
    'center_alt': 35.0,
    'fov_deg': 60.0,
    'rotation': 0.0,
  },
  'stars': <Map<String, dynamic>>[
    <String, dynamic>{
      'name': 'Alpha',
      'az_deg': 110.0,
      'alt_deg': 35.0,
      'mag': 1.0,
    },
  ],
  'bodies': <Map<String, dynamic>>[],
  'objects': <Map<String, dynamic>>[
    <String, dynamic>{
      'name': 'ISS',
      'type': 'satellite',
      'az_deg': 115.0,
      'alt_deg': 42.0,
      'frequency_hz': 437800000.0,
      'optical_visible': true,
    },
  ],
  'age_s': 0.5,
  'stale': false,
};

class _FakeClient extends DeviceGatewayClient {
  _FakeClient(
    this.payload, {
    this.panoramaPayload,
    this.panoramaError,
    this.passesPayload,
    this.passesError,
    this.proactivePayload,
  }) : super(host: '127.0.0.1', port: 8771);
  final Map<String, dynamic> payload;
  final Map<String, dynamic>? panoramaPayload;

  /// 可变：测试中途模拟全景不可达，验证「上次观测条件」降级。
  Object? panoramaError;
  final Map<String, dynamic>? passesPayload;

  /// 可变：测试中途模拟网关不可达，验证「上次过境」降级。
  Object? passesError;
  final Map<String, dynamic>? proactivePayload;
  Object? proactiveError;
  int skyCalls = 0;
  int panoramaCalls = 0;
  int passesCalls = 0;
  int proactiveCalls = 0;

  /// 可变：测试中途模拟网关不可达，验证「上次结果」降级。
  Object? skyError;
  @override
  Future<Map<String, dynamic>> sky(String token) async {
    skyCalls++;
    final Object? error = skyError;
    if (error != null) throw error;
    return payload;
  }

  @override
  Future<Map<String, dynamic>> panorama(String token) async {
    panoramaCalls++;
    final Object? error = panoramaError;
    if (error != null) throw error;
    return panoramaPayload ?? <String, dynamic>{};
  }

  @override
  Future<Map<String, dynamic>> passes(String token) async {
    passesCalls++;
    final Object? error = passesError;
    if (error != null) throw error;
    return passesPayload ?? <String, dynamic>{};
  }

  @override
  Future<Map<String, dynamic>> proactive(String token) async {
    proactiveCalls++;
    final Object? error = proactiveError;
    if (error != null) throw error;
    return proactivePayload ?? <String, dynamic>{};
  }
}

class _FakeAlerts implements PassAlertNotifier {
  final List<Map<String, Object?>> shown = <Map<String, Object?>>[];
  final List<Map<String, Object?>> scheduled = <Map<String, Object?>>[];
  final List<int> cancelled = <int>[];
  int resumedCalls = 0;

  /// 模拟系统通知被拒/插件不可用：预约与即时提醒都返回 false。
  bool available = true;

  @override
  Future<void> onAppResumed() async {
    resumedCalls += 1;
  }

  @override
  Future<bool> showNextPass({
    required int id,
    required String title,
    required String body,
  }) async {
    shown.add(<String, Object?>{'id': id, 'title': title, 'body': body});
    return available;
  }

  @override
  Future<bool> scheduleNextPass({
    required int id,
    required DateTime at,
    required String title,
    required String body,
  }) async {
    scheduled.add(<String, Object?>{
      'id': id,
      'at': at,
      'title': title,
      'body': body,
    });
    return available;
  }

  @override
  Future<void> cancel(int id) async {
    cancelled.add(id);
  }
}

Widget _wrap(RemoteSkyPage page, SettingsService settings, _FakeClient client) {
  return MultiProvider(
    providers: <SingleChildWidget>[
      ChangeNotifierProvider<SettingsService>.value(value: settings),
      ChangeNotifierProvider<DeviceGatewayStatusController>(
        create: (_) => DeviceGatewayStatusController(
          settings: settings,
          pollInterval: const Duration(hours: 1),
          clientBuilder: (String host, int port) => client,
        ),
      ),
    ],
    child: MaterialApp(
      locale: const Locale('zh'),
      localizationsDelegates: AppLocalizations.localizationsDelegates,
      supportedLocales: AppLocalizations.supportedLocales,
      home: page,
    ),
  );
}

void main() {
  test('remote sky model parses only valid finite read-only snapshots', () {
    final RemoteSkySnapshot snapshot = RemoteSkySnapshot.parse(_sky);
    expect(snapshot.stars.single.name, 'Alpha');
    expect(snapshot.objects.single.frequencyHz, 437800000.0);
    expect(snapshot.objects.single.opticalVisible, isTrue);
    expect(snapshot.stale, isFalse);
    expect(
      () => RemoteSkySnapshot.parse(<String, dynamic>{
        ..._sky,
        'schema': 'wrong',
      }),
      throwsFormatException,
    );
    expect(
      () => RemoteSkySnapshot.parse(<String, dynamic>{
        ..._sky,
        'view': <String, dynamic>{
          'center_az': double.nan,
          'center_alt': 0,
          'fov_deg': 60,
        },
      }),
      throwsFormatException,
    );
  });

  test('projection centers the desktop view and rejects offscreen points', () {
    const RemoteSkyView view = RemoteSkyView(
      centerAz: 110,
      centerAlt: 35,
      fovDeg: 60,
      rotation: 0,
    );
    final ({double x, double y})? center = projectRemoteSkyPoint(view, 110, 35);
    expect(center, isNotNull);
    expect(center!.x.abs(), lessThan(1e-9));
    expect(center.y.abs(), lessThan(1e-9));
    expect(projectRemoteSkyPoint(view, 290, 35), isNull);
  });

  testWidgets('unpaired page is an honest empty state and sends no request', (
    tester,
  ) async {
    final SettingsService settings = SettingsService(
      kv: _MemKv(),
      secure: _MemSecure(),
    );
    await settings.load();
    final _FakeClient client = _FakeClient(_sky);
    await tester.pumpWidget(
      _wrap(RemoteSkyPage(client: client), settings, client),
    );
    await tester.pump();
    expect(find.text('尚未配对桌面网关'), findsOneWidget);
    // 没有回调时不渲染假按钮；有回调时给「去设置」出口。
    expect(find.text('去设置'), findsNothing);
    expect(client.skyCalls, 0);
    await tester.pumpWidget(const SizedBox.shrink());
  });

  testWidgets('unpaired empty state offers 去设置 action when callback provided', (
    tester,
  ) async {
    final SettingsService settings = SettingsService(
      kv: _MemKv(),
      secure: _MemSecure(),
    );
    await settings.load();
    final _FakeClient client = _FakeClient(_sky);
    int opened = 0;
    await tester.pumpWidget(
      _wrap(
        RemoteSkyPage(client: client, onOpenSettings: () => opened++),
        settings,
        client,
      ),
    );
    await tester.pump();
    expect(find.text('尚未配对桌面网关'), findsOneWidget);
    await tester.tap(find.text('去设置'));
    await tester.pump();
    expect(opened, 1);
    expect(client.skyCalls, 0);
    await tester.pumpWidget(const SizedBox.shrink());
  });

  testWidgets('鉴权失效显示重新配对空态而不是「尚未配对」，且不发请求', (
    tester,
  ) async {
    final SettingsService settings = SettingsService(
      kv: _MemKv(),
      secure: _MemSecure(),
    );
    await settings.load();
    settings.controlHubHost = '127.0.0.1';
    settings.deviceGatewayToken = 'tok-1';
    settings.invalidateDeviceGatewayAuthorization();
    expect(settings.deviceGatewayAuthorizationInvalid, isTrue);
    final _FakeClient client = _FakeClient(_sky);
    int opened = 0;
    await tester.pumpWidget(
      _wrap(
        RemoteSkyPage(client: client, onOpenSettings: () => opened++),
        settings,
        client,
      ),
    );
    await tester.pump();
    expect(find.text('鉴权失效，请重新配对'), findsOneWidget);
    expect(find.textContaining('重新配对后再查看'), findsOneWidget);
    expect(find.text('尚未配对桌面网关'), findsNothing);
    expect(client.skyCalls, 0);
    await tester.tap(find.text('去设置'));
    await tester.pump();
    expect(opened, 1);
    await tester.pumpWidget(const SizedBox.shrink());
  });

  testWidgets('回到前台时同时刷新值守建议（只读）', (tester) async {
    final SettingsService settings = SettingsService(
      kv: _MemKv(),
      secure: _MemSecure(),
    );
    await settings.load();
    settings.controlHubHost = '127.0.0.1';
    settings.deviceGatewayToken = 'tok-1';
    final _FakeClient client = _FakeClient(_sky);
    await tester.pumpWidget(
      _wrap(RemoteSkyPage(client: client), settings, client),
    );
    await tester.pumpAndSettle();
    final int before = client.proactiveCalls;
    expect(before, greaterThan(0));
    tester.binding.handleAppLifecycleStateChanged(AppLifecycleState.paused);
    await tester.pump();
    tester.binding.handleAppLifecycleStateChanged(AppLifecycleState.resumed);
    await tester.pumpAndSettle();
    expect(client.proactiveCalls, greaterThan(before));
    await tester.pumpWidget(const SizedBox.shrink());
  });

  testWidgets('paired page shows desktop proactive suggestions (readonly)', (
    tester,
  ) async {
    final SettingsService settings = SettingsService(
      kv: _MemKv(),
      secure: _MemSecure(),
    );
    await settings.load();
    settings.controlHubHost = '127.0.0.1';
    settings.deviceGatewayToken = 'tok-1';
    final _FakeClient client = _FakeClient(
      _sky,
      proactivePayload: <String, dynamic>{
        'schema': 'mbdsdr.proactive-briefing/1',
        'readonly': true,
        'suggestions': <Map<String, dynamic>>[
          <String, dynamic>{
            'action': 'open_sky',
            'title': '过境即将开始',
            'detail': 'ISS 将于 21:40 升起 · 离线星历·可能偏差',
          },
        ],
      },
    );
    await tester.pumpWidget(
      _wrap(RemoteSkyPage(client: client), settings, client),
    );
    await tester.pumpAndSettle();
    expect(client.proactiveCalls, greaterThan(0));
    expect(find.textContaining('桌面值守: 过境即将开始'), findsOneWidget);
    await tester.pumpWidget(const SizedBox.shrink());
  });

  testWidgets('remote proactive empty and failure states are honest', (
    tester,
  ) async {
    final SettingsService settings = SettingsService(
      kv: _MemKv(),
      secure: _MemSecure(),
    );
    await settings.load();
    settings.controlHubHost = '127.0.0.1';
    settings.deviceGatewayToken = 'tok-1';
    final _FakeClient empty = _FakeClient(
      _sky,
      proactivePayload: <String, dynamic>{'suggestions': <dynamic>[]},
    );
    await tester.pumpWidget(
      _wrap(RemoteSkyPage(client: empty), settings, empty),
    );
    await tester.pumpAndSettle();
    expect(find.textContaining('桌面值守: 当前没有待处理建议'), findsOneWidget);
    await tester.pumpWidget(const SizedBox.shrink());

    final _FakeClient failed = _FakeClient(_sky)
      ..proactiveError = StateError('gateway down');
    await tester.pumpWidget(
      _wrap(RemoteSkyPage(client: failed), settings, failed),
    );
    await tester.pumpAndSettle();
    expect(find.textContaining('桌面值守暂不可用'), findsOneWidget);
    expect(find.textContaining('桌面值守: 当前没有待处理建议'), findsNothing);
    await tester.pumpWidget(const SizedBox.shrink());
  });

  testWidgets('paired page renders desktop sky and has no control actions', (
    tester,
  ) async {
    final SettingsService settings = SettingsService(
      kv: _MemKv(),
      secure: _MemSecure(),
    );
    await settings.load();
    settings.controlHubHost = '127.0.0.1';
    settings.deviceGatewayToken = 'tok-1';
    final _FakeClient client = _FakeClient(_sky);
    await tester.pumpWidget(
      _wrap(RemoteSkyPage(client: client), settings, client),
    );
    await tester.pumpAndSettle();
    expect(client.skyCalls, greaterThan(0));
    expect(find.text('ISS'), findsOneWidget);
    expect(find.byType(CustomPaint), findsWidgets);
    expect(find.text('远程天空'), findsOneWidget);
    expect(find.byIcon(Icons.tune), findsNothing);
    expect(find.byIcon(Icons.fiber_manual_record), findsNothing);
    await tester.pumpWidget(const SizedBox.shrink());
  });

  testWidgets('paired page shows observing conditions from panorama', (
    tester,
  ) async {
    final SettingsService settings = SettingsService(
      kv: _MemKv(),
      secure: _MemSecure(),
    );
    await settings.load();
    settings.controlHubHost = '127.0.0.1';
    settings.deviceGatewayToken = 'tok-1';
    final _FakeClient client = _FakeClient(
      _sky,
      panoramaPayload: <String, dynamic>{
        'ok': true,
        'schema': 'mbdsdr.sky-panorama/1',
        'weather': <String, dynamic>{'known': true, 'cloud_cover_pct': 32},
        'sun': <String, dynamic>{'alt_deg': -12.3},
        'tonight': <String, dynamic>{
          'index': <String, dynamic>{'known': true, 'score': 62},
        },
      },
    );
    await tester.pumpWidget(
      _wrap(RemoteSkyPage(client: client), settings, client),
    );
    await tester.pumpAndSettle();
    expect(client.panoramaCalls, greaterThan(0));
    expect(find.text('观测条件: 云量 32% · 太阳高度 -12.3° · 观星指数 62'), findsOneWidget);
    await tester.pumpWidget(const SizedBox.shrink());
  });

  testWidgets('missing weather stays unknown instead of assuming clear sky', (
    tester,
  ) async {
    final SettingsService settings = SettingsService(
      kv: _MemKv(),
      secure: _MemSecure(),
    );
    await settings.load();
    settings.controlHubHost = '127.0.0.1';
    settings.deviceGatewayToken = 'tok-1';
    final _FakeClient client = _FakeClient(
      _sky,
      panoramaPayload: <String, dynamic>{
        'ok': true,
        'schema': 'mbdsdr.sky-panorama/1',
        'weather': <String, dynamic>{'known': false},
        'sun': <String, dynamic>{'alt_deg': 5.0},
        'tonight': <String, dynamic>{
          'index': <String, dynamic>{'known': false},
        },
      },
    );
    await tester.pumpWidget(
      _wrap(RemoteSkyPage(client: client), settings, client),
    );
    await tester.pumpAndSettle();
    expect(find.text('观测条件: 云量 未知 · 太阳高度 5.0° · 观星指数 未知'), findsOneWidget);
    await tester.pumpWidget(const SizedBox.shrink());
  });

  testWidgets('panorama failure says not fetched instead of claiming unknown', (
    tester,
  ) async {
    final SettingsService settings = SettingsService(
      kv: _MemKv(),
      secure: _MemSecure(),
    );
    await settings.load();
    settings.controlHubHost = '127.0.0.1';
    settings.deviceGatewayToken = 'tok-1';
    final _FakeClient client = _FakeClient(
      _sky,
      panoramaError: const FormatException('bad panorama'),
    );
    await tester.pumpWidget(
      _wrap(RemoteSkyPage(client: client), settings, client),
    );
    await tester.pumpAndSettle();
    expect(find.text('ISS'), findsOneWidget);
    // 从没取到过：如实说未联网、自动重试；不能把「没取到」写成「云量 未知」。
    expect(find.text('观测条件未联网：还没取到（不是云量未知）'), findsOneWidget);
    expect(find.text('观测条件: 云量 未知 · 太阳高度 — · 观星指数 未知'),
        findsNothing);
    await tester.pumpWidget(const SizedBox.shrink());
  });

  testWidgets('next pass is shown with countdown and honest empty states', (
    tester,
  ) async {
    final SettingsService settings = SettingsService(
      kv: _MemKv(),
      secure: _MemSecure(),
    );
    await settings.load();
    settings.controlHubHost = '127.0.0.1';
    settings.deviceGatewayToken = 'tok-1';
    final double nowSec =
        DateTime.now().toUtc().millisecondsSinceEpoch / 1000.0;
    final _FakeClient client = _FakeClient(
      _sky,
      passesPayload: <String, dynamic>{
        'schema': 'mbdsdr.sat-passes/1',
        'count': 1,
        'tle_age_hours': 2.5,
        'passes': <Map<String, dynamic>>[
          <String, dynamic>{
            'name': 'ISS',
            'rise_unix': nowSec + 600,
            'set_unix': nowSec + 900,
            'max_alt_deg': 43.0,
          },
        ],
      },
    );
    await tester.pumpWidget(
      _wrap(RemoteSkyPage(client: client), settings, client),
    );
    await tester.pumpAndSettle();
    expect(client.passesCalls, greaterThan(0));
    expect(find.textContaining('下一过境: ISS'), findsOneWidget);
    expect(find.textContaining('10 分钟后'), findsOneWidget);
    expect(find.textContaining('最高 43°'), findsOneWidget);
    // TLE 龄与头显/设置页同口径：知道多旧就写出来。
    expect(find.textContaining('TLE 距今 2.5 小时'), findsOneWidget);
    await tester.pumpWidget(const SizedBox.shrink());
  });

  testWidgets('empty and failed pass data are labelled, not treated as clear', (
    tester,
  ) async {
    final SettingsService settings = SettingsService(
      kv: _MemKv(),
      secure: _MemSecure(),
    );
    await settings.load();
    settings.controlHubHost = '127.0.0.1';
    settings.deviceGatewayToken = 'tok-1';
    final _FakeClient empty = _FakeClient(
      _sky,
      passesPayload: <String, dynamic>{
        'schema': 'mbdsdr.sat-passes/1',
        'count': 0,
        'passes': <Map<String, dynamic>>[],
      },
    );
    await tester.pumpWidget(
      _wrap(RemoteSkyPage(client: empty), settings, empty),
    );
    await tester.pumpAndSettle();
    expect(find.text('下一过境: 未来 24 小时无过境'), findsOneWidget);
    await tester.pumpWidget(const SizedBox.shrink());

    final _FakeClient failed = _FakeClient(
      _sky,
      passesError: const FormatException('no tle'),
    );
    await tester.pumpWidget(
      _wrap(RemoteSkyPage(client: failed), settings, failed),
    );
    await tester.pumpAndSettle();
    // 失败 ≠ 没有过境：说未取到并说明会自动重试，不写「无过境数据」。
    expect(find.text('下一过境: 未取到（过境未联网，稍后自动重试）'), findsOneWidget);
    expect(find.text('下一过境: 无过境数据'), findsNothing);
    await tester.pumpWidget(const SizedBox.shrink());
  });

  testWidgets('empty pass list states the window from the receipt', (tester) async {
    final SettingsService settings = SettingsService(kv: _MemKv(), secure: _MemSecure());
    await settings.load();
    settings.controlHubHost = '127.0.0.1';
    settings.deviceGatewayToken = 'tok-1';
    // 回执说窗口是 6 小时：不能照写死文案说「未来 24 小时无过境」。
    final _FakeClient sixHour = _FakeClient(_sky, passesPayload: <String, dynamic>{
      'schema': 'mbdsdr.sat-passes/1',
      'count': 0,
      'hours': 6.0,
      'passes': <Map<String, dynamic>>[],
    });
    await tester.pumpWidget(
        _wrap(RemoteSkyPage(client: sixHour), settings, sixHour));
    await tester.pumpAndSettle();
    expect(find.text('下一过境: 未来 6 小时无过境'), findsOneWidget);
    expect(find.text('下一过境: 未来 24 小时无过境'), findsNothing);
    await tester.pumpWidget(const SizedBox.shrink());
  });

  testWidgets('ended first pass is skipped instead of mocked as next',
      (tester) async {
    final SettingsService settings = SettingsService(kv: _MemKv(), secure: _MemSecure());
    await settings.load();
    settings.controlHubHost = '127.0.0.1';
    settings.deviceGatewayToken = 'tok-1';
    final double nowSec =
        DateTime.now().toUtc().millisecondsSinceEpoch / 1000.0;
    final _FakeClient client = _FakeClient(_sky, passesPayload: <String, dynamic>{
      'schema': 'mbdsdr.sat-passes/1',
      'count': 2,
      'passes': <Map<String, dynamic>>[
        // 已落地平线 5 分钟：不能再当「下一过境」。
        <String, dynamic>{
          'name': 'ALREADY GONE',
          'rise_unix': nowSec - 900,
          'set_unix': nowSec - 300,
          'max_alt_deg': 30.0,
        },
        <String, dynamic>{
          'name': 'REAL NEXT',
          'rise_unix': nowSec + 600,
          'set_unix': nowSec + 900,
          'max_alt_deg': 43.0,
        },
      ],
    });
    await tester.pumpWidget(_wrap(RemoteSkyPage(client: client), settings, client));
    await tester.pumpAndSettle();
    expect(find.textContaining('下一过境: REAL NEXT'), findsOneWidget);
    expect(find.textContaining('ALREADY GONE'), findsNothing);
    await tester.pumpWidget(const SizedBox.shrink());
  });

  testWidgets('all passes ended says so instead of no-data', (tester) async {
    final SettingsService settings = SettingsService(kv: _MemKv(), secure: _MemSecure());
    await settings.load();
    settings.controlHubHost = '127.0.0.1';
    settings.deviceGatewayToken = 'tok-1';
    final double nowSec =
        DateTime.now().toUtc().millisecondsSinceEpoch / 1000.0;
    final _FakeClient client = _FakeClient(_sky, passesPayload: <String, dynamic>{
      'schema': 'mbdsdr.sat-passes/1',
      'count': 1,
      'passes': <Map<String, dynamic>>[
        <String, dynamic>{
          'name': 'GONE',
          'rise_unix': nowSec - 900,
          'set_unix': nowSec - 300,
          'max_alt_deg': 30.0,
        },
      ],
    });
    await tester.pumpWidget(_wrap(RemoteSkyPage(client: client), settings, client));
    await tester.pumpAndSettle();
    // 数据在、只是过期：不能说「无过境数据」，也不能装作还有下一过境。
    expect(find.text('下一过境: 列出的过境都已结束（等刷新）'), findsOneWidget);
    await tester.pumpWidget(const SizedBox.shrink());
  });

  testWidgets('network failure keeps last sky and labels it offline', (
    tester,
  ) async {
    final SettingsService settings = SettingsService(
      kv: _MemKv(),
      secure: _MemSecure(),
    );
    await settings.load();
    settings.controlHubHost = '127.0.0.1';
    settings.deviceGatewayToken = 'tok-1';
    final _FakeClient client = _FakeClient(_sky);
    await tester.pumpWidget(
      _wrap(RemoteSkyPage(client: client), settings, client),
    );
    await tester.pumpAndSettle();
    expect(find.text('ISS'), findsOneWidget);
    expect(find.textContaining('未联网 · 上次结果'), findsNothing);

    client.skyError = const SocketException('offline');
    await tester.tap(find.byIcon(Icons.refresh));
    await tester.pumpAndSettle();

    // 一次网络失败不能把上次结果抹成空白；必须标明它已不是最新。
    expect(find.textContaining('未联网 · 上次结果'), findsOneWidget);
    expect(find.text('ISS'), findsOneWidget);
    expect(find.textContaining('远程天空读取失败'), findsOneWidget);
    await tester.pumpWidget(const SizedBox.shrink());
  });

  testWidgets('passes failure keeps last pass and labels it offline', (
    tester,
  ) async {
    final SettingsService settings = SettingsService(
      kv: _MemKv(),
      secure: _MemSecure(),
    );
    await settings.load();
    settings.controlHubHost = '127.0.0.1';
    settings.deviceGatewayToken = 'tok-1';
    final double nowSec =
        DateTime.now().toUtc().millisecondsSinceEpoch / 1000.0;
    final _FakeClient client = _FakeClient(
      _sky,
      passesPayload: <String, dynamic>{
        'schema': 'mbdsdr.sat-passes/1',
        'count': 1,
        'passes': <Map<String, dynamic>>[
          <String, dynamic>{
            'name': 'ISS',
            'rise_unix': nowSec + 600,
            'set_unix': nowSec + 900,
            'max_alt_deg': 43.0,
          },
        ],
      },
    );
    await tester.pumpWidget(
      _wrap(RemoteSkyPage(client: client), settings, client),
    );
    await tester.pumpAndSettle();
    expect(find.textContaining('下一过境: ISS'), findsOneWidget);
    expect(find.textContaining('过境未联网'), findsNothing);

    client.passesError = const SocketException('offline');
    await tester.tap(find.byIcon(Icons.refresh));
    await tester.pumpAndSettle();

    // 取不到新过境时不能把上次结果说成「没有过境」。
    expect(find.textContaining('下一过境: ISS'), findsOneWidget);
    expect(find.textContaining('过境未联网 · 上次结果'), findsOneWidget);
    expect(find.text('下一过境: 未知（桌面端未提供数据）'), findsNothing);
    await tester.pumpWidget(const SizedBox.shrink());
  });

  testWidgets(
    'conditions failure keeps last conditions and labels it offline',
    (tester) async {
      final SettingsService settings = SettingsService(
        kv: _MemKv(),
        secure: _MemSecure(),
      );
      await settings.load();
      settings.controlHubHost = '127.0.0.1';
      settings.deviceGatewayToken = 'tok-1';
      final _FakeClient client = _FakeClient(
        _sky,
        panoramaPayload: <String, dynamic>{
          'ok': true,
          'schema': 'mbdsdr.sky-panorama/1',
          'weather': <String, dynamic>{'known': true, 'cloud_cover_pct': 32},
          'sun': <String, dynamic>{'alt_deg': -12.3},
          'tonight': <String, dynamic>{
            'index': <String, dynamic>{'known': true, 'score': 62},
          },
        },
      );
      await tester.pumpWidget(
        _wrap(RemoteSkyPage(client: client), settings, client),
      );
      await tester.pumpAndSettle();
      expect(find.text('观测条件: 云量 32% · 太阳高度 -12.3° · 观星指数 62'), findsOneWidget);

      client.panoramaError = const SocketException('offline');
      await tester.tap(find.byIcon(Icons.refresh));
      await tester.pumpAndSettle();

      // 取不到新条件时保留上次结果，不能退化成「云量 未知」。
      expect(find.text('观测条件: 云量 32% · 太阳高度 -12.3° · 观星指数 62'), findsOneWidget);
      expect(find.textContaining('观测条件未联网 · 上次结果'), findsOneWidget);
      expect(find.text('观测条件: 云量 未知 · 太阳高度 — · 观星指数 未知'), findsNothing);
      await tester.pumpWidget(const SizedBox.shrink());
    },
  );

  testWidgets('next pass within 30 minutes raises one system alert', (
    tester,
  ) async {
    final SettingsService settings = SettingsService(
      kv: _MemKv(),
      secure: _MemSecure(),
    );
    await settings.load();
    settings.controlHubHost = '127.0.0.1';
    settings.deviceGatewayToken = 'tok-1';
    final double nowSec =
        DateTime.now().toUtc().millisecondsSinceEpoch / 1000.0;
    final _FakeClient client = _FakeClient(
      _sky,
      passesPayload: <String, dynamic>{
        'schema': 'mbdsdr.sat-passes/1',
        'count': 1,
        'passes': <Map<String, dynamic>>[
          <String, dynamic>{
            'name': 'ISS',
            'rise_unix': nowSec + 600,
            'set_unix': nowSec + 900,
            'max_alt_deg': 43.0,
            'downlink_hz': 145800000.0,
            'downlink_mode': 'sstv',
          },
        ],
      },
    );
    final _FakeAlerts alerts = _FakeAlerts();
    await tester.pumpWidget(
      _wrap(
        RemoteSkyPage(client: client, passAlerts: alerts),
        settings,
        client,
      ),
    );
    await tester.pumpAndSettle();
    expect(alerts.shown.length, 1);
    expect(alerts.shown.single['body'], contains('ISS'));
    expect(alerts.shown.single['body'], contains('10'));
    expect(alerts.shown.single['body'], contains('145.800'));
    expect(alerts.shown.single['body'], contains('SSTV'));

    // 同一过境重复刷新不得重复打扰。
    await tester.tap(find.byIcon(Icons.refresh));
    await tester.pumpAndSettle();
    expect(alerts.shown.length, 1);
    await tester.pumpWidget(const SizedBox.shrink());
  });

  testWidgets('pass outside the alert window is scheduled, not fired now', (
    tester,
  ) async {
    final SettingsService settings = SettingsService(
      kv: _MemKv(),
      secure: _MemSecure(),
    );
    await settings.load();
    settings.controlHubHost = '127.0.0.1';
    settings.deviceGatewayToken = 'tok-1';
    final double nowSec =
        DateTime.now().toUtc().millisecondsSinceEpoch / 1000.0;
    final _FakeClient client = _FakeClient(
      _sky,
      passesPayload: <String, dynamic>{
        'schema': 'mbdsdr.sat-passes/1',
        'count': 1,
        'passes': <Map<String, dynamic>>[
          <String, dynamic>{
            'name': 'ISS',
            'rise_unix': nowSec + 3600,
            'set_unix': nowSec + 3900,
            'max_alt_deg': 43.0,
          },
        ],
      },
    );
    final _FakeAlerts alerts = _FakeAlerts();
    await tester.pumpWidget(
      _wrap(
        RemoteSkyPage(client: client, passAlerts: alerts),
        settings,
        client,
      ),
    );
    await tester.pumpAndSettle();
    // 窗口还没到：现在不打扰，但预约在 rise-30min 的系统闹钟。
    expect(alerts.shown, isEmpty);
    expect(alerts.scheduled.length, 1);
    final DateTime at = alerts.scheduled.single['at']! as DateTime;
    expect(at.millisecondsSinceEpoch ~/ 1000, closeTo(nowSec + 3600 - 1800, 2));
    expect(alerts.scheduled.single['body']! as String, contains('ISS'));
    expect(alerts.scheduled.single['body']! as String, contains('30'));
    // 页面如实告诉用户提醒已预约，而不是悄悄排完不吭声。
    expect(find.textContaining('过境提醒已预约'), findsOneWidget);

    // 重复刷新同一颗星不得重复预约。
    await tester.tap(find.byIcon(Icons.refresh));
    await tester.pumpAndSettle();
    expect(alerts.scheduled.length, 1);
    expect(find.textContaining('过境提醒已预约'), findsOneWidget);
    await tester.pumpWidget(const SizedBox.shrink());
  });

  testWidgets('过境提醒权限恢复：回前台复检后重新预约，不再显示不可用', (
    tester,
  ) async {
    final SettingsService settings = SettingsService(
      kv: _MemKv(),
      secure: _MemSecure(),
    );
    await settings.load();
    settings.controlHubHost = '127.0.0.1';
    settings.deviceGatewayToken = 'tok-1';
    final double nowSec =
        DateTime.now().toUtc().millisecondsSinceEpoch / 1000.0;
    final _FakeClient client = _FakeClient(
      _sky,
      passesPayload: <String, dynamic>{
        'schema': 'mbdsdr.sat-passes/1',
        'count': 1,
        'passes': <Map<String, dynamic>>[
          <String, dynamic>{
            'name': 'ISS',
            'rise_unix': nowSec + 3600,
            'set_unix': nowSec + 3900,
            'max_alt_deg': 43.0,
          },
        ],
      },
    );
    final _FakeAlerts alerts = _FakeAlerts()..available = false;
    await tester.pumpWidget(
      _wrap(
        RemoteSkyPage(client: client, passAlerts: alerts),
        settings,
        client,
      ),
    );
    await tester.pumpAndSettle();
    expect(alerts.scheduled.length, 1);
    expect(find.text('系统提醒不可用 · 仅应用内倒计时'), findsOneWidget);

    // 用户按帮助去系统设置打开通知后回到应用：复检后应重新预约成功。
    alerts.available = true;
    tester.binding.handleAppLifecycleStateChanged(AppLifecycleState.resumed);
    await tester.pumpAndSettle();
    expect(alerts.resumedCalls, 1);
    expect(alerts.scheduled.length, 2);
    expect(find.textContaining('过境提醒已预约'), findsOneWidget);
    expect(find.text('系统提醒不可用 · 仅应用内倒计时'), findsNothing);
    await tester.pumpWidget(const SizedBox.shrink());
  });

  testWidgets('过境提醒开关关闭：不预约并取消旧预约，页面如实说明', (
    tester,
  ) async {
    final SettingsService settings = SettingsService(
      kv: _MemKv(),
      secure: _MemSecure(),
    );
    await settings.load();
    settings.controlHubHost = '127.0.0.1';
    settings.deviceGatewayToken = 'tok-1';
    final double nowSec =
        DateTime.now().toUtc().millisecondsSinceEpoch / 1000.0;
    final _FakeClient client = _FakeClient(
      _sky,
      passesPayload: <String, dynamic>{
        'schema': 'mbdsdr.sat-passes/1',
        'count': 1,
        'passes': <Map<String, dynamic>>[
          <String, dynamic>{
            'name': 'ISS',
            'rise_unix': nowSec + 3600,
            'set_unix': nowSec + 3900,
            'max_alt_deg': 43.0,
          },
        ],
      },
    );
    final _FakeAlerts alerts = _FakeAlerts();
    await tester.pumpWidget(
      _wrap(
        RemoteSkyPage(client: client, passAlerts: alerts),
        settings,
        client,
      ),
    );
    await tester.pumpAndSettle();
    expect(alerts.scheduled.length, 1);

    settings.proactivePassReminders = false;
    await tester.pumpAndSettle();
    expect(alerts.cancelled, isNotEmpty);
    expect(find.textContaining('过境系统提醒已关闭'), findsOneWidget);
    final int afterOff = alerts.scheduled.length;
    await tester.tap(find.byIcon(Icons.refresh));
    await tester.pumpAndSettle();
    expect(alerts.scheduled.length, afterOff);

    settings.proactivePassReminders = true;
    await tester.pumpAndSettle();
    expect(alerts.scheduled.length, afterOff + 1);
    expect(find.textContaining('过境提醒已预约'), findsOneWidget);
    await tester.pumpWidget(const SizedBox.shrink());
  });

  testWidgets('unavailable system alerts are surfaced honestly', (
    tester,
  ) async {
    final SettingsService settings = SettingsService(
      kv: _MemKv(),
      secure: _MemSecure(),
    );
    await settings.load();
    settings.controlHubHost = '127.0.0.1';
    settings.deviceGatewayToken = 'tok-1';
    final double nowSec =
        DateTime.now().toUtc().millisecondsSinceEpoch / 1000.0;
    final _FakeClient client = _FakeClient(
      _sky,
      passesPayload: <String, dynamic>{
        'schema': 'mbdsdr.sat-passes/1',
        'count': 1,
        'passes': <Map<String, dynamic>>[
          <String, dynamic>{
            'name': 'ISS',
            'rise_unix': nowSec + 3600,
            'set_unix': nowSec + 3900,
            'max_alt_deg': 43.0,
          },
        ],
      },
    );
    final _FakeAlerts alerts = _FakeAlerts()..available = false;
    await tester.pumpWidget(
      _wrap(
        RemoteSkyPage(client: client, passAlerts: alerts),
        settings,
        client,
      ),
    );
    await tester.pumpAndSettle();
    expect(alerts.scheduled.length, 1);
    expect(find.text('系统提醒不可用 · 仅应用内倒计时'), findsOneWidget);
    await tester.pumpWidget(const SizedBox.shrink());
  });

  testWidgets('pass already in progress clears the system alert', (
    tester,
  ) async {
    final SettingsService settings = SettingsService(
      kv: _MemKv(),
      secure: _MemSecure(),
    );
    await settings.load();
    settings.controlHubHost = '127.0.0.1';
    settings.deviceGatewayToken = 'tok-1';
    final double nowSec =
        DateTime.now().toUtc().millisecondsSinceEpoch / 1000.0;
    final _FakeClient client = _FakeClient(
      _sky,
      passesPayload: <String, dynamic>{
        'schema': 'mbdsdr.sat-passes/1',
        'count': 1,
        'passes': <Map<String, dynamic>>[
          <String, dynamic>{
            'name': 'ISS',
            'rise_unix': nowSec - 60,
            'set_unix': nowSec + 600,
            'max_alt_deg': 43.0,
          },
        ],
      },
    );
    final _FakeAlerts alerts = _FakeAlerts();
    await tester.pumpWidget(
      _wrap(
        RemoteSkyPage(client: client, passAlerts: alerts),
        settings,
        client,
      ),
    );
    await tester.pumpAndSettle();
    expect(alerts.shown, isEmpty);
    expect(alerts.cancelled, isNotEmpty);
    // 正在过境就不能再叫「下一过境」：前缀随状态改口，与头显一致。
    expect(find.textContaining('正在过境: ISS'), findsOneWidget);
    expect(find.textContaining('下一过境: ISS'), findsNothing);
    await tester.pumpWidget(const SizedBox.shrink());
  });

  testWidgets('next pass shows catalog downlink and mode', (tester) async {
    final SettingsService settings = SettingsService(
      kv: _MemKv(),
      secure: _MemSecure(),
    );
    await settings.load();
    settings.controlHubHost = '127.0.0.1';
    settings.deviceGatewayToken = 'tok-1';
    final double nowSec =
        DateTime.now().toUtc().millisecondsSinceEpoch / 1000.0;
    final _FakeClient client = _FakeClient(
      _sky,
      passesPayload: <String, dynamic>{
        'schema': 'mbdsdr.sat-passes/1',
        'count': 1,
        'passes': <Map<String, dynamic>>[
          <String, dynamic>{
            'name': 'ISS',
            'rise_unix': nowSec + 600,
            'set_unix': nowSec + 900,
            'max_alt_deg': 43.0,
            'downlink_hz': 145800000.0,
            'downlink_mode': 'sstv',
          },
        ],
      },
    );
    await tester.pumpWidget(
      _wrap(RemoteSkyPage(client: client), settings, client),
    );
    await tester.pumpAndSettle();
    expect(find.textContaining('下行 145.800 MHz SSTV'), findsOneWidget);
    await tester.pumpWidget(const SizedBox.shrink());
  });

  testWidgets('multiple downlinks say they were not picked', (tester) async {
    // 网关对多链路卫星不给频点：手机端不能静默不显示，否则会被读成「没有下行」。
    final SettingsService settings = SettingsService(kv: _MemKv(), secure: _MemSecure());
    await settings.load();
    settings.controlHubHost = '127.0.0.1';
    settings.deviceGatewayToken = 'tok-1';
    final double nowSec =
        DateTime.now().toUtc().millisecondsSinceEpoch / 1000.0;
    final _FakeClient client = _FakeClient(_sky, passesPayload: <String, dynamic>{
      'schema': 'mbdsdr.sat-passes/1',
      'count': 1,
      'passes': <Map<String, dynamic>>[
        <String, dynamic>{
          'name': 'ISS',
          'rise_unix': nowSec + 600,
          'set_unix': nowSec + 900,
          'max_alt_deg': 43.0,
          'downlink_hz': null,
          'downlink_mode': null,
          'downlink_count': 3,
        },
      ],
    });
    await tester.pumpWidget(_wrap(RemoteSkyPage(client: client), settings, client));
    await tester.pumpAndSettle();
    expect(find.textContaining('下行 3 条（未替你选）'), findsOneWidget);
    await tester.pumpWidget(const SizedBox.shrink());
  });

  test('home shell exposes the read-only remote sky page', () {
    final String source = File('lib/app/home_shell.dart').readAsStringSync();
    expect(source, contains("import '../pages/remote_sky_page.dart';"));
    expect(source, contains('l10n.tooltipRemoteSky'));
    expect(
      source,
      contains('RemoteSkyPage(onOpenSettings: _openGatewaySettings)'),
    );
  });

  test(
    'gateway client sky method is GET with bearer and no request body',
    () async {
      Uri? seenUrl;
      String? seenMethod;
      Map<String, String>? seenHeaders;
      String? seenBody;
      final DeviceGatewayClient client = DeviceGatewayClient(
        host: '127.0.0.1',
        port: 8771,
        transport:
            (
              Uri url,
              String method,
              Map<String, String> headers,
              String? body,
            ) async {
              seenUrl = url;
              seenMethod = method;
              seenHeaders = headers;
              seenBody = body;
              return GatewayHttpResponse(200, jsonEncode(_sky));
            },
      );
      await client.sky('tok-1');
      expect(seenUrl?.path, '/sky');
      expect(seenMethod, 'GET');
      expect(seenHeaders?['Authorization'], 'Bearer tok-1');
      expect(seenBody, isNull);
    },
  );
}
