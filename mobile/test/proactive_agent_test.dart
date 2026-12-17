// SPDX-License-Identifier: MIT
// 本地主动 Agent v1：规则层 + 简报面板测试（全部注入 fake RadioApi，禁止联网）。
import 'dart:async';
import 'dart:typed_data';

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:mbdsdr_mobile/astro/passes.dart';
import 'package:mbdsdr_mobile/services/satellite_capture.dart';
import 'package:mbdsdr_mobile/dsp/fft_processor.dart';
import 'package:mbdsdr_mobile/l10n/gen/app_localizations.dart';
import 'package:mbdsdr_mobile/models/radio_state.dart';
import 'package:mbdsdr_mobile/models/recording.dart';
import 'package:mbdsdr_mobile/services/proactive_agent.dart';
import 'package:mbdsdr_mobile/services/radio_controller.dart';
import 'package:mbdsdr_mobile/services/settings_service.dart';
import 'package:mbdsdr_mobile/widgets/proactive_briefing_panel.dart';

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

class _FakeRadio extends ChangeNotifier implements RadioApi {
  @override
  ConnectionStatus status = ConnectionStatus.disconnected;
  @override
  String? errorMessage;
  @override
  int freqHz = 145000000;
  @override
  DemodMode mode = DemodMode.nfm;
  @override
  double gainDb = 20;
  @override
  bool autoGain = true;
  @override
  double sampleRateHz = 2.048e6;
  @override
  double volume = 0.6;
  @override
  bool muted = false;
  @override
  void setVolume(double v) {}
  @override
  void setMuted(bool m) {}
  @override
  bool squelchEnabled = false;
  @override
  double squelchThresholdDb = -50;
  @override
  bool squelchOpen = false;
  @override
  double squelchLevelDb = -120;
  @override
  void setSquelchEnabled(bool on) {}
  @override
  void setSquelchThresholdDb(double db) {}
  @override
  bool get squelchAuto => false;
  @override
  void setSquelchAuto(bool on) {}

  String? connectedHost;
  int? connectedPort;
  bool failConnect = false;

  void setStatus(ConnectionStatus s) {
    status = s;
    notifyListeners();
  }
  int? lastFrequencyHz;
  DemodMode? lastMode;

  @override
  Future<void> connect(String host, int port) async {
    connectedHost = host;
    connectedPort = port;
    if (failConnect) {
      errorMessage = 'connection refused';
      throw StateError('connection refused');
    }
    status = ConnectionStatus.connected;
    notifyListeners();
  }

  @override
  Future<void> disconnect() async {
    status = ConnectionStatus.disconnected;
    notifyListeners();
  }

  @override
  Future<void> setFrequencyHz(int hz) async {
    lastFrequencyHz = hz;
  }

  @override
  void setMode(DemodMode mode) {
    lastMode = mode;
  }
  @override
  Future<void> setGainDb(double db) async {}
  @override
  Future<void> setAutoGain(bool on) async {}
  @override
  Future<void> setSampleRateHz(double hz) async {}
  @override
  Stream<SpectrumFrame> get spectrumStream => const Stream.empty();
  @override
  Stream<Float32List> get audioStream => const Stream.empty();
  @override
  bool get recording => false;
  @override
  Future<void> startRecording() async {}
  @override
  Future<RecordingMeta?> stopRecording() async => null;
  @override
  bool scanning = false;
  @override
  int? scanHz;
  @override
  double scanProgress = 0;
  @override
  bool scanPaused = false;
  @override
  Future<void> startScan({
    required int startHz,
    required int endHz,
    required int stepHz,
    required double thresholdDbfs,
    int dwellMs = 300,
    ScanDirection direction = ScanDirection.up,
    int hitHoldMs = 0,
  }) async {}
  @override
  void stopScan() {}
  @override
  void pauseScan() {}
  @override
  void resumeScan() {}
}

Widget _wrapPanel(ProactiveAgentController controller, {VoidCallback? onOpenSettings, VoidCallback? onOpenSky}) {
  return MaterialApp(
    localizationsDelegates: AppLocalizations.localizationsDelegates,
    supportedLocales: AppLocalizations.supportedLocales,
    locale: const Locale('zh'),
    home: Scaffold(
      body: ProactiveBriefingPanel(
        controller: controller,
        onOpenSettings: onOpenSettings,
        onOpenSky: onOpenSky,
      ),
    ),
  );
}

Future<void> _loadSettings(SettingsService settings) async {
  await settings.load();
}

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();

  test('配置 host 且断连 → 生成可重连建议；点动作真实 connect 后建议消失', () async {
    final SettingsService settings = SettingsService(kv: _MemKv(), secure: _MemSecure());
    await _loadSettings(settings);
    settings.rtlHost = '192.168.1.50';
    settings.rtlPort = 1234;
    final _FakeRadio radio = _FakeRadio();
    final ProactiveAgentController agent = ProactiveAgentController(
      settings: settings,
      radio: radio,
    );
    addTearDown(agent.dispose);

    final ProactiveSuggestion reconnect = agent.suggestions
        .firstWhere((ProactiveSuggestion s) => s.id == 'reconnect_receiver');
    expect(reconnect.action, ProactiveAction.reconnectReceiver);
    expect(reconnect.host, '192.168.1.50');
    expect(reconnect.port, 1234);

    expect(await agent.perform(ProactiveAction.reconnectReceiver), isTrue);
    expect(radio.connectedHost, '192.168.1.50');
    expect(radio.connectedPort, 1234);
    expect(
      agent.suggestions.any((ProactiveSuggestion s) => s.id == 'reconnect_receiver'),
      isFalse,
    );
  });

  test('未配置 host 不出重连建议；缺站址提示设置；忽略后条件消失再出现会恢复', () async {
    final SettingsService settings = SettingsService(kv: _MemKv(), secure: _MemSecure());
    await _loadSettings(settings);
    final _FakeRadio radio = _FakeRadio();
    final ProactiveAgentController agent = ProactiveAgentController(
      settings: settings,
      radio: radio,
    );
    addTearDown(agent.dispose);

    expect(
      agent.suggestions.any((ProactiveSuggestion s) => s.id == 'reconnect_receiver'),
      isFalse,
    );
    expect(
      agent.suggestions.any((ProactiveSuggestion s) => s.id == 'station_missing'),
      isTrue,
    );

    agent.dismiss('station_missing');
    expect(agent.suggestions, isEmpty);

    // 条件先恢复（站址就绪）→ 忽略清除；再缺失 → 重新提醒。
    settings.stationLat = 10.0;
    settings.stationLon = 20.0;
    settings.stationAlt = 0.0;
    expect(
      agent.suggestions.any((ProactiveSuggestion s) => s.id == 'station_missing'),
      isFalse,
    );
    settings.stationLat = null;
    settings.stationLon = null;
    settings.stationAlt = null;
    expect(
      agent.suggestions.any((ProactiveSuggestion s) => s.id == 'station_missing'),
      isTrue,
    );
  });

  test('重连失败保留真实错误并返回 false', () async {
    final SettingsService settings = SettingsService(kv: _MemKv(), secure: _MemSecure());
    await _loadSettings(settings);
    settings.rtlHost = '192.168.1.50';
    final _FakeRadio radio = _FakeRadio()..failConnect = true;
    final ProactiveAgentController agent = ProactiveAgentController(
      settings: settings,
      radio: radio,
    );
    addTearDown(agent.dispose);

    expect(await agent.reconnectReceiver(), isFalse);
    expect(agent.actionError, contains('connection refused'));
    expect(agent.busyReconnect, isFalse);
  });

  testWidgets('简报面板显示真实观察状态与建议，点重连/忽略生效', (tester) async {
    final SettingsService settings = SettingsService(kv: _MemKv(), secure: _MemSecure());
    await _loadSettings(settings);
    settings.rtlHost = '192.168.1.50';
    final _FakeRadio radio = _FakeRadio();
    final ProactiveAgentController agent = ProactiveAgentController(
      settings: settings,
      radio: radio,
    );
    addTearDown(agent.dispose);

    await tester.pumpWidget(_wrapPanel(agent));
    await tester.pump();

    expect(find.text('本地值守'), findsOneWidget);
    expect(find.textContaining('接收机 · 未连接'), findsOneWidget);
    expect(find.text('接收机未连接'), findsOneWidget);

    // 忽略站址建议（只留重连建议）。
    final Finder stationDismiss = find.descendant(
      of: find.byKey(const ValueKey<String>('station_missing')),
      matching: find.text('忽略'),
    );
    await tester.ensureVisible(stationDismiss);
    await tester.tap(stationDismiss);
    await tester.pump();
    expect(find.text('还没有本站位置'), findsNothing);

    final Finder reconnectBtn = find.descendant(
      of: find.byKey(const ValueKey<String>('reconnect_receiver')),
      matching: find.text('重连接收机'),
    );
    await tester.ensureVisible(reconnectBtn);
    await tester.tap(reconnectBtn);
    await tester.pumpAndSettle();
    expect(radio.connectedHost, '192.168.1.50');
    expect(find.textContaining('接收机 · 已连接'), findsOneWidget);
    expect(find.text('接收机未连接'), findsNothing);
  });

  testWidgets('关闭本地值守开关后不产生建议并显示关闭提示', (tester) async {
    final SettingsService settings = SettingsService(kv: _MemKv(), secure: _MemSecure());
    await _loadSettings(settings);
    settings.rtlHost = '192.168.1.50';
    settings.proactiveLocalEnabled = false;
    final _FakeRadio radio = _FakeRadio();
    final ProactiveAgentController agent = ProactiveAgentController(
      settings: settings,
      radio: radio,
    );
    addTearDown(agent.dispose);

    expect(agent.suggestions, isEmpty);
    await tester.pumpWidget(_wrapPanel(agent));
    await tester.pump();
    expect(find.textContaining('本地值守已关闭'), findsOneWidget);
    expect(find.text('接收机未连接'), findsNothing);

    // 重新打开后恢复真实建议
    settings.proactiveLocalEnabled = true;
    await tester.pump();
    expect(find.text('接收机未连接'), findsOneWidget);
  });

  test('下一场 15 分钟内过境 → 生成过境建议；过期/无站址不提示', () async {
    final SettingsService settings = SettingsService(kv: _MemKv(), secure: _MemSecure());
    await _loadSettings(settings);
    settings.stationLat = 10.0;
    settings.stationLon = 20.0;
    settings.stationAlt = 0.0;
    final DateTime now = DateTime.utc(2026, 12, 17, 10, 0);
    final _FakeRadio radio = _FakeRadio();
    final ProactiveAgentController agent = ProactiveAgentController(
      settings: settings,
      radio: radio,
      clock: () => now,
    );
    addTearDown(agent.dispose);

    final Pass soon = Pass(
      name: 'ISS',
      catalogNumber: 25544,
      riseTime: now.add(const Duration(minutes: 5)),
      riseAz: 10,
      setTime: now.add(const Duration(minutes: 12)),
      setAz: 20,
      maxEl: 42.0,
      maxTime: now.add(const Duration(minutes: 8)),
    );
    agent.updateNextPass(soon);
    final ProactiveSuggestion s = agent.suggestions.singleWhere(
      (ProactiveSuggestion s) => s.action == ProactiveAction.openSky,
    );
    expect(s.passName, 'ISS');
    expect(s.passMaxEl, 42.0);

    agent.dismiss(s.id);
    expect(agent.suggestions.any((ProactiveSuggestion x) => x.action == ProactiveAction.openSky), isFalse);

    // 过境结束后不再提示；重新推 null 也不提示。
    agent.updateNextPass(Pass(
      name: 'ISS',
      catalogNumber: 25544,
      riseTime: now.subtract(const Duration(minutes: 30)),
      riseAz: 0,
      setTime: now.subtract(const Duration(minutes: 20)),
      setAz: 0,
      maxEl: 42,
      maxTime: now.subtract(const Duration(minutes: 25)),
    ));
    expect(agent.suggestions.any((ProactiveSuggestion x) => x.action == ProactiveAction.openSky), isFalse);
    agent.updateNextPass(null);
    expect(agent.suggestions.any((ProactiveSuggestion x) => x.action == ProactiveAction.openSky), isFalse);
  });

  testWidgets('过境建议卡片显示真实升起时间/仰角；点去天空页触发回调', (tester) async {
    final SettingsService settings = SettingsService(kv: _MemKv(), secure: _MemSecure());
    await _loadSettings(settings);
    settings.stationLat = 10.0;
    settings.stationLon = 20.0;
    settings.stationAlt = 0.0;
    final DateTime now = DateTime.utc(2026, 12, 17, 10, 0);
    final _FakeRadio radio = _FakeRadio();
    final ProactiveAgentController agent = ProactiveAgentController(
      settings: settings,
      radio: radio,
      clock: () => now,
    );
    addTearDown(agent.dispose);
    agent.updateNextPass(Pass(
      name: 'NOAA 19',
      catalogNumber: 33591,
      riseTime: now.add(const Duration(minutes: 4)),
      riseAz: 0,
      setTime: now.add(const Duration(minutes: 11)),
      setAz: 0,
      maxEl: 33.0,
      maxTime: now.add(const Duration(minutes: 7)),
    ));
    var opened = 0;
    await tester.pumpWidget(_wrapPanel(agent, onOpenSettings: () {}, onOpenSky: () => opened++));
    await tester.pump();
    expect(find.text('过境即将开始'), findsOneWidget);
    expect(find.textContaining('NOAA 19'), findsOneWidget);
    expect(find.textContaining('33°'), findsOneWidget);
    final Finder go = find.text('去天空页');
    await tester.ensureVisible(go);
    await tester.tap(go);
    await tester.pump();
    expect(opened, 1);
  });

  test('过境有真实下行且接收机已连接 → 允许捕获到下行并真实调谐（ISS 145.800 MHz）', () async {
    final SettingsService settings = SettingsService(kv: _MemKv(), secure: _MemSecure());
    await _loadSettings(settings);
    settings.stationLat = 10.0;
    settings.stationLon = 20.0;
    settings.stationAlt = 0.0;
    final DateTime now = DateTime.utc(2026, 12, 17, 10, 0);
    final _FakeRadio radio = _FakeRadio()..status = ConnectionStatus.connected;
    final ProactiveAgentController agent = ProactiveAgentController(
      settings: settings,
      radio: radio,
      clock: () => now,
    );
    addTearDown(agent.dispose);
    agent.updateNextPass(Pass(
      name: 'ISS (ZARYA)',
      catalogNumber: 25544,
      riseTime: now.add(const Duration(minutes: 5)),
      riseAz: 0,
      setTime: now.add(const Duration(minutes: 12)),
      setAz: 0,
      maxEl: 40,
      maxTime: now.add(const Duration(minutes: 8)),
    ));
    final ProactiveSuggestion s = agent.suggestions.singleWhere(
      (ProactiveSuggestion x) => x.action == ProactiveAction.openSky,
    );
    expect(agent.canCapturePass(s), isTrue);
    final CaptureOutcome? out = await agent.capturePassFor(s);
    expect(out, isA<CaptureApplied>());
    expect(radio.lastFrequencyHz, 145800000);
    expect(radio.lastMode, DemodMode.nfm);
  });

  test('关闭过境提醒开关后过境不提示；重新打开恢复', () async {
    final SettingsService settings = SettingsService(kv: _MemKv(), secure: _MemSecure());
    await _loadSettings(settings);
    settings.stationLat = 10.0;
    settings.stationLon = 20.0;
    settings.stationAlt = 0.0;
    settings.proactivePassReminders = false;
    final DateTime now = DateTime.utc(2026, 12, 17, 10, 0);
    final _FakeRadio radio = _FakeRadio();
    final ProactiveAgentController agent = ProactiveAgentController(
      settings: settings,
      radio: radio,
      clock: () => now,
    );
    addTearDown(agent.dispose);
    agent.updateNextPass(Pass(
      name: 'ISS',
      catalogNumber: 25544,
      riseTime: now.add(const Duration(minutes: 5)),
      riseAz: 0,
      setTime: now.add(const Duration(minutes: 12)),
      setAz: 0,
      maxEl: 42,
      maxTime: now.add(const Duration(minutes: 8)),
    ));
    expect(agent.suggestions.any((ProactiveSuggestion x) => x.action == ProactiveAction.openSky), isFalse);
    settings.proactivePassReminders = true;
    expect(agent.suggestions.any((ProactiveSuggestion x) => x.action == ProactiveAction.openSky), isTrue);
  });

  test('新信号活动 → 生成「检测到信号活动」建议；旧日志不回溯；新活动重新提醒', () async {
    final SettingsService settings = SettingsService(kv: _MemKv(), secure: _MemSecure());
    await _loadSettings(settings);
    settings.addActivity(
      frequencyHz: 145500000,
      levelDbfs: -60,
      mode: 'nfm',
      source: 'squelch',
      epochMsUtc: 1000,
    );
    final _FakeRadio radio = _FakeRadio();
    final ProactiveAgentController agent = ProactiveAgentController(
      settings: settings,
      radio: radio,
    );
    addTearDown(agent.dispose);
    // 构造前的旧活动不产生建议（避免启动即旧事重提）。
    expect(agent.suggestions.any((ProactiveSuggestion x) => x.action == ProactiveAction.openSpectrum), isFalse);

    settings.addActivity(
      frequencyHz: 144800000,
      levelDbfs: -55.5,
      mode: 'nfm',
      source: 'scan',
      epochMsUtc: 2000,
    );
    final ProactiveSuggestion s1 = agent.suggestions.singleWhere(
      (ProactiveSuggestion x) => x.action == ProactiveAction.openSpectrum,
    );
    expect(s1.signalFreqHz, 144800000);
    expect(s1.signalMode, 'nfm');
    expect(s1.signalLevelDbfs, -55.5);

    agent.dismiss(s1.id);
    expect(agent.suggestions.any((ProactiveSuggestion x) => x.action == ProactiveAction.openSpectrum), isFalse);

    settings.addActivity(
      frequencyHz: 145000000,
      levelDbfs: -50,
      mode: 'nfm',
      source: 'squelch',
      epochMsUtc: 3000,
    );
    expect(agent.suggestions.any((ProactiveSuggestion x) => x.action == ProactiveAction.openSpectrum), isTrue);
  });

  testWidgets('信号活动建议卡显示频率/模式/电平，点去频谱触发回调', (tester) async {
    final SettingsService settings = SettingsService(kv: _MemKv(), secure: _MemSecure());
    await _loadSettings(settings);
    final _FakeRadio radio = _FakeRadio();
    final ProactiveAgentController agent = ProactiveAgentController(
      settings: settings,
      radio: radio,
    );
    addTearDown(agent.dispose);
    settings.addActivity(
      frequencyHz: 145800000,
      levelDbfs: -48.2,
      mode: 'nfm',
      source: 'scan',
      epochMsUtc: 4000,
    );
    var opened = 0;
    await tester.pumpWidget(MaterialApp(
      localizationsDelegates: AppLocalizations.localizationsDelegates,
      supportedLocales: AppLocalizations.supportedLocales,
      locale: const Locale('zh'),
      home: Scaffold(
        body: ProactiveBriefingPanel(
          controller: agent,
          onOpenSettings: () {},
          onOpenSky: () {},
          onOpenSpectrum: () => opened++,
        ),
      ),
    ));
    await tester.pump();
    expect(find.text('检测到信号活动'), findsOneWidget);
    expect(find.text('145.8000 MHz · NFM · -48.2 dBFS'), findsOneWidget);
    final Finder go = find.text('去频谱');
    await tester.ensureVisible(go);
    await tester.tap(go);
    await tester.pump();
    expect(opened, 1);
  });
  test('留痕：提议/忽略/重连成功与失败均记录真实动作与错误；清空生效', () async {
    final SettingsService settings = SettingsService(kv: _MemKv(), secure: _MemSecure());
    await _loadSettings(settings);
    settings.rtlHost = '192.168.1.50';
    final _FakeRadio radio = _FakeRadio();
    final ProactiveAgentController agent = ProactiveAgentController(
      settings: settings,
      radio: radio,
      clock: () => DateTime.utc(2026, 12, 17, 10, 0),
    );
    addTearDown(agent.dispose);

    expect(
      agent.audit.any((ProactiveAuditEntry e) =>
          e.kind == ProactiveAuditKind.proposed &&
          e.action == ProactiveAction.reconnectReceiver &&
          e.at == DateTime.utc(2026, 12, 17, 10, 0)),
      isTrue,
    );
    final int proposedBefore = agent.audit
        .where((ProactiveAuditEntry e) => e.kind == ProactiveAuditKind.proposed)
        .length;
    // 条件消失再出现算新事件 → 重新记一次「提议」。
    settings.proactiveReceiverWatch = false;
    settings.proactiveReceiverWatch = true;
    expect(
      agent.audit
          .where((ProactiveAuditEntry e) => e.kind == ProactiveAuditKind.proposed)
          .length,
      proposedBefore + 1,
    );

    agent.dismiss('station_missing');
    expect(agent.audit.first.kind, ProactiveAuditKind.dismissed);
    expect(agent.audit.first.action, ProactiveAction.openSettings);

    expect(await agent.perform(ProactiveAction.reconnectReceiver), isTrue);
    expect(agent.audit[0].kind, ProactiveAuditKind.succeeded);
    expect(agent.audit[1].kind, ProactiveAuditKind.accepted);
    expect(agent.audit[1].action, ProactiveAction.reconnectReceiver);

    agent.clearAudit();
    expect(agent.audit, isEmpty);

    final _FakeRadio bad = _FakeRadio()..failConnect = true;
    final ProactiveAgentController failed = ProactiveAgentController(
      settings: settings,
      radio: bad,
    );
    addTearDown(failed.dispose);
    expect(await failed.reconnectReceiver(), isFalse);
    expect(failed.audit[0].kind, ProactiveAuditKind.failed);
    expect(failed.audit[0].error, contains('connection refused'));
    expect(failed.audit[1].kind, ProactiveAuditKind.accepted);
  });

  test('分项开关：关闭接收机值守/信号活动提醒后对应建议消失，重新打开恢复', () async {
    final SettingsService settings = SettingsService(kv: _MemKv(), secure: _MemSecure());
    await _loadSettings(settings);
    settings.rtlHost = '192.168.1.50';
    settings.stationLat = 10.0;
    settings.stationLon = 20.0;
    settings.stationAlt = 0.0;
    final _FakeRadio radio = _FakeRadio();
    final ProactiveAgentController agent = ProactiveAgentController(
      settings: settings,
      radio: radio,
    );
    addTearDown(agent.dispose);

    expect(
      agent.suggestions.any((ProactiveSuggestion s) => s.id == 'reconnect_receiver'),
      isTrue,
    );
    expect(settings.proactiveReceiverWatch, isTrue);
    settings.proactiveReceiverWatch = false;
    expect(
      agent.suggestions.any((ProactiveSuggestion s) => s.id == 'reconnect_receiver'),
      isFalse,
    );
    settings.proactiveReceiverWatch = true;
    expect(
      agent.suggestions.any((ProactiveSuggestion s) => s.id == 'reconnect_receiver'),
      isTrue,
    );

    settings.addActivity(
      frequencyHz: 145800000,
      levelDbfs: -50,
      mode: 'nfm',
      source: 'scan',
      epochMsUtc: 9000,
    );
    expect(
      agent.suggestions.any((ProactiveSuggestion s) => s.action == ProactiveAction.openSpectrum),
      isTrue,
    );
    settings.proactiveSignalReminders = false;
    expect(
      agent.suggestions.any((ProactiveSuggestion s) => s.action == ProactiveAction.openSpectrum),
      isFalse,
    );
    settings.proactiveSignalReminders = true;
    expect(
      agent.suggestions.any((ProactiveSuggestion s) => s.action == ProactiveAction.openSpectrum),
      isTrue,
    );
  });

  test('退避重连中（reconnecting）仍给出可立即执行的建议；握手/已连接时不提示', () async {
    final SettingsService settings = SettingsService(kv: _MemKv(), secure: _MemSecure());
    await _loadSettings(settings);
    settings.rtlHost = '192.168.1.50';
    final _FakeRadio radio = _FakeRadio();
    radio.setStatus(ConnectionStatus.reconnecting);
    final ProactiveAgentController agent = ProactiveAgentController(
      settings: settings,
      radio: radio,
    );
    addTearDown(agent.dispose);
    expect(
      agent.suggestions.any((ProactiveSuggestion s) => s.id == 'reconnect_receiver'),
      isTrue,
    );
    radio.setStatus(ConnectionStatus.connecting);
    expect(
      agent.suggestions.any((ProactiveSuggestion s) => s.id == 'reconnect_receiver'),
      isFalse,
    );
    radio.setStatus(ConnectionStatus.reconnecting);
    expect(
      agent.suggestions.any((ProactiveSuggestion s) => s.id == 'reconnect_receiver'),
      isTrue,
    );
    radio.setStatus(ConnectionStatus.connected);
    expect(
      agent.suggestions.any((ProactiveSuggestion s) => s.id == 'reconnect_receiver'),
      isFalse,
    );
  });

  test('离线星历：updateNextPass(offline:true) 建议带 passOffline；同一场改在线会刷新', () async {
    final SettingsService settings = SettingsService(kv: _MemKv(), secure: _MemSecure());
    await _loadSettings(settings);
    settings.stationLat = 10.0;
    settings.stationLon = 20.0;
    settings.stationAlt = 0.0;
    final DateTime now = DateTime.utc(2026, 12, 17, 10, 0);
    final _FakeRadio radio = _FakeRadio();
    final ProactiveAgentController agent = ProactiveAgentController(
      settings: settings,
      radio: radio,
      clock: () => now,
    );
    addTearDown(agent.dispose);
    final Pass pass = Pass(
      name: 'ISS',
      catalogNumber: 25544,
      riseTime: now.add(const Duration(minutes: 5)),
      riseAz: 0,
      setTime: now.add(const Duration(minutes: 12)),
      setAz: 0,
      maxEl: 42,
      maxTime: now.add(const Duration(minutes: 8)),
    );
    agent.updateNextPass(pass, offline: true);
    ProactiveSuggestion s = agent.suggestions.singleWhere(
      (ProactiveSuggestion x) => x.action == ProactiveAction.openSky,
    );
    expect(s.passOffline, isTrue);

    // 同一场、同一对象改回在线（联网成功）→ 仍会刷新为 false。
    agent.updateNextPass(pass, offline: false);
    s = agent.suggestions.singleWhere(
      (ProactiveSuggestion x) => x.action == ProactiveAction.openSky,
    );
    expect(s.passOffline, isFalse);
  });

  testWidgets('离线星历过境建议卡显示「离线星历·可能偏差」徽标，在线时不显示', (tester) async {
    final SettingsService settings = SettingsService(kv: _MemKv(), secure: _MemSecure());
    await _loadSettings(settings);
    settings.stationLat = 10.0;
    settings.stationLon = 20.0;
    settings.stationAlt = 0.0;
    final DateTime now = DateTime.utc(2026, 12, 17, 10, 0);
    final _FakeRadio radio = _FakeRadio();
    final ProactiveAgentController agent = ProactiveAgentController(
      settings: settings,
      radio: radio,
      clock: () => now,
    );
    addTearDown(agent.dispose);
    final Pass pass = Pass(
      name: 'ISS',
      catalogNumber: 25544,
      riseTime: now.add(const Duration(minutes: 5)),
      riseAz: 0,
      setTime: now.add(const Duration(minutes: 12)),
      setAz: 0,
      maxEl: 42,
      maxTime: now.add(const Duration(minutes: 8)),
    );
    agent.updateNextPass(pass, offline: true);
    await tester.pumpWidget(MaterialApp(
      localizationsDelegates: AppLocalizations.localizationsDelegates,
      supportedLocales: AppLocalizations.supportedLocales,
      locale: const Locale('zh'),
      home: Scaffold(
        body: SingleChildScrollView(
          child: ProactiveBriefingPanel(controller: agent),
        ),
      ),
    ));
    await tester.pump();
    expect(find.text('离线星历·可能偏差'), findsOneWidget);

    agent.updateNextPass(pass, offline: false);
    await tester.pump();
    expect(find.text('离线星历·可能偏差'), findsNothing);
  });

  testWidgets('面板显示最近动作留痕与下一场过境行，清空按钮生效', (tester) async {
    final SettingsService settings = SettingsService(kv: _MemKv(), secure: _MemSecure());
    await _loadSettings(settings);
    settings.rtlHost = '192.168.1.50';
    settings.stationLat = 10.0;
    settings.stationLon = 20.0;
    settings.stationAlt = 0.0;
    final _FakeRadio radio = _FakeRadio();
    final ProactiveAgentController agent = ProactiveAgentController(
      settings: settings,
      radio: radio,
      clock: () => DateTime.utc(2026, 12, 17, 10, 2),
    );
    addTearDown(agent.dispose);
    agent.updateNextPass(Pass(
      name: 'ISS',
      catalogNumber: 25544,
      riseTime: DateTime.utc(2026, 12, 17, 20, 30),
      riseAz: 0,
      setTime: DateTime.utc(2026, 12, 17, 20, 40),
      setAz: 0,
      maxEl: 40,
      maxTime: DateTime.utc(2026, 12, 17, 20, 35),
    ));
    await tester.pumpWidget(MaterialApp(
      localizationsDelegates: AppLocalizations.localizationsDelegates,
      supportedLocales: AppLocalizations.supportedLocales,
      locale: const Locale('zh'),
      home: Scaffold(
        body: SingleChildScrollView(
          child: ProactiveBriefingPanel(controller: agent),
        ),
      ),
    ));
    await tester.pump();

    expect(find.textContaining('下一事件：ISS'), findsOneWidget);
    // 留痕默认折叠：明细不在屏上，点开才显示。
    expect(find.text('最近动作（本次会话）'), findsOneWidget);
    expect(find.textContaining('已感知并提议'), findsNothing);
    await tester.ensureVisible(find.text('最近动作（本次会话）'));
    await tester.tap(find.text('最近动作（本次会话）'));
    await tester.pump();
    expect(find.textContaining('已感知并提议'), findsWidgets);
    final Finder clear = find.text('清空');
    await tester.ensureVisible(clear);
    await tester.tap(clear);
    await tester.pump();
    expect(find.text('最近动作（本次会话）'), findsNothing);
  });
}
