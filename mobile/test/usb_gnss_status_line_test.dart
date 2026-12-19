import 'dart:async';
import 'dart:convert';
import 'dart:typed_data';

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:mbdsdr_mobile/gnss/usb_gnss_controller.dart';
import 'package:mbdsdr_mobile/gnss/usb_serial_port.dart';
import 'package:mbdsdr_mobile/l10n/gen/app_localizations.dart';
import 'package:mbdsdr_mobile/widgets/usb_gnss_status_line.dart';

void main() {
  testWidgets('USB GNSS 授权被拒显示明确状态且不显示坐标', (tester) async {
    final port = FakeUsbSerialPort(
      supportsUsbHost: true,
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
    final controller = UsbGnssController(port: port)..start();
    await tester.pump();
    port.fail(
      kind: UsbSerialFailureKind.permissionDenied,
      reason: 'permission denied',
    );
    await tester.pump();

    await tester.pumpWidget(
      MaterialApp(
        home: Scaffold(body: UsbGnssStatusLine(controller: controller)),
      ),
    );
    expect(find.text('USB GNSS 授权被拒 · 去系统设置允许后返回，或重新插拔'), findsOneWidget);
    expect(find.textContaining('45.5'), findsNothing);

    // 授权被拒时提供应用内「重试」：点按重新打开串口（等同从系统设置允许后返回前台）。
    expect(find.text('重试'), findsOneWidget);
    final int opensBefore = port.openCalls;
    await tester.tap(find.text('重试'));
    await tester.pump();
    expect(port.openCalls, opensBefore + 1);
    expect(find.text('USB GNSS 授权被拒 · 去系统设置允许后返回，或重新插拔'), findsNothing);
    controller.dispose();
    await port.dispose();
  });

  testWidgets('USB GNSS 关闭中和关闭失败不显示在线或已停止', (tester) async {
    final closeGate = Completer<void>();
    final port = FakeUsbSerialPort(
      supportsUsbHost: true,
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
    final controller = UsbGnssController(port: port)..start();
    await tester.pump();
    await tester.pumpWidget(
      MaterialApp(
        home: Scaffold(body: UsbGnssStatusLine(controller: controller)),
      ),
    );
    expect(find.text('USB GNSS 已连接 · 等待定位'), findsOneWidget);

    unawaited(controller.stop().then<void>((_) {}, onError: (Object _) {}));
    await tester.pump();
    expect(find.text('USB GNSS 正在释放串口'), findsOneWidget);
    expect(find.text('USB GNSS 已停止'), findsNothing);
    expect(find.text('USB GNSS 已连接 · 等待定位'), findsNothing);

    closeGate.completeError(StateError('close failed'));
    await tester.pumpAndSettle();
    expect(controller.status, UsbGnssStatus.stopFailed);
    expect(find.text('USB GNSS 关闭失败 · 硬件未确认释放'), findsOneWidget);
    expect(find.text('USB GNSS 已停止'), findsNothing);
    controller.dispose();
    await port.dispose();
  });

  testWidgets('USB GNSS 口开着没数据时状态行说清楚，不冒充「等待定位」', (tester) async {
    final port = FakeUsbSerialPort(
      supportsUsbHost: true,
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
    final controller = UsbGnssController(port: port)..start();
    await tester.pump();
    await tester.pumpWidget(
      MaterialApp(
        home: Scaffold(body: UsbGnssStatusLine(controller: controller)),
      ),
    );
    // 刚连上：等一会儿定位是正常的，先说「等待定位」。
    expect(find.text('USB GNSS 已连接 · 等待定位'), findsOneWidget);
    // 5 s 窗口过后仍一字节没有：该动手了（换口/确认模块输出 NMEA）。
    await tester.pump(const Duration(seconds: 6));
    expect(find.text('USB GNSS 已连接 · 串口开着但没数据'), findsOneWidget);
    expect(find.text('USB GNSS 已连接 · 等待定位'), findsNothing);
    expect(find.textContaining('45.5'), findsNothing);
    controller.dispose();
    await port.dispose();
  });

  testWidgets('USB GNSS 会话中数据中断显示「数据中断」而不是「等待定位」', (tester) async {
    final port = FakeUsbSerialPort(
      supportsUsbHost: true,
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
    final controller = UsbGnssController(port: port)..start();
    await tester.pump();
    await tester.pumpWidget(
      MaterialApp(
        home: Scaffold(body: UsbGnssStatusLine(controller: controller)),
      ),
    );
    port.emit(Uint8List.fromList(utf8.encode('noise')));
    await tester.pump();
    expect(find.text('USB GNSS 已连接 · 等待定位'), findsOneWidget);

    // 之后 10 s 一字节都没有：线松动/模块停推，必须明说数据中断。
    await tester.pump(const Duration(seconds: 11));
    expect(find.text('USB GNSS 已连接 · 数据中断'), findsOneWidget);
    expect(find.text('USB GNSS 已连接 · 等待定位'), findsNothing);

    // 点一下展开详情，能看到原因与下一步。
    await tester.tap(find.text('USB GNSS 已连接 · 数据中断'));
    await tester.pump();
    expect(find.textContaining('10 s 没有收到 USB GNSS 数据'), findsOneWidget);

    // 数据恢复后回到正常文案。
    port.emit(Uint8List.fromList(utf8.encode('noise')));
    await tester.pump();
    expect(find.text('USB GNSS 已连接 · 数据中断'), findsNothing);
    expect(find.text('USB GNSS 已连接 · 等待定位'), findsOneWidget);
    controller.dispose();
    await port.dispose();
  });

  testWidgets('英文界面下数据中断详情为英文，不混入中文原因', (tester) async {
    final port = FakeUsbSerialPort(
      supportsUsbHost: true,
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
    final controller = UsbGnssController(port: port)..start();
    await tester.pump();
    await tester.pumpWidget(
      MaterialApp(
        locale: const Locale('en'),
        localizationsDelegates: AppLocalizations.localizationsDelegates,
        supportedLocales: AppLocalizations.supportedLocales,
        home: Scaffold(body: UsbGnssStatusLine(controller: controller)),
      ),
    );
    port.emit(Uint8List.fromList(utf8.encode('noise')));
    await tester.pump();
    expect(find.text('USB GNSS connected · waiting for a fix'), findsOneWidget);

    await tester.pump(const Duration(seconds: 11));
    expect(find.text('USB GNSS connected · data stalled'), findsOneWidget);
    await tester.tap(find.text('USB GNSS connected · data stalled'));
    await tester.pump();
    expect(find.textContaining('No USB GNSS data for 10 seconds'), findsOneWidget);
    expect(find.textContaining('10 s 没有收到 USB GNSS 数据'), findsNothing);
    controller.dispose();
    await port.dispose();
  });

  testWidgets('USB GNSS 状态行显示平台不支持且不显示坐标', (tester) async {
    final port = FakeUsbSerialPort(supportsUsbHost: false);
    final controller = UsbGnssController(port: port)..start();

    await tester.pumpWidget(
      MaterialApp(
        home: Scaffold(body: UsbGnssStatusLine(controller: controller)),
      ),
    );

    expect(find.text('当前平台不支持外接 USB GNSS'), findsOneWidget);
    expect(find.textContaining('45.5'), findsNothing);
    controller.dispose();
    await port.dispose();
  });

  testWidgets('英文界面下串口错误与限制说明本地化，不混入中文原文', (tester) async {
    final port = FakeUsbSerialPort(
      supportsUsbHost: true,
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
    final controller = UsbGnssController(port: port)..start();
    await tester.pump();
    await tester.pumpWidget(
      MaterialApp(
        locale: const Locale('en'),
        localizationsDelegates: AppLocalizations.localizationsDelegates,
        supportedLocales: AppLocalizations.supportedLocales,
        home: Scaffold(body: UsbGnssStatusLine(controller: controller)),
      ),
    );
    expect(find.text('USB GNSS connected · waiting for a fix'), findsOneWidget);
    await tester.tap(find.text('USB GNSS connected · waiting for a fix'));
    await tester.pump();
    expect(find.textContaining('USB serial chip'), findsOneWidget);
    expect(find.textContaining('未识别'), findsNothing);

    port.fail(
      kind: UsbSerialFailureKind.readFailed,
      reason: '串口读失败：中文原始原因',
    );
    await tester.pump();
    expect(find.text('USB GNSS read failed · reconnecting'), findsOneWidget);
    expect(find.textContaining('USB GNSS serial error'), findsOneWidget);
    expect(find.textContaining('中文原始原因'), findsNothing);
    controller.dispose();
    await port.dispose();
  });
}
