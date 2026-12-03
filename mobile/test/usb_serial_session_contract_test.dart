import 'dart:async';

import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:mbdsdr_mobile/gnss/usb_serial_port.dart';

Future<void> _native(
  MethodChannel channel,
  String method,
  Map<String, Object?> args,
) async {
  await TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger
      .handlePlatformMessage(
        channel.name,
        channel.codec.encodeMethodCall(MethodCall(method, args)),
        (_) {},
      );
}

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();

  test('Platform 过滤旧代事件与迟到 open 回复', () async {
    const channel = MethodChannel('mbdsdr/usb_serial_contract_test');
    final replies = <int, Completer<Map<String, Object?>>>{};
    TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger
        .setMockMethodCallHandler(channel, (call) async {
          if (call.method == 'open') {
            final arguments = call.arguments;
            final token = arguments is Map
                ? arguments['requestGeneration'] as int
                : -1;
            return (replies[token] ??= Completer<Map<String, Object?>>())
                .future;
          }
          return null;
        });
    final port = PlatformUsbSerialPort(channel: channel);
    final sessions = <UsbSerialSession>[];
    final chunks = <UsbSerialData>[];
    final failures = <UsbSerialFailure>[];
    final sessionSub = port.openedSessions.listen(sessions.add);
    final dataSub = port.readData.listen(chunks.add);
    final failureSub = port.terminalErrors.listen(failures.add);

    final oldOpen = port.open(deviceId: 1);
    await port.close();
    replies[1]!.complete({
      'status': 'opened',
      'requestGeneration': 1,
      'generation': 10,
      'sessionId': 20,
      'deviceId': 1,
      'baud': 9600,
    });
    expect((await oldOpen).status, UsbOpenStatus.stopped);

    await _native(channel, 'onOpened', {
      'requestGeneration': 1,
      'generation': 10,
      'sessionId': 20,
      'deviceId': 1,
      'baud': 9600,
    });
    await _native(channel, 'onData', {
      'requestGeneration': 1,
      'generation': 10,
      'sessionId': 20,
      'bytes': Uint8List.fromList([1]),
    });
    await _native(channel, 'onFailed', {
      'requestGeneration': 1,
      'generation': 10,
      'sessionId': 20,
      'kind': 'read_failed',
      'reason': 'old failure',
    });
    expect(sessions, isEmpty);
    expect(chunks, isEmpty);
    expect(failures, isEmpty);

    final newOpen = port.open(deviceId: 1);
    replies[3]!.complete({
      'status': 'opened',
      'requestGeneration': 3,
      'generation': 11,
      'sessionId': 21,
      'deviceId': 1,
      'baud': 9600,
      'baudConfigured': true,
    });
    expect((await newOpen).status, UsbOpenStatus.opened);
    await _native(channel, 'onOpened', {
      'requestGeneration': 3,
      'generation': 11,
      'sessionId': 21,
      'deviceId': 1,
      'baud': 9600,
      'baudConfigured': true,
    });
    await _native(channel, 'onData', {
      'requestGeneration': 3,
      'generation': 11,
      'sessionId': 21,
      'bytes': Uint8List.fromList([2]),
    });
    await _native(channel, 'onFailed', {
      'requestGeneration': 3,
      'generation': 11,
      'sessionId': 21,
      'kind': 'read_failed',
      'reason': 'current failure',
    });
    expect(sessions.single.generation, 11);
    expect(sessions.single.baudConfigured, isTrue);
    expect(sessions.single.limitation, isNull);
    expect(chunks.single.bytes, [2]);
    expect(failures.single.generation, 11);

    await sessionSub.cancel();
    await dataSub.cancel();
    await failureSub.cancel();
    await port.dispose();
    TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger
        .setMockMethodCallHandler(channel, null);
  });
}
