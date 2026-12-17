// SPDX-License-Identifier: MIT
//
// 五大行星低精度历表（水星/金星/火星/木星/土星；纯 Dart，无外部依赖）。
//
// 算法来源：Paul Schlyter「How to compute planetary positions」轨道根数 + 开普勒方程
// 固定点迭代 + 日心→地心黄道→赤道转换（与 sun_moon.dart 的月亮同一套口径）。
// 未加木星/土星互摄动与大行星摄动项；与 Skyfield de421 对照实测高度最大误差：水/火星 0.31°、
// 土星 0.14°、木星 0.08°，只用于星图展示与对象信息卡；不用于精密指向/测控（对外标「低精度历表」）。

import 'dart:math' as math;

import 'sky_transform.dart';

const double _deg2rad = math.pi / 180.0;
const double _rad2deg = 180.0 / math.pi;

double _norm360(double d) {
  final double r = d % 360.0;
  return r < 0 ? r + 360.0 : r;
}

class _Elements {
  const _Elements(this.id, this.zh, this.en, this.color);
  final String id;
  final String zh;
  final String en;
  final int color;
}

const List<_Elements> _planetDefs = <_Elements>[
  _Elements('mercury', '水星', 'Mercury', 0xFFB8C0CC),
  _Elements('venus', '金星', 'Venus', 0xFFFFF0C2),
  _Elements('mars', '火星', 'Mars', 0xFFFF8A65),
  _Elements('jupiter', '木星', 'Jupiter', 0xFFFFE2A8),
  _Elements('saturn', '土星', 'Saturn', 0xFFE8D9A0),
];

/// 行星地心位置（当日赤道坐标 + 地心距离）。
class PlanetPosition {
  const PlanetPosition({
    required this.id,
    required this.nameZh,
    required this.nameEn,
    required this.raDeg,
    required this.decDeg,
    required this.distanceAu,
    required this.colorArgb,
  });

  final String id;
  final String nameZh;
  final String nameEn;
  final double raDeg;
  final double decDeg;
  final double distanceAu;
  final int colorArgb;
}

({double xs, double ys}) _sunRectEcliptic(double d) {
  final double w = _norm360(282.9404 + 4.70935e-5 * d);
  final double m = _norm360(356.0470 + 0.9856002585 * d);
  final double e = 0.016709 - 1.151e-9 * d;
  double ea = m;
  for (int k = 0; k < 6; k++) {
    final double er = ea * _deg2rad;
    ea = m + (e * _rad2deg) * math.sin(er) * (1.0 + e * math.cos(er));
  }
  final double er = ea * _deg2rad;
  final double xv = math.cos(er) - e;
  final double yv = math.sqrt(1.0 - e * e) * math.sin(er);
  final double v = math.atan2(yv, xv);
  final double r = math.sqrt(xv * xv + yv * yv);
  final double lon = v + w * _deg2rad;
  return (xs: r * math.cos(lon), ys: r * math.sin(lon));
}

double _eclipticObliquityDeg(double jd) {
  final double t = (jd - 2451545.0) / 36525.0;
  return 23.439291 - 0.0130042 * t - 1.64e-7 * t * t + 5.04e-7 * t * t * t;
}

/// 计算五大行星的地心赤道坐标（按水/金/火/木/土顺序）。
List<PlanetPosition> planetPositions(double jd) {
  final double d = jd - 2451543.5;
  final ({double xs, double ys}) sun = _sunRectEcliptic(d);
  final double eps = _eclipticObliquityDeg(jd) * _deg2rad;
  // [a, e(c0,c1), i(c0,c1), N(c0,c1), w(c0,c1), M(c0,c1)]
  final List<List<double>> el = <List<double>>[
    <double>[0.387098, 0.205635, 5.59e-10, 7.0047, 5.00e-8, 48.3313, 3.24587e-5, 29.1241, 1.01444e-5, 168.6562, 4.0923344368],
    <double>[0.723330, 0.006773, -1.302e-9, 3.3946, 2.75e-8, 76.6799, 2.46590e-5, 54.8910, 1.38374e-5, 48.0052, 1.6021302244],
    <double>[1.523688, 0.093405, 2.516e-9, 1.8497, -1.78e-8, 49.5574, 2.11081e-5, 286.5016, 2.92961e-5, 18.6021, 0.5240207766],
    <double>[5.20256, 0.048498, 4.469e-9, 1.3030, -1.557e-7, 100.4542, 2.76854e-5, 273.8777, 1.64505e-5, 19.8950, 0.0830853001],
    <double>[9.55475, 0.055546, -9.499e-9, 2.4886, -1.081e-7, 113.6634, 2.38980e-5, 339.3939, 2.97661e-5, 316.9670, 0.0334442282],
  ];
  final List<PlanetPosition> out = <PlanetPosition>[];
  for (int idx = 0; idx < el.length; idx++) {
    final List<double> p = el[idx];
    final double a = p[0];
    final double e = p[1] + p[2] * d;
    final double inc = (p[3] + p[4] * d) * _deg2rad;
    final double node = _norm360(p[5] + p[6] * d) * _deg2rad;
    final double w = _norm360(p[7] + p[8] * d) * _deg2rad;
    final double m = _norm360(p[9] + p[10] * d);
    double ea = m;
    for (int k = 0; k < 8; k++) {
      final double er = ea * _deg2rad;
      ea = m + (e * _rad2deg) * math.sin(er) * (1.0 + e * math.cos(er));
    }
    final double er = ea * _deg2rad;
    final double xv = a * (math.cos(er) - e);
    final double yv = a * math.sqrt(1.0 - e * e) * math.sin(er);
    final double v = math.atan2(yv, xv);
    final double r = math.sqrt(xv * xv + yv * yv);
    final double vw = v + w;
    final double xh =
        r * (math.cos(node) * math.cos(vw) - math.sin(node) * math.sin(vw) * math.cos(inc));
    final double yh =
        r * (math.sin(node) * math.cos(vw) + math.cos(node) * math.sin(vw) * math.cos(inc));
    final double zh = r * (math.sin(vw) * math.sin(inc));
    // 地心黄道直角坐标 = 日心 + 太阳地心坐标。
    final double xg = xh + sun.xs;
    final double yg = yh + sun.ys;
    final double zg = zh;
    final double dist = math.sqrt(xg * xg + yg * yg + zg * zg);
    // 黄道 → 赤道。
    final double xe = xg;
    final double ye = yg * math.cos(eps) - zg * math.sin(eps);
    final double ze = yg * math.sin(eps) + zg * math.cos(eps);
    final double ra = _norm360(math.atan2(ye, xe) * _rad2deg);
    final double dec = math.asin((ze / dist).clamp(-1.0, 1.0)) * _rad2deg;
    final _Elements def = _planetDefs[idx];
    out.add(
      PlanetPosition(
        id: def.id,
        nameZh: def.zh,
        nameEn: def.en,
        raDeg: ra,
        decDeg: dec,
        distanceAu: dist,
        colorArgb: def.color,
      ),
    );
  }
  return out;
}

/// 地平坐标（当日赤道 → 地平；不做折射）。
AzAlt planetAltAz({
  required PlanetPosition planet,
  required double jd,
  required double latDeg,
  required double lonDeg,
}) {
  return altAzFromDate(
    raDeg: planet.raDeg,
    decDeg: planet.decDeg,
    latDeg: latDeg,
    lonDeg: lonDeg,
    jdUt1: jd,
  );
}
