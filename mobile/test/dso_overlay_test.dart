/// DSO 目录解析、投影与准星拾取：只认打包的 OpenNGC 导出。
library;

import 'dart:convert';
import 'dart:math' as math;
import 'package:flutter_test/flutter_test.dart';
import 'package:mbdsdr_mobile/astro/asterism_overlay.dart';
import 'package:mbdsdr_mobile/astro/dso.dart';
import 'package:mbdsdr_mobile/astro/sky_projection.dart';
import 'package:mbdsdr_mobile/astro/sky_transform.dart';

const SkySite _site = SkySite(latDeg: 45, lonDeg: 120);
const double _jd = 2461355.25;

Map<String, dynamic> _record({double ra = 10.669, double dec = 41.269}) =>
    <String, dynamic>{
      'name': 'M31',
      'name_en': 'Andromeda Galaxy',
      'zh_name': '仙女座星系',
      'dso_type': 'galaxy',
      'ra_deg': ra,
      'dec_deg': dec,
      'magnitude': 3.4,
      'size_arcmin': 178.0,
      'size_minor_arcmin': null,
      'axis_ratio': null,
      'position_angle_deg': 35.0,
      'constellation': 'And',
      'distance_pc': null,
      'catalog_type': 'G',
      'source': 'OpenNGC',
      'source_url': 'https://example.invalid/openngc',
      'source_license': 'CC-BY-SA-4.0',
      'attribution': 'OpenNGC test attribution',
      'source_file': 'NGC.csv',
      'source_row': 1,
      'source_name': 'NGC224',
      'magnitude_band': 'V',
      'magnitude_source': 'catalog',
      'size_source': 'catalog',
      'axis_ratio_source': 'unknown',
      'position_angle_source': 'openngc',
      'parallax_mas': null,
      'distance_uncertainty_pc': null,
      'distance_source': 'unknown',
      'zh_name_source': 'Wikidata',
      'zh_name_ref': 'Q3332',
    };

String _payload(Map<String, dynamic> record) => jsonEncode(<String, dynamic>{
      'meta': <String, dynamic>{
        'schema': 'mbdsdr.mobile.dso.v1',
        'source': 'OpenNGC',
        'source_url': 'https://example.invalid/openngc',
        'source_license': 'CC-BY-SA-4.0',
        'license': 'CC-BY-SA-4.0',
        'attribution': 'OpenNGC test attribution',
        'source_license_url': 'https://example.invalid/license',
        'source_schema': 'mbdsdr.dso_catalog.v2',
        'source_data_sha256': 'a' * 64,
        'count': 1,
        'generated_utc': '2026-11-25T00:00:00Z',
      },
      'objects': <dynamic>[record],
    });

DsoObject _objectAt(double az, double alt,
    {String type = 'galaxy',
    double? sizeArcmin,
    double? axisRatio,
    String axisRatioSource = 'unknown',
    double? positionAngleDeg}) {
  final radec = j2000FromAltAz(
      azDeg: az, altDeg: alt, latDeg: _site.latDeg, lonDeg: _site.lonDeg, jdUt1: _jd);
  return DsoObject(
    name: 'M31',
    dsoType: type,
    raDeg: radec.raDeg,
    decDeg: radec.decDeg,
    constellation: 'And',
    sizeArcmin: sizeArcmin,
    axisRatio: axisRatio,
    axisRatioSource: axisRatioSource,
    positionAngleDeg: positionAngleDeg,
  );
}
void main() {
  test('解析保留 null 与来源，未知值不变成 0/99', () {
    final catalog = DsoCatalog.parse(_payload(_record()));
    final dso = catalog.objects.single;
    expect(dso.name, 'M31');
    expect(dso.displayName, '仙女座星系');
    expect(dso.raDeg, closeTo(10.669, 1e-12));
    expect(dso.decDeg, closeTo(41.269, 1e-12));
    expect(dso.sizeMinorArcmin, isNull);
    expect(dso.axisRatio, isNull);
    expect(dso.distancePc, isNull);
    expect(dso.parallaxMas, isNull);
    expect(dso.positionAngleDeg, 35.0);
    expect(dso.source, 'OpenNGC');
    expect(dso.sourceFile, 'NGC.csv');
    expect(dso.sourceRow, 1);
    expect(dso.distanceSource, 'unknown');
    expect(catalog.meta.license, 'CC-BY-SA-4.0');
    expect(catalog.meta.attribution, contains('OpenNGC'));
    expect(catalog.meta.count, 1);
  });

  test('坏 JSON、缺字段、越界坐标与未知类型必须显式失败', () {
    expect(() => DsoCatalog.parse('{'), throwsFormatException);
    expect(() => DsoCatalog.parse('[]'), throwsFormatException);
    final missing = _record()..remove('distance_pc');
    expect(() => DsoCatalog.parse(_payload(missing)), throwsFormatException);
    expect(() => DsoCatalog.parse(_payload(_record(ra: 360))), throwsFormatException);
    expect(() => DsoCatalog.parse(_payload(_record(dec: 91))), throwsFormatException);
    final badType = _record()..['dso_type'] = 'decorative_nebula';
    expect(() => DsoCatalog.parse(_payload(badType)), throwsFormatException);
  });

  test('meta 计数与许可不符必须失败', () {
    final root = jsonDecode(_payload(_record())) as Map<String, dynamic>;
    (root['meta'] as Map<String, dynamic>)['count'] = 2;
    expect(() => DsoCatalog.parse(jsonEncode(root)), throwsFormatException);
    final unlicensed = jsonDecode(_payload(_record())) as Map<String, dynamic>;
    (unlicensed['meta'] as Map<String, dynamic>)['license'] = 'unknown';
    expect(() => DsoCatalog.parse(jsonEncode(unlicensed)), throwsFormatException);
  });

  test('投影只保留地平线上且画布内的 DSO，数量与坐标链一致', () {
    final engine = DsoOverlayEngine(<DsoObject>[
      _objectAt(123, 45),
      _objectAt(123, 30),
      _objectAt(243, -20),
    ]);
    final view = SkyView(
        centerAzDeg: 123, centerAltDeg: 45, fovDeg: 25, width: 1080, height: 1920);
    final result = engine.compute(site: _site, jdUt1: _jd, view: view);
    expect(result, hasLength(2));
    final first = result.first;
    final aa = altAzFromJ2000(
        raDeg: first.dso.raDeg,
        decDeg: first.dso.decDeg,
        latDeg: _site.latDeg,
        lonDeg: _site.lonDeg,
        jdUt1: _jd);
    final point = projectAzAlt(aa.azDeg, aa.altDeg, view)!;
    expect(first.point.x, closeTo(point.x, 1e-9));
    expect(first.point.y, closeTo(point.y, 1e-9));
    expect(first.altAz.altDeg, greaterThan(0));
    expect(first.radiusPx, greaterThanOrEqualTo(4));
  });

  test('角径随视场缩放，未知角径只用最小可辨符号', () {
    final object = _objectAt(123, 45, sizeArcmin: 60);
    final engine = DsoOverlayEngine(<DsoObject>[object]);
    double radius(double fov) => engine
        .compute(
            site: _site,
            jdUt1: _jd,
            view: SkyView(
                centerAzDeg: 123,
                centerAltDeg: 45,
                fovDeg: fov,
                width: 1080,
                height: 1920))
        .single
        .radiusPx;
    expect(radius(5), greaterThan(radius(25)));
    final unknown = _objectAt(123, 45);
    expect(
        DsoOverlayEngine(<DsoObject>[unknown])
            .compute(
                site: _site,
                jdUt1: _jd,
                view: const SkyView(
                    centerAzDeg: 123,
                    centerAltDeg: 45,
                    fovDeg: 25,
                    width: 1080,
                    height: 1920))
            .single
            .radiusPx,
        4);
  });

  test('星系长轴按目录 PA 与同一帧北/东投影换算，不猜默认朝向', () {
    final object = _objectAt(123, 45,
        axisRatio: 0.4, axisRatioSource: 'catalog', positionAngleDeg: 35);
    const view = SkyView(
        centerAzDeg: 123, centerAltDeg: 45, fovDeg: 25, width: 1080, height: 1920);
    final item = DsoOverlayEngine(<DsoObject>[object])
        .compute(site: _site, jdUt1: _jd, view: view)
        .single;
    ScreenPoint project(double ra, double dec) {
      final aa = altAzFromJ2000(
          raDeg: ra, decDeg: dec, latDeg: _site.latDeg, lonDeg: _site.lonDeg, jdUt1: _jd);
      return projectAzAlt(aa.azDeg, aa.altDeg, view)!;
    }

    final north = project(object.raDeg, object.decDeg + 0.2);
    final cosDec = math.cos(object.decDeg * math.pi / 180).abs();
    final east = project(normalizeDeg(object.raDeg + 0.2 / cosDec), object.decDeg);
    final ndx = north.x - item.point.x;
    final ndy = north.y - item.point.y;
    final edx = east.x - item.point.x;
    final edy = east.y - item.point.y;
    final pa = 35 * math.pi / 180;
    final ux = ndx * math.cos(pa) + edx * math.sin(pa);
    final uy = ndy * math.cos(pa) + edy * math.sin(pa);
    final expected = math.atan2(uy, ux) * 180 / math.pi;
    expect(item.rotationDeg, isNotNull);
    expect(item.rotationDeg!, closeTo(expected, 1e-9));
  });

  test('中心拾取返回最近 DSO 与真实球面角距，忽略远处目标', () {
    final engine = DsoOverlayEngine(<DsoObject>[
      _objectAt(123, 45),
      _objectAt(125, 45),
      _objectAt(243, 45),
    ]);
    final view = const SkyView(
        centerAzDeg: 123, centerAltDeg: 45, fovDeg: 60, width: 1080, height: 1920);
    final projected = engine.compute(site: _site, jdUt1: _jd, view: view);
    final center = const AzAlt(azDeg: 123, altDeg: 45);
    final hit = engine.pickDso(center: center, projected: projected, maxSeparationDeg: 3);
    expect(hit, isNotNull);
    expect(hit!.dso.raDeg, closeTo(projected.first.dso.raDeg, 1e-12));
    expect(hit.separationDeg, closeTo(0, 1e-9));
    expect(
        engine.pickDso(
            center: const AzAlt(azDeg: 200, altDeg: 45),
            projected: projected,
            maxSeparationDeg: 3),
        isNull);
  });
}
