import 'dart:async';
import 'dart:convert';

import 'package:fake_async/fake_async.dart';
import 'package:flutter/foundation.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:mbdsdr_mobile/app/station_controller.dart';
import 'package:mbdsdr_mobile/gnss/gnss_fix.dart';
import 'package:mbdsdr_mobile/gnss/nmea_parser.dart';
import 'package:mbdsdr_mobile/gnss/usb_gnss_controller.dart';
import 'package:mbdsdr_mobile/gnss/usb_serial_port.dart';
import 'package:mbdsdr_mobile/models/satellite.dart';

String _nmea(String body) =>
    '\$$body*${nmeaChecksum(body).toRadixString(16).padLeft(2, '0').toUpperCase()}\r\n';

FakeUsbSerialPort _port() => FakeUsbSerialPort(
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

class _ManualSource extends ChangeNotifier {
  Station? station;
  void set(Station? value) {
    station = value;
    notifyListeners();
  }
}

Map<String, dynamic> _gatewayStatus({
  required DateTime observedAt,
  double lat = 3,
  double lon = 4,
  double altMeters = 5.0,
}) => <String, dynamic>{
  'at_utc': observedAt.toUtc().toIso8601String(),
  'station': <String, dynamic>{
    'lat_deg': lat,
    'lon_deg': lon,
    'alt_m': altMeters,
    'observed_at_utc': observedAt.toUtc().toIso8601String(),
  },
};

void main() {
  test('NMEA UTC 保留到完整时刻，跨午夜取最近日期', () {
    expect(
      parseNmeaUtc('235959.25', DateTime.utc(2026, 1, 2, 0, 0, 1)),
      DateTime.utc(2026, 1, 1, 23, 59, 59, 250),
    );
    expect(
      parseNmeaUtc('000001.00', DateTime.utc(2026, 1, 1, 23, 59, 59)),
      DateTime.utc(2026, 1, 2, 0, 0, 1),
    );
    expect(parseNmeaUtc('bad', DateTime.utc(2026)), isNull);
  });

  test('海拔米→公里：设置与网关的 alt_m 不能当成 km', () {
    expect(
      Station.fromAltitudeMeters(lat: 39.9, lon: 116.4, altMeters: 1500).alt,
      1.5,
    );
    expect(
      Station.fromAltitudeMeters(lat: 39.9, lon: 116.4, altMeters: null).alt,
      0.0,
    );
    final DateTime now = DateTime.utc(2026, 1, 1, 7, 25, 45);
    final stations = StationController(
      clock: () => now,
      usbGnss: null,
      manualStationProvider: () => null,
    );
    stations.updateDesktopGatewayStatus(
      _gatewayStatus(observedAt: now, altMeters: 1500),
    );
    expect(stations.station!.alt, 1.5);
    stations.dispose();
  });

  test('手填设置变化会立即更新或撤销有效本站', () {
    final manual = _ManualSource();
    final stations = StationController(
      usbGnss: null,
      manualStationProvider: () => manual.station,
      manualStationNotifier: manual,
    );
    expect(stations.station, isNull);

    manual.set(const Station(lat: 0, lon: 0));
    expect(stations.station, manual.station);
    expect(stations.source, StationSource.manual);
    expect(stations.snapshot?.observedAt, isA<DateTime>());
    expect(stations.snapshot?.monotonicDeadline, isNull);

    manual.set(null);
    expect(stations.station, isNull);
    expect(stations.source, isNull);
    stations.dispose();
    manual.dispose();
  });

  test('非法手填不发布空站，继续合法系统与网关回退', () {
    final DateTime now = DateTime.utc(2026, 1, 1, 7, 25, 45);
    final stations = StationController(
      clock: () => now,
      usbGnss: null,
      manualStationProvider: () => const Station(lat: 91, lon: 0),
    );
    stations.updateSystemStation(
      StationObservation(lat: 1, lon: 2, observedAt: now),
    );
    expect(stations.station, const Station(lat: 1, lon: 2));
    expect(stations.source, StationSource.systemLocation);

    stations.clearSystemStation();
    stations.updateDesktopGatewayStatus(_gatewayStatus(observedAt: now));
    expect(stations.station, const Station(lat: 3, lon: 4, alt: 0.005));
    expect(stations.source, StationSource.desktopGateway);
    stations.dispose();
  });

  test('手填 > USB > 系统 > 网关；停止和断开立即回退', () {
    fakeAsync((async) {
      final DateTime now = DateTime.utc(2026, 1, 1, 7, 25, 45);
      final port = _port();
      final usb = UsbGnssController(port: port, clock: () => now);
      Station? manual;
      final stations = StationController(
        clock: () => now,
        usbGnss: usb,
        manualStationProvider: () => manual,
      );
      stations.updateSystemStation(
        StationObservation(lat: 1, lon: 2, observedAt: now),
      );
      stations.updateDesktopGatewayStatus(_gatewayStatus(observedAt: now));
      expect(stations.source, StationSource.systemLocation);

      usb.start();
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
      expect(stations.source, StationSource.usbGnss);

      manual = const Station(lat: 0, lon: 0);
      stations.refresh();
      expect(stations.station, manual);
      expect(stations.source, StationSource.manual);

      unawaited(usb.stop());
      async.flushMicrotasks();
      expect(stations.station, manual);
      manual = null;
      stations.refresh();
      expect(stations.station, const Station(lat: 1, lon: 2));
      expect(stations.source, StationSource.systemLocation);

      stations.clearSystemStation();
      expect(stations.station, const Station(lat: 3, lon: 4, alt: 0.005));
      expect(stations.source, StationSource.desktopGateway);
      stations.updateDesktopGatewayStatus(null);
      expect(stations.station, isNull);
      expect(stations.source, isNull);
      stations.dispose();
      usb.dispose();
      port.dispose();
    });
  });

  test('USB 快照保留 NMEA UTC 与本地单调期限，静默过期撤销', () {
    fakeAsync((async) {
      var now = DateTime.utc(2026, 1, 1, 7, 25, 45);
      var elapsed = Duration.zero;
      final port = _port();
      final usb = UsbGnssController(port: port, clock: () => now);
      final stations = StationController(
        clock: () => now,
        monotonicClock: () => elapsed,
        usbGnss: usb,
        manualStationProvider: () => null,
      );
      final snapshots = <StationSnapshot?>[];
      stations.snapshotStream.listen(snapshots.add);
      usb.start();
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

      expect(stations.station, const Station(lat: 10, lon: 20, alt: 0.15));
      expect(stations.source, StationSource.usbGnss);
      expect(
        stations.snapshot?.observedAt,
        DateTime.utc(2026, 1, 1, 7, 25, 45),
      );
      expect(stations.snapshot?.monotonicDeadline, const Duration(seconds: 10));
      expect(snapshots.last, stations.snapshot);

      now = now.add(const Duration(seconds: 10, milliseconds: 1));
      elapsed = const Duration(seconds: 10, milliseconds: 1);
      async.elapse(const Duration(seconds: 10, milliseconds: 1));
      expect(stations.station, isNull);
      expect(stations.source, isNull);
      expect(snapshots.last, isNull);

      stations.dispose();
      usb.dispose();
      port.dispose();
    });
  });

  test('旧系统 fix 不因 USB 接管而续命', () {
    fakeAsync((async) {
      var now = DateTime.utc(2026, 1, 1, 7, 25, 45);
      var elapsed = Duration.zero;
      final port = _port();
      final usb = UsbGnssController(port: port, clock: () => now);
      final stations = StationController(
        clock: () => now,
        monotonicClock: () => elapsed,
        usbGnss: usb,
        manualStationProvider: () => null,
      );
      stations.updateSystemStation(
        StationObservation(lat: 1, lon: 2, observedAt: now),
      );
      usb.start();
      async.flushMicrotasks();
      port.emit(
        Uint8List.fromList(
          utf8.encode(
            _nmea(
              'GNGGA,072546.00,1000.0000,N,02000.0000,E,1,09,0.9,150.0,M,0.0,M,,',
            ),
          ),
        ),
      );
      async.flushMicrotasks();
      expect(stations.source, StationSource.usbGnss);

      now = now.add(const Duration(seconds: 10, milliseconds: 1));
      elapsed = const Duration(seconds: 10, milliseconds: 1);
      async.elapse(const Duration(seconds: 10, milliseconds: 1));
      expect(stations.source, StationSource.systemLocation);

      now = now.add(const Duration(seconds: 20));
      elapsed = const Duration(seconds: 30, milliseconds: 1);
      async.elapse(const Duration(seconds: 20));
      expect(stations.station, isNull);
      expect(stations.source, isNull);
      stations.dispose();
      usb.dispose();
      port.dispose();
    });
  });

  test('系统定位缺失时间或旧 Position.timestamp 均拒绝发布', () {
    final DateTime now = DateTime.utc(2026, 1, 1, 7, 25, 45);
    final stations = StationController(
      clock: () => now,
      usbGnss: null,
      manualStationProvider: () => null,
    );
    stations.updateSystemStation(const Station(lat: 1, lon: 2));
    expect(stations.station, isNull);
    stations.updateSystemStation(
      StationObservation(
        lat: 1,
        lon: 2,
        observedAt: now.subtract(const Duration(seconds: 31)),
      ),
    );
    expect(stations.station, isNull);
    stations.updateSystemStation(
      StationObservation(lat: 1, lon: 2, observedAt: now),
    );
    expect(stations.source, StationSource.systemLocation);
    expect(stations.snapshot?.observedAt, now);
    stations.dispose();
  });

  test('网关只用站址观测时间；重复快照不续期，stale 立即撤销', () {
    fakeAsync((async) {
      var now = DateTime.utc(2026, 1, 1, 7, 25, 45);
      var elapsed = Duration.zero;
      final stations = StationController(
        clock: () => now,
        monotonicClock: () => elapsed,
        usbGnss: null,
        manualStationProvider: () => null,
        timerFactory: (duration, callback) {
          expect(duration > Duration.zero, isTrue,
              reason: '到期快照不得再排零延时 Timer');
          return Timer(duration, callback);
        },
      );
      stations.updateDesktopGatewayStatus(
        _gatewayStatus(observedAt: now.subtract(const Duration(seconds: 7))),
      );
      expect(stations.station, isNull, reason: 'at_utc 再新也不能救旧站址观测');

      final status = _gatewayStatus(observedAt: now);
      stations.updateDesktopGatewayStatus(status);
      expect(stations.source, StationSource.desktopGateway);
      expect(stations.snapshot?.monotonicDeadline, const Duration(seconds: 6));

      now = now.add(const Duration(seconds: 3));
      elapsed = const Duration(seconds: 3);
      async.elapse(const Duration(seconds: 3));
      stations.updateDesktopGatewayStatus(status);
      expect(stations.snapshot?.monotonicDeadline, const Duration(seconds: 6));

      now = now.add(const Duration(seconds: 3));
      elapsed = const Duration(seconds: 6);
      async.elapse(const Duration(seconds: 3));
      expect(stations.station, isNull);

      stations.updateDesktopGatewayStatus(
        _gatewayStatus(observedAt: now),
      );
      expect(stations.isAvailable, isTrue);
      stations.updateDesktopGatewayStatus(
        _gatewayStatus(observedAt: now),
        stale: true,
      );
      expect(stations.station, isNull);
      stations.dispose();
    });
  });
}
