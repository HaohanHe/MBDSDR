// 五大行星低精度历表：距日角距上限、冲日位置、距离范围。
import 'dart:math' as math;

import 'package:flutter_test/flutter_test.dart';
import 'package:mbdsdr_mobile/astro/planets.dart';
import 'package:mbdsdr_mobile/astro/sky_transform.dart';
import 'package:mbdsdr_mobile/astro/sun_moon.dart';

double _jd(DateTime utc) => julianDateFromUtc(utc);

double _angSepDeg(double ra1, double dec1, double ra2, double dec2) {
  final double r1 = ra1 * math.pi / 180, d1 = dec1 * math.pi / 180;
  final double r2 = ra2 * math.pi / 180, d2 = dec2 * math.pi / 180;
  final double c =
      math.sin(d1) * math.sin(d2) +
      math.cos(d1) * math.cos(d2) * math.cos(r1 - r2);
  return math.acos(c.clamp(-1.0, 1.0)) * 180 / math.pi;
}

void main() {
  test('内外行星距日角距：水星 ≤ 29°、金星 ≤ 48.5°（多日期抽样）', () {
    for (final DateTime t in <DateTime>[
      DateTime.utc(2024, 6, 1),
      DateTime.utc(2025, 3, 1),
      DateTime.utc(2026, 1, 15),
    ]) {
      final double jd = _jd(t);
      final EquatorialPosition sun = sunEquatorial(jd);
      final List<PlanetPosition> ps = planetPositions(jd);
      final PlanetPosition mercury = ps.firstWhere((p) => p.id == 'mercury');
      final PlanetPosition venus = ps.firstWhere((p) => p.id == 'venus');
      expect(
        _angSepDeg(mercury.raDeg, mercury.decDeg, sun.raDeg, sun.decDeg),
        lessThanOrEqualTo(29.0),
        reason: '水星大距不超过约 28°: $t',
      );
      expect(
        _angSepDeg(venus.raDeg, venus.decDeg, sun.raDeg, sun.decDeg),
        lessThanOrEqualTo(48.5),
        reason: '金星大距不超过约 47.5°: $t',
      );
    }
  });

  test('木星 2024-12-07 冲日附近：赤经约 5h（75°）、赤纬约 +22°，距离约 4 AU', () {
    final List<PlanetPosition> ps = planetPositions(
      _jd(DateTime.utc(2024, 12, 7)),
    );
    final PlanetPosition jupiter = ps.firstWhere((p) => p.id == 'jupiter');
    expect(jupiter.raDeg, closeTo(75.5, 4.0));
    expect(jupiter.decDeg, closeTo(22.4, 3.0));
    expect(jupiter.distanceAu, inInclusiveRange(3.9, 4.7));
  });

  test('五颗行星赤经赤纬合法且地心距离在合理范围', () {
    final double jd = _jd(DateTime.utc(2025, 6, 1));
    final List<PlanetPosition> ps = planetPositions(jd);
    expect(ps.map((p) => p.id).toList(), <String>[
      'mercury',
      'venus',
      'mars',
      'jupiter',
      'saturn',
    ]);
    final Map<String, List<double>> range = <String, List<double>>{
      'mercury': <double>[0.5, 1.6],
      'venus': <double>[0.25, 1.8],
      'mars': <double>[0.35, 2.7],
      'jupiter': <double>[3.9, 6.5],
      'saturn': <double>[7.9, 11.1],
    };
    for (final PlanetPosition p in ps) {
      expect(p.raDeg, inInclusiveRange(0.0, 360.0), reason: p.id);
      expect(p.decDeg, inInclusiveRange(-30.0, 30.0), reason: p.id);
      expect(
        p.distanceAu,
        inInclusiveRange(range[p.id]![0], range[p.id]![1]),
        reason: p.id,
      );
      expect(p.colorArgb, isNot(0));
    }
  });

  test('planetAltAz：赤道测站春分正午太阳附近行星不全在地平下', () {
    final double jd = _jd(DateTime.utc(2024, 3, 20, 12));
    bool anyUp = false;
    for (final PlanetPosition p in planetPositions(jd)) {
      final AzAlt a = planetAltAz(
        planet: p,
        jd: jd,
        latDeg: 0,
        lonDeg: 0,
      );
      if (a.altDeg > 0) anyUp = true;
      expect(a.azDeg, inInclusiveRange(0.0, 360.0));
      expect(a.altDeg, inInclusiveRange(-90.0, 90.0));
    }
    expect(anyUp, isTrue);
  });
}
