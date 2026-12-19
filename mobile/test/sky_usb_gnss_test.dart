import 'dart:async';
import 'dart:convert';
import 'dart:typed_data';

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:mbdsdr_mobile/app/station_controller.dart';
import 'package:mbdsdr_mobile/gnss/nmea_parser.dart';
import 'package:mbdsdr_mobile/gnss/usb_gnss_controller.dart';
import 'package:mbdsdr_mobile/gnss/usb_serial_port.dart';
import 'package:mbdsdr_mobile/models/satellite.dart';
import 'package:mbdsdr_mobile/pages/sky_page.dart';
import 'package:mbdsdr_mobile/services/location_service.dart';
import 'package:mbdsdr_mobile/services/orientation_service.dart';
import 'package:mbdsdr_mobile/services/tle_client.dart';

String _nmea(String body) =>
    '\$$body*${nmeaChecksum(body).toRadixString(16).padLeft(2, '0').toUpperCase()}\r\n';

class _UnavailableLocation implements LocationService {
  @override
  Stream<void> get stationUnavailableStream => const Stream<void>.empty();
  @override
  LocationStatus get status => LocationStatus.unavailable;
  @override
  Station? get station => null;
  @override
  Stream<Station> get stationStream => const Stream<Station>.empty();
  @override
  Future<LocationStatus> resolve() async => LocationStatus.unavailable;
  @override
  Future<void> openSettings() async {}
  @override
  void dispose() {}
}

class _NoOrientation implements OrientationService {
  @override
  Stream<DeviceOrientation> get stream =>
      const Stream<DeviceOrientation>.empty();
  @override
  void dispose() {}
}

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();

  FakeUsbSerialPort portWithGnss() => FakeUsbSerialPort(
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

  test('天空控制器消费生产 USB GNSS fix，并在失联后清空本站', () async {
    final port = portWithGnss();
    final clock = DateTime.utc(2026, 1, 1, 7, 25, 45);
    final usb = UsbGnssController(port: port, clock: () => clock);
    final stations = StationController(
      usbGnss: usb,
      manualStationProvider: () => null,
      clock: () => clock,
    );
    final sky = SkyController(
      tleClient: TleClient(),
      locationService: _UnavailableLocation(),
      orientationService: _NoOrientation(),
      stationController: stations,
      usbGnss: usb,
    );
    usb.start();
    sky.start();
    await Future<void>.delayed(Duration.zero);

    port.emit(
      Uint8List.fromList(
        utf8.encode(
          _nmea(
            'GNGGA,072545.00,1000.0000,N,02000.0000,E,1,09,0.9,150.0,M,0.0,M,,',
          ),
        ),
      ),
    );
    await Future<void>.delayed(Duration.zero);

    expect(sky.stationFromUsb, isTrue);
    expect(sky.station?.lat, closeTo(10.0, 1e-6));
    expect(sky.station?.lon, closeTo(20.0, 1e-6));
    expect(stations.station, same(sky.station));
    expect(stations.source, StationSource.usbGnss);

    port.detach();
    await Future<void>.delayed(Duration.zero);
    expect(sky.stationFromUsb, isFalse);
    expect(sky.station, isNull);

    sky.dispose();
    stations.dispose();
    usb.dispose();
    await port.dispose();
  });

  testWidgets('USB GNSS 静默过期会清空天空站址且无需拔线', (tester) async {
    var now = DateTime.utc(2026, 1, 1, 7, 25, 45);
    final port = portWithGnss();
    final usb = UsbGnssController(port: port, clock: () => now);
    final stations = StationController(
      usbGnss: usb,
      manualStationProvider: () => null,
      clock: () => now,
    );
    final sky = SkyController(
      tleClient: TleClient(),
      locationService: _UnavailableLocation(),
      orientationService: _NoOrientation(),
      stationController: stations,
      usbGnss: usb,
    );
    usb.start();
    sky.start();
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
    final session = usb.session;
    expect(sky.stationFromUsb, isTrue);
    expect(sky.station?.lat, closeTo(10.0, 1e-6));
    expect(sky.station?.lon, closeTo(20.0, 1e-6));
    expect(stations.station, same(sky.station));
    expect(stations.source, StationSource.usbGnss);

    now = now.add(const Duration(seconds: 10, milliseconds: 1));
    await tester.pump(const Duration(seconds: 10, milliseconds: 1));
    expect(usb.session, same(session));
    expect(usb.status, UsbGnssStatus.connected);
    expect(sky.stationFromUsb, isFalse);
    expect(sky.station, isNull);

    sky.dispose();
    stations.dispose();
    usb.dispose();
    await port.dispose();
  });

  test('手填站址优先于外接 USB GNSS', () async {
    final port = portWithGnss();
    final usb = UsbGnssController(port: port, clock: () => DateTime.utc(2026, 1, 1, 7, 25, 45));
    final stations = StationController(
      usbGnss: usb,
      manualStationProvider: () => const Station(lat: 0, lon: 0),
    );
    final sky = SkyController(
      tleClient: TleClient(),
      locationService: _UnavailableLocation(),
      orientationService: _NoOrientation(),
      stationController: stations,
      usbGnss: usb,
    );
    usb.start();
    sky.start();
    await Future<void>.delayed(Duration.zero);

    port.emit(
      Uint8List.fromList(
        utf8.encode(
          _nmea(
            'GNGGA,072545.00,1000.0000,N,02000.0000,E,1,09,0.9,150.0,M,0.0,M,,',
          ),
        ),
      ),
    );
    await Future<void>.delayed(Duration.zero);

    expect(sky.stationFromUsb, isFalse);
    expect(sky.station, const Station(lat: 0, lon: 0));

    sky.dispose();
    stations.dispose();
    usb.dispose();
    await port.dispose();
  });

  testWidgets('天空页 USB GNSS 状态行可容纳重试按钮与展开详情，不被固定高度裁剪', (
    tester,
  ) async {
    tester.view.physicalSize = const Size(800, 1200);
    tester.view.devicePixelRatio = 1.0;
    addTearDown(tester.view.reset);
    final port = portWithGnss();
    final usb = UsbGnssController(port: port);
    usb.start();
    await tester.pump();
    port.fail(
      kind: UsbSerialFailureKind.permissionDenied,
      reason: 'permission denied',
    );
    await tester.pump();
    await tester.pumpWidget(
      MaterialApp(
        home: SkyPage(
          locationService: _UnavailableLocation(),
          orientationService: _NoOrientation(),
          tleClient: TleClient(),
          usbGnss: usb,
        ),
      ),
    );
    await tester.pump();
    expect(find.text('USB GNSS 授权被拒 · 去系统设置允许后返回，或重新插拔'), findsOneWidget);
    expect(find.text('重试'), findsOneWidget);
    final Size btn = tester.getSize(find.widgetWithText(TextButton, '重试'));
    expect(btn.height, greaterThanOrEqualTo(44.0));
    await tester.tap(find.text('USB GNSS 授权被拒 · 去系统设置允许后返回，或重新插拔'));
    await tester.pump();
    expect(tester.takeException(), isNull);
    usb.dispose();
    await port.dispose();
  });
}
