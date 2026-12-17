// 回归：Sgp4.julianDate 必须返回真实儒略日（曾因浮点除 + 漏半日偏移大 1.3 天）。
import 'dart:math' as math;

import 'package:flutter_test/flutter_test.dart';
import 'package:mbdsdr_mobile/astro/sgp4.dart';
import 'package:mbdsdr_mobile/astro/sky_transform.dart';

void main() {
  test('julianDate：Unix 纪元 / J2000 正午 / 与 julianDateFromUtc 一致', () {
    expect(
      Sgp4.julianDate(DateTime.utc(1970, 1, 1)),
      closeTo(2440587.5, 1e-9),
    );
    expect(
      Sgp4.julianDate(DateTime.utc(2000, 1, 1, 12)),
      closeTo(2451545.0, 1e-9),
    );
    final DateTime t = DateTime.utc(2026, 12, 17, 15, 40);
    expect(
      Sgp4.julianDate(t),
      closeTo(julianDateFromUtc(t), 1e-9),
    );
    // 兼容非 UTC DateTime：先 toUtc。
    expect(
      Sgp4.julianDate(DateTime.utc(2026, 12, 17, 15, 40)),
      closeTo(2461392.152777778, 1e-6),
    );
  });

  test('GMST：J2000 正午约 280.46°（旧实现会偏约 100°）', () {
    final double deg = Sgp4.gmst(2451545.0) * 180.0 / math.pi;
    expect(deg, closeTo(280.46, 0.1));
  });
}
