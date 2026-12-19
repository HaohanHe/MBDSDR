import 'dart:async';
import 'dart:convert';
import 'dart:typed_data';

import 'package:fake_async/fake_async.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:mbdsdr_mobile/gnss/nmea_parser.dart';
import 'package:mbdsdr_mobile/gnss/usb_gnss_controller.dart';
import 'package:mbdsdr_mobile/gnss/usb_serial_port.dart';

String _nmea(String body) =>
    '\$$body*${nmeaChecksum(body).toRadixString(16).padLeft(2, '0').toUpperCase()}\r\n';

class _ReplyOnlyPort extends FakeUsbSerialPort {
  _ReplyOnlyPort({required super.devices});

  @override
  Stream<UsbSerialSession> get openedSessions =>
      const Stream<UsbSerialSession>.empty();

  @override
  Future<UsbOpenResult> open({required int deviceId, int baud = 9600}) async {
    final result = await super.open(deviceId: deviceId, baud: baud);
    return UsbOpenResult(
      status: result.status,
      generation: result.generation,
      sessionId: result.sessionId,
      reason: result.reason,
      baudConfigured: false,
      limitation: '仅透传模块当前速率',
    );
  }
}

class _ThrowingClosePort extends FakeUsbSerialPort {
  _ThrowingClosePort({required super.devices, required this.closeError});

  final Object closeError;

  @override
  Future<void> close() async {
    closeCalls++;
    final gate = closeGate;
    if (gate != null) await gate;
    throw closeError;
  }
}

void main() {
  test('生产 controller 把分包 NMEA 合并为真实 fix', () {
    fakeAsync((async) {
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
      final controller = UsbGnssController(
        port: port,
        clock: () => DateTime.utc(2026, 11, 27),
      );
      controller.start();
      async.flushMicrotasks();

      expect(controller.status, UsbGnssStatus.connected);
      expect(controller.fix.hasFix, isFalse);

      final sentence = utf8.encode(
        _nmea(
          'GNGGA,072545.00,1000.0000,N,02000.0000,E,1,09,0.9,150.0,M,0.0,M,,',
        ),
      );
      port.emit(Uint8List.fromList(sentence.sublist(0, 17)));
      port.emit(Uint8List.fromList(sentence.sublist(17)));
      async.flushMicrotasks();

      expect(controller.fix.source, 'real');
      expect(controller.fix.hasFix, isTrue);
      expect(controller.fix.latitude, closeTo(10.0, 1e-6));
      expect(controller.fix.longitude, closeTo(20.0, 1e-6));
      expect(controller.fix.altitudeM, 150);
      controller.dispose();
      port.dispose();
    });
  });

  test('未知 bulk-IN 设备不会被自动 claim', () {
    fakeAsync((async) {
      final port = FakeUsbSerialPort(
        devices: const [
          UsbDeviceInfo(
            deviceId: 9,
            productName: 'USB peripheral',
            manufacturerName: 'test',
            vidPid: '1234:5678',
            hasBulkIn: true,
            serialCandidate: false,
          ),
        ],
      );
      final controller = UsbGnssController(port: port);
      controller.start();
      async.flushMicrotasks();

      expect(controller.status, UsbGnssStatus.noDevice);
      expect(port.openCalls, 0);
      controller.dispose();
      port.dispose();
    });
  });

  testWidgets('旧 fix 过期后通知监听者，不继续向天空续命', (tester) async {
    var now = DateTime.utc(2026, 11, 27);
    final port = FakeUsbSerialPort(
      devices: const [
        UsbDeviceInfo(
          deviceId: 1,
          productName: 'GNSS',
          manufacturerName: '',
          vidPid: '',
          hasBulkIn: true,
          serialCandidate: true,
        ),
      ],
    );
    final controller = UsbGnssController(port: port, clock: () => now);
    controller.start();
    await tester.pump();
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
    expect(controller.fix.hasFix, isTrue);

    var expiryNotifications = 0;
    controller.addListener(() {
      if (!controller.fix.hasFix) expiryNotifications++;
    });
    await tester.pump(const Duration(seconds: 9));
    expect(expiryNotifications, 0);
    now = now.add(const Duration(seconds: 10, milliseconds: 1));
    await tester.pump(const Duration(seconds: 1, milliseconds: 1));
    expect(expiryNotifications, 1);
    expect(controller.fix.source, 'none');
    expect(controller.fix.latitude, isNull);

    await tester.pump(const Duration(minutes: 1));
    expect(expiryNotifications, 1);
    controller.dispose();
    await port.dispose();
  });

  testWidgets('后续有效 fix 会重新计算过期时间', (tester) async {
    var now = DateTime.utc(2026, 11, 27);
    final port = FakeUsbSerialPort(
      devices: const [
        UsbDeviceInfo(
          deviceId: 1,
          productName: 'GNSS',
          manufacturerName: '',
          vidPid: '',
          hasBulkIn: true,
          serialCandidate: true,
        ),
      ],
    );
    final controller = UsbGnssController(port: port, clock: () => now);
    controller.start();
    await tester.pump();
    void emitFix(String sentence) {
      port.emit(Uint8List.fromList(utf8.encode(_nmea(sentence))));
    }

    emitFix(
      'GNGGA,072545.00,1000.0000,N,02000.0000,E,1,09,0.9,150.0,M,0.0,M,,',
    );
    await tester.pump();
    var expiryNotifications = 0;
    controller.addListener(() {
      if (!controller.fix.hasFix) expiryNotifications++;
    });

    now = now.add(const Duration(seconds: 9));
    await tester.pump(const Duration(seconds: 9));
    expect(controller.fix.hasFix, isTrue);
    emitFix(
      'GNGGA,072546.00,1001.0000,N,02001.0000,E,1,09,0.9,151.0,M,0.0,M,,',
    );
    await tester.pump();

    now = now.add(const Duration(seconds: 9));
    await tester.pump(const Duration(seconds: 9));
    expect(expiryNotifications, 0);
    expect(controller.fix.hasFix, isTrue);

    now = now.add(const Duration(seconds: 1, milliseconds: 1));
    await tester.pump(const Duration(seconds: 1, milliseconds: 1));
    expect(expiryNotifications, 1);
    expect(controller.fix.hasFix, isFalse);
    controller.dispose();
    await port.dispose();
  });

  test('dispose 取消 fix 过期计时器', () {
    fakeAsync((async) {
      final port = FakeUsbSerialPort(
        devices: const [
          UsbDeviceInfo(
            deviceId: 1,
            productName: 'GNSS',
            manufacturerName: '',
            vidPid: '',
            hasBulkIn: true,
            serialCandidate: true,
          ),
        ],
      );
      final controller = UsbGnssController(
        port: port,
        clock: () => DateTime.utc(2026, 11, 27),
      );
      controller.start();
      async.flushMicrotasks();
      port.emit(
        Uint8List.fromList(
          utf8.encode(
            _nmea(
              'GNGGA,072545.00,1000.0000,N,02000.0000,E,1,09,0.9,150.0,M,0.0,M,,',
            ),
          ),
        ),
      );
      async.flushMicrotasks();
      expect(async.nonPeriodicTimerCount, 1);

      var notifications = 0;
      controller.addListener(() => notifications++);
      controller.dispose();
      expect(async.nonPeriodicTimerCount, 0);
      async.elapse(const Duration(minutes: 1));
      expect(notifications, 0);
      port.dispose();
    });
  });

  test('意外断开指数退避重连，旧会话数据不得进入新会话', () {
    fakeAsync((async) {
      final port = FakeUsbSerialPort(
        devices: const [
          UsbDeviceInfo(
            deviceId: 1,
            productName: 'GNSS',
            manufacturerName: '',
            vidPid: '',
            hasBulkIn: true,
            serialCandidate: true,
          ),
        ],
      );
      final delays = <Duration>[];
      final controller = UsbGnssController(
        port: port,
        clock: () => DateTime.utc(2026, 11, 27),
        backoff: (attempt) {
          final delay = Duration(milliseconds: 100 * (attempt + 1));
          delays.add(delay);
          return delay;
        },
      );
      controller.start();
      async.flushMicrotasks();
      final oldSession = port.session!;
      port.emit(
        Uint8List.fromList(
          utf8.encode(
            _nmea(
              'GNGGA,072545.00,1000.0000,N,02000.0000,E,1,09,0.9,150.0,M,0.0,M,,',
            ),
          ),
        ),
      );
      async.flushMicrotasks();
      expect(controller.fix.hasFix, isTrue);

      port.detach();
      expect(controller.status, UsbGnssStatus.readFailed);
      expect(controller.fix.source, 'none');
      async.elapse(const Duration(milliseconds: 99));
      expect(port.openCalls, 1);
      async.elapse(const Duration(milliseconds: 1));
      async.flushMicrotasks();
      expect(port.openCalls, 2);
      expect(controller.status, UsbGnssStatus.connected);
      expect(controller.fix.source, 'none');
      expect(delays, [const Duration(milliseconds: 100)]);

      port.emit(
        Uint8List.fromList(
          utf8.encode(
            _nmea(
              'GNGGA,072546.00,1001.0000,N,02001.0000,E,1,09,0.9,151.0,M,0.0,M,,',
            ),
          ),
        ),
        generation: oldSession,
      );
      async.flushMicrotasks();
      expect(controller.fix.source, 'none');
      controller.dispose();
      port.dispose();
    });
  });

  test('回前台立即重试退避中的连接，已连接时不重复打开', () {
    fakeAsync((async) {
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
      final controller = UsbGnssController(port: port);
      controller.start();
      async.flushMicrotasks();
      expect(controller.status, UsbGnssStatus.connected);
      expect(port.openCalls, 1);

      controller.onAppResumed();
      async.flushMicrotasks();
      expect(port.openCalls, 1, reason: '已连接时回前台不得重复打开');

      port.fail(reason: 'cable glitch');
      async.flushMicrotasks();
      expect(controller.status, UsbGnssStatus.readFailed);
      controller.onAppResumed();
      async.flushMicrotasks();
      expect(port.openCalls, 2, reason: '回前台应立即重试，不等退避计时器');
      expect(controller.status, UsbGnssStatus.connected);
      controller.dispose();
      port.dispose();
    });
  });

  test('权限被拒后回前台重试授权：恢复授权即可重新连接', () {
    fakeAsync((async) {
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
      final controller = UsbGnssController(port: port);
      controller.start();
      async.flushMicrotasks();
      expect(controller.status, UsbGnssStatus.connected);

      port.fail(
        kind: UsbSerialFailureKind.permissionDenied,
        reason: 'denied',
      );
      async.flushMicrotasks();
      expect(controller.status, UsbGnssStatus.permissionDenied);
      final int callsBefore = port.openCalls;

      controller.onAppResumed();
      async.flushMicrotasks();
      expect(port.openCalls, callsBefore + 1, reason: '回前台应重新请求一次授权/打开');
      expect(controller.status, UsbGnssStatus.connected);
      controller.dispose();
      port.dispose();
    });
  });

  test('停止等待 close 完成期间不发布 stopped', () {
    fakeAsync((async) {
      final closeGate = Completer<void>();
      final port = FakeUsbSerialPort(
        devices: const [
          UsbDeviceInfo(
            deviceId: 1,
            productName: 'GNSS',
            manufacturerName: '',
            vidPid: '',
            hasBulkIn: true,
            serialCandidate: true,
          ),
        ],
      )..closeGate = closeGate.future;
      final controller = UsbGnssController(port: port);
      controller.start();
      async.flushMicrotasks();
      expect(controller.closeState, UsbGnssCloseState.idle);

      var stopCompleted = false;
      final stopping = controller.stop().then<void>((_) {
        stopCompleted = true;
      });
      async.flushMicrotasks();

      expect(controller.closeState, UsbGnssCloseState.stopping);
      expect(controller.status, UsbGnssStatus.stopping);
      expect(controller.error, isNull);
      expect(port.isOpen, isTrue);
      expect(stopCompleted, isFalse);

      closeGate.complete();
      async.elapse(Duration.zero);
      for (var i = 0; i < 5; i++) {
        async.flushMicrotasks();
      }

      expect(stopCompleted, isTrue);
      expect(controller.closeState, UsbGnssCloseState.closed);
      expect(controller.status, UsbGnssStatus.stopped);
      expect(port.isOpen, isFalse);
      controller.dispose();
      async.flushMicrotasks();
      port.dispose();
      expect(stopping, isA<Future<void>>());
    });
  });

  test('close 失败明确保留硬件未释放状态', () {
    fakeAsync((async) {
      final closeFailure = StateError('close exploded');
      final port = _ThrowingClosePort(
        devices: const [
          UsbDeviceInfo(
            deviceId: 1,
            productName: 'GNSS',
            manufacturerName: '',
            vidPid: '',
            hasBulkIn: true,
            serialCandidate: true,
          ),
        ],
        closeError: closeFailure,
      );
      final controller = UsbGnssController(port: port, onCloseError: (_, _) {});
      controller.start();
      async.flushMicrotasks();

      Object? caughtError;
      StackTrace? caughtStackTrace;
      final stopping = controller.stop().then<void>(
        (_) {},
        onError: (Object error, StackTrace stackTrace) {
          caughtError = error;
          caughtStackTrace = stackTrace;
        },
      );
      async.flushMicrotasks();

      expect(caughtError, same(closeFailure));
      expect(caughtStackTrace, isNotNull);
      expect(controller.closeState, UsbGnssCloseState.failed);
      expect(controller.status, UsbGnssStatus.stopFailed);
      expect(controller.error, contains('close exploded'));
      expect(port.isOpen, isTrue);
      expect(port.closeCalls, 1);

      controller.dispose();
      async.flushMicrotasks();
      port.dispose();
      expect(stopping, isA<Future<void>>());
    });
  });

  test('停止后立即重启，旧枚举续体不得卡死新连接', () {
    fakeAsync((async) {
      final gate = Completer<void>();
      final port = FakeUsbSerialPort(
        devices: const [
          UsbDeviceInfo(
            deviceId: 1,
            productName: 'GNSS',
            manufacturerName: '',
            vidPid: '',
            hasBulkIn: true,
            serialCandidate: true,
          ),
        ],
      )..listGate = gate.future;
      final controller = UsbGnssController(port: port);

      controller.start();
      async.flushMicrotasks();
      unawaited(controller.stop());
      async.flushMicrotasks();
      controller.start();
      async.flushMicrotasks();

      gate.complete();
      async.flushMicrotasks();

      expect(controller.status, UsbGnssStatus.connected);
      expect(port.openCalls, 1);
      controller.dispose();
      port.dispose();
    });
  });

  test('停止的迟到 close 不得关闭重启后的新会话', () {
    fakeAsync((async) {
      final closeGate = Completer<void>();
      final port = FakeUsbSerialPort(
        devices: const [
          UsbDeviceInfo(
            deviceId: 1,
            productName: 'GNSS',
            manufacturerName: '',
            vidPid: '',
            hasBulkIn: true,
            serialCandidate: true,
          ),
        ],
      )..closeGate = closeGate.future;
      final controller = UsbGnssController(port: port);

      controller.start();
      async.flushMicrotasks();
      expect(controller.status, UsbGnssStatus.connected);
      final firstSession = port.session;

      var stopCompleted = false;
      final stopping = controller.stop().then<void>((_) {
        stopCompleted = true;
      });
      controller.start();
      async.flushMicrotasks();

      expect(controller.status, UsbGnssStatus.connected);
      expect(controller.closeState, UsbGnssCloseState.idle);
      expect(port.isOpen, isTrue);
      expect(port.session, isNot(same(firstSession)));
      expect(stopCompleted, isFalse);

      closeGate.complete();
      for (var i = 0; i < 5; i++) {
        async.flushMicrotasks();
      }
      expect(stopCompleted, isTrue);
      expect(controller.status, UsbGnssStatus.connected);
      expect(controller.closeState, UsbGnssCloseState.idle);
      expect(port.isOpen, isTrue);

      port.emit(
        Uint8List.fromList(
          utf8.encode(
            _nmea(
              'GNGGA,072545.00,1000.0000,N,02000.0000,E,1,09,0.9,150.0,M,0.0,M,,',
            ),
          ),
        ),
      );
      async.flushMicrotasks();
      expect(controller.fix.hasFix, isTrue);
      controller.dispose();
      port.dispose();
      expect(stopping, isA<Future<void>>());
    });
  });

  test('重启后旧 close 失败不得覆盖新 run', () {
    fakeAsync((async) {
      final closeGate = Completer<void>();
      final closeFailure = StateError('late close failed');
      final port = _ThrowingClosePort(
        devices: const [
          UsbDeviceInfo(
            deviceId: 1,
            productName: 'GNSS',
            manufacturerName: '',
            vidPid: '',
            hasBulkIn: true,
            serialCandidate: true,
          ),
        ],
        closeError: closeFailure,
      )..closeGate = closeGate.future;
      final controller = UsbGnssController(port: port, onCloseError: (_, _) {});
      controller.start();
      async.flushMicrotasks();
      final firstSession = port.session;

      Object? oldStopError;
      final oldStop = controller.stop().then<void>(
        (_) {},
        onError: (Object error, StackTrace _) {
          oldStopError = error;
        },
      );
      expect(controller.closeState, UsbGnssCloseState.stopping);
      controller.start();
      async.flushMicrotasks();

      expect(controller.status, UsbGnssStatus.connected);
      expect(controller.closeState, UsbGnssCloseState.idle);
      expect(port.session, isNot(same(firstSession)));
      expect(port.isOpen, isTrue);

      closeGate.complete();
      for (var i = 0; i < 5; i++) {
        async.flushMicrotasks();
      }

      expect(oldStopError, same(closeFailure));
      expect(controller.status, UsbGnssStatus.connected);
      expect(controller.closeState, UsbGnssCloseState.idle);
      expect(controller.error, isNull);
      expect(port.isOpen, isTrue);
      controller.dispose();
      async.flushMicrotasks();
      port.dispose();
      expect(oldStop, isA<Future<void>>());
    });
  });

  test('dispose 的 close 失败可观察且不通知监听者', () {
    fakeAsync((async) {
      final closeFailure = StateError('dispose close failed');
      final port = _ThrowingClosePort(
        devices: const [
          UsbDeviceInfo(
            deviceId: 1,
            productName: 'GNSS',
            manufacturerName: '',
            vidPid: '',
            hasBulkIn: true,
            serialCandidate: true,
          ),
        ],
        closeError: closeFailure,
      );
      final errors = <Object>[];
      final stackTraces = <StackTrace>[];
      final controller = UsbGnssController(
        port: port,
        onCloseError: (error, stackTrace) {
          errors.add(error);
          stackTraces.add(stackTrace);
        },
      );
      controller.start();
      async.flushMicrotasks();
      var notifications = 0;
      controller.addListener(() => notifications++);

      controller.dispose();
      expect(controller.closeState, UsbGnssCloseState.stopping);
      async.flushMicrotasks();

      expect(errors, [same(closeFailure)]);
      expect(stackTraces, hasLength(1));
      expect(stackTraces.single.toString(), isNotEmpty);
      expect(controller.closeState, UsbGnssCloseState.failed);
      expect(controller.status, UsbGnssStatus.stopFailed);
      expect(controller.error, contains('dispose close failed'));
      expect(port.isOpen, isTrue);
      expect(notifications, 0);
      port.dispose();
    });
  });

  test('手动停止后拔线与定时器均不重连', () {
    fakeAsync((async) {
      final port = FakeUsbSerialPort(
        devices: const [
          UsbDeviceInfo(
            deviceId: 1,
            productName: 'GNSS',
            manufacturerName: '',
            vidPid: '',
            hasBulkIn: true,
            serialCandidate: true,
          ),
        ],
      );
      final controller = UsbGnssController(
        port: port,
        clock: () => DateTime.utc(2026, 11, 27),
        backoff: (_) => const Duration(milliseconds: 100),
      );
      controller.start();
      async.flushMicrotasks();
      port.detach();
      unawaited(controller.stop());
      async.flushMicrotasks();
      async.elapse(const Duration(seconds: 5));
      port.detach();
      async.flushMicrotasks();
      expect(controller.status, UsbGnssStatus.stopped);
      expect(port.openCalls, 1);
      controller.dispose();
      port.dispose();
    });
  });

  test('只有打开回复时仍保留原生波特率与限制元数据', () {
    fakeAsync((async) {
      final port = _ReplyOnlyPort(
        devices: const [
          UsbDeviceInfo(
            deviceId: 1,
            productName: 'GNSS',
            manufacturerName: '',
            vidPid: '',
            hasBulkIn: true,
            serialCandidate: true,
          ),
        ],
      );
      final controller = UsbGnssController(port: port);
      controller.start();
      async.flushMicrotasks();
      expect(controller.status, UsbGnssStatus.connected);
      expect(controller.session?.baudConfigured, isFalse);
      expect(controller.session?.limitation, '仅透传模块当前速率');
      controller.dispose();
      port.dispose();
    });
  });

  test('权限拒绝后停止自动重试，热插拔或手动重启才可恢复', () {
    fakeAsync((async) {
      final port = FakeUsbSerialPort(
        devices: const [
          UsbDeviceInfo(
            deviceId: 7,
            productName: 'GNSS',
            manufacturerName: '',
            vidPid: '',
            hasBulkIn: true,
            serialCandidate: true,
          ),
        ],
      );
      final controller = UsbGnssController(
        port: port,
        backoff: (_) => const Duration(milliseconds: 100),
      );
      controller.start();
      async.flushMicrotasks();
      port.fail(
        kind: UsbSerialFailureKind.permissionDenied,
        reason: 'USB permission denied',
      );
      async.flushMicrotasks();
      expect(controller.status, UsbGnssStatus.permissionDenied);
      expect(controller.fix.source, 'none');

      async.elapse(const Duration(seconds: 5));
      expect(port.openCalls, 1);

      port.hotplug(true);
      async.flushMicrotasks();
      expect(port.openCalls, 2);
      expect(controller.status, UsbGnssStatus.connected);

      port.fail(
        kind: UsbSerialFailureKind.permissionDenied,
        reason: 'USB permission denied again',
      );
      async.flushMicrotasks();
      async.elapse(const Duration(seconds: 5));
      expect(port.openCalls, 2);

      unawaited(controller.stop());
      async.flushMicrotasks();
      controller.start();
      async.flushMicrotasks();
      expect(port.openCalls, 3);
      expect(controller.status, UsbGnssStatus.connected);
      controller.dispose();
      port.dispose();
    });
  });

  test('权限授予后原生自动打开，无需用户再次调用 open', () {
    fakeAsync((async) {
      final port = FakeUsbSerialPort(
        permissionPending: true,
        devices: const [
          UsbDeviceInfo(
            deviceId: 7,
            productName: 'GNSS',
            manufacturerName: '',
            vidPid: '',
            hasBulkIn: true,
            serialCandidate: true,
          ),
        ],
      );
      final controller = UsbGnssController(
        port: port,
        clock: () => DateTime.utc(2026, 11, 27),
      );
      controller.start();
      async.flushMicrotasks();
      expect(controller.status, UsbGnssStatus.waitingPermission);
      expect(port.openCalls, 1);
      port.completePermission();
      async.flushMicrotasks();
      expect(controller.status, UsbGnssStatus.connected);
      expect(port.openCalls, 1);
      expect(port.lastDeviceId, 7);
      controller.dispose();
      port.dispose();
    });
  });

  test('口开着但 5 s 内一字节没有时报原因，收到数据后撤销', () {
    fakeAsync((async) {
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
      final controller = UsbGnssController(
        port: port,
        clock: () => DateTime.utc(2026, 11, 27),
      );
      controller.start();
      async.flushMicrotasks();
      expect(controller.status, UsbGnssStatus.connected);
      expect(controller.noDataReason, isNull);

      // 5 s 窗口没到就先下结论会冤杀刚上电的模块（TTFF 本来就要等）。
      async.elapse(const Duration(seconds: 4));
      expect(controller.noDataReason, isNull);
      async.elapse(const Duration(milliseconds: 1200));
      expect(controller.noDataReason, isNotNull);
      expect(controller.noDataReason, contains('5 s 内没有收到任何数据'));

      // 收到任意字节（哪怕不是有效 NMEA）就撤销：此刻属于「在搜星」。
      port.emit(Uint8List.fromList(utf8.encode('noise')));
      async.flushMicrotasks();
      expect(controller.noDataReason, isNull);
      controller.dispose();
      port.dispose();
    });
  });

  test('5 s 内收到过字节就不算「口开着没数据」', () {
    fakeAsync((async) {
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
      final controller = UsbGnssController(
        port: port,
        clock: () => DateTime.utc(2026, 11, 27),
      );
      controller.start();
      async.flushMicrotasks();
      port.emit(Uint8List.fromList(utf8.encode('noise')));
      async.flushMicrotasks();
      async.elapse(const Duration(seconds: 10));
      expect(controller.noDataReason, isNull);
      controller.dispose();
      port.dispose();
    });
  });

  test('会话中数据中断 10 s 报原因，恢复数据后撤销', () {
    fakeAsync((async) {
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
      var now = DateTime.utc(2026, 11, 27, 12);
      final controller = UsbGnssController(port: port, clock: () => now);
      controller.start();
      async.flushMicrotasks();
      expect(controller.status, UsbGnssStatus.connected);
      expect(controller.dataStalled, isFalse);

      final sentence = utf8.encode(
        _nmea(
          'GNGGA,072545.00,1000.0000,N,02000.0000,E,1,09,0.9,150.0,M,0.0,M,,',
        ),
      );
      port.emit(Uint8List.fromList(sentence));
      async.flushMicrotasks();
      expect(controller.fix.hasFix, isTrue);
      expect(controller.lastDataAt, now);
      expect(controller.dataStalled, isFalse);

      // 9 s 没有新字节还不到 10 s 窗口，不提前判中断。
      now = now.add(const Duration(seconds: 9));
      async.elapse(const Duration(seconds: 9));
      expect(controller.dataStalled, isFalse);
      expect(controller.stallReason, isNull);

      // 又来一包：重新计时（不是按首包固定 10 s）。
      port.emit(Uint8List.fromList(sentence));
      async.flushMicrotasks();
      now = now.add(const Duration(seconds: 9));
      async.elapse(const Duration(seconds: 9));
      expect(controller.dataStalled, isFalse);
      expect(controller.fix.hasFix, isTrue);

      now = now.add(const Duration(seconds: 2));
      async.elapse(const Duration(seconds: 2));
      expect(controller.dataStalled, isTrue);
      expect(controller.stalledSince, isNotNull);
      expect(controller.stallReason, contains('10 s 没有收到 USB GNSS 数据'));
      expect(controller.stallReason, contains('重新插拔'));

      // 数据恢复：中断标记撤销，重新回到正常在线。
      now = now.add(const Duration(seconds: 2));
      async.elapse(const Duration(seconds: 2));
      port.emit(Uint8List.fromList(utf8.encode('noise')));
      async.flushMicrotasks();
      expect(controller.dataStalled, isFalse);
      expect(controller.stallReason, isNull);
      expect(controller.noDataReason, isNull);
      controller.dispose();
      port.dispose();
    });
  });
}
