import 'dart:async';
import 'dart:convert';

import 'package:flutter/foundation.dart';

import '../models/satellite.dart';
import 'gnss_fix.dart';
import 'nmea_parser.dart';
import 'usb_serial_port.dart';

enum UsbGnssStatus {
  idle,
  unsupported,
  noDevice,
  waitingPermission,
  permissionDenied,
  connected,
  readFailed,
  reconnecting,
  stopping,
  stopFailed,
  stopped,
}

/// Hardware-release state for the current run. [UsbGnssStatus.stopped] is only
/// published after this reaches [UsbGnssCloseState.closed].
enum UsbGnssCloseState { idle, stopping, closed, failed }

/// Application-level USB GNSS lifecycle. Coordinates exist only in memory and are
/// exposed through [stationStream]; this service never writes SettingsService.
class UsbGnssController extends ChangeNotifier {
  UsbGnssController({
    required UsbSerialPort port,
    DateTime Function()? clock,
    Timer Function(Duration, void Function())? timerFactory,
    Duration Function(int attempt)? backoff,

    /// Receives fire-and-forget close failures from [dispose]. Failed release
    /// state is retained even if this callback throws.
    FutureOr<void> Function(Object error, StackTrace stackTrace)? onCloseError,
  }) : _port = port,
       _clock = clock ?? DateTime.now,
       _timerFactory =
           timerFactory ?? ((duration, callback) => Timer(duration, callback)),
       _backoff = backoff ?? _defaultBackoff,
       _onCloseError = onCloseError ?? _defaultCloseErrorHandler;

  final UsbSerialPort _port;
  final DateTime Function() _clock;
  final Timer Function(Duration, void Function()) _timerFactory;
  final Duration Function(int attempt) _backoff;
  final FutureOr<void> Function(Object error, StackTrace stackTrace)
  _onCloseError;
  final _stations = StreamController<Station>.broadcast(sync: true);
  late NmeaParser _parser = NmeaParser();
  late GnssFixMerger _merger = GnssFixMerger(clock: _clock);
  StreamSubscription<UsbSerialData>? _readSub;
  StreamSubscription<UsbSerialSession>? _sessionSub;
  StreamSubscription<UsbSerialFailure>? _failureSub;
  StreamSubscription<bool>? _hotplugSub;
  Timer? _staleTimer;
  Timer? _reconnectTimer;
  Timer? _scanTimer;
  Timer? _silenceTimer;
  Timer? _stallTimer;
  int _rxBytes = 0;
  DateTime? _lastDataAt;
  DateTime? _stalledSince;
  String? _stallReason;
  String? _noDataReason;
  DateTime? _lastPublishedAt;
  bool _hasPublishedFix = false;
  UsbGnssStatus _status = UsbGnssStatus.idle;
  UsbSerialSession? _active;
  String _line = '';
  String? _error;
  bool _running = false;
  bool _connecting = false;
  bool _permissionDenied = false;
  bool _disposed = false;
  UsbGnssCloseState _closeState = UsbGnssCloseState.idle;
  Future<void>? _pendingStop;
  int _runGeneration = 0;
  int _attemptGeneration = 0;
  int _retryAttempt = 0;
  int? _preferredDeviceId;

  UsbGnssStatus get status => _status;
  UsbGnssCloseState get closeState => _closeState;
  GnssFix get fix => _merger.getFix();
  UsbSerialSession? get session => _active;
  String? get error => _error;

  /// 口开着却一字节都没收到时的原因；收到数据、换会话或停止后清空。
  ///
  /// 「连上了但没数据」与「在搜星」是两件事：前者要换口/确认模块输出 NMEA，
  /// 后者只能等。没有数据**不等于**没有硬件（与桌面 GNSS 同一条纪律）。
  String? get noDataReason => _noDataReason;

  /// 会话中曾收到过数据，随后连续 10 s 没有新字节：链路开着但模块不再推送。
  /// 非空后界面不得再显示成「等待定位」（那是刚上电搜星的正常状态）。
  DateTime? get stalledSince => _stalledSince;
  bool get dataStalled => _stalledSince != null;
  String? get stallReason => _stallReason;
  DateTime? get lastDataAt => _lastDataAt;
  Stream<Station> get stationStream => _stations.stream;

  static const Duration _stallWindow = Duration(seconds: 10);

  static void _defaultCloseErrorHandler(Object error, StackTrace stackTrace) {
    debugPrint('USB GNSS close failed: $error\n$stackTrace');
  }

  static Duration _defaultBackoff(int attempt) {
    final milliseconds = 500 * (1 << attempt.clamp(0, 6));
    return Duration(milliseconds: milliseconds.clamp(500, 30000));
  }

  void start() {
    if (_disposed || _running) return;
    if (!_port.supportsUsbHost) {
      _setStatus(UsbGnssStatus.unsupported);
      return;
    }
    _running = true;
    // A restart supersedes an older stop for all observable state. Its close
    // future still completes independently, but can no longer publish a result.
    _pendingStop = null;
    _setCloseState(UsbGnssCloseState.idle);
    _error = null;
    _retryAttempt = 0;
    _permissionDenied = false;
    _readSub = _port.readData.listen(_onData);
    _sessionSub = _port.openedSessions.listen(_onSession);
    _failureSub = _port.terminalErrors.listen(_onFailure);
    _hotplugSub = _port.hotplugState.listen(_onHotplug);
    final run = ++_runGeneration;
    unawaited(_connect(run));
  }

  Future<void> _connect(int run) async {
    if (!_isRunning(run) || _connecting || _permissionDenied) return;
    _connecting = true;
    _reconnectTimer = null;
    _scanTimer?.cancel();
    _scanTimer = null;
    final attempt = ++_attemptGeneration;
    try {
      if (_error != null) _setStatus(UsbGnssStatus.reconnecting);
      final devices = (await _port.listDevices())
          .where((device) => device.hasBulkIn && device.serialCandidate)
          .toList();
      if (!_isRunning(run, attempt)) return;
      if (devices.isEmpty) {
        _preferredDeviceId = null;
        _resetFix();
        _setStatus(UsbGnssStatus.noDevice);
        _scanTimer = _timerFactory(const Duration(seconds: 2), () {
          if (_isRunning(run)) unawaited(_connect(run));
        });
        return;
      }
      final device = devices.firstWhere(
        (item) => item.deviceId == _preferredDeviceId,
        orElse: () => devices.first,
      );
      final result = await _port.open(deviceId: device.deviceId);
      if (!_isRunning(run, attempt)) return;
      switch (result.status) {
        case UsbOpenStatus.opened:
          if (_active == null && result.generation > 0) {
            _onSession(
              UsbSerialSession(
                generation: result.generation,
                sessionId: result.sessionId,
                deviceId: device.deviceId,
                baud: 9600,
                baudConfigured: result.baudConfigured,
                limitation: result.limitation,
              ),
            );
          }
        case UsbOpenStatus.permissionPending:
          _setStatus(UsbGnssStatus.waitingPermission);
        case UsbOpenStatus.failed:
          _unexpectedFailure(result.reason ?? 'USB GNSS 打开失败', run);
        case UsbOpenStatus.stopped:
          break;
      }
    } catch (error) {
      if (!_isRunning(run, attempt)) return;
      _unexpectedFailure('USB GNSS 枚举/打开失败：$error', run);
    } finally {
      // A stopped/replaced attempt must not clear the flag of a newer connect.
      if (_attemptGeneration == attempt) _connecting = false;
    }
  }

  bool _isRunning(int run, [int? attempt]) =>
      _running &&
      !_disposed &&
      _runGeneration == run &&
      (attempt == null || _attemptGeneration == attempt);

  void _onSession(UsbSerialSession session) {
    if (!_running || _disposed) return;
    final active = _active;
    if (active != null &&
        (active.generation == session.generation ||
            session.generation < active.generation)) {
      return;
    }
    _active = session;
    _preferredDeviceId = session.deviceId;
    _resetFix();
    _error = null;
    _retryAttempt = 0;
    _permissionDenied = false;
    _reconnectTimer?.cancel();
    _reconnectTimer = null;
    _setStatus(UsbGnssStatus.connected);
    // 口开了不等于有数据：5 s 内一字节都没来，多半是接错口/模块不输出 NMEA。
    _rxBytes = 0;
    _noDataReason = null;
    _silenceTimer?.cancel();
    _silenceTimer = _timerFactory(const Duration(seconds: 5), _checkSilence);
    _stallTimer?.cancel();
    _stallTimer = null;
    _lastDataAt = null;
    _stalledSince = null;
    _stallReason = null;
  }

  void _checkSilence() {
    _silenceTimer = null;
    if (!_running || _disposed || _active == null) return;
    if (_rxBytes > 0) return;
    _noDataReason = '串口已打开，但 5 s 内没有收到任何数据：换一个 USB 口，'
        '或确认这个模块确实输出 NMEA';
    notifyListeners();
  }

  void _onData(UsbSerialData chunk) {
    final active = _active;
    if (!_running ||
        active == null ||
        active.generation != chunk.session.generation ||
        active.sessionId != chunk.session.sessionId) {
      return;
    }
    _rxBytes += chunk.bytes.length;
    _lastDataAt = _clock();
    final wasStalled = _stallReason != null;
    // 收到过任何字节就不再判「口开着没数据」：此刻即使没有 fix，也是在搜星。
    _silenceTimer?.cancel();
    _silenceTimer = null;
    _noDataReason = null;
    // 数据恢复：撤销「会话中数据中断」，并重新计 10 s 静默窗口。
    _stalledSince = null;
    _stallReason = null;
    if (wasStalled) notifyListeners();
    _line += ascii.decode(chunk.bytes, allowInvalid: true);
    var newline = _line.indexOf('\n');
    while (newline >= 0) {
      final line = _line.substring(0, newline).replaceAll('\r', '');
      _line = _line.substring(newline + 1);
      final record = _parser.parse(line, now: _clock());
      if (record != null) {
        _merger.feed(record);
        final current = fix;
        if (current.hasFix) {
          _hasPublishedFix = true;
          _lastPublishedAt = _clock();
          _scheduleFixExpiry();
          _stations.add(
            Station(
              lat: current.latitude!,
              lon: current.longitude!,
              alt: (current.altitudeM ?? 0) / 1000,
            ),
          );
        }
        notifyListeners();
      }
      newline = _line.indexOf('\n');
    }
    if (_line.length > 4096) _line = '';
    _armStallTimer();
  }

  /// 数据静默看门狗：有 fix 过期计时器在跑时由它统一负责（10 s 静默与
  /// fix 过期同一时刻，避免重复通知/双计时器）；否则单独计时。
  void _armStallTimer({Duration? after}) {
    _stallTimer?.cancel();
    _stallTimer = null;
    if (!_running || _disposed || _active == null || _lastDataAt == null) {
      return;
    }
    if (_staleTimer != null) return;
    _stallTimer = _timerFactory(after ?? _stallWindow, _checkStall);
  }

  void _markStalled() {
    if (_stalledSince != null) return;
    _stalledSince = _clock();
    _stallReason =
        '已 ${_stallWindow.inSeconds} s 没有收到 USB GNSS 数据：'
        '检查模块供电/USB 线是否松动，或重新插拔后再试';
  }

  void _checkStall() {
    _stallTimer = null;
    if (!_running || _disposed || _active == null || _lastDataAt == null) {
      return;
    }
    if (_staleTimer != null) return;
    _markStalled();
    notifyListeners();
  }

  /// fix 刚过期时顺带判定数据是否也已静默（同一次 notify 里完成，不重复通知）。
  void _noteSilenceAfterExpiry() {
    final last = _lastDataAt;
    if (last == null) return;
    final silent = _clock().difference(last);
    if (silent >= _stallWindow) {
      _markStalled();
      return;
    }
    final remaining = _stallWindow - silent;
    _armStallTimer(
      after: remaining > Duration.zero ? remaining : const Duration(milliseconds: 1),
    );
  }

  void _onFailure(UsbSerialFailure failure) {
    final active = _active;
    if (active != null &&
        (failure.generation != active.generation ||
            failure.sessionId != active.sessionId)) {
      return;
    }
    if (!_isRunning(_runGeneration)) return;
    if (failure.kind == UsbSerialFailureKind.permissionDenied) {
      _active = null;
      _resetFix();
      _error = failure.reason;
      _reconnectTimer?.cancel();
      _reconnectTimer = null;
      _permissionDenied = true;
      _setStatus(UsbGnssStatus.permissionDenied);
      return;
    }
    _unexpectedFailure(failure.reason, _runGeneration);
  }

  void _unexpectedFailure(String reason, int run) {
    if (!_isRunning(run)) return;
    _active = null;
    _resetFix();
    _error = reason;
    _reconnectTimer?.cancel();
    _reconnectTimer = null;
    _setStatus(UsbGnssStatus.readFailed);
    final retry = _retryAttempt++;
    _reconnectTimer = _timerFactory(_backoff(retry), () {
      if (_isRunning(run)) unawaited(_connect(run));
    });
  }

  void _onHotplug(bool attached) {
    if (!attached || !_running || _active != null) return;
    _permissionDenied = false;
    _reconnectTimer?.cancel();
    _reconnectTimer = null;
    final run = _runGeneration;
    unawaited(_connect(run));
  }

  /// 应用回到前台：若服务仍在运行且当前没有活跃连接/进行中的连接（退避或扫描
  /// 等待中），取消等待立即重试一次。权限被拒后用户可能已去系统设置打开权限
  /// 再回来：清掉拒绝标记重试一次；仍无权限会在 _onFailure 里重新置位并停下，
  /// 不会形成弹窗循环。
  void onAppResumed() {
    if (_disposed || !_running || _connecting) return;
    if (_active != null) return;
    _permissionDenied = false;
    _scanTimer?.cancel();
    _scanTimer = null;
    _reconnectTimer?.cancel();
    _reconnectTimer = null;
    unawaited(_connect(_runGeneration));
  }

  void _scheduleFixExpiry() {
    _staleTimer?.cancel();
    _stallTimer?.cancel();
    _stallTimer = null;
    final last = _lastPublishedAt;
    if (!_hasPublishedFix || last == null) {
      _staleTimer = null;
      return;
    }
    final remaining = _merger.fixStale - _clock().difference(last);
    // A zero-delay timer would spin when the injected clock is exactly on the
    // boundary; GnssFixMerger only expires strictly after that boundary.
    final delay = remaining > Duration.zero
        ? remaining
        : const Duration(milliseconds: 1);
    _staleTimer = _timerFactory(delay, () {
      _staleTimer = null;
      if (!_running || _disposed || !_hasPublishedFix) return;
      if (fix.hasFix) {
        _scheduleFixExpiry();
        return;
      }
      _hasPublishedFix = false;
      _lastPublishedAt = null;
      _noteSilenceAfterExpiry();
      notifyListeners();
    });
  }

  void _resetFix() {
    _parser = NmeaParser();
    _merger = GnssFixMerger(clock: _clock);
    _line = '';
    _staleTimer?.cancel();
    _staleTimer = null;
    _lastPublishedAt = null;
    _hasPublishedFix = false;
    _silenceTimer?.cancel();
    _silenceTimer = null;
    _noDataReason = null;
    _stallTimer?.cancel();
    _stallTimer = null;
    _lastDataAt = null;
    _stalledSince = null;
    _stallReason = null;
  }

  Future<void> stop() {
    if (_disposed) return Future<void>.value();
    final pending = _pendingStop;
    if (pending != null) return pending;
    if (!_running &&
        _status == UsbGnssStatus.stopped &&
        _closeState == UsbGnssCloseState.closed) {
      return Future<void>.value();
    }

    late final Future<void> stopping;
    stopping = _stop().whenComplete(() {
      if (identical(_pendingStop, stopping)) _pendingStop = null;
    });
    _pendingStop = stopping;
    return stopping;
  }

  Future<void> _stop() async {
    final run = ++_runGeneration;
    _running = false;
    _attemptGeneration++;
    _connecting = false;
    _reconnectTimer?.cancel();
    _reconnectTimer = null;
    _scanTimer?.cancel();
    _scanTimer = null;
    _silenceTimer?.cancel();
    _silenceTimer = null;
    _noDataReason = null;
    _stallTimer?.cancel();
    _stallTimer = null;

    // Detach this run before invoking close so an immediate restart owns new
    // subscriptions. Cancellation is best-effort local cleanup; hardware-release
    // truth depends only on close, not on stream cancellation timing.
    final readSub = _readSub;
    final sessionSub = _sessionSub;
    final failureSub = _failureSub;
    final hotplugSub = _hotplugSub;
    if (readSub != null) unawaited(readSub.cancel());
    if (sessionSub != null) unawaited(sessionSub.cancel());
    if (failureSub != null) unawaited(failureSub.cancel());
    if (hotplugSub != null) unawaited(hotplugSub.cancel());
    _readSub = null;
    _sessionSub = null;
    _failureSub = null;
    _hotplugSub = null;
    _active = null;
    _resetFix();
    _error = null;

    try {
      // Start close before notifying so even a re-entrant listener restart
      // cannot make this stop close the newly opened run.
      final closing = _port.close();
      _setCloseState(UsbGnssCloseState.stopping);
      _setStatus(UsbGnssStatus.stopping);
      await closing;
      if (!_isCurrentStop(run)) return;
      _error = null;
      _setCloseState(UsbGnssCloseState.closed);
      _setStatus(UsbGnssStatus.stopped);
    } catch (error) {
      if (_isCurrentStop(run)) {
        _error = _closeFailureMessage(error);
        _setCloseState(UsbGnssCloseState.failed);
        _setStatus(UsbGnssStatus.stopFailed);
      }
      rethrow;
    }
  }

  bool _isCurrentStop(int run) =>
      !_disposed && !_running && _runGeneration == run;

  void _setCloseState(UsbGnssCloseState value) {
    if (_closeState == value || _disposed) return;
    _closeState = value;
    notifyListeners();
  }

  void _setStatus(UsbGnssStatus value) {
    if (_status == value || _disposed) return;
    _status = value;
    notifyListeners();
  }

  Future<void> _closeAfterDispose() async {
    try {
      await _port.close();
      _closeState = UsbGnssCloseState.closed;
      _status = UsbGnssStatus.stopped;
      _error = null;
    } catch (error, stackTrace) {
      _closeState = UsbGnssCloseState.failed;
      _status = UsbGnssStatus.stopFailed;
      _error = _closeFailureMessage(error);
      await _reportCloseError(error, stackTrace);
    }
  }

  Future<void> _reportCloseError(Object error, StackTrace stackTrace) async {
    try {
      await _onCloseError(error, stackTrace);
    } catch (callbackError, callbackStack) {
      // A logger/error hook must not turn fire-and-forget disposal into an
      // unhandled exception or hide the original close failure.
      debugPrint('USB GNSS close failed: $error\n$stackTrace');
      debugPrint(
        'USB GNSS close error callback failed: '
        '$callbackError\n$callbackStack',
      );
    }
  }

  static String _closeFailureMessage(Object error) => 'USB GNSS 关闭失败：$error';

  @override
  void dispose() {
    if (_disposed) return;
    _running = false;
    _runGeneration++;
    _attemptGeneration++;
    _connecting = false;
    _reconnectTimer?.cancel();
    _scanTimer?.cancel();
    _staleTimer?.cancel();
    _silenceTimer?.cancel();
    _stallTimer?.cancel();
    _readSub?.cancel();
    _sessionSub?.cancel();
    _failureSub?.cancel();
    _hotplugSub?.cancel();
    _active = null;
    _pendingStop = null;
    _closeState = UsbGnssCloseState.stopping;
    _status = UsbGnssStatus.stopping;
    _disposed = true;
    unawaited(_closeAfterDispose());
    unawaited(_stations.close());
    super.dispose();
  }
}
