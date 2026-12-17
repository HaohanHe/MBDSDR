// SPDX-License-Identifier: MIT
//
// 主动 Agent v1：本地规则值守层（不需要 API key、不发网络请求、不伪造数据）。
//
// 设计边界（来自 product-design Audit）：
//   * 感知：只读取真实状态（SettingsService / RadioApi / StationController）；
//   * 判断：确定性规则，只在“有可执行动作”时给出建议，宁缺毋滥；
//   * 同意：建议必须由用户点动作才执行；忽略（dismiss）在条件恢复前不再提示；
//   * 诚实：动作失败保留真实错误；不显示假状态、不自动发射、不落盘位置。
//
// 建议只携带 id/动作/真实参数，文案由 UI 按当前语言渲染（见 ProactiveBriefingPanel）。
library;

import 'package:flutter/foundation.dart';

import '../app/station_controller.dart';
import '../astro/passes.dart';
import '../models/activity_log.dart';
import '../models/radio_state.dart';
import '../models/satellite.dart';
import '../models/satellite_downlink.dart';
import 'satellite_capture.dart';
import 'radio_controller.dart';
import 'settings_service.dart';

enum ProactiveAction { reconnectReceiver, openSettings, openSky, openSpectrum }

@immutable
class ProactiveSuggestion {
  const ProactiveSuggestion({
    required this.id,
    required this.action,
    this.host,
    this.port,
    this.passName,
    this.passRise,
    this.passMaxEl,
    this.pass,
    this.signalFreqHz,
    this.signalMode,
    this.signalLevelDbfs,
  });

  final String id;
  final ProactiveAction action;
  final String? host;
  final int? port;
  final String? passName;
  final DateTime? passRise;
  final double? passMaxEl;
  final Pass? pass;
  final int? signalFreqHz;
  final String? signalMode;
  final double? signalLevelDbfs;
}

class ProactiveAgentController extends ChangeNotifier {
  ProactiveAgentController({
    required this.settings,
    required this.radio,
    this.stations,
    DateTime Function()? clock,
  }) : _clock = clock ?? DateTime.now {
    final List<ActivityEntry> initial = settings.activities;
    _lastActivityKey = initial.isEmpty ? null : _activityKey(initial.first);
    settings.addListener(_refresh);
    if (radio is Listenable) (radio as Listenable).addListener(_refresh);
    stations?.addListener(_refresh);
    _refresh();
  }

  final SettingsService settings;
  final RadioApi radio;
  final StationController? stations;
  final DateTime Function() _clock;

  /// 最近一次由天空页提供的下一场可用过境（无站址/无 TLE 时为 null）。
  Pass? _nextPass;

  /// 最近一条新到的真实信号活动（仅由构造后的新增活动触发，不回溯旧日志）。
  ActivityEntry? _latestSignal;
  String? _lastActivityKey;
  final Set<String> _dismissed = <String>{};
  bool _busyReconnect = false;
  String? _actionError;
  bool _disposed = false;

  bool get receiverConnected => radio.status == ConnectionStatus.connected;
  bool get receiverConfigured => settings.rtlHost.trim().isNotEmpty;
  bool get receiverConnecting =>
      radio.status == ConnectionStatus.connecting ||
      radio.status == ConnectionStatus.reconnecting;
  String? get receiverError => radio.errorMessage;
  bool get stationReady =>
      stations?.station != null ||
      (stations == null && settings.hasManualStation);
  bool get chatConfigured => settings.apiKey.trim().isNotEmpty;
  bool get enabled => settings.proactiveLocalEnabled;
  bool get busyReconnect => _busyReconnect;
  String? get actionError => _actionError;

  /// 天空页推送下一场过境；null 表示当前没有可用预测。
  void updateNextPass(Pass? pass) {
    if (_disposed) return;
    if (identical(_nextPass, pass) ||
        (_nextPass?.name == pass?.name &&
            _nextPass?.riseTime == pass?.riseTime &&
            _nextPass?.maxEl == pass?.maxEl)) {
      return;
    }
    _nextPass = pass;
    _refresh();
  }

  /// 当前对用户可见的主动建议（已过滤忽略项）。
  List<ProactiveSuggestion> get suggestions => enabled
      ? _rawSuggestions()
            .where((ProactiveSuggestion s) => !_dismissed.contains(s.id))
            .toList(growable: false)
      : const <ProactiveSuggestion>[];

  List<ProactiveSuggestion> _rawSuggestions() {
    final List<ProactiveSuggestion> out = <ProactiveSuggestion>[];
    if (receiverConfigured && !receiverConnected && !receiverConnecting) {
      out.add(
        ProactiveSuggestion(
          id: 'reconnect_receiver',
          action: ProactiveAction.reconnectReceiver,
          host: settings.rtlHost.trim(),
          port: settings.rtlPort,
        ),
      );
    }
    final Pass? pass = _nextPass;
    if (settings.proactivePassReminders && stationReady && pass != null) {
      final DateTime now = _clock().toUtc();
      final Duration untilRise = pass.riseTime.toUtc().difference(now);
      final bool soon =
          untilRise <= const Duration(minutes: 15) &&
          pass.setTime.toUtc().isAfter(now);
      if (soon) {
        out.add(
          ProactiveSuggestion(
            id: 'pass_${pass.name}_${pass.riseTime.toUtc().millisecondsSinceEpoch}',
            action: ProactiveAction.openSky,
            passName: pass.name,
            passRise: pass.riseTime,
            passMaxEl: pass.maxEl,
            pass: pass,
          ),
        );
      }
    }
    final ActivityEntry? sig = _latestSignal;
    if (sig != null) {
      out.add(
        ProactiveSuggestion(
          id: 'signal_${sig.epochMsUtc}_${sig.frequencyHz}',
          action: ProactiveAction.openSpectrum,
          signalFreqHz: sig.frequencyHz,
          signalMode: sig.mode,
          signalLevelDbfs: sig.levelDbfs,
        ),
      );
    }
    if (!stationReady) {
      out.add(
        const ProactiveSuggestion(
          id: 'station_missing',
          action: ProactiveAction.openSettings,
        ),
      );
    }
    return out;
  }

  static String? _activityKey(ActivityEntry? a) => a == null
      ? null
      : '${a.epochMsUtc}_${a.frequencyHz}_${a.source}';

  /// 当前是否有真实测站（USB/桌面/手填任一仲裁结果）。
  Station? get station =>
      stations?.station ??
      (settings.hasManualStation
          ? Station(
              lat: settings.stationLat!,
              lon: settings.stationLon!,
              alt: settings.stationAlt!,
            )
          : null);

  /// 该过境建议是否能「捕获到下行」：接收机已连接且目录含真实下行频率。
  bool canCapturePass(ProactiveSuggestion s) =>
      s.pass != null &&
      satelliteDownlink(s.pass!.catalogNumber) != null &&
      receiverConnected;

  /// 用户点击「捕获」后执行一次真实调谐（一次性多普勒偏置，不实时跟踪）。
  Future<CaptureOutcome?> capturePassFor(ProactiveSuggestion s) async {
    final Pass? p = s.pass;
    if (p == null) return null;
    return capturePass(
      radio: radio,
      pass: p,
      tle: null,
      station: station,
      now: _clock(),
    );
  }

  /// 忽略某条建议：直到该条件先消失再出现之前，不再提示（防重复打扰）。
  void dismiss(String id) {
    if (_disposed || _dismissed.contains(id)) return;
    _dismissed.add(id);
    notifyListeners();
  }

  /// 执行建议的主动作；返回是否成功。失败原因保存在 [actionError]。
  Future<bool> perform(ProactiveAction action) async {
    if (_disposed) return false;
    switch (action) {
      case ProactiveAction.reconnectReceiver:
        return reconnectReceiver();
      case ProactiveAction.openSettings:
      case ProactiveAction.openSky:
      case ProactiveAction.openSpectrum:
        return true;
    }
  }

  /// 真实重连接收机：使用已保存的 host/port 调 RadioApi.connect。
  Future<bool> reconnectReceiver() async {
    if (_disposed || _busyReconnect) return false;
    final String host = settings.rtlHost.trim();
    if (host.isEmpty) return false;
    _busyReconnect = true;
    _actionError = null;
    notifyListeners();
    try {
      await radio.connect(host, settings.rtlPort);
      // 用户已同意这次重连：先压住，等条件真正变化后自然恢复。
      _dismissed.add('reconnect_receiver');
      return true;
    } catch (e) {
      _actionError = '$e';
      return false;
    } finally {
      _busyReconnect = false;
      if (!_disposed) notifyListeners();
    }
  }

  void _refresh() {
    if (_disposed) return;
    final List<ActivityEntry> acts = settings.activities;
    final ActivityEntry? latest = acts.isEmpty ? null : acts.first;
    final String? key = _activityKey(latest);
    if (key != _lastActivityKey) {
      _lastActivityKey = key;
      _latestSignal = latest;
    }
    // 条件已消失的忽略项要清掉，之后同类事件可以重新提醒。
    final Set<String> activeIds = _rawSuggestions()
        .map((ProactiveSuggestion s) => s.id)
        .toSet();
    _dismissed.removeWhere((String id) => !activeIds.contains(id));
    notifyListeners();
  }

  @override
  void dispose() {
    if (_disposed) return;
    _disposed = true;
    settings.removeListener(_refresh);
    if (radio is Listenable) (radio as Listenable).removeListener(_refresh);
    stations?.removeListener(_refresh);
    super.dispose();
  }
}
