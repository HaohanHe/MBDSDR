import 'dart:async';

import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:mbdsdr_mobile/gnss/usb_gnss_controller.dart';
import 'package:mbdsdr_mobile/gnss/usb_serial_port.dart';
import 'package:mbdsdr_mobile/services/usb_gnss_keepalive.dart';

void main() {
  test('only active/reconnecting statuses should keep the service running', () {
    final keepAlive = UsbGnssKeepAlive(invoke: (_) async => true);
    expect(keepAlive.shouldRun(UsbGnssStatus.connected), isTrue);
    expect(keepAlive.shouldRun(UsbGnssStatus.readFailed), isTrue);
    expect(keepAlive.shouldRun(UsbGnssStatus.reconnecting), isTrue);
    expect(keepAlive.shouldRun(UsbGnssStatus.idle), isFalse);
    expect(keepAlive.shouldRun(UsbGnssStatus.noDevice), isFalse);
    expect(keepAlive.shouldRun(UsbGnssStatus.stopped), isFalse);
  });

  test('sync dedupes calls and never stops before a native start', () async {
    final calls = <String>[];
    final keepAlive = UsbGnssKeepAlive(invoke: (method) async {
      calls.add(method);
      return true;
    });
    await keepAlive.sync(false);
    expect(calls, isEmpty); // 从未 start 过就不去 stop
    await keepAlive.sync(true);
    await keepAlive.sync(true); // 同态去重
    expect(calls, ['start']);
    await keepAlive.sync(false);
    await keepAlive.sync(false);
    expect(calls, ['start', 'stop']);
  });

  test('missing native plugin degrades silently and stops retrying', () async {
    var attempts = 0;
    final keepAlive = UsbGnssKeepAlive(invoke: (method) async {
      attempts++;
      throw MissingPluginException('no plugin');
    });
    await keepAlive.sync(true);
    await keepAlive.sync(false);
    await keepAlive.sync(true);
    expect(attempts, 1);
  });

  test('attach starts once controller becomes active and stays on across noDevice', () async {
    final calls = <String>[];
    final keepAlive = UsbGnssKeepAlive(invoke: (method) async {
      calls.add(method);
      return true;
    });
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
    final controller = UsbGnssController(port: port);
    keepAlive.attach(controller);
    await Future<void>.delayed(Duration.zero);
    expect(calls, isEmpty); // 初始 idle 不启前台服务

    controller.start();
    await Future<void>.delayed(const Duration(milliseconds: 10));
    expect(controller.status, UsbGnssStatus.connected);
    expect(calls, ['start']);

    // 读取失败/重连中：守护保持，不误停服务。
    port.fail(kind: UsbSerialFailureKind.readFailed, reason: 'unplugged');
    await Future<void>.delayed(const Duration(milliseconds: 10));
    expect(controller.status, isNot(UsbGnssStatus.idle));
    expect(calls, ['start']);

    controller.dispose();
    await port.dispose();
  });
}
