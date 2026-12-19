// 响应式外壳：窄屏底部导航收敛为 5 项（Material 3 建议 ≤5），
// 「活动记录」收进 AppBar 历史入口；宽屏 NavigationRail 保留 6 项。
import 'dart:async';
import 'dart:convert';
import 'dart:typed_data';

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:mbdsdr_mobile/app/home_shell.dart';
import 'package:mbdsdr_mobile/app/station_controller.dart';
import 'package:mbdsdr_mobile/app/tokens.dart';
import 'package:mbdsdr_mobile/gnss/nmea_parser.dart';
import 'package:mbdsdr_mobile/gnss/usb_gnss_controller.dart';
import 'package:mbdsdr_mobile/gnss/usb_serial_port.dart';
import 'package:mbdsdr_mobile/dsp/iq.dart';
import 'package:mbdsdr_mobile/l10n/gen/app_localizations.dart';
import 'package:mbdsdr_mobile/models/radio_state.dart';
import 'package:mbdsdr_mobile/models/satellite.dart';
import 'package:mbdsdr_mobile/pages/activity_log_page.dart';
import 'package:mbdsdr_mobile/pages/chat_page.dart';
import 'package:mbdsdr_mobile/pages/pointing_page.dart';
import 'package:mbdsdr_mobile/pages/settings_page.dart';
import 'package:mbdsdr_mobile/pages/sky_page.dart';
import 'package:mbdsdr_mobile/services/device_gateway_client.dart';
import 'package:mbdsdr_mobile/services/device_gateway_status_controller.dart';
import 'package:mbdsdr_mobile/services/radio_controller.dart';
import 'package:mbdsdr_mobile/services/rtl_tcp_client.dart';
import 'package:mbdsdr_mobile/services/proactive_notifier.dart';
import 'package:mbdsdr_mobile/services/settings_service.dart';
import 'package:mbdsdr_mobile/widgets/desktop_hardware_status_line.dart';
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
  @override
  Future<String?> get(String k) async => null;
  @override
  Future<void> set(String k, String v) async {}
  @override
  Future<void> delete(String k) async {}
}

String _statusPayload({
  DateTime? at,
  bool sdrConnected = true,
  bool? stalled = false,
  bool gnssConnected = true,
  bool fix = true,
  List<String> missing = const <String>[],
}) {
  final DateTime timestamp = at ?? DateTime.utc(2026, 11, 26, 7);
  final String atUtc = timestamp.toUtc().toIso8601String();
  return jsonEncode(<String, Object?>{
    'schema': 'mbdsdr.desktop-status/1',
    'authority': 'desktop',
    'at_utc': atUtc,
    'station': null,
    'sdr': <String, Object?>{
      'connected': sdrConnected,
      'stalled': stalled,
      if (sdrConnected) 'last_update_utc': atUtc,
    },
    'gnss': <String, Object?>{
      'connected': gnssConnected,
      'fix': fix,
      if (fix) 'last_update_utc': atUtc,
    },
    'missing': missing,
  });
}

String _nmea(String body) =>
    '\$$body*${nmeaChecksum(body).toRadixString(16).padLeft(2, '0').toUpperCase()}\r\n';

/// 测试壳固定源语言 zh（gen-l10n delegates + 显式 locale），
/// 既有标签断言与源语言真值一致。
/// 冷启动自动连接假客户端：不建真实 Socket，只记录 connect 参数。
class _AutoConnectFakeClient extends RtlTcpClient {
  // ignore: close_sinks
  final StreamController<IqBlock> _iq = StreamController<IqBlock>.broadcast();
  ConnectionStatus _status = ConnectionStatus.disconnected;
  int connectCalls = 0;
  String? lastHost;
  int? lastPort;

  @override
  Stream<IqBlock> get iqStream => _iq.stream;
  @override
  ConnectionStatus get status => _status;
  @override
  String? get lastError;

  @override
  Future<void> connect(String host, int port) async {
    connectCalls += 1;
    lastHost = host;
    lastPort = port;
    _status = ConnectionStatus.connected;
  }

  @override
  Future<void> disconnect() async {
    _status = ConnectionStatus.disconnected;
  }

  @override
  Future<void> setGainMode({required bool automatic}) async {}
  @override
  Future<void> setAgcMode({required bool on}) async {}
  @override
  Future<void> setGainDb(double db) async {}
  @override
  Future<void> setSampleRateHz(int hz) async {}
  @override
  Future<void> setFrequencyHz(int hz) async {}
}

class _FakeProactiveNotifier implements ProactiveNotifier {
  final List<({int id, String title, String body})> shown =
      <({int id, String title, String body})>[];
  final List<int> cancelled = <int>[];
  int resumedCalls = 0;
  bool allowShow = true;
  @override
  Future<void> handleLaunchTap() async {}
  @override
  Future<void> onAppResumed() async {
    resumedCalls += 1;
  }

  @override
  Future<void> cancel(int id) async {
    cancelled.add(id);
  }

  @override
  Future<bool> show({
    required int id,
    required String title,
    required String body,
  }) async {
    shown.add((id: id, title: title, body: body));
    return allowShow;
  }
}

Widget _wrap(
  SettingsService settings,
  RadioController radio, {
  ProactiveNotifier? proactiveNotifier,
  DeviceGatewayStatusController? statusController,
  UsbGnssController? usbGnss,
  StationController? stations,
  Widget Function(SettingsService settings, RadioApi radio)?
  settingsPageBuilder,
}) => MaterialApp(
  debugShowCheckedModeBanner: false,
  localizationsDelegates: AppLocalizations.localizationsDelegates,
  supportedLocales: AppLocalizations.supportedLocales,
  locale: const Locale('zh'),
  home: MultiProvider(
    providers: <ChangeNotifierProvider<ChangeNotifier>>[
      ChangeNotifierProvider<SettingsService>.value(value: settings),
      ChangeNotifierProvider<RadioController>.value(value: radio),
      if (statusController != null)
        ChangeNotifierProvider<DeviceGatewayStatusController>.value(
          value: statusController,
        ),
      if (usbGnss != null)
        ChangeNotifierProvider<UsbGnssController>.value(value: usbGnss),
      if (stations != null)
        ChangeNotifierProvider<StationController>.value(value: stations),
    ],
    child: HomeShell(settingsPageBuilder: settingsPageBuilder, proactiveNotifier: proactiveNotifier),
  ),
);

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();

  testWidgets('应用壳把同一有效站址状态接入天空、指天和 AI', (tester) async {
    tester.view.physicalSize = const Size(420, 1600);
    tester.view.devicePixelRatio = 1.0;
    addTearDown(tester.view.reset);
    final settings = SettingsService(kv: _MemKv(), secure: _MemSecure());
    await settings.load();
    final radio = RadioController();
    final port = FakeUsbSerialPort(
      devices: const [
        UsbDeviceInfo(
          deviceId: 1,
          productName: 'USB GNSS',
          manufacturerName: 'test',
          vidPid: '1546:01A9',
          hasBulkIn: true,
          serialCandidate: true,
        ),
      ],
    );
    final usb = UsbGnssController(port: port, clock: () => DateTime.utc(2026, 1, 1, 7, 25, 45));
    final stations = StationController(
      clock: () => DateTime.utc(2026, 1, 1, 7, 25, 45),
      usbGnss: usb,
      manualStationNotifier: settings,
      manualStationProvider: () => settings.hasManualStation
          ? Station(
              lat: settings.stationLat!,
              lon: settings.stationLon!,
              alt: settings.stationAlt!,
            )
          : null,
    );
    addTearDown(port.dispose);
    addTearDown(usb.dispose);
    addTearDown(stations.dispose);
    usb.start();

    Future<Map<String, dynamic>> predictWithoutName() async {
      final ChatPage chat = tester.widget<ChatPage>(
        find.byType(ChatPage, skipOffstage: false),
      );
      final tool = chat.clientFactory().tools.firstWhere(
        (tool) => tool.name == 'predict_passes',
      );
      return jsonDecode(await tool.execute(<String, dynamic>{}))
          as Map<String, dynamic>;
    }

    await tester.pumpWidget(
      _wrap(settings, radio, usbGnss: usb, stations: stations),
    );
    await tester.pump();
    final SkyPage sky = tester.widget<SkyPage>(
      find.byType(SkyPage, skipOffstage: false),
    );
    expect(sky.stationController, same(stations));
    expect(sky.usbGnss, same(usb));
    expect((await predictWithoutName())['error'], contains('测站坐标'));

    port.emit(
      Uint8List.fromList(
        utf8.encode(
          _nmea(
            'GNGGA,072545.00,1000.0000,N,02000.0000,E,1,09,0.9,150.0,M,0.0,M,,',
          ),
        ),
      ),
    );
    await tester.pump();
    expect(stations.station?.lat, 10);
    // 站址已有效，工具应通过站址门并继续校验参数；此处不联网、不预测。
    expect((await predictWithoutName())['error'], contains('satellite_name'));

    await tester.tap(find.text('天空'));
    await tester.pump();
    await tester.tap(find.byTooltip('架设指导'));
    await tester.pump();
    final ChatPage setupChat = tester.widget<ChatPage>(
      find.byType(ChatPage, skipOffstage: false),
    );
    expect(setupChat.initialDraft, contains('telescope_setup_guide'));
    expect(setupChat.draftRevision, greaterThan(0));

    await tester.tap(find.text('天空'));
    await tester.pump();
    await tester.tap(find.byTooltip('指天视图'));
    await tester.pump();
    await tester.pump(const Duration(milliseconds: 300));
    final PointingPage pointing = tester.widget<PointingPage>(
      find.byType(PointingPage),
    );
    expect(pointing.stationController, same(stations));

    await usb.stop();
    await tester.pump();
    expect(stations.station, isNull);
    expect((await predictWithoutName())['error'], contains('测站坐标'));
    expect(find.text('未设置本站坐标'), findsOneWidget);

    await tester.pumpWidget(const SizedBox.shrink());
  });

  test('桌面硬件状态健康分类覆盖在线、停顿、等待定位、离线与未知', () async {
    final settings = SettingsService(kv: _MemKv(), secure: _MemSecure());
    await settings.load();
    settings.controlHubHost = '127.0.0.1';
    settings.deviceGatewayToken = 'tok-1';

    Future<DeviceGatewayHealth> healthFor(String payload) async {
      final controller = DeviceGatewayStatusController(
        settings: settings,
        clock: () => DateTime.utc(2026, 11, 26, 7),
        clientBuilder: (String host, int port) => DeviceGatewayClient(
          host: host,
          port: port,
          transport:
              (
                Uri url,
                String method,
                Map<String, String> headers,
                String? body,
              ) async => GatewayHttpResponse(200, payload),
        ),
      );
      addTearDown(controller.dispose);
      await controller.refresh();
      return controller.health;
    }

    expect(await healthFor(_statusPayload()), DeviceGatewayHealth.online);
    expect(
      await healthFor(_statusPayload(stalled: true)),
      DeviceGatewayHealth.warning,
    );
    expect(
      await healthFor(_statusPayload(fix: false)),
      DeviceGatewayHealth.warning,
    );
    expect(
      await healthFor(_statusPayload(sdrConnected: false)),
      DeviceGatewayHealth.offline,
    );
    expect(
      await healthFor(_statusPayload(stalled: null)),
      DeviceGatewayHealth.unknown,
    );

    var offline = false;
    final staleController = DeviceGatewayStatusController(
      settings: settings,
      clock: () => DateTime.utc(2026, 11, 26, 7),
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
              if (offline) throw const DeviceGatewayException('offline');
              return Future<GatewayHttpResponse>.value(
                GatewayHttpResponse(200, _statusPayload()),
              );
            },
      ),
    );
    addTearDown(staleController.dispose);
    await staleController.refresh();
    offline = true;
    await staleController.refresh(automatic: true);
    expect(staleController.stale, isTrue);
    expect(staleController.health, DeviceGatewayHealth.warning);
  });

  testWidgets('未进入设置页时主界面常驻显示桌面 SDR/GNSS', (tester) async {
    tester.view.physicalSize = const Size(360, 800);
    tester.view.devicePixelRatio = 1.0;
    addTearDown(tester.view.reset);

    final settings = SettingsService(kv: _MemKv(), secure: _MemSecure());
    await settings.load();
    settings.controlHubHost = '127.0.0.1';
    settings.deviceGatewayToken = 'tok-1';
    final radio = RadioController();
    int statusRequests = 0;
    final statusController = DeviceGatewayStatusController(
      settings: settings,
      clock: () => DateTime.utc(2026, 11, 26, 7),
      clientBuilder: (String host, int port) => DeviceGatewayClient(
        host: host,
        port: port,
        transport:
            (
              Uri url,
              String method,
              Map<String, String> headers,
              String? body,
            ) async {
              statusRequests += 1;
              return GatewayHttpResponse(
                200,
                _statusPayload(
                  stalled: true,
                  missing: const <String>['station'],
                ),
              );
            },
      ),
    );
    addTearDown(statusController.dispose);

    await tester.pumpWidget(
      _wrap(settings, radio, statusController: statusController),
    );
    await tester.pump();
    await tester.pump(const Duration(seconds: 3));
    expect(statusRequests, 1);
    expect(
      find.text('SDR 在线·读停顿 · GNSS 在线·fix 有效 · 缺项 station'),
      findsOneWidget,
    );
    final dot = tester.widget<Container>(
      find.descendant(
        of: find.byType(DesktopHardwareStatusLine),
        matching: find.byType(Container),
      ),
    );
    expect((dot.decoration! as BoxDecoration).color, AppTokens.warning);
    expect(find.text('rtl_tcp 未连接'), findsOneWidget);
    expect(find.textContaining('tok-1'), findsNothing);
    expect(tester.takeException(), isNull);

    settings.deviceGatewayToken = '';
    await tester.pump();
    expect(find.text('SDR 在线·读停顿 · GNSS 在线·fix 有效 · 缺项 station'), findsNothing);
    expect(find.text('rtl_tcp 未连接'), findsOneWidget);
  });

  testWidgets('HomeShell 与设置页共用 controller 时 3 秒只请求一次', (tester) async {
    tester.view.physicalSize = const Size(360, 800);
    tester.view.devicePixelRatio = 1.0;
    addTearDown(tester.view.reset);

    final settings = SettingsService(kv: _MemKv(), secure: _MemSecure());
    await settings.load();
    settings.controlHubHost = '127.0.0.1';
    settings.deviceGatewayToken = 'tok-1';
    final radio = RadioController();
    int statusRequests = 0;
    Future<GatewayHttpResponse> transport(
      Uri url,
      String method,
      Map<String, String> headers,
      String? body,
    ) async {
      statusRequests += 1;
      return GatewayHttpResponse(200, _statusPayload(fix: false));
    }

    DeviceGatewayClient buildClient(String host, int port) =>
        DeviceGatewayClient(host: host, port: port, transport: transport);
    final statusController = DeviceGatewayStatusController(
      settings: settings,
      clock: () => DateTime.utc(2026, 11, 26, 7),
      clientBuilder: buildClient,
    );
    addTearDown(statusController.dispose);

    await tester.pumpWidget(
      _wrap(
        settings,
        radio,
        statusController: statusController,
        settingsPageBuilder: (SettingsService s, RadioApi r) => SettingsPage(
          settings: s,
          radio: r,
          gatewayClientBuilder: buildClient,
        ),
      ),
    );
    await tester.pump();
    expect(statusRequests, 0);

    // IndexedStack 会预先构建设置页，但两个页面只能共享应用级这一个轮询。
    await tester.pump(const Duration(seconds: 3));
    await tester.pump();
    expect(statusRequests, 1);
  });

  testWidgets('回前台立即刷新桌面网关状态，不等 3 秒轮询', (tester) async {
    tester.view.physicalSize = const Size(360, 800);
    tester.view.devicePixelRatio = 1.0;
    addTearDown(tester.view.reset);

    final settings = SettingsService(kv: _MemKv(), secure: _MemSecure());
    await settings.load();
    settings.controlHubHost = '127.0.0.1';
    settings.deviceGatewayToken = 'tok-1';
    final radio = RadioController();
    int statusRequests = 0;
    final statusController = DeviceGatewayStatusController(
      settings: settings,
      clock: () => DateTime.utc(2026, 11, 26, 7),
      clientBuilder: (String host, int port) => DeviceGatewayClient(
        host: host,
        port: port,
        transport:
            (
              Uri url,
              String method,
              Map<String, String> headers,
              String? body,
            ) async {
              statusRequests += 1;
              return GatewayHttpResponse(200, _statusPayload(fix: true));
            },
      ),
    );
    addTearDown(statusController.dispose);

    await tester.pumpWidget(
      _wrap(settings, radio, statusController: statusController),
    );
    await tester.pump();
    expect(statusRequests, 0);

    tester.binding.handleAppLifecycleStateChanged(AppLifecycleState.inactive);
    await tester.pump();
    tester.binding.handleAppLifecycleStateChanged(AppLifecycleState.resumed);
    await tester.pump();
    await tester.pump(const Duration(milliseconds: 50));
    expect(statusRequests, 1, reason: '回前台应立即补拉一次，不等 3s 轮询周期');
  });

  testWidgets('桌面状态快照超过 TTL 自动陈旧，刷新成功恢复', (tester) async {
    final settings = SettingsService(kv: _MemKv(), secure: _MemSecure());
    await settings.load();
    settings.controlHubHost = '127.0.0.1';
    settings.deviceGatewayToken = 'tok-1';
    var now = DateTime.utc(2026, 11, 26, 7);
    Duration monotonic = Duration.zero;
    final controller = DeviceGatewayStatusController(
      settings: settings,
      clock: () => now,
      monotonicClock: () => monotonic,
      statusTtl: const Duration(seconds: 6),
      pollInterval: const Duration(hours: 1),
      clientBuilder: (String host, int port) => DeviceGatewayClient(
        host: host,
        port: port,
        transport:
            (
              Uri url,
              String method,
              Map<String, String> headers,
              String? body,
            ) async => GatewayHttpResponse(200, _statusPayload(at: now)),
      ),
    );
    addTearDown(controller.dispose);

    await controller.refresh();
    expect(controller.health, DeviceGatewayHealth.online);
    expect(controller.stale, isFalse);

    monotonic = const Duration(seconds: 7);
    now = now.add(const Duration(seconds: 7));
    expect(controller.stale, isTrue);
    expect(controller.health, DeviceGatewayHealth.warning);

    await controller.refresh();
    expect(controller.stale, isFalse);
    expect(controller.health, DeviceGatewayHealth.online);

    settings.deviceGatewayToken = '';
    expect(controller.rawStatus, isNull);
    expect(controller.stale, isFalse);
  });

  testWidgets('网关 401 清失效凭据、停止轮询，重新配对后恢复', (tester) async {
    final settings = SettingsService(kv: _MemKv(), secure: _MemSecure());
    await settings.load();
    settings.controlHubHost = '127.0.0.1';
    settings.deviceGatewayToken = 'tok-1';
    settings.deviceGatewayDeviceId = 'dev-1';
    var unauthorized = false;
    var requests = 0;
    final controller = DeviceGatewayStatusController(
      settings: settings,
      clock: () => DateTime.utc(2026, 11, 26, 7),
      pollInterval: const Duration(milliseconds: 10),
      clientBuilder: (String host, int port) => DeviceGatewayClient(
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
              return unauthorized
                  ? const GatewayHttpResponse(401, '{"reason":"token expired"}')
                  : GatewayHttpResponse(200, _statusPayload());
            },
      ),
    );
    addTearDown(controller.dispose);

    await controller.refresh();
    expect(controller.health, DeviceGatewayHealth.online);
    unauthorized = true;
    await controller.refresh(automatic: true);

    expect(controller.authorizationExpired, isTrue);
    expect(controller.summary, isNull);
    expect(controller.stale, isFalse);
    expect(controller.health, DeviceGatewayHealth.unknown);
    expect(controller.lastError, contains('鉴权'));
    expect(settings.deviceGatewayToken, isEmpty);
    expect(settings.deviceGatewayDeviceId, isEmpty);
    final int stoppedAt = requests;
    await tester.pump(const Duration(milliseconds: 40));
    expect(requests, stoppedAt);

    var notifications = 0;
    controller.addListener(() => notifications += 1);
    settings.clearDeviceGatewayAuthorizationFailure();
    expect(controller.authorizationExpired, isFalse);
    expect(notifications, 1);

    unauthorized = false;
    settings.deviceGatewayToken = 'tok-2';
    settings.deviceGatewayDeviceId = 'dev-2';
    expect(controller.authorizationExpired, isFalse);
    await tester.pump(const Duration(milliseconds: 40));
    expect(requests, greaterThan(stoppedAt));
    expect(controller.health, DeviceGatewayHealth.online);
  });

  testWidgets('主界面把 401 显示为鉴权失效而非未联网', (tester) async {
    final settings = SettingsService(kv: _MemKv(), secure: _MemSecure());
    await settings.load();
    settings.controlHubHost = '127.0.0.1';
    settings.deviceGatewayToken = 'tok-1';
    final controller = DeviceGatewayStatusController(
      settings: settings,
      clientBuilder: (String host, int port) => DeviceGatewayClient(
        host: host,
        port: port,
        transport:
            (
              Uri url,
              String method,
              Map<String, String> headers,
              String? body,
            ) async => const GatewayHttpResponse(401, '{"reason":"expired"}'),
      ),
    );
    addTearDown(controller.dispose);
    await controller.refresh(automatic: true);
    final RadioController radio = RadioController();
    addTearDown(radio.dispose);

    await tester.pumpWidget(
      _wrap(settings, radio, statusController: controller),
    );
    await tester.pump();

    expect(find.text('鉴权失效，请重新配对'), findsOneWidget);
    expect(find.textContaining('未联网·上次结果'), findsNothing);
    final dot = tester.widget<Container>(
      find.descendant(
        of: find.byType(DesktopHardwareStatusLine),
        matching: find.byType(Container),
      ),
    );
    expect((dot.decoration! as BoxDecoration).color, AppTokens.textSecondary);
  });

  testWidgets('窄屏(360)底栏 5 项，不含「活动」，AppBar 有历史入口', (tester) async {
    tester.view.physicalSize = const Size(360, 800);
    tester.view.devicePixelRatio = 1.0;
    addTearDown(tester.view.reset);

    final settings = SettingsService(kv: _MemKv(), secure: _MemSecure());
    await settings.load();
    final radio = RadioController();

    await tester.pumpWidget(_wrap(settings, radio));
    await tester.pump();

    // 窄屏走 BottomNavigationBar。
    final bar = tester.widget<BottomNavigationBar>(
      find.byType(BottomNavigationBar),
    );
    expect(bar.items.length, 5, reason: '窄屏底栏应收敛为 5 项');
    expect(
      bar.items.any((BottomNavigationBarItem i) => i.label == '活动'),
      isFalse,
      reason: '「活动记录」应从窄屏底栏移除，收进 AppBar',
    );

    // AppBar 历史入口存在（窄屏进入活动记录的通道）。
    expect(find.byIcon(Icons.history), findsOneWidget);
  });

  testWidgets('点 AppBar 历史入口进活动记录不崩（底栏 currentIndex 合法占位）',
      (tester) async {
    tester.view.physicalSize = const Size(360, 800);
    tester.view.devicePixelRatio = 1.0;
    addTearDown(tester.view.reset);

    final settings = SettingsService(kv: _MemKv(), secure: _MemSecure());
    await settings.load();
    final radio = RadioController();

    await tester.pumpWidget(_wrap(settings, radio));
    await tester.pump();
    await tester.tap(find.byIcon(Icons.history));
    await tester.pump();

    expect(tester.takeException(), isNull);
    expect(find.byType(ActivityLogPage), findsOneWidget);
    final bar = tester.widget<BottomNavigationBar>(
      find.byType(BottomNavigationBar),
    );
    expect(bar.currentIndex, inInclusiveRange(0, bar.items.length - 1));
  });

  testWidgets('宽屏(800)走 NavigationRail，保留 6 个目的地', (tester) async {
    tester.view.physicalSize = const Size(800, 600);
    tester.view.devicePixelRatio = 1.0;
    addTearDown(tester.view.reset);

    final settings = SettingsService(kv: _MemKv(), secure: _MemSecure());
    await settings.load();
    final radio = RadioController();

    await tester.pumpWidget(_wrap(settings, radio));
    await tester.pump();

    expect(find.byType(NavigationRail), findsOneWidget);
    final rail = tester.widget<NavigationRail>(find.byType(NavigationRail));
    expect(rail.destinations.length, 6, reason: '宽屏 Rail 不拥挤，保留全部 6 个目的地');
    // 宽屏不出现底栏。
    expect(find.byType(BottomNavigationBar), findsNothing);
  });

  testWidgets('AI 空态「去设置」切到设置并滚到 AI 助手分区', (tester) async {
    tester.view.physicalSize = const Size(390, 844);
    tester.view.devicePixelRatio = 1.0;
    addTearDown(tester.view.reset);

    final settings = SettingsService(kv: _MemKv(), secure: _MemSecure());
    await settings.load();
    final radio = RadioController();

    await tester.pumpWidget(_wrap(settings, radio));
    await tester.pump();
    await tester.tap(find.text('AI'));
    await tester.pump();
    final Finder aiSettingsBtn = find.descendant(
      of: find.byType(ChatPage),
      matching: find.text('去设置'),
    );
    expect(aiSettingsBtn, findsOneWidget);
    await tester.tap(aiSettingsBtn);
    // 逐步滚动的多帧 + ensureVisible 动画：用有界 pump，避免依赖 pumpAndSettle。
    for (var i = 0; i < 40; i++) {
      await tester.pump(const Duration(milliseconds: 50));
    }

    // 设置页打开后已滚到「AI 助手」分区，鼠标/手指无需再从顶部下滑。
    final Finder aiTitle = find.text('AI 助手');
    expect(aiTitle, findsOneWidget);
    final Rect rect = tester.getRect(aiTitle);
    expect(rect.top, greaterThanOrEqualTo(0));
    expect(rect.top, lessThan(420));
    expect(rect.bottom, lessThanOrEqualTo(844));
    expect(find.text('API key'), findsOneWidget);

    await tester.pumpWidget(const SizedBox.shrink());
  });

  testWidgets('AI 页未配置 key 也显示本地主动值守面板（无需 key）', (tester) async {
    tester.view.physicalSize = const Size(390, 844);
    tester.view.devicePixelRatio = 1.0;
    addTearDown(tester.view.reset);

    final settings = SettingsService(kv: _MemKv(), secure: _MemSecure());
    await settings.load();
    settings.firstRunGuideSeen = true;
    final radio = RadioController();

    await tester.pumpWidget(_wrap(settings, radio));
    await tester.pump();
    await tester.tap(find.text('AI'));
    await tester.pump();

    expect(find.text('本地值守'), findsOneWidget);
    expect(find.textContaining('接收机 · 未配置地址'), findsOneWidget);
    expect(find.text('还没有本站位置'), findsOneWidget);
    expect(find.text('尚未配置 AI API key'), findsOneWidget);
    await tester.pumpWidget(const SizedBox.shrink());
  });

  testWidgets('有主动建议时顶栏常驻提示图标，点击直达 AI 值守页', (tester) async {
    tester.view.physicalSize = const Size(390, 844);
    tester.view.devicePixelRatio = 1.0;
    addTearDown(tester.view.reset);

    final settings = SettingsService(kv: _MemKv(), secure: _MemSecure());
    await settings.load();
    settings.firstRunGuideSeen = true;
    settings.stationLat = 10.0;
    settings.stationLon = 20.0;
    settings.stationAlt = 0.0;
    final radio = RadioController();

    await tester.pumpWidget(_wrap(settings, radio));
    await tester.pump();
    // 冷启动自动连接只尝试一次；首帧后再保存地址 → 走「断连建议」路径
    // （不触发真实 Socket 连接），此时顶栏应出现常驻铃铛。
    settings.rtlHost = '192.168.1.50';
    await tester.pump();
    final Finder bell = find.byIcon(Icons.notifications_active_outlined);
    expect(bell, findsOneWidget);
    await tester.tap(bell);
    await tester.pump();
    expect(find.text('尚未配置 AI API key'), findsOneWidget);
    expect(find.text('接收机未连接'), findsOneWidget);
    await tester.pumpWidget(const SizedBox.shrink());
  });
  testWidgets('常驻在线：冷启动即自动连接已保存的接收机地址', (tester) async {
    tester.view.physicalSize = const Size(390, 844);
    tester.view.devicePixelRatio = 1.0;
    addTearDown(tester.view.reset);

    final settings = SettingsService(kv: _MemKv(), secure: _MemSecure());
    await settings.load();
    settings.rtlHost = '192.168.1.50';
    settings.rtlPort = 1234;
    final client = _AutoConnectFakeClient();
    final radio = RadioController(clientFactory: () => client);

    await tester.pumpWidget(_wrap(settings, radio));
    await tester.pump();
    await tester.pump(const Duration(milliseconds: 50));

    expect(client.connectCalls, 1);
    expect(client.lastHost, '192.168.1.50');
    expect(client.lastPort, 1234);
    expect(radio.status, ConnectionStatus.connected);
    await tester.pumpWidget(const SizedBox.shrink());
    radio.dispose();
  });

  testWidgets('常驻在线：关闭「接收机断连值守」或未保存地址时，冷启动不自动连接', (tester) async {
    tester.view.physicalSize = const Size(390, 844);
    tester.view.devicePixelRatio = 1.0;
    addTearDown(tester.view.reset);

    final settings = SettingsService(kv: _MemKv(), secure: _MemSecure());
    await settings.load();
    settings.rtlHost = '192.168.1.50';
    settings.proactiveReceiverWatch = false;
    final client = _AutoConnectFakeClient();
    final radio = RadioController(clientFactory: () => client);

    await tester.pumpWidget(_wrap(settings, radio));
    await tester.pump();
    await tester.pump(const Duration(milliseconds: 50));
    expect(client.connectCalls, 0);
    expect(radio.status, ConnectionStatus.disconnected);
    await tester.pumpWidget(const SizedBox.shrink());
    radio.dispose();
  });
  testWidgets('主动值守系统通知：新建议出现发一次通知，重复刷新不重复', (tester) async {
    tester.view.physicalSize = const Size(390, 844);
    tester.view.devicePixelRatio = 1.0;
    addTearDown(tester.view.reset);

    final settings = SettingsService(kv: _MemKv(), secure: _MemSecure());
    await settings.load();
    settings.firstRunGuideSeen = true;
    settings.stationLat = 10.0;
    settings.stationLon = 20.0;
    settings.stationAlt = 0.0;
    final radio = RadioController();
    final notifier = _FakeProactiveNotifier();

    await tester.pumpWidget(
      _wrap(settings, radio, proactiveNotifier: notifier),
    );
    await tester.pump();
    expect(notifier.shown, isEmpty);

    settings.rtlHost = '192.168.1.50';
    // 去抖 600ms 后才真正发通知。
    await tester.pump(const Duration(milliseconds: 700));
    expect(notifier.shown.length, 1);
    expect(notifier.shown.first.title, '接收机未连接');
    expect(notifier.shown.first.body, contains('192.168.1.50:1234'));

    // 无关刷新（过境提醒开关开合）不改变这条建议的标题/正文 → 不重复通知。
    settings.proactivePassReminders = false;
    await tester.pump(const Duration(milliseconds: 700));
    settings.proactivePassReminders = true;
    await tester.pump(const Duration(milliseconds: 700));
    expect(notifier.shown.length, 1);

    // 用户可见内容变化（端口改了）→ 视为新提醒，再发一次。
    settings.rtlPort = 1235;
    await tester.pump(const Duration(milliseconds: 700));
    expect(notifier.shown.length, 2);
    expect(notifier.shown.last.body, contains('192.168.1.50:1235'));

    await tester.pumpWidget(const SizedBox.shrink());
  });
  testWidgets('主动值守通知：回前台调用 onAppResumed 复检权限', (tester) async {
    tester.view.physicalSize = const Size(390, 844);
    tester.view.devicePixelRatio = 1.0;
    addTearDown(tester.view.reset);

    final settings = SettingsService(kv: _MemKv(), secure: _MemSecure());
    await settings.load();
    settings.firstRunGuideSeen = true;
    settings.stationLat = 10.0;
    settings.stationLon = 20.0;
    settings.stationAlt = 0.0;
    final radio = RadioController();
    final notifier = _FakeProactiveNotifier();

    await tester.pumpWidget(
      _wrap(settings, radio, proactiveNotifier: notifier),
    );
    await tester.pump();
    expect(notifier.resumedCalls, 0);

    tester.binding.handleAppLifecycleStateChanged(AppLifecycleState.resumed);
    await tester.pump();
    await tester.pump();
    expect(notifier.resumedCalls, 1);

    await tester.pumpWidget(const SizedBox.shrink());
  });
  testWidgets('系统通知首次被拦截后，下一次分发重试同一条建议', (tester) async {
    tester.view.physicalSize = const Size(390, 844);
    tester.view.devicePixelRatio = 1.0;
    addTearDown(tester.view.reset);

    final settings = SettingsService(kv: _MemKv(), secure: _MemSecure());
    await settings.load();
    settings.firstRunGuideSeen = true;
    settings.stationLat = 10.0;
    settings.stationLon = 20.0;
    settings.stationAlt = 0.0;
    settings.proactiveNotifications = true;
    final radio = RadioController();
    final notifier = _FakeProactiveNotifier()..allowShow = false;

    await tester.pumpWidget(
      _wrap(settings, radio, proactiveNotifier: notifier),
    );
    await tester.pump();
    settings.rtlHost = '192.168.1.50';
    await tester.pump(const Duration(milliseconds: 700));
    expect(notifier.shown.length, 1, reason: '首次提醒被拦截仍尝试过一次');

    // 权限已由系统设置/回前台恢复后，下一次建议分发必须重试同一条提醒。
    notifier.allowShow = true;
    settings.proactivePassReminders = false;
    await tester.pump();
    settings.proactivePassReminders = true;
    await tester.pump(const Duration(milliseconds: 700));
    expect(notifier.shown.length, 2);
    expect(notifier.shown.last.body, contains('192.168.1.50:1234'));

    await tester.pumpWidget(const SizedBox.shrink());
  });
  testWidgets('主动值守建议消失或关闭通知时撤销旧系统通知', (tester) async {
    tester.view.physicalSize = const Size(390, 844);
    tester.view.devicePixelRatio = 1.0;
    addTearDown(tester.view.reset);

    final settings = SettingsService(kv: _MemKv(), secure: _MemSecure());
    await settings.load();
    settings.firstRunGuideSeen = true;
    settings.stationLat = 10.0;
    settings.stationLon = 20.0;
    settings.stationAlt = 0.0;
    settings.proactiveNotifications = true;
    final radio = RadioController();
    final notifier = _FakeProactiveNotifier();

    await tester.pumpWidget(
      _wrap(settings, radio, proactiveNotifier: notifier),
    );
    await tester.pump();
    settings.rtlHost = '192.168.1.50';
    await tester.pump(const Duration(milliseconds: 700));
    expect(notifier.shown.length, 1);
    final int firstId = notifier.shown.single.id;

    // 条件消失（清空主机）→ 旧通知必须撤销。
    settings.rtlHost = '';
    await tester.pump(const Duration(milliseconds: 700));
    expect(notifier.cancelled, contains(firstId));

    // 再次出现建议 → 关闭「系统通知」开关后同样撤销。
    settings.rtlHost = '192.168.1.51';
    await tester.pump(const Duration(milliseconds: 700));
    expect(notifier.shown.length, 2);
    final int secondId = notifier.shown.last.id;
    settings.proactiveNotifications = false;
    await tester.pump(const Duration(milliseconds: 700));
    expect(notifier.cancelled, contains(secondId));
    await tester.pumpWidget(const SizedBox.shrink());
  });
  testWidgets('关闭「系统通知」开关后不发系统通知；重新开启恢复', (tester) async {
    tester.view.physicalSize = const Size(390, 844);
    tester.view.devicePixelRatio = 1.0;
    addTearDown(tester.view.reset);

    final settings = SettingsService(kv: _MemKv(), secure: _MemSecure());
    await settings.load();
    settings.firstRunGuideSeen = true;
    settings.stationLat = 10.0;
    settings.stationLon = 20.0;
    settings.stationAlt = 0.0;
    settings.proactiveNotifications = false;
    final radio = RadioController();
    final notifier = _FakeProactiveNotifier();

    await tester.pumpWidget(
      _wrap(settings, radio, proactiveNotifier: notifier),
    );
    await tester.pump();
    settings.rtlHost = '192.168.1.50';
    await tester.pump(const Duration(milliseconds: 700));
    expect(notifier.shown, isEmpty);

    settings.proactiveNotifications = true;
    await tester.pump(const Duration(milliseconds: 700));
    expect(notifier.shown.length, 1);
    expect(notifier.shown.first.title, '接收机未连接');

    await tester.pumpWidget(const SizedBox.shrink());
  });
  testWidgets('切页有 240ms 淡入过渡（页面状态仍由 IndexedStack 保持）', (tester) async {
    tester.view.physicalSize = const Size(390, 844);
    tester.view.devicePixelRatio = 1.0;
    addTearDown(tester.view.reset);

    final settings = SettingsService(kv: _MemKv(), secure: _MemSecure());
    await settings.load();
    final radio = RadioController();

    await tester.pumpWidget(_wrap(settings, radio));
    await tester.pump();
    final Finder fade = find
        .ancestor(of: find.byType(IndexedStack), matching: find.byType(FadeTransition))
        .first;
    expect(tester.widget<FadeTransition>(fade).opacity.value, 1.0);

    await tester.tap(find.text('AI'));
    await tester.pump();
    final double mid = tester.widget<FadeTransition>(fade).opacity.value;
    expect(mid, lessThan(1.0));
    expect(mid, greaterThanOrEqualTo(0.72));

    await tester.pump(const Duration(milliseconds: 300));
    expect(tester.widget<FadeTransition>(fade).opacity.value, closeTo(1.0, 0.001));
    expect(find.byType(IndexedStack), findsOneWidget);
    await tester.pumpWidget(const SizedBox.shrink());
  });
}
