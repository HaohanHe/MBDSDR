// USB-serial 抽象测试：FakeUsbSerialPort 枚举/打开/字节流/关闭，不碰平台通道。
import 'dart:async';

import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:mbdsdr_mobile/gnss/usb_serial_port.dart';

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();

  Future<void> sendNative(
    MethodChannel channel,
    String method,
    Map<Object?, Object?> args,
  ) async {
    final completed = Completer<void>();
    await TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger
        .handlePlatformMessage(
          channel.name,
          const StandardMethodCodec().encodeMethodCall(
            MethodCall(method, args),
          ),
          (ByteData? _) => completed.complete(),
        );
    await completed.future;
  }

  test('onOpened 先于 open 回复时仍返回有效会话和限制元数据', () async {
    const channel = MethodChannel('mbdsdr/usb_serial_test_open_reply');
    final port = PlatformUsbSerialPort(channel: channel);
    addTearDown(port.dispose);
    TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger
        .setMockMethodCallHandler(channel, (MethodCall call) async {
          if (call.method != 'open') return null;
          final args = call.arguments as Map<Object?, Object?>;
          final request = args['requestGeneration']! as int;
          await sendNative(channel, 'onOpened', {
            'requestGeneration': request,
            'generation': 7,
            'sessionId': 9,
            'deviceId': 1,
            'baud': 9600,
            'baudConfigured': false,
            'limitation': '仅透传模块当前速率',
          });
          return {
            'status': 'opened',
            'requestGeneration': request,
            'generation': 7,
            'sessionId': 9,
            'deviceId': 1,
            'baud': 9600,
            'baudConfigured': false,
            'limitation': '仅透传模块当前速率',
          };
        });

    final result = await port.open(deviceId: 1);
    expect(result.status, UsbOpenStatus.opened);
    expect(result.generation, 7);
    expect(result.sessionId, 9);
    expect(result.baudConfigured, isFalse);
    expect(result.limitation, '仅透传模块当前速率');
  });

  test('当前请求的权限拒绝不会被权限令牌代次过滤', () async {
    const channel = MethodChannel('mbdsdr/usb_serial_test_permission_denied');
    final port = PlatformUsbSerialPort(channel: channel);
    addTearDown(port.dispose);
    TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger
        .setMockMethodCallHandler(channel, (MethodCall call) async {
          if (call.method != 'open') return null;
          final args = call.arguments as Map<Object?, Object?>;
          final request = args['requestGeneration']! as int;
          // token=1 differs from request=2, as on a later permission request.
          await sendNative(channel, 'onFailed', {
            'requestGeneration': request,
            'generation': request,
            'sessionId': 0,
            'deviceId': 1,
            'baud': 9600,
            'kind': 'permission_denied',
            'reason': 'permission denied',
          });
          return {'status': 'failed', 'requestGeneration': request};
        });
    final failures = <UsbSerialFailure>[];
    final sub = port.terminalErrors.listen(failures.add);
    addTearDown(sub.cancel);

    await port.open(deviceId: 1);
    await port.open(deviceId: 1);
    expect(failures, hasLength(2));
    expect(failures.last.kind, UsbSerialFailureKind.permissionDenied);
    expect(failures.last.generation, 2);
  });

  test('FakeUsbSerialPort：list/open/emit/close', () async {
    const dev = UsbDeviceInfo(
      deviceId: 1,
      productName: 'CH340',
      manufacturerName: 'QinHeng',
      vidPid: '1A86:7523',
      hasBulkIn: true,
    );
    final port = FakeUsbSerialPort(devices: [dev]);

    final list = await port.listDevices();
    expect(list.single.productName, 'CH340');
    expect(list.single.vidPid, '1A86:7523');

    expect(
      (await port.open(deviceId: 1, baud: 9600)).status,
      UsbOpenStatus.opened,
    );
    expect(port.lastBaud, 9600);
    expect(port.isOpen, isTrue);

    // 订阅后推入一段 NMEA 字节，断言流收到。
    final bytes = <int>[];
    final sub = port.readBytes.listen(bytes.addAll);
    port.emit(Uint8List.fromList('\$GNGGA*hh\r\n'.codeUnits));
    await Future<void>.delayed(const Duration(milliseconds: 10));
    expect(bytes, isNotEmpty);

    await sub.cancel();
    await port.close();
    expect(port.isOpen, isFalse);
  });

  test('UsbDeviceInfo.fromMap 容错（缺字段/null）', () {
    expect(UsbDeviceInfo.fromMap(null), isNull);
    expect(UsbDeviceInfo.fromMap({'deviceId': 5})!.deviceId, 5);
    expect(UsbDeviceInfo.fromMap({'deviceId': 5})!.productName, '');
    expect(
      UsbDeviceInfo.fromMap({
        'deviceId': 5,
        'hasBulkIn': true,
        'serialCandidate': true,
      })!.serialCandidate,
      isTrue,
    );
    expect(
      UsbDeviceInfo.fromMap({
        'deviceId': 5,
        'hasBulkIn': true,
      })!.serialCandidate,
      isFalse,
    );
  });
}
