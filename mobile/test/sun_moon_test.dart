// 太阳/月亮低精度历表：至点/分点赤纬、月相比例、地平高度。
import 'package:flutter_test/flutter_test.dart';
import 'package:mbdsdr_mobile/astro/sun_moon.dart';
import 'package:mbdsdr_mobile/astro/sky_transform.dart';

double _jd(DateTime utc) => julianDateFromUtc(utc);

void main() {
  test('太阳：夏至/冬至赤纬约 ±23.44°，春分赤经接近 0°', () {
    final EquatorialPosition summer = sunEquatorial(
      _jd(DateTime.utc(2024, 6, 21, 12)),
    );
    expect(summer.decDeg, closeTo(23.44, 0.35));
    final EquatorialPosition winter = sunEquatorial(
      _jd(DateTime.utc(2024, 12, 21, 12)),
    );
    expect(winter.decDeg, closeTo(-23.44, 0.35));
    final EquatorialPosition equinox = sunEquatorial(
      _jd(DateTime.utc(2024, 3, 20, 3, 6)),
    );
    expect(equinox.decDeg, closeTo(0.0, 0.6));
    final double ra = equinox.raDeg > 180 ? equinox.raDeg - 360 : equinox.raDeg;
    expect(ra, closeTo(0.0, 1.2));
  });

  test('太阳地平：赤道春分正午高度接近 90°（略偏南/北均属正常）', () {
    final AzAlt a = sunAltAz(
      jd: _jd(DateTime.utc(2024, 3, 20, 12, 0)),
      latDeg: 0.0,
      lonDeg: 0.0,
    );
    expect(a.altDeg, greaterThan(82.0));
  });

  test('月相：2024-01-25 满月照亮比接近 1，2024-01-11 新月接近 0', () {
    final MoonPhase full = moonPhase(
      _jd(DateTime.utc(2024, 1, 25, 17, 54)),
    );
    expect(full.illuminated, greaterThan(0.92));
    final MoonPhase fresh = moonPhase(
      _jd(DateTime.utc(2024, 1, 11, 11, 57)),
    );
    expect(fresh.illuminated, lessThan(0.08));
  });

  test('月亮赤经赤纬在合法范围且随日期变化', () {
    final EquatorialPosition a = moonEquatorial(
      _jd(DateTime.utc(2024, 1, 1, 0)),
    );
    final EquatorialPosition b = moonEquatorial(
      _jd(DateTime.utc(2024, 1, 2, 0)),
    );
    expect(a.raDeg, inInclusiveRange(0.0, 360.0));
    expect(a.decDeg, inInclusiveRange(-29.0, 29.0));
    expect(a.distanceEarthRadii, inInclusiveRange(55.0, 64.0));
    // 一天内月亮赤经明显移动（约 13°）。
    final double dra = (b.raDeg - a.raDeg + 360.0) % 360.0;
    expect(dra, greaterThan(8.0));
    expect(dra, lessThan(20.0));
  });
}
