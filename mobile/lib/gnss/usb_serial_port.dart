// USB-serial contract: every frame, opened session and terminal error carries the
// native generation/session identity. PlatformUsbSerialPort discards late generations.
library;

import 'dart:async';

import 'package:flutter/foundation.dart';
import 'package:flutter/services.dart';

const String kUsbBaudLimitation = '未识别或未配置 USB 串口芯片，仅透传模块当前速率';

class UsbDeviceInfo {
  const UsbDeviceInfo({
    required this.deviceId,
    required this.productName,
    required this.manufacturerName,
    required this.vidPid,
    this.hasBulkIn = false,
    this.serialCandidate = false,
  });

  final int deviceId;
  final String productName;
  final String manufacturerName;
  final String vidPid;
  final bool hasBulkIn;
  final bool serialCandidate;

  static UsbDeviceInfo? fromMap(Object? m) {
    if (m is! Map) return null;
    final id = (m['deviceId'] as num?)?.toInt();
    if (id == null) return null;
    return UsbDeviceInfo(
      deviceId: id,
      productName: m['productName'] as String? ?? '',
      manufacturerName: m['manufacturerName'] as String? ?? '',
      vidPid: m['vidPid'] as String? ?? '',
      hasBulkIn: m['hasBulkIn'] == true,
      serialCandidate: m['serialCandidate'] == true,
    );
  }
}

enum UsbOpenStatus { opened, permissionPending, failed, stopped }

class UsbOpenResult {
  const UsbOpenResult({
    required this.status,
    this.generation = 0,
    this.sessionId = 0,
    this.reason,
    this.baudConfigured = false,
    this.limitation,
  });

  final UsbOpenStatus status;
  final int generation;
  final int sessionId;
  final String? reason;
  final bool baudConfigured;
  final String? limitation;
  bool get opened => status == UsbOpenStatus.opened;
}

class UsbSerialSession {
  const UsbSerialSession({
    required this.generation,
    required this.sessionId,
    required this.deviceId,
    required this.baud,
    this.baudConfigured = false,
    this.limitation = kUsbBaudLimitation,
  });

  final int generation;
  final int sessionId;
  final int deviceId;
  final int baud;
  final bool baudConfigured;
  final String? limitation;
}

class UsbSerialData {
  const UsbSerialData({required this.session, required this.bytes});
  final UsbSerialSession session;
  final Uint8List bytes;
}

enum UsbSerialFailureKind { readFailed, detached, permissionDenied, openFailed }

class UsbSerialFailure {
  const UsbSerialFailure({
    required this.kind,
    required this.reason,
    required this.generation,
    required this.sessionId,
    required this.deviceId,
    required this.baud,
  });

  final UsbSerialFailureKind kind;
  final String reason;
  final int generation;
  final int sessionId;
  final int deviceId;
  final int baud;
}

abstract class UsbSerialPort {
  bool get supportsUsbHost;
  Future<List<UsbDeviceInfo>> listDevices();
  Future<UsbOpenResult> open({required int deviceId, int baud = 9600});
  Stream<UsbSerialData> get readData;
  Stream<Uint8List> get readBytes;
  Stream<UsbSerialSession> get openedSessions;
  Stream<UsbSerialFailure> get terminalErrors;
  Stream<bool> get hotplugState;
  Future<void> close();
}

class PlatformUsbSerialPort implements UsbSerialPort {
  PlatformUsbSerialPort({MethodChannel? channel})
    : _channel = channel ?? const MethodChannel('mbdsdr/usb_serial') {
    _channel.setMethodCallHandler(_onNativeCall);
  }

  final MethodChannel _channel;
  final _readCtrl = StreamController<UsbSerialData>.broadcast(sync: true);
  final _openedCtrl = StreamController<UsbSerialSession>.broadcast(sync: true);
  final _failureCtrl = StreamController<UsbSerialFailure>.broadcast(sync: true);
  final _hotplugCtrl = StreamController<bool>.broadcast(sync: true);
  final _pendingData = <UsbSerialData>[];
  final _terminalRequests = <int>{};
  int _requestGeneration = 0;
  int _latestGeneration = 0;
  UsbSerialSession? _active;
  bool _disposed = false;

  @override
  bool get supportsUsbHost =>
      !kIsWeb && defaultTargetPlatform == TargetPlatform.android;

  @override
  Stream<UsbSerialData> get readData => _readCtrl.stream;
  @override
  Stream<Uint8List> get readBytes => readData.map((event) => event.bytes);
  @override
  Stream<UsbSerialSession> get openedSessions => _openedCtrl.stream;
  @override
  Stream<UsbSerialFailure> get terminalErrors => _failureCtrl.stream;
  @override
  Stream<bool> get hotplugState => _hotplugCtrl.stream;

  bool _isCurrent(int requestGeneration) =>
      !_disposed && requestGeneration == _requestGeneration;

  UsbSerialSession? _session(Map<Object?, Object?> args) {
    final generation = (args['generation'] as num?)?.toInt() ?? 0;
    final sessionId = (args['sessionId'] as num?)?.toInt() ?? 0;
    if (generation <= 0 || sessionId <= 0) return null;
    if (generation <= _latestGeneration) {
      final active = _active;
      return active != null &&
              active.generation == generation &&
              active.sessionId == sessionId
          ? active
          : null;
    }
    return UsbSerialSession(
      generation: generation,
      sessionId: sessionId,
      deviceId: (args['deviceId'] as num?)?.toInt() ?? -1,
      baud: (args['baud'] as num?)?.toInt() ?? 9600,
      baudConfigured: args['baudConfigured'] == true,
      limitation: args['limitation'] as String?,
    );
  }

  void _acceptSession(UsbSerialSession session) {
    if (_disposed || session.generation <= _latestGeneration) return;
    _latestGeneration = session.generation;
    _active = session;
    _openedCtrl.add(session);
    final pending = List<UsbSerialData>.of(_pendingData);
    _pendingData.clear();
    for (final data in pending) {
      if (data.session.generation == session.generation) _readCtrl.add(data);
    }
  }

  Future<dynamic> _onNativeCall(MethodCall call) async {
    final args = call.arguments;
    if (args is! Map) return;
    if (call.method == 'onAttached') {
      if (!_disposed) _hotplugCtrl.add(true);
      return;
    }
    final request = (args['requestGeneration'] as num?)?.toInt() ?? 0;
    if (!_isCurrent(request)) return;
    switch (call.method) {
      case 'onOpened':
        final session = _session(args);
        if (session != null) _acceptSession(session);
      case 'onData':
        final generation = (args['generation'] as num?)?.toInt() ?? 0;
        final sessionId = (args['sessionId'] as num?)?.toInt() ?? 0;
        final bytes = args['bytes'];
        if (bytes is! Uint8List) return;
        final active = _active;
        if (active == null) {
          if (_pendingData.length < 64) {
            _pendingData.add(
              UsbSerialData(
                session: UsbSerialSession(
                  generation: generation,
                  sessionId: sessionId,
                  deviceId: (args['deviceId'] as num?)?.toInt() ?? -1,
                  baud: (args['baud'] as num?)?.toInt() ?? 9600,
                ),
                bytes: bytes,
              ),
            );
          }
        } else if (active.generation == generation &&
            active.sessionId == sessionId) {
          _readCtrl.add(UsbSerialData(session: active, bytes: bytes));
        }
      case 'onFailed':
        final generation = (args['generation'] as num?)?.toInt() ?? 0;
        final sessionId = (args['sessionId'] as num?)?.toInt() ?? 0;
        _terminalRequests.add(request);
        _pendingData.clear();
        if (_active == null ||
            (_active!.generation == generation &&
                _active!.sessionId == sessionId)) {
          _active = null;
        }
        _failureCtrl.add(
          UsbSerialFailure(
            kind: _failureKind(args['kind'] as String?),
            reason: args['reason'] as String? ?? 'USB GNSS 读失败',
            generation: generation,
            sessionId: sessionId,
            deviceId: (args['deviceId'] as num?)?.toInt() ?? -1,
            baud: (args['baud'] as num?)?.toInt() ?? 9600,
          ),
        );
      case 'onDetached':
        final generation = (args['generation'] as num?)?.toInt();
        if (_active != null &&
            generation != null &&
            generation != _active!.generation) {
          return;
        }
        _active = null;
        _pendingData.clear();
        _hotplugCtrl.add(false);
    }
  }

  UsbSerialFailureKind _failureKind(String? raw) => switch (raw) {
    'detached' => UsbSerialFailureKind.detached,
    'permission_denied' => UsbSerialFailureKind.permissionDenied,
    'open_failed' => UsbSerialFailureKind.openFailed,
    _ => UsbSerialFailureKind.readFailed,
  };

  @override
  Future<List<UsbDeviceInfo>> listDevices() async {
    if (!supportsUsbHost) return const [];
    try {
      final result = await _channel.invokeMethod<List<Object?>>('listDevices');
      return (result ?? const [])
          .map(UsbDeviceInfo.fromMap)
          .whereType<UsbDeviceInfo>()
          .toList();
    } on MissingPluginException {
      return const [];
    } on PlatformException {
      rethrow;
    }
  }

  @override
  Future<UsbOpenResult> open({required int deviceId, int baud = 9600}) async {
    final request = ++_requestGeneration;
    _active = null;
    _pendingData.clear();
    _terminalRequests.remove(request);
    try {
      final result = await _channel.invokeMethod<Map<Object?, Object?>>(
        'open',
        {'deviceId': deviceId, 'baud': baud, 'requestGeneration': request},
      );
      if (!_isCurrent(request)) {
        return const UsbOpenResult(status: UsbOpenStatus.stopped);
      }
      if (_terminalRequests.contains(request)) {
        return const UsbOpenResult(status: UsbOpenStatus.stopped);
      }
      final status = switch (result?['status']) {
        'opened' => UsbOpenStatus.opened,
        'permission_pending' => UsbOpenStatus.permissionPending,
        _ => UsbOpenStatus.failed,
      };
      final session = _session(result ?? const {});
      if (status == UsbOpenStatus.opened && session != null) {
        _acceptSession(session);
      }
      return UsbOpenResult(
        status: status,
        generation: session?.generation ?? 0,
        sessionId: session?.sessionId ?? 0,
        reason: result?['reason'] as String?,
        baudConfigured: result?['baudConfigured'] == true,
        limitation: result?['limitation'] as String?,
      );
    } on PlatformException catch (error) {
      if (!_isCurrent(request)) {
        return const UsbOpenResult(status: UsbOpenStatus.stopped);
      }
      return UsbOpenResult(
        status: UsbOpenStatus.failed,
        reason: error.message ?? error.code,
      );
    }
  }

  @override
  Future<void> close() async {
    final request = _requestGeneration;
    _requestGeneration++;
    _active = null;
    _pendingData.clear();
    await _channel.invokeMethod<void>('close', {'requestGeneration': request});
  }

  Future<void> dispose() async {
    _disposed = true;
    _requestGeneration++;
    _channel.setMethodCallHandler(null);
    await _readCtrl.close();
    await _openedCtrl.close();
    await _failureCtrl.close();
    await _hotplugCtrl.close();
  }
}

class FakeUsbSerialPort implements UsbSerialPort {
  FakeUsbSerialPort({
    this.devices = const [],
    this.permissionPending = false,
    this.failNextOpen = false,
    this.supportsUsbHost = true,
  });

  final List<UsbDeviceInfo> devices;
  final bool permissionPending;
  bool failNextOpen;
  Future<void>? listGate;
  Future<void>? closeGate;
  @override
  final bool supportsUsbHost;
  final _readCtrl = StreamController<UsbSerialData>.broadcast(sync: true);
  final _openedCtrl = StreamController<UsbSerialSession>.broadcast(sync: true);
  final _failureCtrl = StreamController<UsbSerialFailure>.broadcast(sync: true);
  final _hotplugCtrl = StreamController<bool>.broadcast(sync: true);
  int _generation = 0;
  int _sessionId = 0;
  int _request = 0;
  UsbSerialSession? _active;
  int? _pendingDevice;
  int _pendingBaud = 9600;
  bool _open = false;

  int openCalls = 0;
  int closeCalls = 0;
  int lastBaud = -1;
  int? lastDeviceId;
  UsbSerialSession? get session => _active;
  bool get isOpen => _open;

  void emit(Uint8List bytes, {UsbSerialSession? generation}) {
    final session = generation ?? _active;
    if (session != null) {
      _readCtrl.add(UsbSerialData(session: session, bytes: bytes));
    }
  }

  void completePermission({bool granted = true}) {
    final device = _pendingDevice;
    _pendingDevice = null;
    if (!granted || device == null) return;
    _publish(device, _pendingBaud, _request);
  }

  void fail({
    UsbSerialFailureKind kind = UsbSerialFailureKind.readFailed,
    String reason = 'read failed',
  }) {
    final session = _active;
    if (session == null) return;
    _active = null;
    _open = false;
    _failureCtrl.add(
      UsbSerialFailure(
        kind: kind,
        reason: reason,
        generation: session.generation,
        sessionId: session.sessionId,
        deviceId: session.deviceId,
        baud: session.baud,
      ),
    );
  }

  void detach() {
    fail(kind: UsbSerialFailureKind.detached, reason: 'USB device detached');
    _hotplugCtrl.add(false);
  }

  void hotplug(bool attached) => _hotplugCtrl.add(attached);

  void _publish(int deviceId, int baud, int request) {
    final session = UsbSerialSession(
      generation: ++_generation,
      sessionId: ++_sessionId,
      deviceId: deviceId,
      baud: baud,
    );
    _active = session;
    _open = true;
    _openedCtrl.add(session);
  }

  @override
  Future<List<UsbDeviceInfo>> listDevices() async {
    await listGate;
    return List.of(devices);
  }

  @override
  Future<UsbOpenResult> open({required int deviceId, int baud = 9600}) async {
    openCalls++;
    lastDeviceId = deviceId;
    lastBaud = baud;
    _request++;
    if (failNextOpen) {
      failNextOpen = false;
      return const UsbOpenResult(
        status: UsbOpenStatus.failed,
        reason: 'open failed',
      );
    }
    if (permissionPending && _pendingDevice == null) {
      _pendingDevice = deviceId;
      _pendingBaud = baud;
      return const UsbOpenResult(status: UsbOpenStatus.permissionPending);
    }
    _publish(deviceId, baud, _request);
    return UsbOpenResult(
      status: UsbOpenStatus.opened,
      generation: _active!.generation,
      sessionId: _active!.sessionId,
    );
  }

  @override
  Stream<UsbSerialData> get readData => _readCtrl.stream;
  @override
  Stream<Uint8List> get readBytes => readData.map((event) => event.bytes);
  @override
  Stream<UsbSerialSession> get openedSessions => _openedCtrl.stream;
  @override
  Stream<UsbSerialFailure> get terminalErrors => _failureCtrl.stream;
  @override
  Stream<bool> get hotplugState => _hotplugCtrl.stream;

  @override
  Future<void> close() async {
    closeCalls++;
    final request = _request;
    final session = _active;
    await closeGate;
    // 迟到 close 只能关闭发起时的那个 native 请求代次；重启后的新会话
    // 即使共享同一个 port 实例，也不能被旧 stop 清掉。
    if (request == _request && identical(session, _active)) {
      _pendingDevice = null;
      _active = null;
      _open = false;
    }
  }

  Future<void> dispose() async {
    await _readCtrl.close();
    await _openedCtrl.close();
    await _failureCtrl.close();
    await _hotplugCtrl.close();
  }
}
