// GnssFixMerger 诚实态测试：no-fix 不回 (0,0)；过期退化 none；real 定位保留。
import 'package:flutter_test/flutter_test.dart';
import 'package:mbdsdr_mobile/gnss/gnss_fix.dart';
import 'package:mbdsdr_mobile/gnss/nmea_parser.dart';

String mk(String body) =>
    '\$$body*${nmeaChecksum(body).toRadixString(16).padLeft(2, '0').toUpperCase()}';

void main() {
  group('GnssFixMerger 诚实 no-fix', () {
    test('无数据 source=none，坐标全 null', () {
      final m = GnssFixMerger(clock: () => DateTime.utc(2026));
      expect(m.getFix().source, 'none');
      expect(m.getFix().latitude, isNull);
    });

    test('GGA fixQuality=1 → real 且有坐标', () {
      final now = DateTime.utc(2026, 10, 1);
      final m = GnssFixMerger(clock: () => now);
      final r = NmeaParser().parse(
        mk('GNGGA,072545.00,4530.0000,N,12030.0000,E,1,09,0.9,150.0,M,0.0,M,,'),
      )!;
      m.feed(r);
      final f = m.getFix();
      expect(f.source, 'real');
      expect(f.hasFix, isTrue);
      expect(f.latitude, closeTo(45 + 30 / 60.0, 1e-4));
      expect(f.fixQuality, 1);
    });

    test('GGA 声称有效但缺坐标时不得续用旧 fix', () {
      final now = DateTime.utc(2026, 10, 1);
      final m = GnssFixMerger(clock: () => now);
      final parser = NmeaParser();
      m.feed(
        parser.parse(
          mk(
            'GNGGA,072545.00,1000.0000,N,02000.0000,E,1,09,0.9,150.0,M,0.0,M,,',
          ),
        )!,
      );
      expect(m.getFix().hasFix, isTrue);

      m.feed(parser.parse(mk('GNGGA,072546.00,,,,,1,09,0.9,150.0,M,0.0,M,,'))!);

      final f = m.getFix();
      expect(f.source, 'real');
      expect(f.hasFix, isFalse);
      expect(f.latitude, isNull);
      expect(f.longitude, isNull);
      expect(f.fixQuality, 0);
    });

    test('GGA fixQuality=0 → source=real 但坐标 null（绝不返回 0,0）', () {
      final now = DateTime.utc(2026, 10, 1);
      final m = GnssFixMerger(clock: () => now);
      final r = NmeaParser().parse(mk('GNGGA,072545.00,,,,,0,00,99.0,,,,'))!;
      m.feed(r);
      final f = m.getFix();
      expect(f.source, 'real');
      expect(f.hasFix, isFalse);
      expect(f.latitude, isNull);
      expect(f.longitude, isNull);
      expect(f.fixQuality, 0);
    });

    test('超过 10s 无新语句 → 退化 none（旧坐标不残留）', () {
      var now = DateTime.utc(2026, 10, 1);
      final m = GnssFixMerger(clock: () => now);
      final r = NmeaParser().parse(
        mk('GNGGA,072545.00,4530.0000,N,12030.0000,E,1,09,0.9,150.0,M,,,,'),
      )!;
      m.feed(r);
      expect(m.getFix().source, 'real');
      // 拨时钟 11s。
      now = now.add(const Duration(seconds: 11));
      expect(m.getFix().source, 'none');
      expect(m.getFix().latitude, isNull);
    });

    test('RMC status=V 不写坐标；GSA/GSV 按 talker 缓存', () {
      final now = DateTime.utc(2026, 10, 1);
      final m = GnssFixMerger(clock: () => now);
      final rmc = NmeaParser().parse(
        mk('GNRMC,072545.00,V,4530.00,N,12030.00,E,0,0,010126,,A'),
      )!;
      m.feed(rmc);
      expect(m.getFix().latitude, isNull);

      final gsa = NmeaParser().parse(
        mk('GPGSA,A,3,01,02,,,,,,,,,,,1.0,0.8,0.9'),
      )!;
      m.feed(gsa);
      expect(m.latestGsa['GP'], isNotNull);
      expect(m.latestGsa['GP']!.satellitesUsed, [1, 2]);
    });

    test('有效 GGA → 无效 RMC 清空定位与运动；有效 GGA 可恢复', () {
      var now = DateTime.utc(2026, 10, 1);
      final m = GnssFixMerger(clock: () => now);
      final parser = NmeaParser();
      m.feed(
        parser.parse(
          mk(
            'GNGGA,072545.00,4530.0000,N,12030.0000,E,1,09,0.9,150.0,M,0.0,M,,',
          ),
        )!,
      );
      m.feed(
        parser.parse(
          mk('GNRMC,072545.00,A,4530.0000,N,12030.0000,E,10.5,45.0,010126,,A'),
        )!,
      );
      expect(m.getFix().speedKmh, closeTo(10.5 * 1.852, 1e-3));
      expect(m.getFix().courseDeg, 45.0);

      m.feed(
        parser.parse(
          mk('GNRMC,072546.00,V,4530.0000,N,12030.0000,E,0,0,010126,,A'),
        )!,
      );
      final lost = m.getFix();
      expect(lost.source, 'real');
      expect(lost.hasFix, isFalse);
      expect(lost.latitude, isNull);
      expect(lost.longitude, isNull);
      expect(lost.altitudeM, isNull);
      expect(lost.fixQuality, 0);
      expect(lost.speedKmh, isNull);
      expect(lost.courseDeg, isNull);

      now = now.add(const Duration(seconds: 1));
      m.feed(
        parser.parse(
          mk('GNRMC,072546.00,A,4530.5000,N,12030.5000,E,,,010126,,A'),
        )!,
      );
      final rmcRecovered = m.getFix();
      expect(rmcRecovered.hasFix, isTrue);
      expect(rmcRecovered.fixQuality, 1);

      now = now.add(const Duration(seconds: 1));
      m.feed(
        parser.parse(
          mk(
            'GNGGA,072547.00,4531.0000,N,12031.0000,E,1,08,0.8,120.0,M,0.0,M,,',
          ),
        )!,
      );
      final recovered = m.getFix();
      expect(recovered.hasFix, isTrue);
      expect(recovered.latitude, closeTo(45 + 31 / 60.0, 1e-4));
      expect(recovered.longitude, closeTo(120 + 31 / 60.0, 1e-4));
      expect(recovered.altitudeM, 120.0);
      expect(recovered.fixQuality, 1);
      expect(recovered.speedKmh, isNull);
      expect(recovered.courseDeg, isNull);
    });

    test('GSA/GSV 不刷新 fix 过期计时或恢复坐标', () {
      var now = DateTime.utc(2026, 10, 1);
      final m = GnssFixMerger(clock: () => now);
      final parser = NmeaParser();
      m.feed(
        parser.parse(
          mk(
            'GNGGA,072545.00,4530.0000,N,12030.0000,E,1,09,0.9,150.0,M,0.0,M,,',
          ),
        )!,
      );
      m.feed(
        parser.parse(
          mk('GNRMC,072546.00,V,4530.0000,N,12030.0000,E,0,0,010126,,A'),
        )!,
      );
      now = now.add(const Duration(seconds: 9));
      m.feed(parser.parse(mk('GPGSA,A,3,01,02,,,,,,,,,,,1.0,0.8,0.9'))!);
      m.feed(parser.parse(mk('GNGSV,1,1,4,01,80,040,40'))!);

      expect(m.latestGsa['GP'], isNotNull);
      expect(m.latestGsv['GN'], isNotNull);
      final lost = m.getFix();
      expect(lost.source, 'real');
      expect(lost.hasFix, isFalse);
      expect(lost.latitude, isNull);
      expect(lost.longitude, isNull);

      now = now.add(const Duration(seconds: 11));
      final stale = m.getFix();
      expect(stale.source, 'none');
      expect(stale.hasFix, isFalse);
      expect(stale.latitude, isNull);
      expect(stale.longitude, isNull);
    });
  });
}
