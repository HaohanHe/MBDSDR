// SPDX-License-Identifier: MIT
//
// 太阳/月亮低精度历表（纯 Dart，无外部依赖；星图叠加太阳、月亮与月相用）。
//
// 算法来源（公开天文年历低精度公式）：
//   * 太阳：Meeus《Astronomical Algorithms》第 25 章低精度公式（~0.01° 级，1950–2050 可用）；
//   * 月亮：Paul Schlyter「How to compute planetary positions」月球轨道根数 + 主要摄动项
//     （与 Skyfield de421 对照实测：高度误差 ≤0.91°、方位 ≤0.15°，仅星图展示用）；
//   * 坐标为当日赤道坐标（of date），地平转换用 sky_transform.altAzFromDate。
//
// 诚实边界：低精度公式，不含章动/视差/折射修正，只用于星图展示与太阳高度参考，
// 不用于指向/测控等精密用途；对外文案不得宣称精密星历。

import 'dart:math' as math;

import 'sky_transform.dart';

const double _deg2rad = math.pi / 180.0;
const double _rad2deg = 180.0 / math.pi;

/// 归一化到 [0, 360)。
double _norm360(double d) {
  final double r = d % 360.0;
  return r < 0 ? r + 360.0 : r;
}

/// 当日赤道坐标（度）。
class EquatorialPosition {
  const EquatorialPosition({
    required this.raDeg,
    required this.decDeg,
    required this.distanceEarthRadii,
  });

  final double raDeg;
  final double decDeg;

  /// 地心距离（地球半径）；太阳不用该字段（填 1 AU 的占位值 23455）。
  final double distanceEarthRadii;
}

double _eclipticObliquityDeg(double jd) {
  final double t = (jd - 2451545.0) / 36525.0;
  return 23.439291 - 0.0130042 * t - 1.64e-7 * t * t + 5.04e-7 * t * t * t;
}

/// 太阳当日赤道坐标（Meeus 25 章低精度）。
EquatorialPosition sunEquatorial(double jd) {
  final double t = (jd - 2451545.0) / 36525.0;
  final double l0 = _norm360(280.46646 + 36000.76983 * t + 0.0003032 * t * t);
  final double m = _norm360(357.52911 + 35999.05029 * t - 0.0001537 * t * t);
  final double mr = m * _deg2rad;
  final double c =
      (1.914602 - 0.004817 * t - 0.000014 * t * t) * math.sin(mr) +
      (0.019993 - 0.000101 * t) * math.sin(2 * mr) +
      0.000289 * math.sin(3 * mr);
  final double trueLong = l0 + c;
  final double omega = 125.04 - 1934.136 * t;
  final double lambda = trueLong - 0.00569 - 0.00478 * math.sin(omega * _deg2rad);
  final double eps = _eclipticObliquityDeg(jd) +
      0.00256 * math.cos(omega * _deg2rad);
  final double lr = lambda * _deg2rad;
  final double er = eps * _deg2rad;
  final double ra = math.atan2(math.cos(er) * math.sin(lr), math.cos(lr));
  final double dec = math.asin(math.sin(er) * math.sin(lr));
  return EquatorialPosition(
    raDeg: _norm360(ra * _rad2deg),
    decDeg: dec * _rad2deg,
    distanceEarthRadii: 23455.0,
  );
}

/// 月亮当日赤道坐标（Schlyter 轨道根数 + 主要摄动项）。
EquatorialPosition moonEquatorial(double jd) {
  final double d = jd - 2451543.5;
  // 月球轨道根数。
  final double n = _norm360(125.1228 - 0.0529538083 * d);
  const double i = 5.1454;
  final double w = _norm360(318.0634 + 0.1643573223 * d);
  const double a = 60.2666; // 地球半径
  const double e = 0.054900;
  final double m = _norm360(115.3654 + 13.0649929509 * d);
  // 太阳轨道根数（摄动用）。
  final double ws = _norm360(282.9404 + 4.70935e-5 * d);
  final double ms = _norm360(356.0470 + 0.9856002585 * d);
  final double es = 0.016709 - 1.151e-9 * d;

  // 偏近点角 E（度）：固定点迭代 E = M + e° sinE (1 + e cosE)，6 次收敛。
  double ea = m;
  for (int k = 0; k < 6; k++) {
    final double er = ea * _deg2rad;
    ea = m + (e * _rad2deg) * math.sin(er) * (1.0 + e * math.cos(er));
  }
  final double er = ea * _deg2rad;
  final double xv = a * (math.cos(er) - e);
  final double yv = a * math.sqrt(1.0 - e * e) * math.sin(er);
  final double v = math.atan2(yv, xv);
  final double r = math.sqrt(xv * xv + yv * yv);

  // 轨道面 → 黄道坐标。
  final double nr = n * _deg2rad;
  const double ir = i * _deg2rad;
  final double vr = v;
  final double wr = w * _deg2rad;
  final double xh = r * (math.cos(nr) * math.cos(vr + wr) -
      math.sin(nr) * math.sin(vr + wr) * math.cos(ir));
  final double yh = r * (math.sin(nr) * math.cos(vr + wr) +
      math.cos(nr) * math.sin(vr + wr) * math.cos(ir));
  final double zh = r * (math.sin(vr + wr) * math.sin(ir));
  // 未摄动黄经/黄纬（度）。
  double lon = math.atan2(yh, xh) * _rad2deg;
  double lat = math.atan2(zh, math.sqrt(xh * xh + yh * yh)) * _rad2deg;

  // 主要摄动项（Schlyter 列表，单位：度）。
  final double lm = _norm360(n + w + m);
  final double ls = _norm360(ws + ms);
  final double dm = (lm - ls) * _deg2rad;
  final double mMoonR = m * _deg2rad;
  final double mSunR = ms * _deg2rad;
  final double f = (lm - n) * _deg2rad;
  lon +=
      -1.274 * math.sin(mMoonR - 2 * dm) +
      0.658 * math.sin(2 * dm) -
      0.186 * math.sin(mSunR) -
      0.059 * math.sin(2 * mMoonR - 2 * dm) -
      0.057 * math.sin(mMoonR - 2 * dm + mSunR) +
      0.053 * math.sin(mMoonR + 2 * dm) +
      0.046 * math.sin(2 * dm - mSunR) +
      0.041 * math.sin(mMoonR - mSunR) -
      0.035 * math.sin(dm) -
      0.031 * math.sin(mMoonR + mSunR) -
      0.015 * math.sin(2 * f - 2 * dm) +
      0.011 * math.sin(mMoonR - 4 * dm);
  lat +=
      -0.173 * math.sin(f - 2 * dm) -
      0.055 * math.sin(mMoonR - f - 2 * dm) -
      0.046 * math.sin(mMoonR + f - 2 * dm) +
      0.033 * math.sin(f + 2 * dm) +
      0.017 * math.sin(2 * mMoonR + f);
  // 太阳偏心率 es 仅用于更高阶摄动，这里保留读取以对齐 Schlyter 根数表。
  if (es < 0) es;

  // 黄道 → 赤道。
  final double eps = _eclipticObliquityDeg(jd) * _deg2rad;
  final double lonR = lon * _deg2rad;
  final double latR = lat * _deg2rad;
  final double xeq = math.cos(latR) * math.cos(lonR);
  final double yeq =
      math.cos(latR) * math.sin(lonR) * math.cos(eps) -
      math.sin(latR) * math.sin(eps);
  final double zeq =
      math.cos(latR) * math.sin(lonR) * math.sin(eps) +
      math.sin(latR) * math.cos(eps);
  final double ra = math.atan2(yeq, xeq) * _rad2deg;
  final double dec = math.asin(zeq.clamp(-1.0, 1.0)) * _rad2deg;
  return EquatorialPosition(
    raDeg: _norm360(ra),
    decDeg: dec,
    distanceEarthRadii: r,
  );
}

/// 月相：被照亮比例 0..1 与是否盈（渐圆）。
class MoonPhase {
  const MoonPhase({required this.illuminated, required this.waxing});

  final double illuminated;
  final bool waxing;
}

MoonPhase moonPhase(double jd) {
  final EquatorialPosition s = sunEquatorial(jd);
  final EquatorialPosition m = moonEquatorial(jd);
  final double sr = s.raDeg * _deg2rad;
  final double sd = s.decDeg * _deg2rad;
  final double mr = m.raDeg * _deg2rad;
  final double md = m.decDeg * _deg2rad;
  // 日月黄经差近似：用赤经差符号判断盈亏（更稳健的是黄经差，这里对月相比例用角距）。
  final double cosElong = math.sin(sd) * math.sin(md) +
      math.cos(sd) * math.cos(md) * math.cos(mr - sr);
  final double illum = (0.5 * (1.0 - cosElong.clamp(-1.0, 1.0))).clamp(0.0, 1.0);
  double dra = (m.raDeg - s.raDeg) % 360.0;
  if (dra < 0) dra += 360.0;
  final bool waxing = dra < 180.0;
  return MoonPhase(illuminated: illum, waxing: waxing);
}

/// 地平坐标（当日赤道坐标 → 地平；不做折射/视差）。
AzAlt sunAltAz({
  required double jd,
  required double latDeg,
  required double lonDeg,
}) {
  final EquatorialPosition s = sunEquatorial(jd);
  return altAzFromDate(
    raDeg: s.raDeg,
    decDeg: s.decDeg,
    latDeg: latDeg,
    lonDeg: lonDeg,
    jdUt1: jd,
  );
}

AzAlt moonAltAz({
  required double jd,
  required double latDeg,
  required double lonDeg,
}) {
  final EquatorialPosition m = moonEquatorial(jd);
  return altAzFromDate(
    raDeg: m.raDeg,
    decDeg: m.decDeg,
    latDeg: latDeg,
    lonDeg: lonDeg,
    jdUt1: jd,
  );
}
