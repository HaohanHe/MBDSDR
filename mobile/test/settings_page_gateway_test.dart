// 设置页「多设备网关（配对）」UI 回归：全部走注入的 fake transport，离线。
//
// 覆盖：
//   * 未配对态如实显示「未配对」；
//   * 设备名/配对码本地校验（错码不发请求）；
//   * 配对成功 → token 落安全存储、状态显示「已配对 · 角色」；
//   * 角色切换后配对请求带新角色；
//   * 读取全景 → 摘要展示站址/太阳高度/缺项；
//   * 解除配对 → token 清空、回到未配对态。
import 'dart:async';
import 'dart:convert';

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:mbdsdr_mobile/l10n/gen/app_localizations.dart';
import 'package:mbdsdr_mobile/pages/settings_page.dart';
import 'package:mbdsdr_mobile/services/device_gateway_client.dart';
import 'package:mbdsdr_mobile/services/device_gateway_status_controller.dart';
import 'package:mbdsdr_mobile/services/lan_discovery.dart';
import 'package:mbdsdr_mobile/services/nfc_connect.dart';
import 'package:mbdsdr_mobile/services/radio_controller.dart';
import 'package:mbdsdr_mobile/services/settings_service.dart';
import 'package:provider/provider.dart';

class _MemKv implements KvStore {
  final Map<String, Object?> d = <String, Object?>{};

  @override
  String? getString(String k) => d[k] as String?;

  @override
  Future<void> setString(String k, String v) async => d[k] = v;

  @override
  double? getDouble(String k) => d[k] as double?;

  @override
  Future<void> setDouble(String k, double v) async => d[k] = v;

  @override
  int? getInt(String k) => d[k] as int?;

  @override
  Future<void> setInt(String k, int v) async => d[k] = v;

  @override
  bool? getBool(String k) => d[k] as bool?;

  @override
  Future<void> setBool(String k, bool v) async => d[k] = v;

  @override
  Future<void> remove(String k) async => d.remove(k);
}

class _MemSecure implements SecureStore {
  final Map<String, String> d = <String, String>{};

  @override
  Future<String?> get(String k) async => d[k];

  @override
  Future<void> set(String k, String v) async => d[k] = v;

  @override
  Future<void> delete(String k) async => d.remove(k);
}

/// 记录请求并按路径回冻结契约形状的假传输。
class _FakeGateway {
  final List<Uri> paths = <Uri>[];
  final List<Map<String, dynamic>> postBodies = <Map<String, dynamic>>[];

  Future<GatewayHttpResponse> call(
    Uri url,
    String method,
    Map<String, String> headers,
    String? body,
  ) async {
    paths.add(url);
    if (method == 'POST') {
      postBodies.add(jsonDecode(body!) as Map<String, dynamic>);
    }
    switch (url.path) {
      case '/pair':
        final Map<String, dynamic> requested = postBodies.last;
        final String role = '${requested['role']}';
        return GatewayHttpResponse(
          200,
          jsonEncode(<String, dynamic>{
            'token': 'tok-1',
            'device': <String, dynamic>{
              'id': 'dev-$role',
              'name': requested['device_name'],
              'role': role,
            },
          }),
        );
      case '/panorama':
        return const GatewayHttpResponse(200, jsonEncoder);
      case '/roster':
        return const GatewayHttpResponse(200, _rosterJson);
      case '/status':
        return const GatewayHttpResponse(200, _statusJson);
      case '/passes':
        return const GatewayHttpResponse(200, _passesJson);
      case '/spectrum':
        return const GatewayHttpResponse(200, _spectrumJson);
      case '/fuse':
        return const GatewayHttpResponse(200, _fuseJson);
      case '/poses':
        return const GatewayHttpResponse(200, _posesJson);
      default:
        return const GatewayHttpResponse(404, '{"reason":"not found"}');
    }
  }

  static const String _posesJson =
      '{"schema":"mbdsdr.sky-poses/1","poses":['
      '{"schema":"sky-pose/1","source":"d1","role":"lens","t_utc":1.0,'
      '"az_deg":76.9,"alt_deg":0.0,"accuracy_deg":1.0},'
      '{"schema":"sky-pose/1","source":"d2","role":"eyepiece","t_utc":1.0,'
      '"az_deg":78.0,"alt_deg":1.5,"accuracy_deg":0.8,'
      '"identification":{"name":"织女一","hip":91262,"separation_deg":0.35}}]}';

  static const String _fuseJson =
      '{"schema":"mbdsdr.pose-fusion/1","observations":2,"valid":true,'
      '"level":"fused","az_deg":77.57,"alt_deg":0.91,"accuracy_deg":0.62,'
      '"sources":["dev-a","dev-b"],"reason":""}';

  static const String _spectrumJson =
      '{"schema":"mbdsdr.spectrum-snapshot/1","authority":"desktop",'
      '"readonly":true,"realtime":false,"source":"live",'
      '"center_freq_hz":100000000.0,"sample_rate_hz":2400000.0,'
      '"span_hz":2400000.0,"fft_size":2048,"bins":512,'
      '"freq_start_hz":98800000.0,"freq_step_hz":4687.5,'
      '"powers_db":[-90.0,-88.5,null],"finite_bins":2,'
      '"peak_freq_hz":100125000.0,"peak_power_db":-20.5,'
      '"noise_floor_db":-70.0,"age_s":0.4,"stale":false}';

  static const String _passesJson =
      '{"schema":"mbdsdr.sat-passes/1","count":5,"returned":2,'
      '"hours":24.0,"min_alt_deg":10.0,'
      '"tle_age_hours":2.5,"passes":['
      '{"name":"NOAA 19","rise_utc":"2026-11-24T12:34:00Z",'
      '"set_utc":"2026-11-24T12:45:00Z","max_alt_deg":48.2,"duration_s":660},'
      '{"name":"ISS","rise_utc":"2026-11-24T13:02:00Z",'
      '"set_utc":"2026-11-24T13:08:00Z","max_alt_deg":22.7,"duration_s":360}]}';

  static const String _statusJson =
      '{"schema":"mbdsdr.desktop-status/1","authority":"desktop",'
      '"at_utc":"2026-11-24T12:34:56Z",'
      '"station":{"lat_deg":10.0,"lon_deg":20.0,"alt_m":10.0},'
      '"sdr":{"rtl_tcp":{"host":"127.0.0.1","port":1234},'
      '"lease_active":false,"dongle_probed":false,'
      '"reason":"仅配置了 rtl_tcp 地址与租约状态，未探测 dongle"},'
      '"gnss":null,"missing":[]}';
  static const String _liveStatusJson =
      '{"schema":"mbdsdr.desktop-status/1","authority":"desktop",'
      '"at_utc":"2026-11-24T12:34:56Z",'
      '"station":null,'
      '"sdr":{"connected":true,"device":"RTL-SDR","stalled":true,'
      '"data_age_s":6.0,'
      '"last_read_reason":"reader timeout","last_update_utc":"2026-11-24T12:34:56Z",'
      '"reconnect":{"enabled":true,"attempts":2,"max_attempts":5,'
      '"next_retry_in_s":0.0,"last_error":"reader timeout",'
      '"stopped_reason":"","source":"live"},'
      '"reason":"reader timeout","rtl_tcp":{"host":"192.168.1.20","port":1234},'
      '"lease_active":true,"lease":{"name":"头显","role":"headset"}},'
      '"gnss":{"connected":true,"port":"/dev/ttyUSB0","fix":true,'
      '"fix_age_s":1.5,"time_source":"pps",'
      '"satellites":11,"hdop":0.82,"antenna":"external",'
      '"last_update_utc":"2026-11-24T12:34:55Z",'
      '"precision":1.5,"site_source":"desktop","reason":""},'
      '"missing":["station"]}';
  static const String jsonEncoder =
      '{"schema":"mbdsdr.sky-panorama/1","site":{"lat_deg":40.5,"lon_deg":-100.25},'
      '"sun":{"alt_deg":-18.4},'
      '"weather":{"known":false,"cloud_cover_pct":null,'
      '"reason":"URLError: handshake timed out"},'
      '"space_weather":{"known":false,"kp":null,"f107":124.0,"ssn":45.7,'
      '"xray_class":"B"},'
      '"missing":["weather.cloud_cover_pct","space_weather.kp"]}';

  static const String _rosterJson =
      '{"schema":"mbdsdr.device-roster/1","authority":"desktop",'
      '"devices":[{"id":"d1","role":"lens","name":"手机A"},'
      '{"id":"d2","role":"eyepiece","name":"手机B"}]}';
  static const String _rosterJsonB =
      '{"schema":"mbdsdr.device-roster/1","authority":"desktop",'
      '"devices":[{"id":"d3","role":"lens","name":"手机C"}]}';
}

// 配对遇到非 DeviceGatewayException：走通用兜底文案，不透出原始异常。
class _RawFailureGatewayClient extends DeviceGatewayClient {
  _RawFailureGatewayClient()
      : super(
          host: '192.168.1.20',
          port: 8771,
          transport: (_, _, _, _) async =>
              const GatewayHttpResponse(404, '{"reason":"not found"}'),
        );

  @override
  Future<Map<String, dynamic>> pair({
    required String code,
    required String deviceName,
    required String role,
  }) async {
    throw StateError('raw-pair-internal-detail');
  }
}

// 老网关不给 station.source_kind：站址照显示，来源必须写「来源未知」，
// 不能被读成 GNSS 定位。
const String _legacyStatusSummary =
    '站址 10.00, 20.00 · 来源未知 · SDR — · 设备 — · rtl_tcp 127.0.0.1:1234 · '
    '更新 — · 租约：空闲 · 原因 仅配置了 rtl_tcp 地址与租约状态，未探测 dongle · '
    'GNSS — · 缺项 —';
const String _liveStatusSummary =
    '站址 — · SDR 在线·读停顿 · 设备 RTL-SDR · 距上次数据 6 s · '
    'rtl_tcp 192.168.1.20:1234 · '
    '自动重连 2/5 · 最近错误 reader timeout · 更新 12:34:56Z · 租约：头显 占用 · '
    '原因 reader timeout · '
    'GNSS 在线·fix 有效 · 端口 /dev/ttyUSB0 · 卫星 11 · HDOP 0.82 · '
    '时基 GNSS-PPS · 距上次定位 1.5 s · '
    '更新 12:34:55Z · 缺项 station';

Widget _wrap(Widget home) => MaterialApp(
  debugShowCheckedModeBanner: false,
  localizationsDelegates: AppLocalizations.localizationsDelegates,
  supportedLocales: AppLocalizations.supportedLocales,
  locale: const Locale('zh'),
  home: home,
);

/// 状态测试注入已迁移到应用级 controller；同一 factory 仍供配对/全景等使用。
Widget _wrapSettings(SettingsPage page) =>
    ChangeNotifierProvider<DeviceGatewayStatusController>(
      create: (_) => DeviceGatewayStatusController(
        settings: page.settings,
        clientBuilder: page.gatewayClientBuilder,
        clock: () => DateTime.utc(2026, 11, 24, 12, 34, 56),
      ),
      child: MaterialApp(
        debugShowCheckedModeBanner: false,
        localizationsDelegates: AppLocalizations.localizationsDelegates,
        supportedLocales: AppLocalizations.supportedLocales,
        locale: const Locale('zh'),
        home: Scaffold(body: page),
      ),
    );

Finder _fieldByLabel(String label) =>
    find.ancestor(of: find.text(label), matching: find.byType(TextField));

void main() {
  _registerDiscoveryTest();
  _registerNfcTests();
  TestWidgetsFlutterBinding.ensureInitialized();

  group('TLE 龄文案', () {
    final AppLocalizations zh = lookupAppLocalizations(const Locale('zh'));

    test('老网关没给 / 类型不对 / 非有限值 都不写年龄', () {
      expect(formatTleAge(null, zh), isNull);
      expect(formatTleAge('2.5', zh), isNull);
      expect(formatTleAge(double.nan, zh), isNull);
    });

    test('不足一小时按分钟，满一小时按小时', () {
      expect(formatTleAge(0.5, zh), 'TLE 距今 30 分钟');
      expect(formatTleAge(0.999, zh), 'TLE 距今 1.0 小时');
      expect(formatTleAge(2.44, zh), 'TLE 距今 2.4 小时');
    });

    test('负龄不夹成 0，明说历元在未来', () {
      expect(formatTleAge(-0.5, zh), contains('在未来'));
      expect(formatTleAge(-0.5, zh), isNot(contains('距今')));
    });
  });

  test('状态客户端拒绝缺少信封字段的半截回执', () async {
    final DeviceGatewayClient client = DeviceGatewayClient(
      host: '127.0.0.1',
      port: 8771,
      transport: (_, _, _, _) async => const GatewayHttpResponse(
        200,
        '{"sdr":{"connected":true},"gnss":{"connected":true}}',
      ),
    );

    await expectLater(
      client.status('tok-1'),
      throwsA(
        isA<DeviceGatewayException>().having(
          (DeviceGatewayException e) => e.message,
          'message',
          contains('回执缺'),
        ),
      ),
    );
  });

  test('新信封携带陈旧硬件时间戳时不能刷新健康快照', () async {
    final SettingsService settings = SettingsService(
      kv: _MemKv(),
      secure: _MemSecure(),
    );
    await settings.load();
    settings.controlHubHost = '192.168.1.20';
    settings.deviceGatewayToken = 'tok-1';
    final Map<String, dynamic> stale =
        jsonDecode(_FakeGateway._liveStatusJson) as Map<String, dynamic>;
    (stale['sdr'] as Map<String, dynamic>)['last_update_utc'] =
        '2026-11-24T12:30:00Z';
    final DeviceGatewayStatusController controller =
        DeviceGatewayStatusController(
          settings: settings,
          clock: () => DateTime.utc(2026, 11, 24, 12, 34, 56),
          clientBuilder: (String host, int port) => DeviceGatewayClient(
            host: host,
            port: port,
            transport: (_, _, _, _) async =>
                GatewayHttpResponse(200, jsonEncode(stale)),
          ),
        );
    addTearDown(controller.dispose);

    await controller.refresh();

    expect(controller.rawStatus, isNull);
    expect(controller.stale, isTrue);
    expect(controller.lastError, contains('硬件数据时间缺失'));
  });

  test('可容忍的时钟偏差不延长本地单调 TTL', () async {
    final SettingsService settings = SettingsService(
      kv: _MemKv(),
      secure: _MemSecure(),
    );
    await settings.load();
    settings.controlHubHost = '192.168.1.20';
    settings.deviceGatewayToken = 'tok-1';
    final Map<String, dynamic> skewed =
        jsonDecode(_FakeGateway._liveStatusJson) as Map<String, dynamic>;
    const String skewedAt = '2026-11-24T12:35:06Z';
    skewed['at_utc'] = skewedAt;
    (skewed['sdr'] as Map<String, dynamic>)['last_update_utc'] = skewedAt;
    (skewed['gnss'] as Map<String, dynamic>)['last_update_utc'] = skewedAt;
    Duration monotonic = Duration.zero;
    final DeviceGatewayStatusController controller =
        DeviceGatewayStatusController(
          settings: settings,
          clock: () => DateTime.utc(2026, 11, 24, 12, 34, 56),
          monotonicClock: () => monotonic,
          clientBuilder: (String host, int port) => DeviceGatewayClient(
            host: host,
            port: port,
            transport: (_, _, _, _) async =>
                GatewayHttpResponse(200, jsonEncode(skewed)),
          ),
        );
    addTearDown(controller.dispose);

    await controller.refresh();
    expect(controller.rawStatus, isNotNull);
    expect(controller.stale, isFalse);
    monotonic = const Duration(seconds: 7);
    expect(controller.stale, isTrue);
  });

  testWidgets('TTL 到期主动通知，不依赖下一次轮询或墙钟', (tester) async {
    final SettingsService settings = SettingsService(
      kv: _MemKv(),
      secure: _MemSecure(),
    );
    await settings.load();
    settings.controlHubHost = '192.168.1.20';
    settings.deviceGatewayToken = 'tok-1';
    Duration monotonic = Duration.zero;
    final DeviceGatewayStatusController controller =
        DeviceGatewayStatusController(
          settings: settings,
          clock: () => DateTime.utc(2026, 11, 24, 12, 34, 56),
          monotonicClock: () => monotonic,
          pollInterval: const Duration(hours: 1),
          statusTtl: const Duration(seconds: 6),
          clientBuilder: (String host, int port) => DeviceGatewayClient(
            host: host,
            port: port,
            transport: (_, _, _, _) async =>
                const GatewayHttpResponse(200, _FakeGateway._liveStatusJson),
          ),
        );
    addTearDown(controller.dispose);
    var notifications = 0;
    controller.addListener(() => notifications++);

    await controller.refresh();
    expect(controller.stale, isFalse);
    final int beforeExpiry = notifications;
    monotonic = const Duration(seconds: 7);
    await tester.pump(const Duration(seconds: 6));

    expect(controller.stale, isTrue);
    expect(notifications, greaterThan(beforeExpiry));
  });

  test('未来或畸形硬件时间戳即使离线也不能进入快照', () async {
    final SettingsService settings = SettingsService(
      kv: _MemKv(),
      secure: _MemSecure(),
    );
    await settings.load();
    settings.controlHubHost = '192.168.1.20';
    settings.deviceGatewayToken = 'tok-1';
    final Map<String, dynamic> future =
        jsonDecode(_FakeGateway._liveStatusJson) as Map<String, dynamic>;
    future['at_utc'] = '2026-11-24T12:35:27Z';
    final Map<String, dynamic> malformedOffline =
        jsonDecode(_FakeGateway._liveStatusJson) as Map<String, dynamic>;
    (malformedOffline['sdr'] as Map<String, dynamic>)['connected'] = false;
    (malformedOffline['sdr'] as Map<String, dynamic>)['last_update_utc'] =
        'bad';
    (malformedOffline['gnss'] as Map<String, dynamic>)['fix'] = false;
    (malformedOffline['gnss'] as Map<String, dynamic>)['last_update_utc'] =
        'bad';

    for (final Map<String, dynamic> payload in <Map<String, dynamic>>[
      future,
      malformedOffline,
    ]) {
      final DeviceGatewayStatusController controller =
          DeviceGatewayStatusController(
            settings: settings,
            clock: () => DateTime.utc(2026, 11, 24, 12, 34, 56),
            clientBuilder: (String host, int port) => DeviceGatewayClient(
              host: host,
              port: port,
              transport: (_, _, _, _) async =>
                  GatewayHttpResponse(200, jsonEncode(payload)),
            ),
          );
      await controller.refresh();
      expect(controller.rawStatus, isNull);
      expect(controller.stale, isTrue);
      controller.dispose();
    }
  });

  testWidgets('挂起状态请求超时后释放 busy，晚回执不得更新', (tester) async {
    final SettingsService settings = SettingsService(
      kv: _MemKv(),
      secure: _MemSecure(),
    );
    await settings.load();
    settings.controlHubHost = '192.168.1.20';
    settings.deviceGatewayToken = 'tok-1';
    final Completer<GatewayHttpResponse> pending =
        Completer<GatewayHttpResponse>();
    final DeviceGatewayStatusController controller =
        DeviceGatewayStatusController(
          settings: settings,
          requestTimeout: const Duration(milliseconds: 100),
          clientBuilder: (String host, int port) => DeviceGatewayClient(
            host: host,
            port: port,
            transport: (_, _, _, _) => pending.future,
          ),
        );
    addTearDown(controller.dispose);

    unawaited(controller.refresh());
    expect(controller.busy, isTrue);
    await tester.pump(const Duration(milliseconds: 101));
    expect(controller.busy, isFalse);
    expect(controller.stale, isTrue);
    expect(controller.lastError, contains('超时'));

    pending.complete(
      const GatewayHttpResponse(200, _FakeGateway._liveStatusJson),
    );
    await tester.pump();
    expect(controller.rawStatus, isNull);
    expect(controller.busy, isFalse);
  });

  test('SDR 读状态未知时格式化不显示在线', () {
    final String text = formatDeviceGatewayStatusSummary(
      <String, dynamic>{
        'sdr': <String, dynamic>{'connected': true},
        'gnss': <String, dynamic>{'connected': true, 'fix': true},
        'missing': <Object?>[],
      },
      lookupAppLocalizations(const Locale('zh')),
      compact: true,
    );

    expect(text, startsWith('SDR —'));
    expect(text, isNot(contains('SDR 在线')));
  });

  test('SDR 读停顿带「距上次数据」秒数，缺测/时钟回拨不编', () {
    String summarize(Object? dataAge) => formatDeviceGatewayStatusSummary(
      <String, dynamic>{
        'sdr': <String, dynamic>{
          'connected': true,
          'stalled': true,
          'device': 'RTL-SDR',
          'data_age_s': ?dataAge,
        },
        'gnss': <String, dynamic>{'connected': true, 'fix': true},
        'missing': <Object?>[],
      },
      lookupAppLocalizations(const Locale('zh')),
    );

    // 6 秒不写成 6.0 秒；小数秒保留真实精度。
    expect(summarize(6.0), contains('距上次数据 6 s'));
    expect(summarize(6.0), isNot(contains('距上次数据 6.0 s')));
    expect(summarize(0.25), contains('距上次数据 0.25 s'));
    // ≥60 s 换分钟，向下取整（与桌面/头显同一口径，119 s 仍是 1 分钟）。
    expect(summarize(60.0), contains('距上次数据 1 分钟'));
    expect(summarize(119.9), contains('距上次数据 1 分钟'));
    expect(summarize(600.0), contains('距上次数据 10 分钟'));
    // 负数（权威端时钟回拨）与缺测都不猜秒数，但也不许把「读停顿」写没：
    // 桌面/头显都会写明「时钟回拨」，手机端同样要看见这个异常。
    expect(summarize(-0.5), isNot(contains('距上次数据')));
    expect(summarize(-0.5), contains('在线·读停顿'));
    expect(summarize(-0.5), contains('时钟回拨'));
    expect(summarize(null), isNot(contains('距上次数据')));
    expect(summarize('6'), isNot(contains('距上次数据')));
  });

  test('GNSS 已定位带「距上次定位」秒数，缺测/时钟回拨不编', () {
    String summarize(Object? fixAge) => formatDeviceGatewayStatusSummary(
      <String, dynamic>{
        'sdr': <String, dynamic>{'connected': true, 'stalled': false},
        'gnss': <String, dynamic>{
          'connected': true,
          'fix': true,
          'port': 'COM10',
          'satellites': 8,
          'hdop': 0.8,
          'fix_age_s': ?fixAge,
          'last_update_utc': '2026-11-24T12:34:55Z',
        },
        'missing': <Object?>[],
      },
      lookupAppLocalizations(const Locale('zh')),
    );

    expect(summarize(12.0), contains('距上次定位 12 s'));
    expect(summarize(0.25), contains('距上次定位 0.25 s'));
    // ≥60 s 换分钟：1800 s 写成「30 分钟」，不再让用户自己做除法。
    expect(summarize(60.0), contains('距上次定位 1 分钟'));
    expect(summarize(1800.0), contains('距上次定位 30 分钟'));
    // 负数（GNSS/本机时钟回拨）与缺测都不猜秒数，但「已定位」本身照实显示，
    // 且「时钟回拨」必须写出来（跨端同口径）。
    expect(summarize(-1.0), isNot(contains('距上次定位')));
    expect(summarize(-1.0), contains('在线·fix 有效'));
    expect(summarize(-1.0), contains('时钟回拨'));
    expect(summarize(null), isNot(contains('距上次定位')));
    expect(summarize('12'), isNot(contains('距上次定位')));
  });

  test('GNSS 卫星数/HDOP 只写可信读数：小数、负数、非正值一律「—」', () {
    String summarize({Object? satellites = 8, Object? hdop = 0.8}) =>
        formatDeviceGatewayStatusSummary(
          <String, dynamic>{
            'sdr': <String, dynamic>{'connected': true, 'stalled': false},
            'gnss': <String, dynamic>{
              'connected': true,
              'fix': true,
              'port': 'COM10',
              'satellites': ?satellites,
              'hdop': ?hdop,
              'last_update_utc': '2026-11-24T12:34:55Z',
            },
            'missing': <Object?>[],
          },
          lookupAppLocalizations(const Locale('zh')),
        );

    // 正常读数照实写（与桌面/头显同一份 /status）。
    expect(summarize(), contains('卫星 8'));
    expect(summarize(), contains('HDOP 0.80'));
    expect(summarize(satellites: 9.0), contains('卫星 9'));
    // 小数卫星数是上游塞错字段：不截成 3，也不写 3.7，直接「—」。
    expect(summarize(satellites: 3.7), contains('卫星 —'));
    expect(summarize(satellites: -1), contains('卫星 —'));
    // HDOP 定义域 (0, +∞)：0/负数/NaN/Inf 都是坏读数。
    expect(summarize(hdop: 0), contains('HDOP —'));
    expect(summarize(hdop: -0.3), contains('HDOP —'));
    expect(summarize(hdop: double.nan), contains('HDOP —'));
    expect(summarize(hdop: double.infinity), contains('HDOP —'));
  });

  test('GNSS 天线开路/短路/正常照实显示，未知不占位', () {
    String summarize(Object? antenna) => formatDeviceGatewayStatusSummary(
      <String, dynamic>{
        'sdr': <String, dynamic>{'connected': true, 'stalled': false},
        'gnss': <String, dynamic>{
          'connected': true,
          'fix': antenna == 'ok',
          'port': 'COM10',
          'satellites': 8,
          'hdop': 0.8,
          'antenna': ?antenna,
          'last_update_utc': '2026-11-24T12:34:55Z',
        },
        'missing': <Object?>[],
      },
      lookupAppLocalizations(const Locale('zh')),
    );

    expect(summarize('open'), contains('天线开路'));
    expect(summarize('short'), contains('天线短路'));
    expect(summarize('ok'), contains('天线正常'));
    // 未知/老网关的其它措辞不猜，也不占一段位置。
    expect(summarize('unknown'), isNot(contains('天线')));
    expect(summarize('external'), isNot(contains('天线')));
    expect(summarize(null), isNot(contains('天线')));
  });

  test('GNSS 未连接时把「口开着没数据」与「真的没连」分开说', () {
    String summarize({
      Object? connected = false,
      Object? portError,
      bool compact = false,
    }) => formatDeviceGatewayStatusSummary(
      <String, dynamic>{
        'sdr': <String, dynamic>{'connected': true, 'stalled': false},
        'gnss': <String, dynamic>{
          'connected': ?connected,
          'fix': false,
          'port': 'COM6',
          'port_error': ?portError,
          'last_update_utc': '2026-11-24T12:34:55Z',
        },
        'missing': <Object?>[],
      },
      lookupAppLocalizations(const Locale('zh')),
      compact: compact,
    );

    const String reason = '串口 COM6 已打开，但 5 s 内没有收到任何数据：检查波特率/接线';
    // 口开着没数据：摘要给短句，明细带完整原因（与桌面面板/桌面一句话版同一细分）。
    expect(summarize(portError: reason), contains('串口开着但没数据'));
    expect(summarize(portError: reason), contains('5 s 内没有收到任何数据'));
    // 紧凑行只给结论，不把整段原因塞进状态条。
    expect(
      summarize(portError: reason, compact: true),
      contains('串口开着但没数据'),
    );
    expect(
      summarize(portError: reason, compact: true),
      isNot(contains('检查波特率')),
    );
    // 没有原因（真没连）时不加这句，否则会把「没插」说成「口开着」。
    expect(summarize(), isNot(contains('串口开着但没数据')));
    expect(summarize(portError: '   '), isNot(contains('串口开着但没数据')));
    // 已连接时旧原因不占位：自愈之后不该继续吓人。
    expect(
      summarize(connected: true, portError: reason),
      isNot(contains('串口开着但没数据')),
    );
  });

  test('SDR 重连：停了说停与原因，失败带最近错误且截断', () {
    String summarize(Map<String, dynamic> reconnect) =>
        formatDeviceGatewayStatusSummary(
          <String, dynamic>{
            'sdr': <String, dynamic>{
              'connected': false,
              'reconnect': reconnect,
              'last_update_utc': '2026-11-24T12:34:55Z',
            },
            'gnss': <String, dynamic>{
              'connected': true,
              'fix': true,
              'last_update_utc': '2026-11-24T12:34:55Z',
            },
            'missing': <Object?>[],
          },
          lookupAppLocalizations(const Locale('zh')),
        );

    // 已经停了就别再写「第 N/M 次」——那会让人以为它还在试。
    final String stopped = summarize(<String, dynamic>{
      'enabled': true,
      'attempts': 3,
      'max_attempts': 3,
      'stopped_reason': '达到重试上限',
    });
    expect(stopped, contains('重连已停（达到重试上限）'));
    expect(stopped, isNot(contains('s 后重试')));

    // 重连一直失败时要带原因（桌面一句话版与头显摘要同口径）。
    final String failed = summarize(<String, dynamic>{
      'enabled': true,
      'attempts': 2,
      'max_attempts': 6,
      'next_retry_in_s': 4,
      'last_error': 'OSError: [Errno 13] Access is denied',
    });
    expect(failed, contains('最近错误 OSError'));
    expect(failed, contains('Access is denied'));

    // 长原因截断但保留开头：不能把整段堆进一行。
    final String longReason = summarize(<String, dynamic>{
      'enabled': true,
      'attempts': 1,
      'last_error': List<String>.filled(200, 'X').join(),
    });
    expect(longReason, contains('…'));
    expect(longReason, isNot(contains(List<String>.filled(100, 'X').join())));

    // 缺原因 / 空白原因都不占位。
    expect(
      summarize(<String, dynamic>{'enabled': true, 'attempts': 1}),
      isNot(contains('最近错误')),
    );
    expect(
      summarize(<String, dynamic>{
        'enabled': true,
        'attempts': 1,
        'last_error': '   ',
      }),
      isNot(contains('最近错误')),
    );
  });

  test('GNSS 时基照实写：GNSS 授时 / NTP / 本机时钟 / 未知', () {
    String summarize(Object? timeSource) => formatDeviceGatewayStatusSummary(
      <String, dynamic>{
        'sdr': <String, dynamic>{'connected': true, 'stalled': false},
        'gnss': <String, dynamic>{
          'connected': true,
          'fix': true,
          'port': 'COM10',
          'satellites': 8,
          'hdop': 0.8,
          'time_source': ?timeSource,
          'last_update_utc': '2026-11-24T12:34:55Z',
        },
        'missing': <Object?>[],
      },
      lookupAppLocalizations(const Locale('zh')),
    );

    expect(summarize('pps'), contains('时基 GNSS-PPS'));
    expect(summarize('nmea'), contains('时基 GNSS-NMEA'));
    expect(summarize('ntp'), contains('时基 NTP'));
    expect(summarize('none'), contains('时基 本机时钟（未授时）'));
    expect(summarize('unknown'), contains('时基 —'));
    // 旧网关的别名按文档口径归一：gnss=nmea、system=none。
    expect(summarize('gnss'), contains('时基 GNSS-NMEA'));
    expect(summarize('system'), contains('时基 本机时钟（未授时）'));
    // 缺字段或认不出的值都不猜成「已授时」。
    expect(summarize(null), isNot(contains('时基')));
    expect(summarize('gps'), isNot(contains('时基')));
  });

  test('过境筛选口径：窗口与最低仰角都来自回执，缺一项少说一项', () {
    final AppLocalizations zh = lookupAppLocalizations(const Locale('zh'));
    expect(formatPassCriteria(24.0, 10.0, zh), '未来 24 小时 · 仰角 ≥10°');
    // 小数保留一位，整数值不写成 24.0。
    expect(formatPassCriteria(6.5, null, zh), '未来 6.5 小时');
    expect(formatPassCriteria(24.0, null, zh), '未来 24 小时');
    expect(formatPassCriteria(null, 10.0, zh), '仰角 ≥10°');
    // 缺字段/怪值不编口径。
    expect(formatPassCriteria(null, null, zh), isNull);
    expect(formatPassCriteria('24', '10', zh), isNull);
    expect(formatPassCriteria(0, 10.0, zh), '仰角 ≥10°');
    expect(formatPassCriteria(double.nan, double.infinity, zh), isNull);
  });

  test('站址来源严格三态：手填与缺失都不得读成 GNSS 定位', () {
    String summarize(Object? sourceKind, String locale) {
      final Map<String, dynamic> station = <String, dynamic>{
        'lat_deg': 45.0,
        'lon_deg': 120.0,
        'alt_m': 10.0,
      };
      if (sourceKind != null) station['source_kind'] = sourceKind;
      return formatDeviceGatewayStatusSummary(
        <String, dynamic>{
          'station': station,
          'sdr': <String, dynamic>{'connected': true, 'stalled': false},
          'gnss': <String, dynamic>{'connected': true, 'fix': true},
          'missing': <Object?>[],
        },
        lookupAppLocalizations(Locale(locale)),
      );
    }

    expect(summarize('gnss', 'zh'), contains('45.00, 120.00 · GNSS 定位'));
    expect(summarize('manual', 'zh'), contains('45.00, 120.00 · 手填'));
    expect(summarize('preview', 'zh'), contains('45.00, 120.00 · 来源未知'));
    expect(summarize(null, 'zh'), contains('45.00, 120.00 · 来源未知'));
    expect(summarize('gnss', 'en'), contains('45.00, 120.00 · GNSS fix'));
    expect(summarize('manual', 'ja'), contains('45.00, 120.00 · 手動入力'));
    expect(summarize('manual', 'zh'), isNot(contains('GNSS 定位')));
  });

  test('站址来源 gnss 但丢 fix 时降级为「GNSS 未定位」', () {
    String summarize(Object? fix, String locale) => formatDeviceGatewayStatusSummary(
      <String, dynamic>{
        'station': <String, dynamic>{
          'lat_deg': 45.0,
          'lon_deg': 120.0,
          'source_kind': 'gnss',
        },
        'sdr': <String, dynamic>{'connected': true, 'stalled': false},
        'gnss': <String, dynamic>{
          'connected': true,
          if (fix != null) 'fix': fix,
        },
        'missing': <Object?>[],
      },
      lookupAppLocalizations(Locale(locale)),
    );

    // 坐标是上一次定位留下的：不能继续读成「GNSS 定位」。
    expect(summarize(false, 'zh'), contains('45.00, 120.00 · GNSS 未定位'));
    expect(summarize(true, 'zh'), contains('45.00, 120.00 · GNSS 定位'));
    // 没报告 fix 时不额外加字，也不猜成已定位。
    expect(summarize(null, 'zh'), contains('45.00, 120.00 · GNSS 定位'));
    expect(summarize(false, 'en'), contains('GNSS, no fix'));
    expect(summarize(false, 'ja'), contains('GNSS 未測位'));
  });

  testWidgets('手动读取返回 401 时清凭据并显示鉴权失效', (tester) async {
    tester.view.physicalSize = const Size(420, 5200);
    tester.view.devicePixelRatio = 1.0;
    addTearDown(tester.view.reset);
    final SettingsService settings = SettingsService(
      kv: _MemKv(),
      secure: _MemSecure(),
    );
    await settings.load();
    settings.controlHubHost = '192.168.1.20';
    settings.deviceGatewayToken = 'tok-old';
    settings.deviceGatewayDeviceId = 'dev-old';
    var requests = 0;
    final RadioController radio = RadioController();
    addTearDown(radio.dispose);

    await tester.pumpWidget(
      _wrapSettings(
        SettingsPage(
          settings: settings,
          radio: radio,
          gatewayClientBuilder: (String host, int port) => DeviceGatewayClient(
            host: host,
            port: port,
            transport:
                (
                  Uri url,
                  String method,
                  Map<String, String> headers,
                  String? body,
                ) async {
                  requests += 1;
                  return const GatewayHttpResponse(401, '{"reason":"expired"}');
                },
          ),
        ),
      ),
    );
    await tester.pump();
    await tester.tap(find.widgetWithText(OutlinedButton, '刷新名册'));
    await tester.pumpAndSettle();

    expect(requests, 1);
    expect(settings.deviceGatewayAuthorizationInvalid, isTrue);
    expect(settings.deviceGatewayToken, isEmpty);
    expect(settings.deviceGatewayDeviceId, isEmpty);
    expect(find.text('鉴权失效，请重新配对'), findsOneWidget);
    expect(find.text('未配对'), findsNothing);
  });

  testWidgets('配对接口 401 不清除现有有效凭据', (tester) async {
    tester.view.physicalSize = const Size(420, 5200);
    tester.view.devicePixelRatio = 1.0;
    addTearDown(tester.view.reset);
    final SettingsService settings = SettingsService(
      kv: _MemKv(),
      secure: _MemSecure(),
    );
    await settings.load();
    settings.controlHubHost = '192.168.1.20';
    settings.deviceGatewayToken = 'tok-valid';
    settings.deviceGatewayDeviceId = 'dev-valid';
    final RadioController radio = RadioController();
    addTearDown(radio.dispose);

    await tester.pumpWidget(
      _wrapSettings(
        SettingsPage(
          settings: settings,
          radio: radio,
          gatewayClientBuilder: (String host, int port) => DeviceGatewayClient(
            host: host,
            port: port,
            transport:
                (
                  Uri url,
                  String method,
                  Map<String, String> headers,
                  String? body,
                ) async => const GatewayHttpResponse(
                  401,
                  '{"reason":"pairing code invalid"}',
                ),
          ),
        ),
      ),
    );
    await tester.pump();
    await tester.enterText(_fieldByLabel('设备名'), '手机A');
    await tester.pump();
    await tester.enterText(_fieldByLabel('配对码'), '123456');
    await tester.pump();
    await tester.tap(find.widgetWithText(FilledButton, '配对'));
    await tester.pumpAndSettle();

    expect(settings.deviceGatewayToken, 'tok-valid');
    expect(settings.deviceGatewayDeviceId, 'dev-valid');
    expect(settings.deviceGatewayAuthorizationInvalid, isFalse);
    expect(find.textContaining('pairing code invalid'), findsOneWidget);
  });

  testWidgets('配对期间切换端点，迟到回执不能写入新端点凭据', (tester) async {
    tester.view.physicalSize = const Size(420, 5200);
    tester.view.devicePixelRatio = 1.0;
    addTearDown(tester.view.reset);
    final SettingsService settings = SettingsService(
      kv: _MemKv(),
      secure: _MemSecure(),
    );
    await settings.load();
    settings.controlHubHost = '192.168.1.20';
    settings.controlHubHost = '192.168.1.20';
    settings.deviceGatewayToken = 'tok-old';
    settings.deviceGatewayDeviceId = 'dev-old';
    final Completer<GatewayHttpResponse> pending =
        Completer<GatewayHttpResponse>();
    final RadioController radio = RadioController();
    addTearDown(radio.dispose);

    await tester.pumpWidget(
      _wrapSettings(
        SettingsPage(
          settings: settings,
          radio: radio,
          gatewayClientBuilder: (String host, int port) => DeviceGatewayClient(
            host: host,
            port: port,
            transport: (_, _, _, _) => pending.future,
          ),
        ),
      ),
    );
    await tester.pump();
    await tester.enterText(_fieldByLabel('设备名'), '手机A');
    await tester.enterText(_fieldByLabel('配对码'), '123456');
    await tester.tap(find.widgetWithText(FilledButton, '配对'));
    await tester.pump();

    settings.controlHubHost = '192.168.1.21';
    await tester.pump();
    pending.complete(
      const GatewayHttpResponse(
        200,
        '{"token":"tok-from-A","device":{"id":"dev-A"}}',
      ),
    );
    await tester.pumpAndSettle();

    expect(settings.deviceGatewayToken, 'tok-old');
    expect(settings.deviceGatewayDeviceId, 'dev-old');
  });

  testWidgets('手动请求的迟到 401 不清除重配后的新凭据', (tester) async {
    tester.view.physicalSize = const Size(420, 5200);
    tester.view.devicePixelRatio = 1.0;
    addTearDown(tester.view.reset);
    final SettingsService settings = SettingsService(
      kv: _MemKv(),
      secure: _MemSecure(),
    );
    await settings.load();
    settings.controlHubHost = '192.168.1.20';
    settings.deviceGatewayToken = 'tok-old';
    settings.deviceGatewayDeviceId = 'dev-old';
    final Completer<GatewayHttpResponse> pending =
        Completer<GatewayHttpResponse>();
    final RadioController radio = RadioController();
    addTearDown(radio.dispose);

    await tester.pumpWidget(
      _wrapSettings(
        SettingsPage(
          settings: settings,
          radio: radio,
          gatewayClientBuilder: (String host, int port) => DeviceGatewayClient(
            host: host,
            port: port,
            transport:
                (
                  Uri url,
                  String method,
                  Map<String, String> headers,
                  String? body,
                ) async {
                  if (url.path == '/roster') return pending.future;
                  return const GatewayHttpResponse(200, '{}');
                },
          ),
        ),
      ),
    );
    await tester.pump();
    await tester.tap(find.widgetWithText(OutlinedButton, '刷新名册'));
    await tester.pump();
    settings.deviceGatewayToken = 'tok-new';
    settings.deviceGatewayDeviceId = 'dev-new';
    await tester.pump();
    pending.complete(const GatewayHttpResponse(401, '{"reason":"expired"}'));
    await tester.pumpAndSettle();

    expect(settings.deviceGatewayToken, 'tok-new');
    expect(settings.deviceGatewayDeviceId, 'dev-new');
    expect(settings.deviceGatewayAuthorizationInvalid, isFalse);
  });

  testWidgets('挂起名册请求在端点变化后迟到成功不覆盖新端点且不清 busy', (tester) async {
    tester.view.physicalSize = const Size(420, 5200);
    tester.view.devicePixelRatio = 1.0;
    addTearDown(tester.view.reset);
    final SettingsService settings = SettingsService(
      kv: _MemKv(),
      secure: _MemSecure(),
    );
    await settings.load();
    settings.controlHubHost = '192.168.1.20';
    settings.controlHubHost = '192.168.1.20';
    settings.deviceGatewayPort = 8771;
    settings.deviceGatewayToken = 'tok-A';
    final Completer<GatewayHttpResponse> oldResponse =
        Completer<GatewayHttpResponse>();
    final Completer<GatewayHttpResponse> newResponse =
        Completer<GatewayHttpResponse>();
    final List<({String host, int port, String? authorization})> requests =
        <({String host, int port, String? authorization})>[];
    final RadioController radio = RadioController();
    addTearDown(radio.dispose);

    await tester.pumpWidget(
      _wrapSettings(
        SettingsPage(
          settings: settings,
          radio: radio,
          gatewayClientBuilder: (String host, int port) => DeviceGatewayClient(
            host: host,
            port: port,
            transport:
                (
                  Uri url,
                  String method,
                  Map<String, String> headers,
                  String? body,
                ) {
                  requests.add((
                    host: url.host,
                    port: url.port,
                    authorization: headers['Authorization'],
                  ));
                  return url.host == '192.168.1.20' && url.port == 8771
                      ? oldResponse.future
                      : newResponse.future;
                },
          ),
        ),
      ),
    );
    await tester.pump();

    await tester.tap(find.widgetWithText(OutlinedButton, '刷新名册'));
    await tester.pump();
    expect(requests, <({String host, int port, String? authorization})>[
      (host: '192.168.1.20', port: 8771, authorization: 'Bearer tok-A'),
    ]);

    settings.controlHubHost = '192.168.1.21';
    settings.deviceGatewayPort = 9001;
    await tester.pump();
    expect(
      tester
          .widget<OutlinedButton>(find.widgetWithText(OutlinedButton, '刷新名册'))
          .onPressed,
      isNotNull,
      reason: '端点变化必须释放旧请求占用的 busy',
    );

    await tester.tap(find.widgetWithText(OutlinedButton, '刷新名册'));
    await tester.pump();
    expect(requests, <({String host, int port, String? authorization})>[
      (host: '192.168.1.20', port: 8771, authorization: 'Bearer tok-A'),
      (host: '192.168.1.21', port: 9001, authorization: 'Bearer tok-A'),
    ]);

    oldResponse.complete(
      const GatewayHttpResponse(200, _FakeGateway._rosterJson),
    );
    await tester.pumpAndSettle();
    expect(find.textContaining('名册（'), findsNothing);
    expect(
      tester
          .widget<OutlinedButton>(find.widgetWithText(OutlinedButton, '刷新名册'))
          .onPressed,
      isNull,
      reason: '旧请求 finally 不得清掉新请求的 busy',
    );

    newResponse.complete(
      const GatewayHttpResponse(200, _FakeGateway._rosterJsonB),
    );
    await tester.pumpAndSettle();
    expect(find.text('名册（1 台）：镜头（视觉初指向） · 手机C'), findsOneWidget);
    expect(
      tester
          .widget<OutlinedButton>(find.widgetWithText(OutlinedButton, '刷新名册'))
          .onPressed,
      isNotNull,
    );
  });

  testWidgets('挂起名册请求在解除配对后迟到成功不得回填名册', (tester) async {
    tester.view.physicalSize = const Size(420, 5200);
    tester.view.devicePixelRatio = 1.0;
    addTearDown(tester.view.reset);
    final SettingsService settings = SettingsService(
      kv: _MemKv(),
      secure: _MemSecure(),
    );
    await settings.load();
    settings.controlHubHost = '192.168.1.20';
    settings.deviceGatewayToken = 'tok-old';
    final Completer<GatewayHttpResponse> pending =
        Completer<GatewayHttpResponse>();
    final RadioController radio = RadioController();
    addTearDown(radio.dispose);

    await tester.pumpWidget(
      _wrapSettings(
        SettingsPage(
          settings: settings,
          radio: radio,
          gatewayClientBuilder: (String host, int port) => DeviceGatewayClient(
            host: host,
            port: port,
            transport: (_, _, _, _) => pending.future,
          ),
        ),
      ),
    );
    await tester.pump();

    await tester.tap(find.widgetWithText(OutlinedButton, '刷新名册'));
    await tester.pump();
    expect(
      tester
          .widget<OutlinedButton>(find.widgetWithText(OutlinedButton, '刷新名册'))
          .onPressed,
      isNull,
    );

    await tester.tap(find.widgetWithText(TextButton, '解除配对'));
    await tester.pumpAndSettle();
    expect(settings.deviceGatewayToken, isEmpty);
    expect(find.text('未配对'), findsOneWidget);

    pending.complete(const GatewayHttpResponse(200, _FakeGateway._rosterJson));
    await tester.pumpAndSettle();
    expect(settings.deviceGatewayToken, isEmpty);
    expect(find.text('未配对'), findsOneWidget);
    expect(find.textContaining('名册（'), findsNothing);
    expect(tester.takeException(), isNull);
  });

  testWidgets('挂起名册请求的迟到 401 不影响变更后的端点凭据', (tester) async {
    tester.view.physicalSize = const Size(420, 5200);
    tester.view.devicePixelRatio = 1.0;
    addTearDown(tester.view.reset);
    final SettingsService settings = SettingsService(
      kv: _MemKv(),
      secure: _MemSecure(),
    );
    await settings.load();
    settings.controlHubHost = '192.168.1.20';
    settings.controlHubHost = '192.168.1.20';
    settings.deviceGatewayPort = 8771;
    settings.deviceGatewayToken = 'tok-A';
    final Completer<GatewayHttpResponse> pending =
        Completer<GatewayHttpResponse>();
    final RadioController radio = RadioController();
    addTearDown(radio.dispose);

    await tester.pumpWidget(
      _wrapSettings(
        SettingsPage(
          settings: settings,
          radio: radio,
          gatewayClientBuilder: (String host, int port) => DeviceGatewayClient(
            host: host,
            port: port,
            transport: (_, _, _, _) => pending.future,
          ),
        ),
      ),
    );
    await tester.pump();

    await tester.tap(find.widgetWithText(OutlinedButton, '刷新名册'));
    await tester.pump();
    settings.controlHubHost = '192.168.1.21';
    settings.deviceGatewayPort = 9001;
    await tester.pump();

    pending.complete(const GatewayHttpResponse(401, '{"reason":"expired"}'));
    await tester.pumpAndSettle();
    expect(settings.deviceGatewayToken, 'tok-A');
    expect(settings.deviceGatewayAuthorizationInvalid, isFalse);
    expect(find.text('配对失败：expired'), findsNothing);
  });

  testWidgets('配对 → 全景 → 解除配对：全链路离线可走通', (tester) async {
    tester.view.physicalSize = const Size(420, 5200);
    tester.view.devicePixelRatio = 1.0;
    addTearDown(tester.view.reset);

    final _MemKv kv = _MemKv();
    final _MemSecure secure = _MemSecure();
    final SettingsService settings = SettingsService(kv: kv, secure: secure);
    await settings.load();
    settings.controlHubHost = '192.168.1.20';

    final _FakeGateway fake = _FakeGateway();
    await tester.pumpWidget(
      _wrapSettings(
        SettingsPage(
          settings: settings,
          radio: RadioController(),
          gatewayClientBuilder: (String host, int port) =>
              DeviceGatewayClient(host: host, port: port, transport: fake.call),
        ),
      ),
    );
    await tester.pump();

    // 未配对态。
    expect(find.text('未配对'), findsOneWidget);

    // 设备名 + 配对码，点「配对」。
    await tester.enterText(_fieldByLabel('设备名'), '手机A');
    await tester.pump();
    expect(settings.deviceGatewayName, '手机A');

    await tester.enterText(_fieldByLabel('配对码'), '123456');
    await tester.tap(find.widgetWithText(FilledButton, '配对'));
    await tester.pumpAndSettle();

    // 配对请求只打 /pair，载荷带设备名/角色/配对码。
    expect(fake.paths.map((Uri u) => u.path), <String>['/pair']);
    expect(fake.postBodies.single['code'], '123456');
    expect(fake.postBodies.single['device_name'], '手机A');
    expect(fake.postBodies.single['role'], 'handheld');

    // token 只进安全存储；UI 变成已配对 + 角色标签。
    expect(secure.d['deviceGatewayToken'], 'tok-1');
    expect(kv.d.containsKey('deviceGatewayToken'), isFalse);
    expect(settings.deviceGatewayDeviceId, 'dev-handheld');
    expect(settings.deviceGatewayRole, 'handheld');
    expect(settings.deviceGatewayName, '手机A');
    expect(settings.deviceGatewayPairingConfirmed, isTrue);
    expect(kv.d['deviceGatewayRoleConfirmed'], isTrue);
    expect(find.text('未配对'), findsNothing);
    expect(find.text('已配对 · 手持（只读）'), findsOneWidget);

    // 读取全景：摘要包含站址、太阳高度与缺项（不猜、不补）。
    await tester.tap(find.widgetWithText(OutlinedButton, '读取全景'));
    await tester.pumpAndSettle();
    expect(fake.paths.map((Uri u) => u.path), <String>['/pair', '/panorama']);
    expect(
      find.text(
        '站址 40.50, -100.25 · 太阳高度 -18.4° · 天气 未知 · '
        '空间天气 不完整（F10.7 124.0 · SSN 45.7 · X 射线 B） · '
        '观星指数 未知 · 缺项 weather.cloud_cover_pct, space_weather.kp',
      ),
      findsOneWidget,
    );

    // 刷新名册：只显示角色/名字，不显示任何凭据。
    await tester.tap(find.widgetWithText(OutlinedButton, '刷新名册'));
    await tester.pumpAndSettle();
    expect(fake.paths.map((Uri u) => u.path), <String>[
      '/pair',
      '/panorama',
      '/roster',
    ]);
    expect(find.text('名册（2 台）：镜头（视觉初指向） · 手机A，目镜（认星） · 手机B'), findsOneWidget);
    expect(find.textContaining('tok-1'), findsNothing);

    // 读取桌面状态：站址/SDR 配置/缺项如实展示（不缺就不编）。
    await tester.tap(find.widgetWithText(OutlinedButton, '读取桌面状态'));
    await tester.pumpAndSettle();
    expect(fake.paths.map((Uri u) => u.path), <String>[
      '/pair',
      '/panorama',
      '/roster',
      '/status',
      '/status',
    ]);
    expect(find.text(_legacyStatusSummary), findsOneWidget);

    // 读取过境：只列前 3 条，时间按 UTC，仰角取整。
    await tester.tap(find.widgetWithText(OutlinedButton, '读取过境'));
    await tester.pumpAndSettle();
    expect(fake.paths.map((Uri u) => u.path), <String>[
      '/pair',
      '/panorama',
      '/roster',
      '/status',
      '/status',
      '/passes',
    ]);
    expect(
      find.text(
        '过境（5 次）：NOAA 19 12:34Z 峰值 48°，ISS 13:02Z 峰值 23° … · '
        '未来 24 小时 · 仰角 ≥10° · TLE 距今 2.5 小时',
      ),
      findsOneWidget,
    );

    // 读取频谱快照：单帧只读、非实时；功率是相对量，非有限 bin 如实标出。
    await tester.tap(find.widgetWithText(OutlinedButton, '读取频谱快照'));
    await tester.pumpAndSettle();
    expect(fake.paths.map((Uri u) => u.path), <String>[
      '/pair',
      '/panorama',
      '/roster',
      '/status',
      '/status',
      '/passes',
      '/spectrum',
    ]);
    expect(
      find.text(
        '频谱（只读·非实时）：中心 100.000 MHz · 采样 2.40 MHz · '
        '512 bin · 峰值 100.125 MHz / -20.5 dB · 噪声底 -70.0 dB · '
        '帧龄 0.4 s · 1 个 bin 非有限',
      ),
      findsOneWidget,
    );

    // 读取融合：有效时显示加权位姿/精度/来源；不可用时只转述原因。
    await tester.tap(find.widgetWithText(OutlinedButton, '读取融合'));
    await tester.pumpAndSettle();
    expect(fake.paths.map((Uri u) => u.path), <String>[
      '/pair',
      '/panorama',
      '/roster',
      '/status',
      '/status',
      '/passes',
      '/spectrum',
      '/fuse',
    ]);
    expect(
      find.text(
        '融合（2 条 · fused）：方位 77.6° · 高度 0.9° · '
        '精度 ±0.62° · 来源 dev-a, dev-b',
      ),
      findsOneWidget,
    );

    // 解除配对：token 清空，回到未配对态。
    await tester.tap(find.widgetWithText(TextButton, '解除配对'));
    await tester.pumpAndSettle();
    expect(secure.d.containsKey('deviceGatewayToken'), isFalse);
    expect(settings.deviceGatewayToken, '');
    expect(settings.deviceGatewayPairingConfirmed, isFalse);
    expect(kv.d.containsKey('deviceGatewayRoleConfirmed'), isFalse);
    expect(find.text('未配对'), findsOneWidget);
    expect(find.text('已配对 · 手持（只读）'), findsNothing);
  });

  testWidgets('配对成功后无需手动操作即可自动刷新桌面状态', (tester) async {
    tester.view.physicalSize = const Size(420, 5200);
    tester.view.devicePixelRatio = 1.0;
    addTearDown(tester.view.reset);

    final SettingsService settings = SettingsService(
      kv: _MemKv(),
      secure: _MemSecure(),
    );
    await settings.load();
    settings.controlHubHost = '192.168.1.20';
    final _FakeGateway fake = _FakeGateway();
    await tester.pumpWidget(
      _wrapSettings(
        SettingsPage(
          settings: settings,
          radio: RadioController(),
          gatewayClientBuilder: (String host, int port) =>
              DeviceGatewayClient(host: host, port: port, transport: fake.call),
        ),
      ),
    );
    await tester.pump();

    await tester.enterText(_fieldByLabel('设备名'), '手机A');
    await tester.enterText(_fieldByLabel('配对码'), '123456');
    await tester.tap(find.widgetWithText(FilledButton, '配对'));
    await tester.pumpAndSettle();
    expect(fake.paths.map((Uri u) => u.path), <String>['/pair']);

    await tester.pump(const Duration(seconds: 3));
    await tester.pump();
    expect(fake.paths.map((Uri u) => u.path), <String>['/pair', '/status']);
    expect(find.text(_legacyStatusSummary), findsOneWidget);
  });

  test('端点或凭据变化后，旧回执不能覆盖新端点快照', () async {
    final SettingsService settings = SettingsService(
      kv: _MemKv(),
      secure: _MemSecure(),
    );
    await settings.load();
    settings.controlHubHost = '192.168.1.20';
    settings.deviceGatewayToken = 'tok-1';

    final Completer<GatewayHttpResponse> oldResponse =
        Completer<GatewayHttpResponse>();
    final Completer<GatewayHttpResponse> newResponse =
        Completer<GatewayHttpResponse>();
    final List<({String host, int port, String? authorization})> requests =
        <({String host, int port, String? authorization})>[];
    final DeviceGatewayStatusController controller =
        DeviceGatewayStatusController(
          settings: settings,
          clock: () => DateTime.utc(2026, 11, 24, 12, 34, 56),
          clientBuilder: (String host, int port) => DeviceGatewayClient(
            host: host,
            port: port,
            transport:
                (
                  Uri url,
                  String method,
                  Map<String, String> headers,
                  String? body,
                ) {
                  requests.add((
                    host: url.host,
                    port: url.port,
                    authorization: headers['Authorization'],
                  ));
                  return url.port == 8771
                      ? oldResponse.future
                      : newResponse.future;
                },
          ),
        );
    addTearDown(controller.dispose);

    final Future<void> oldRefresh = controller.refresh();
    settings.deviceGatewayPort = 9001;
    settings.deviceGatewayToken = 'tok-2';
    final Future<void> newRefresh = controller.refresh();

    newResponse.complete(
      const GatewayHttpResponse(
        200,
        '{"schema":"mbdsdr.desktop-status/1","authority":"desktop",'
        '"at_utc":"2026-11-24T12:34:56Z","station":null,'
        '"sdr":{"connected":false},"gnss":{"connected":false,"fix":false},'
        '"missing":[]}',
      ),
    );
    await newRefresh;
    expect(controller.summary, 'SDR 离线 · GNSS 离线');
    expect(controller.stale, isFalse);

    oldResponse.complete(
      const GatewayHttpResponse(
        200,
        '{"schema":"mbdsdr.desktop-status/1","authority":"desktop",'
        '"at_utc":"2026-11-24T12:34:56Z","station":null,'
        '"sdr":{"connected":true},"gnss":{"connected":true,"fix":true},'
        '"missing":[]}',
      ),
    );
    await oldRefresh;
    expect(controller.summary, 'SDR 离线 · GNSS 离线');
    expect(controller.stale, isFalse);
    expect(requests.map((r) => r.port), <int>[8771, 9001]);
    expect(requests.map((r) => r.authorization), <String?>[
      'Bearer tok-1',
      'Bearer tok-2',
    ]);
    expect(controller.summary!.contains('tok-'), isFalse);
  });

  test('自动失败且无旧快照时保留空摘要，只标记 stale', () async {
    final SettingsService settings = SettingsService(
      kv: _MemKv(),
      secure: _MemSecure(),
    );
    await settings.load();
    settings.controlHubHost = '192.168.1.20';
    settings.deviceGatewayToken = 'tok-1';
    final DeviceGatewayStatusController controller =
        DeviceGatewayStatusController(
          settings: settings,
          clock: () => DateTime.utc(2026, 11, 24, 12, 34, 56),
          clientBuilder: (String host, int port) => DeviceGatewayClient(
            host: host,
            port: port,
            transport:
                (
                  Uri url,
                  String method,
                  Map<String, String> headers,
                  String? body,
                ) async => const GatewayHttpResponse(
                  503,
                  '{"reason":"status_unavailable"}',
                ),
          ),
        );
    addTearDown(controller.dispose);

    await controller.refresh(automatic: true);
    expect(controller.rawStatus, isNull);
    expect(controller.summary, isNull);
    expect(controller.stale, isTrue);
    expect(controller.lastError, isNull);
    expect(controller.busy, isFalse);
  });

  testWidgets('自动刷新在 busy 时跳过，dispose 后取消且晚回执不更新', (tester) async {
    tester.view.physicalSize = const Size(420, 5200);
    tester.view.devicePixelRatio = 1.0;
    addTearDown(tester.view.reset);

    final SettingsService settings = SettingsService(
      kv: _MemKv(),
      secure: _MemSecure(),
    );
    await settings.load();
    settings.controlHubHost = '192.168.1.20';
    settings.deviceGatewayToken = 'tok-1';
    final Completer<GatewayHttpResponse> pending =
        Completer<GatewayHttpResponse>();
    final List<String> paths = <String>[];

    await tester.pumpWidget(
      _wrapSettings(
        SettingsPage(
          settings: settings,
          radio: RadioController(),
          gatewayClientBuilder: (String host, int port) => DeviceGatewayClient(
            host: host,
            port: port,
            transport:
                (
                  Uri url,
                  String method,
                  Map<String, String> headers,
                  String? payload,
                ) {
                  paths.add(url.path);
                  return pending.future;
                },
          ),
        ),
      ),
    );
    await tester.pump();

    await tester.tap(find.widgetWithText(OutlinedButton, '读取桌面状态'));
    await tester.pump();
    expect(paths, <String>['/status']);
    expect(
      tester
          .widget<OutlinedButton>(find.widgetWithText(OutlinedButton, '读取桌面状态'))
          .onPressed,
      isNull,
      reason: '共享 controller 刷新期间按钮必须禁用',
    );
    await tester.pump(const Duration(seconds: 3));
    expect(paths, <String>['/status']);

    await tester.pumpWidget(_wrap(const SizedBox.shrink()));
    pending.complete(
      const GatewayHttpResponse(200, _FakeGateway._liveStatusJson),
    );
    await tester.pump();
    await tester.pump(const Duration(seconds: 6));
    expect(paths, <String>['/status']);
    expect(tester.takeException(), isNull);
  });

  testWidgets('缺少桌面主机时自动刷新不发请求也不弹错误', (tester) async {
    tester.view.physicalSize = const Size(420, 5200);
    tester.view.devicePixelRatio = 1.0;
    addTearDown(tester.view.reset);

    final SettingsService settings = SettingsService(
      kv: _MemKv(),
      secure: _MemSecure(),
    );
    await settings.load();
    settings.controlHubHost = '192.168.1.20';
    settings.controlHubHost = '';
    settings.deviceGatewayToken = 'tok-1';
    final List<String> paths = <String>[];

    await tester.pumpWidget(
      _wrapSettings(
        SettingsPage(
          settings: settings,
          radio: RadioController(),
          gatewayClientBuilder: (String host, int port) => DeviceGatewayClient(
            host: host,
            port: port,
            transport:
                (
                  Uri url,
                  String method,
                  Map<String, String> headers,
                  String? payload,
                ) async {
                  paths.add(url.path);
                  return const GatewayHttpResponse(
                    200,
                    _FakeGateway._liveStatusJson,
                  );
                },
          ),
        ),
      ),
    );
    await tester.pump();
    await tester.pump(const Duration(seconds: 3));
    expect(paths, isEmpty);
    expect(find.byType(SnackBar), findsNothing);
  });

  testWidgets('错码/缺名本地拦截，一个请求都不发', (tester) async {
    tester.view.physicalSize = const Size(420, 5200);
    tester.view.devicePixelRatio = 1.0;
    addTearDown(tester.view.reset);

    final SettingsService settings = SettingsService(
      kv: _MemKv(),
      secure: _MemSecure(),
    );
    await settings.load();
    settings.controlHubHost = '192.168.1.20';
    final _FakeGateway fake = _FakeGateway();

    await tester.pumpWidget(
      _wrapSettings(
        SettingsPage(
          settings: settings,
          radio: RadioController(),
          gatewayClientBuilder: (String host, int port) =>
              DeviceGatewayClient(host: host, port: port, transport: fake.call),
        ),
      ),
    );
    await tester.pump();

    // 缺设备名。
    await tester.enterText(_fieldByLabel('配对码'), '123456');
    await tester.tap(find.widgetWithText(FilledButton, '配对'));
    await tester.pumpAndSettle();
    expect(find.text('请先填写设备名'), findsOneWidget);
    expect(fake.paths, isEmpty);

    // 让第一条 SnackBar 走完（默认 4s），否则第二条排队不显示。
    await tester.pump(const Duration(seconds: 5));
    await tester.pumpAndSettle();

    // 设备名有了，配对码不足 6 位。
    await tester.enterText(_fieldByLabel('设备名'), '手机B');
    await tester.enterText(_fieldByLabel('配对码'), '12');
    await tester.tap(find.widgetWithText(FilledButton, '配对'));
    await tester.pumpAndSettle();
    expect(find.text('配对码应为 6 位数字'), findsOneWidget);
    expect(fake.paths, isEmpty);
    expect(settings.deviceGatewayPaired, isFalse);
  });

  testWidgets('桌面状态缺项如实展示；503 报错不编摘要', (tester) async {
    tester.view.physicalSize = const Size(420, 5200);
    tester.view.devicePixelRatio = 1.0;
    addTearDown(tester.view.reset);

    final SettingsService settings = SettingsService(
      kv: _MemKv(),
      secure: _MemSecure(),
    );
    await settings.load();
    settings.controlHubHost = '192.168.1.20';
    settings.deviceGatewayToken = 'tok-1';

    final List<String> paths = <String>[];
    int status = 200;
    String body =
        '{"schema":"mbdsdr.desktop-status/1","authority":"desktop",'
        '"at_utc":"2026-11-24T12:34:56Z","station":null,"sdr":null,'
        '"gnss":null,"missing":["station","sdr"]}';

    await tester.pumpWidget(
      _wrapSettings(
        SettingsPage(
          settings: settings,
          radio: RadioController(),
          gatewayClientBuilder: (String host, int port) => DeviceGatewayClient(
            host: host,
            port: port,
            transport:
                (
                  Uri url,
                  String method,
                  Map<String, String> headers,
                  String? payload,
                ) async {
                  paths.add(url.path);
                  return GatewayHttpResponse(status, body);
                },
          ),
        ),
      ),
    );
    await tester.pump();

    await tester.tap(find.widgetWithText(OutlinedButton, '读取桌面状态'));
    await tester.pumpAndSettle();
    expect(paths, <String>['/status']);
    expect(
      find.text('站址 — · SDR — · GNSS — · 缺项 station, sdr'),
      findsOneWidget,
    );

    // 权威端没接状态提供者：如实报原因，不把旧摘要当新结果。
    status = 503;
    body = '{"error":"status_unavailable","reason":"权威端尚未接入状态提供者"}';
    await tester.tap(find.widgetWithText(OutlinedButton, '读取桌面状态'));
    await tester.pumpAndSettle();
    expect(find.text('读取桌面状态失败：权威端尚未接入状态提供者'), findsOneWidget);
  });

  testWidgets('桌面实时状态显示 SDR 停顿与 GNSS fix，不输出 GNSS 坐标', (tester) async {
    tester.view.physicalSize = const Size(420, 5200);
    tester.view.devicePixelRatio = 1.0;
    addTearDown(tester.view.reset);

    final SettingsService settings = SettingsService(
      kv: _MemKv(),
      secure: _MemSecure(),
    );
    await settings.load();
    settings.controlHubHost = '192.168.1.20';
    settings.deviceGatewayToken = 'tok-1';

    await tester.pumpWidget(
      _wrapSettings(
        SettingsPage(
          settings: settings,
          radio: RadioController(),
          gatewayClientBuilder: (String host, int port) => DeviceGatewayClient(
            host: host,
            port: port,
            transport:
                (
                  Uri url,
                  String method,
                  Map<String, String> headers,
                  String? payload,
                ) async => const GatewayHttpResponse(
                  200,
                  _FakeGateway._liveStatusJson,
                ),
          ),
        ),
      ),
    );
    await tester.pump();

    await tester.tap(find.widgetWithText(OutlinedButton, '读取桌面状态'));
    await tester.pumpAndSettle();
    expect(find.text(_liveStatusSummary), findsOneWidget);
    expect(find.textContaining('lat_deg'), findsNothing);
    expect(find.textContaining('lon_deg'), findsNothing);
    expect(find.textContaining('alt_m'), findsNothing);
  });

  testWidgets('离线 SDR 显示重连延迟，GNSS 等待 fix 且缺失值不伪造', (tester) async {
    tester.view.physicalSize = const Size(420, 5200);
    tester.view.devicePixelRatio = 1.0;
    addTearDown(tester.view.reset);

    final SettingsService settings = SettingsService(
      kv: _MemKv(),
      secure: _MemSecure(),
    );
    await settings.load();
    settings.controlHubHost = '192.168.1.20';
    settings.deviceGatewayToken = 'tok-1';

    await tester.pumpWidget(
      _wrapSettings(
        SettingsPage(
          settings: settings,
          radio: RadioController(),
          gatewayClientBuilder: (String host, int port) => DeviceGatewayClient(
            host: host,
            port: port,
            transport:
                (
                  Uri url,
                  String method,
                  Map<String, String> headers,
                  String? payload,
                ) async => const GatewayHttpResponse(
                  200,
                  '{"schema":"mbdsdr.desktop-status/1","authority":"desktop",'
                  '"at_utc":"2026-11-24T12:34:56Z","station":null,'
                  '"sdr":{"connected":false,"device":null,"stalled":false,'
                  '"last_read_reason":"device missing","last_update_utc":null,'
                  '"reconnect":{"enabled":true,"attempts":3,"max_attempts":4,'
                  '"next_retry_in_s":2.5,"last_error":"device missing",'
                  '"stopped_reason":"","source":"live"},'
                  '"reason":"device missing","rtl_tcp":{"host":"127.0.0.1","port":1234},'
                  '"lease_active":false},'
                  '"gnss":{"connected":true,"port":null,"fix":false,'
                  '"satellites":null,"hdop":null,"antenna":"",'
                  '"last_update_utc":null,"time_source":"","precision":null,'
                  '"site_source":"","reason":""},"missing":[]}',
                ),
          ),
        ),
      ),
    );
    await tester.pump();

    await tester.tap(find.widgetWithText(OutlinedButton, '读取桌面状态'));
    await tester.pumpAndSettle();
    expect(
      find.text(
        '站址 — · SDR 离线 · 设备 — · rtl_tcp 127.0.0.1:1234 · '
        '自动重连 3/4 · 2.5 s 后重试 · 最近错误 device missing · 更新 — · '
        '租约：空闲 · 原因 device missing · '
        'GNSS 在线·等待 fix · 端口 — · 卫星 — · HDOP — · 更新 — · 缺项 —',
      ),
      findsOneWidget,
    );
    expect(find.textContaining('fix 有效'), findsNothing);
    expect(find.textContaining('卫星 0'), findsNothing);
    expect(find.textContaining('HDOP 0'), findsNothing);
  });

  testWidgets('无限重连不显示成 0/0 上限', (tester) async {
    tester.view.physicalSize = const Size(420, 5200);
    tester.view.devicePixelRatio = 1.0;
    addTearDown(tester.view.reset);

    final SettingsService settings = SettingsService(
      kv: _MemKv(),
      secure: _MemSecure(),
    );
    await settings.load();
    settings.controlHubHost = '192.168.1.20';
    settings.deviceGatewayToken = 'tok-1';

    await tester.pumpWidget(
      _wrapSettings(
        SettingsPage(
          settings: settings,
          radio: RadioController(),
          gatewayClientBuilder: (String host, int port) => DeviceGatewayClient(
            host: host,
            port: port,
            transport:
                (
                  Uri url,
                  String method,
                  Map<String, String> headers,
                  String? payload,
                ) async => const GatewayHttpResponse(
                  200,
                  '{"schema":"mbdsdr.desktop-status/1","authority":"desktop",'
                  '"at_utc":"2026-11-24T12:34:56Z","station":null,'
                  '"sdr":{"connected":false,'
                  '"reconnect":{"enabled":true,"attempts":3,"max_attempts":0,'
                  '"next_retry_in_s":4.0},"reason":"device missing"},'
                  '"gnss":null,"missing":[]}',
                ),
          ),
        ),
      ),
    );
    await tester.pump();

    await tester.tap(find.widgetWithText(OutlinedButton, '读取桌面状态'));
    await tester.pumpAndSettle();
    expect(find.textContaining('自动重连第 3 次·持续重试'), findsOneWidget);
    expect(find.textContaining('4.0 s 后重试'), findsOneWidget);
    expect(find.textContaining('0/0'), findsNothing);
  });

  testWidgets('自动刷新失败保留旧摘要并标注未联网，恢复后清除标注', (tester) async {
    tester.view.physicalSize = const Size(420, 5200);
    tester.view.devicePixelRatio = 1.0;
    addTearDown(tester.view.reset);

    final SettingsService settings = SettingsService(
      kv: _MemKv(),
      secure: _MemSecure(),
    );
    await settings.load();
    settings.controlHubHost = '192.168.1.20';
    settings.deviceGatewayToken = 'tok-1';

    final List<String> paths = <String>[];
    int statusCode = 200;
    String body = _FakeGateway._liveStatusJson;
    await tester.pumpWidget(
      _wrapSettings(
        SettingsPage(
          settings: settings,
          radio: RadioController(),
          gatewayClientBuilder: (String host, int port) => DeviceGatewayClient(
            host: host,
            port: port,
            transport:
                (
                  Uri url,
                  String method,
                  Map<String, String> headers,
                  String? payload,
                ) async {
                  paths.add(url.path);
                  return GatewayHttpResponse(statusCode, body);
                },
          ),
        ),
      ),
    );
    await tester.pump();

    await tester.tap(find.widgetWithText(OutlinedButton, '读取桌面状态'));
    await tester.pumpAndSettle();
    expect(paths, <String>['/status']);
    expect(find.text(_liveStatusSummary), findsOneWidget);

    statusCode = 503;
    body = '{"error":"status_unavailable","reason":"网关暂时不可达"}';
    await tester.pump(const Duration(seconds: 3));
    await tester.pump();
    expect(paths, <String>['/status', '/status']);
    expect(find.text('未联网·上次结果 · $_liveStatusSummary'), findsOneWidget);
    expect(find.text('读取桌面状态失败：网关暂时不可达'), findsNothing);
    expect(find.byType(SnackBar), findsNothing);

    statusCode = 200;
    body = _FakeGateway._liveStatusJson;
    await tester.pump(const Duration(seconds: 3));
    await tester.pump();
    expect(paths, <String>['/status', '/status', '/status']);
    expect(find.text(_liveStatusSummary), findsOneWidget);
    expect(find.textContaining('未联网·上次结果'), findsNothing);
  });

  testWidgets('桌面状态显示他人持有 SDR 租约', (tester) async {
    tester.view.physicalSize = const Size(420, 5200);
    tester.view.devicePixelRatio = 1.0;
    addTearDown(tester.view.reset);

    final SettingsService settings = SettingsService(
      kv: _MemKv(),
      secure: _MemSecure(),
    );
    await settings.load();
    settings.controlHubHost = '192.168.1.20';
    settings.deviceGatewayToken = 'tok-1';

    await tester.pumpWidget(
      _wrapSettings(
        SettingsPage(
          settings: settings,
          radio: RadioController(),
          gatewayClientBuilder: (String host, int port) => DeviceGatewayClient(
            host: host,
            port: port,
            transport:
                (
                  Uri url,
                  String method,
                  Map<String, String> headers,
                  String? payload,
                ) async {
                  return const GatewayHttpResponse(
                    200,
                    '{"schema":"mbdsdr.desktop-status/1","authority":"desktop",'
                    '"at_utc":"2026-11-24T12:34:56Z","station":null,'
                    '"sdr":{"rtl_tcp":{"host":"127.0.0.1","port":1234},'
                    '"lease_active":true,"lease":{"name":"头显","role":"headset"}},'
                    '"gnss":null,"missing":["station"]}',
                  );
                },
          ),
        ),
      ),
    );
    await tester.pump();

    await tester.tap(find.widgetWithText(OutlinedButton, '读取桌面状态'));
    await tester.pumpAndSettle();
    expect(
      find.text(
        '站址 — · SDR — · 设备 — · rtl_tcp 127.0.0.1:1234 · 更新 — · '
        '租约：头显 占用 · GNSS — · 缺项 station',
      ),
      findsOneWidget,
    );
  });

  testWidgets('全景已知天气/空间天气与权威观星指数：按回执显示，不重算', (tester) async {
    tester.view.physicalSize = const Size(420, 5200);
    tester.view.devicePixelRatio = 1.0;
    addTearDown(tester.view.reset);

    final SettingsService settings = SettingsService(
      kv: _MemKv(),
      secure: _MemSecure(),
    );
    await settings.load();
    settings.controlHubHost = '192.168.1.20';
    settings.deviceGatewayToken = 'tok-1';

    await tester.pumpWidget(
      _wrapSettings(
        SettingsPage(
          settings: settings,
          radio: RadioController(),
          gatewayClientBuilder: (String host, int port) => DeviceGatewayClient(
            host: host,
            port: port,
            transport:
                (
                  Uri url,
                  String method,
                  Map<String, String> headers,
                  String? payload,
                ) async {
                  return const GatewayHttpResponse(
                    200,
                    '{"schema":"mbdsdr.sky-panorama/1",'
                    '"site":{"lat_deg":10.0,"lon_deg":20.0},'
                    '"sun":{"alt_deg":-20.1},'
                    '"weather":{"known":true,"cloud_cover_pct":12.0},'
                    '"space_weather":{"known":true,"kp":2,"f107":130.5,'
                    '"ssn":60.2,"xray_class":"C"},"missing":[],'
                    '"tonight":{"index":{"known":true,"score":88.0,'
                    '"level":"excellent","level_zh":"极佳",'
                    '"text":"云量 12%；月亮在地平线下"},'
                    '"astro":{"known":true,'
                    '"text":"视宁度 0.5–0.75″（越小越好）；透明度 0.85–1（单位：星等/大气质量）",'
                    '"at":"2026-11-23T12:00:00Z",'
                    '"source":"7Timer! ASTRO (GFS)"}}}',
                  );
                },
          ),
        ),
      ),
    );
    await tester.pump();

    await tester.tap(find.widgetWithText(OutlinedButton, '读取全景'));
    await tester.pumpAndSettle();
    expect(
      find.text(
        '站址 10.00, 20.00 · 太阳高度 -20.1° · 天气 云量 12% · '
        '空间天气 Kp 2 · F10.7 130.5 · SSN 60.2 · X 射线 C · '
        '观星指数 88.0 · 极佳 · 云量 12%；月亮在地平线下 · 缺项 — · '
        '天文天气 视宁度 0.5–0.75″（越小越好）；透明度 0.85–1'
        '（单位：星等/大气质量）（预报 2026-11-23T12:00:00Z，'
        '来源 7Timer! ASTRO (GFS)，非实测）',
      ),
      findsOneWidget,
    );
  });

  testWidgets('全景观星指数缺测或畸形：不猜分并保留权威端原因', (tester) async {
    tester.view.physicalSize = const Size(420, 5200);
    tester.view.devicePixelRatio = 1.0;
    addTearDown(tester.view.reset);

    final SettingsService settings = SettingsService(
      kv: _MemKv(),
      secure: _MemSecure(),
    );
    await settings.load();
    settings.controlHubHost = '192.168.1.20';
    settings.deviceGatewayToken = 'tok-1';
    String panorama =
        '{"site":{},"sun":{},"weather":{},"space_weather":{},'
        '"missing":["astro.seeing","astro.transparency"],'
        '"tonight":{"index":{"known":false,"score":99.0,'
        '"reason":"缺少云量实况，不给观星指数"},'
        '"astro":{"known":false,"reason":"7Timer 预报没有可用视宁度分档"}}}';

    await tester.pumpWidget(
      _wrapSettings(
        SettingsPage(
          settings: settings,
          radio: RadioController(),
          gatewayClientBuilder: (String host, int port) => DeviceGatewayClient(
            host: host,
            port: port,
            transport:
                (
                  Uri url,
                  String method,
                  Map<String, String> headers,
                  String? payload,
                ) async {
                  return GatewayHttpResponse(200, panorama);
                },
          ),
        ),
      ),
    );
    await tester.pump();

    await tester.tap(find.widgetWithText(OutlinedButton, '读取全景'));
    await tester.pumpAndSettle();
    expect(find.textContaining('观星指数 未知 · 缺少云量实况，不给观星指数'), findsOneWidget);
    expect(find.textContaining('视宁度/透明度 未知 · 7Timer 预报没有可用视宁度分档'), findsOneWidget);
    expect(find.textContaining('99.0'), findsNothing);

    panorama =
        '{"site":{},"sun":{},"weather":{},"space_weather":{},'
        '"missing":[],"tonight":{"index":{"known":true,"score":"bad",'
        '"level":"excellent"}}}';
    await tester.tap(find.widgetWithText(OutlinedButton, '读取全景'));
    await tester.pumpAndSettle();
    expect(find.textContaining('观星指数 未知'), findsOneWidget);
    expect(find.textContaining('bad'), findsNothing);

    panorama =
        '{"site":{},"sun":{},"weather":{},"space_weather":{},'
        '"missing":["astro.seeing","astro.transparency"],'
        '"tonight":{"astro":{"known":true,"text":99,"score":88.0}}}';
    await tester.tap(find.widgetWithText(OutlinedButton, '读取全景'));
    await tester.pumpAndSettle();
    expect(find.textContaining('视宁度/透明度 未知'), findsOneWidget);
    expect(find.textContaining('88.0'), findsNothing);

    panorama =
        '{"site":{},"sun":{},"weather":{},"space_weather":{},'
        '"missing":["astro.seeing","astro.transparency"],'
        '"tonight":{"astro":[]}}';
    await tester.tap(find.widgetWithText(OutlinedButton, '读取全景'));
    await tester.pumpAndSettle();
    expect(find.textContaining('视宁度/透明度 未知'), findsOneWidget);
  });

  testWidgets('频谱无帧 503：如实报原因，不编快照', (tester) async {
    tester.view.physicalSize = const Size(420, 5200);
    tester.view.devicePixelRatio = 1.0;
    addTearDown(tester.view.reset);

    final SettingsService settings = SettingsService(
      kv: _MemKv(),
      secure: _MemSecure(),
    );
    await settings.load();
    settings.controlHubHost = '192.168.1.20';
    settings.deviceGatewayToken = 'tok-1';

    await tester.pumpWidget(
      _wrapSettings(
        SettingsPage(
          settings: settings,
          radio: RadioController(),
          gatewayClientBuilder: (String host, int port) => DeviceGatewayClient(
            host: host,
            port: port,
            transport:
                (
                  Uri url,
                  String method,
                  Map<String, String> headers,
                  String? payload,
                ) async {
                  return const GatewayHttpResponse(
                    503,
                    '{"error":"spectrum_unavailable","reason":"没有可读的频谱帧"}',
                  );
                },
          ),
        ),
      ),
    );
    await tester.pump();

    await tester.tap(find.widgetWithText(OutlinedButton, '读取频谱快照'));
    await tester.pumpAndSettle();
    expect(find.text('读取频谱失败：没有可读的频谱帧'), findsOneWidget);
    expect(find.textContaining('频谱（'), findsNothing);
  });

  testWidgets('融合不可用：只转述原因，不显示方位/高度', (tester) async {
    tester.view.physicalSize = const Size(420, 5200);
    tester.view.devicePixelRatio = 1.0;
    addTearDown(tester.view.reset);

    final SettingsService settings = SettingsService(
      kv: _MemKv(),
      secure: _MemSecure(),
    );
    await settings.load();
    settings.controlHubHost = '192.168.1.20';
    settings.deviceGatewayToken = 'tok-1';

    await tester.pumpWidget(
      _wrapSettings(
        SettingsPage(
          settings: settings,
          radio: RadioController(),
          gatewayClientBuilder: (String host, int port) => DeviceGatewayClient(
            host: host,
            port: port,
            transport:
                (
                  Uri url,
                  String method,
                  Map<String, String> headers,
                  String? payload,
                ) async {
                  return const GatewayHttpResponse(
                    200,
                    '{"schema":"mbdsdr.pose-fusion/1","observations":2,'
                    '"valid":false,"az_deg":null,"alt_deg":null,'
                    '"reason":"没有可用观测：2 条全部被丢弃（陈旧）"}',
                  );
                },
          ),
        ),
      ),
    );
    await tester.pump();

    await tester.tap(find.widgetWithText(OutlinedButton, '读取融合'));
    await tester.pumpAndSettle();
    expect(find.text('融合不可用：没有可用观测：2 条全部被丢弃（陈旧）'), findsOneWidget);
    expect(find.textContaining('方位 '), findsNothing);
  });

  testWidgets('读取位姿：逐设备一行，目镜识别单列', (tester) async {
    tester.view.physicalSize = const Size(420, 5200);
    tester.view.devicePixelRatio = 1.0;
    addTearDown(tester.view.reset);

    final SettingsService settings = SettingsService(
      kv: _MemKv(),
      secure: _MemSecure(),
    );
    await settings.load();
    settings.controlHubHost = '192.168.1.20';
    settings.deviceGatewayToken = 'tok-1';
    final _FakeGateway fake = _FakeGateway();

    await tester.pumpWidget(
      _wrapSettings(
        SettingsPage(
          settings: settings,
          radio: RadioController(),
          gatewayClientBuilder: (String host, int port) =>
              DeviceGatewayClient(host: host, port: port, transport: fake.call),
        ),
      ),
    );
    await tester.pump();

    await tester.tap(find.widgetWithText(OutlinedButton, '读取位姿'));
    await tester.pumpAndSettle();
    expect(fake.paths.map((Uri u) => u.path), <String>['/poses']);
    expect(
      find.text(
        '位姿（2 条）：镜头（视觉初指向） · 方位 76.9° 高度 0.0° ±1.0°；'
        '目镜（认星） · 方位 78.0° 高度 1.5° ±0.8° · '
        '织女一 HIP 91262 角距 0.35°',
      ),
      findsOneWidget,
    );
  });

  testWidgets('读取位姿：没有上报时如实说空', (tester) async {
    tester.view.physicalSize = const Size(420, 5200);
    tester.view.devicePixelRatio = 1.0;
    addTearDown(tester.view.reset);

    final SettingsService settings = SettingsService(
      kv: _MemKv(),
      secure: _MemSecure(),
    );
    await settings.load();
    settings.controlHubHost = '192.168.1.20';
    settings.deviceGatewayToken = 'tok-1';

    await tester.pumpWidget(
      _wrapSettings(
        SettingsPage(
          settings: settings,
          radio: RadioController(),
          gatewayClientBuilder: (String host, int port) => DeviceGatewayClient(
            host: host,
            port: port,
            transport:
                (
                  Uri url,
                  String method,
                  Map<String, String> headers,
                  String? payload,
                ) async {
                  return const GatewayHttpResponse(
                    200,
                    '{"schema":"mbdsdr.sky-poses/1","poses":[]}',
                  );
                },
          ),
        ),
      ),
    );
    await tester.pump();

    await tester.tap(find.widgetWithText(OutlinedButton, '读取位姿'));
    await tester.pumpAndSettle();
    expect(find.text('位姿：还没有设备上报'), findsOneWidget);
  });

  testWidgets('配对后改角色只改草稿，保存角色/token 不变并要求重新配对', (tester) async {
    tester.view.physicalSize = const Size(420, 5200);
    tester.view.devicePixelRatio = 1.0;
    addTearDown(tester.view.reset);
    final _MemKv kv = _MemKv();
    final _MemSecure secure = _MemSecure();
    final SettingsService settings = SettingsService(kv: kv, secure: secure);
    await settings.load();
    settings.controlHubHost = '192.168.1.20';
    final _FakeGateway fake = _FakeGateway();
    final RadioController radio = RadioController();
    addTearDown(radio.dispose);

    await tester.pumpWidget(
      _wrapSettings(
        SettingsPage(
          settings: settings,
          radio: radio,
          gatewayClientBuilder: (String host, int port) =>
              DeviceGatewayClient(host: host, port: port, transport: fake.call),
        ),
      ),
    );
    await tester.enterText(_fieldByLabel('设备名'), '手机A');
    await tester.enterText(_fieldByLabel('配对码'), '123456');
    await tester.tap(find.widgetWithText(FilledButton, '配对'));
    await tester.pumpAndSettle();
    expect(settings.deviceGatewayRole, 'handheld');
    expect(settings.deviceGatewayPairingConfirmed, isTrue);

    final Map<String, Object?> kvBefore = Map<String, Object?>.of(kv.d);
    final Map<String, String> secureBefore = Map<String, String>.of(secure.d);
    await tester.tap(find.byIcon(Icons.arrow_drop_down).first);
    await tester.pumpAndSettle();
    await tester.tap(find.text('目镜（认星）').last);
    await tester.pumpAndSettle();

    expect(
      tester
          .widget<DropdownButton<String>>(find.byType(DropdownButton<String>))
          .value,
      'eyepiece',
    );
    expect(settings.deviceGatewayRole, 'handheld');
    expect(settings.deviceGatewayToken, 'tok-1');
    expect(kv.d, kvBefore);
    expect(secure.d, secureBefore);
    expect(find.textContaining('角色草稿已更改'), findsOneWidget);
    expect(find.textContaining('请重新配对后生效'), findsOneWidget);
    expect(find.text('已配对 · 手持（只读）'), findsOneWidget);
    expect(find.text('已配对 · 目镜（认星）'), findsNothing);
  });

  final List<({String label, Map<String, dynamic> receipt})> invalidReceipts =
      <({String label, Map<String, dynamic> receipt})>[
        (
          label: '角色不一致',
          receipt: <String, dynamic>{
            'token': 'tok-new',
            'device': <String, dynamic>{
              'id': 'dev-new',
              'name': '手机B',
              'role': 'eyepiece',
            },
          },
        ),
        (
          label: '缺 token',
          receipt: <String, dynamic>{
            'device': <String, dynamic>{
              'id': 'dev-new',
              'name': '手机B',
              'role': 'lens',
            },
          },
        ),
        (
          label: '设备 id 畸形',
          receipt: <String, dynamic>{
            'token': 'tok-new',
            'device': <String, dynamic>{
              'id': 42,
              'name': '手机B',
              'role': 'lens',
            },
          },
        ),
        (
          label: '角色不支持',
          receipt: <String, dynamic>{
            'token': 'tok-new',
            'device': <String, dynamic>{
              'id': 'dev-new',
              'name': '手机B',
              'role': 'camera',
            },
          },
        ),
        (
          label: '缺设备名',
          receipt: <String, dynamic>{
            'token': 'tok-new',
            'device': <String, dynamic>{'id': 'dev-new', 'role': 'lens'},
          },
        ),
      ];

  for (final ({String label, Map<String, dynamic> receipt}) invalid
      in invalidReceipts) {
    testWidgets('配对回执${invalid.label}时整份凭据保持不变', (tester) async {
      tester.view.physicalSize = const Size(420, 5200);
      tester.view.devicePixelRatio = 1.0;
      addTearDown(tester.view.reset);
      final _MemKv kv = _MemKv();
      final _MemSecure secure = _MemSecure();
      final SettingsService settings = SettingsService(kv: kv, secure: secure);
      await settings.load();
    settings.controlHubHost = '192.168.1.20';
      await settings.confirmDeviceGatewayPairing(
        token: 'tok-old',
        deviceId: 'dev-old',
        deviceName: '手机A',
        role: 'lens',
      );
      final RadioController radio = RadioController();
      addTearDown(radio.dispose);

      await tester.pumpWidget(
        _wrapSettings(
          SettingsPage(
            settings: settings,
            radio: radio,
            gatewayClientBuilder: (String host, int port) =>
                DeviceGatewayClient(
                  host: host,
                  port: port,
                  transport: (_, _, _, _) async =>
                      GatewayHttpResponse(200, jsonEncode(invalid.receipt)),
                ),
          ),
        ),
      );
      await tester.enterText(_fieldByLabel('设备名'), '手机B');
      await tester.enterText(_fieldByLabel('配对码'), '654321');
      final Map<String, Object?> kvBefore = Map<String, Object?>.of(kv.d);
      final Map<String, String> secureBefore = Map<String, String>.of(secure.d);

      await tester.tap(find.widgetWithText(FilledButton, '配对'));
      await tester.pumpAndSettle();

      expect(kv.d, kvBefore);
      expect(secure.d, secureBefore);
      expect(settings.deviceGatewayToken, 'tok-old');
      expect(settings.deviceGatewayDeviceId, 'dev-old');
      expect(settings.deviceGatewayName, '手机B');
      expect(settings.deviceGatewayRole, 'lens');
      expect(settings.deviceGatewayPairingConfirmed, isTrue);
      expect(find.textContaining('未保存任何凭据'), findsOneWidget);
      expect(find.text('已配对 · 镜头（视觉初指向）'), findsOneWidget);
    });
  }

  testWidgets('角色切到目镜后，配对请求带 eyepiece', (tester) async {
    tester.view.physicalSize = const Size(420, 5200);
    tester.view.devicePixelRatio = 1.0;
    addTearDown(tester.view.reset);

    final SettingsService settings = SettingsService(
      kv: _MemKv(),
      secure: _MemSecure(),
    );
    await settings.load();
    settings.controlHubHost = '192.168.1.20';
    final _FakeGateway fake = _FakeGateway();

    await tester.pumpWidget(
      _wrapSettings(
        SettingsPage(
          settings: settings,
          radio: RadioController(),
          gatewayClientBuilder: (String host, int port) =>
              DeviceGatewayClient(host: host, port: port, transport: fake.call),
        ),
      ),
    );
    await tester.pump();

    await tester.enterText(_fieldByLabel('设备名'), '目镜机');
    // 打开角色下拉，选「目镜（认星）」。
    await tester.tap(find.byIcon(Icons.arrow_drop_down).first);
    await tester.pumpAndSettle();
    await tester.tap(find.text('目镜（认星）').last);
    await tester.pumpAndSettle();
    expect(settings.deviceGatewayRole, 'handheld');
    expect(find.textContaining('角色草稿已更改'), findsNothing);

    await tester.enterText(_fieldByLabel('配对码'), '654321');
    await tester.tap(find.widgetWithText(FilledButton, '配对'));
    await tester.pumpAndSettle();

    expect(fake.postBodies.single['role'], 'eyepiece');
    expect(settings.deviceGatewayRole, 'eyepiece');
    expect(settings.deviceGatewayDeviceId, 'dev-eyepiece');
    expect(settings.deviceGatewayPairingConfirmed, isTrue);
    expect(settings.deviceGatewayPaired, isTrue);
    expect(find.text('已配对 · 目镜（认星）'), findsOneWidget);
  });
}

class _FakeDiscovery extends LanDesktopDiscovery {
  _FakeDiscovery(this.found);
  final List<DiscoveredDesktop> found;
  @override
  Future<List<DiscoveredDesktop>> discover() async => found;
}

void _registerDiscoveryTest() {
  testWidgets('局域网发现电脑：点结果自动填 host/port（不填配对码）', (tester) async {
    tester.view.physicalSize = const Size(420, 5200);
    tester.view.devicePixelRatio = 1.0;
    addTearDown(tester.view.reset);
    final SettingsService settings = SettingsService(
      kv: _MemKv(),
      secure: _MemSecure(),
    );
    await settings.load();
    final RadioController radio = RadioController();
    addTearDown(radio.dispose);
    await tester.pumpWidget(
      _wrapSettings(
        SettingsPage(
          settings: settings,
          radio: radio,
          lanDiscovery: _FakeDiscovery(const <DiscoveredDesktop>[
            DiscoveredDesktop(host: '192.168.1.77', port: 8771, name: '书房电脑'),
          ]),
        ),
      ),
    );
    await tester.pump();

    final Finder btn = find.byKey(const Key('settings-gateway-discover'));
    await tester.ensureVisible(btn);
    await tester.pump();
    await tester.tap(btn);
    await tester.pump();
    await tester.pump();

    final Finder chip = find.byKey(
      const ValueKey<String>('settings-gateway-found-192.168.1.77:8771'),
    );
    await tester.ensureVisible(chip);
    await tester.pump();
    expect(find.textContaining('书房电脑'), findsOneWidget);
    expect(find.textContaining('发现包不含配对码'), findsOneWidget);
    await tester.tap(chip);
    await tester.pump();

    expect(settings.controlHubHost, '192.168.1.77');
    expect(settings.deviceGatewayPort, 8771);
    expect(settings.deviceGatewayToken, isEmpty);
  });
}

class _FakeNfc extends NfcGatewayService {
  _FakeNfc({
    this.available = true,
    this.readResult = const NfcConnectResult(status: 'timeout'),
  });

  final bool available;
  final NfcConnectResult readResult;
  final String writeStatus = 'written';
  final List<String> writtenUris = <String>[];

  @override
  Future<bool> isAvailable() async => available;

  @override
  Future<NfcConnectResult> read({
    Duration timeout = const Duration(seconds: 30),
  }) async => readResult;

  @override
  Future<NfcConnectResult> write(
    String uri, {
    Duration timeout = const Duration(seconds: 30),
  }) async {
    writtenUris.add(uri);
    return NfcConnectResult(status: writeStatus, uri: uri);
  }

  @override
  Future<void> cancel() async {}
}

void _registerNfcTests() {
  testWidgets('NFC 碰一碰读取：标签里的网关地址自动填 host/port（不填配对码）', (
    tester,
  ) async {
    tester.view.physicalSize = const Size(420, 5200);
    tester.view.devicePixelRatio = 1.0;
    addTearDown(tester.view.reset);
    final SettingsService settings = SettingsService(
      kv: _MemKv(),
      secure: _MemSecure(),
    );
    await settings.load();
    final RadioController radio = RadioController();
    addTearDown(radio.dispose);
    final _FakeNfc nfc = _FakeNfc(
      readResult: const NfcConnectResult(
        status: 'read',
        text:
            'mbdsdr://gateway?host=10.1.2.3&port=8771&name=%E4%B9%A6%E6%88%BFNFC',
      ),
    );
    await tester.pumpWidget(
      _wrapSettings(
        SettingsPage(settings: settings, radio: radio, nfcGateway: nfc),
      ),
    );
    await tester.pump();

    final Finder btn = find.byKey(const Key('settings-gateway-nfc-read'));
    await tester.ensureVisible(btn);
    await tester.pump();
    await tester.tap(btn);
    await tester.pump();
    await tester.pump();

    expect(settings.controlHubHost, '10.1.2.3');
    expect(settings.deviceGatewayPort, 8771);
    expect(settings.deviceGatewayToken, isEmpty);
    expect(find.textContaining('已填入 10.1.2.3:8771'), findsOneWidget);
  });

  testWidgets('NFC 读取到 discover：触发局域网发现并出结果 chip', (tester) async {
    tester.view.physicalSize = const Size(420, 5200);
    tester.view.devicePixelRatio = 1.0;
    addTearDown(tester.view.reset);
    final SettingsService settings = SettingsService(
      kv: _MemKv(),
      secure: _MemSecure(),
    );
    await settings.load();
    final RadioController radio = RadioController();
    addTearDown(radio.dispose);
    final _FakeNfc nfc = _FakeNfc(
      readResult: const NfcConnectResult(
        status: 'read',
        text: 'mbdsdr://discover',
      ),
    );
    await tester.pumpWidget(
      _wrapSettings(
        SettingsPage(
          settings: settings,
          radio: radio,
          nfcGateway: nfc,
          lanDiscovery: _FakeDiscovery(const <DiscoveredDesktop>[
            DiscoveredDesktop(host: '192.168.1.88', port: 8771, name: '客厅电脑'),
          ]),
        ),
      ),
    );
    await tester.pump();

    final Finder btn = find.byKey(const Key('settings-gateway-nfc-read'));
    await tester.ensureVisible(btn);
    await tester.pump();
    await tester.tap(btn);
    await tester.pump();
    await tester.pump();

    expect(
      find.byKey(const ValueKey<String>('settings-gateway-found-192.168.1.88:8771')),
      findsOneWidget,
    );
    expect(settings.deviceGatewayToken, isEmpty);
  });

  testWidgets('NFC 超时/关闭：如实提示，不改设置', (tester) async {
    tester.view.physicalSize = const Size(420, 5200);
    tester.view.devicePixelRatio = 1.0;
    addTearDown(tester.view.reset);
    final SettingsService settings = SettingsService(
      kv: _MemKv(),
      secure: _MemSecure(),
    );
    await settings.load();
    settings.controlHubHost = '192.168.1.20';
    final RadioController radio = RadioController();
    addTearDown(radio.dispose);
    final _FakeNfc nfc = _FakeNfc(
      readResult: const NfcConnectResult(status: 'timeout'),
    );
    await tester.pumpWidget(
      _wrapSettings(
        SettingsPage(settings: settings, radio: radio, nfcGateway: nfc),
      ),
    );
    await tester.pump();
    final Finder btn = find.byKey(const Key('settings-gateway-nfc-read'));
    await tester.ensureVisible(btn);
    await tester.pump();
    await tester.tap(btn);
    await tester.pump();
    await tester.pump();
    expect(find.textContaining('未检测到 NFC 标签'), findsOneWidget);
    expect(settings.controlHubHost, '192.168.1.20');
  });

  testWidgets('NFC 未开启：如实提示，不改设置', (tester) async {
    tester.view.physicalSize = const Size(420, 5200);
    tester.view.devicePixelRatio = 1.0;
    addTearDown(tester.view.reset);
    final SettingsService settings = SettingsService(
      kv: _MemKv(),
      secure: _MemSecure(),
    );
    await settings.load();
    settings.controlHubHost = '192.168.1.20';
    final RadioController radio = RadioController();
    addTearDown(radio.dispose);
    final _FakeNfc off = _FakeNfc(available: false);
    await tester.pumpWidget(
      _wrapSettings(
        SettingsPage(settings: settings, radio: radio, nfcGateway: off),
      ),
    );
    await tester.pump();
    final Finder btn = find.byKey(const Key('settings-gateway-nfc-read'));
    await tester.ensureVisible(btn);
    await tester.pump();
    await tester.tap(btn);
    await tester.pump();
    await tester.pump();
    expect(find.textContaining('未开启 NFC'), findsOneWidget);
    expect(settings.controlHubHost, '192.168.1.20');
  });

  testWidgets('NFC 写入标签：只写网关 URI（不含配对码/token）', (tester) async {
    tester.view.physicalSize = const Size(420, 5200);
    tester.view.devicePixelRatio = 1.0;
    addTearDown(tester.view.reset);
    final SettingsService settings = SettingsService(
      kv: _MemKv(),
      secure: _MemSecure(),
    );
    await settings.load();
    settings.controlHubHost = '10.1.2.3';
    settings.deviceGatewayPort = 8771;
    settings.deviceGatewayToken = 'secret-token-should-not-leak';
    final RadioController radio = RadioController();
    addTearDown(radio.dispose);
    final _FakeNfc nfc = _FakeNfc();
    await tester.pumpWidget(
      _wrapSettings(
        SettingsPage(settings: settings, radio: radio, nfcGateway: nfc),
      ),
    );
    await tester.pump();

    final Finder btn = find.byKey(const Key('settings-gateway-nfc-write'));
    await tester.ensureVisible(btn);
    await tester.pump();
    await tester.tap(btn);
    await tester.pump();
    await tester.pump();

    expect(nfc.writtenUris, <String>[
      'mbdsdr://gateway?host=10.1.2.3&port=8771',
    ]);
    expect(nfc.writtenUris.single.contains('secret-token'), isFalse);
    expect(nfc.writtenUris.single.contains('code='), isFalse);
    expect(find.textContaining('已写入 NFC 标签'), findsOneWidget);
  });

  testWidgets('配对遇到非领域异常：提示通用失败文案，不透出原始异常', (tester) async {
    tester.view.physicalSize = const Size(420, 5200);
    tester.view.devicePixelRatio = 1.0;
    addTearDown(tester.view.reset);
    final SettingsService settings = SettingsService(
      kv: _MemKv(),
      secure: _MemSecure(),
    );
    await settings.load();
    settings.controlHubHost = '192.168.1.20';
    final RadioController radio = RadioController();
    addTearDown(radio.dispose);
    await tester.pumpWidget(
      _wrapSettings(
        SettingsPage(
          settings: settings,
          radio: radio,
          gatewayClientBuilder: (String host, int port) =>
              _RawFailureGatewayClient(),
        ),
      ),
    );
    await tester.pump();
    await tester.enterText(_fieldByLabel('设备名'), '手机A');
    await tester.enterText(_fieldByLabel('配对码'), '123456');
    await tester.tap(find.widgetWithText(FilledButton, '配对'));
    await tester.pumpAndSettle();

    expect(find.text('配对失败，请稍后重试或检查网关状态'), findsOneWidget);
    expect(find.textContaining('raw-pair-internal-detail'), findsNothing);
  });
}
