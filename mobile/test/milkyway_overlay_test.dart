import 'dart:typed_data';
import 'dart:ui' as ui;

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:mbdsdr_mobile/astro/asterism_overlay.dart';
import 'package:mbdsdr_mobile/astro/dso.dart';
import 'package:mbdsdr_mobile/astro/sky_projection.dart';
import 'package:mbdsdr_mobile/astro/sky_transform.dart';
import 'package:mbdsdr_mobile/pages/pointing_page.dart';

const SkySite _site = SkySite(latDeg: 45.0, lonDeg: 120.0);
const double _jd = 2461355.25;
const MilkyWayPoint _visible = MilkyWayPoint(
  raDeg: 100.0,
  decDeg: 20.0,
  intensity: 0.72,
);

SkyOverlayEngine _engine(List<MilkyWayPoint> points) => SkyOverlayEngine(
      stars: const <SkyStar>[],
      catalog: const AsterismCatalog(
        asterisms: <Asterism>[],
        regionNames: <String, String>{},
        singleStarNames: <String>[],
        license: 'test',
      ),
      milkyway: points,
    );

SkyView _viewAt(MilkyWayPoint point, {double fovDeg = 60.0}) {
  final AzAlt center = altAzFromJ2000(
    raDeg: point.raDeg,
    decDeg: point.decDeg,
    latDeg: _site.latDeg,
    lonDeg: _site.lonDeg,
    jdUt1: _jd,
  );
  return SkyView(
    centerAzDeg: center.azDeg,
    centerAltDeg: center.altDeg,
    fovDeg: fovDeg,
    width: 1080,
    height: 1920,
  );
}

Future<List<int>> _renderMilkyway(double opacity) async {
  final ui.PictureRecorder recorder = ui.PictureRecorder();
  final Canvas canvas = Canvas(recorder);
  final SkyView view = _viewAt(_visible);
  PointingPainter(
    overlay: OverlayResult(
      asterisms: const <AsterismPresence>[],
      starScreenPoints: const <ScreenPoint>[],
      starHips: const <int>[],
      jdUt1: _jd,
      dsos: const <ProjectedDso>[],
      milkywayScreenPoints: const <ScreenPoint>[ScreenPoint(540, 960)],
      milkywayIntensities: const <double>[1],
    ),
    view: view,
    byHip: const <int, SkyStar>{},
    milkywayOpacity: opacity,
  ).paint(canvas, const Size(1080, 1920));
  final ui.Image image = await recorder.endRecording().toImage(1080, 1920);
  final ByteData? data = await image.toByteData();
  image.dispose();
  return data!.buffer.asUint8List().toList();
}

void main() {
  test('绘制器 opacity=0 不画银河，opacity=1 才产生像素', () async {
    final List<int> hidden = await _renderMilkyway(0);
    final List<int> shown = await _renderMilkyway(1);
    expect(hidden, isNot(equals(shown)));
  });

  test('晨昏显示因子只在民用昏影到日出间渐变', () {
    expect(milkywayVisibilityFactor(-18), 1.0);
    expect(milkywayVisibilityFactor(-6), 1.0);
    expect(milkywayVisibilityFactor(-3), closeTo(0.5, 1e-12));
    expect(milkywayVisibilityFactor(0), 0.0);
    expect(milkywayVisibilityFactor(45), 0.0);
    expect(() => milkywayVisibilityFactor(double.nan), throwsArgumentError);
  });

  test('太阳几何高度区分赤道正午与午夜，并拒绝坏输入', () {
    final double noon = julianDateFromUtc(DateTime.utc(2026, 3, 20, 4));
    expect(sunAltitudeDeg(noon, 0, 120), greaterThan(85));
    expect(sunAltitudeDeg(noon + 0.5, 0, 120), lessThan(-85));
    expect(sunAltitudeDeg(noon, 90, 120), closeTo(0, 0.2));
    expect(() => sunAltitudeDeg(double.nan, 0, 0), throwsArgumentError);
    expect(() => sunAltitudeDeg(noon, 91, 0), throwsArgumentError);
    expect(() => sunAltitudeDeg(noon, 0, double.infinity), throwsArgumentError);
  });

  test('银河点按 J2000 投影，屏幕位置与强度一一对应', () {
    final SkyView view = _viewAt(_visible);
    final OverlayResult result = _engine(const <MilkyWayPoint>[
      _visible,
      const MilkyWayPoint(raDeg: 100.5, decDeg: 20.5, intensity: 0.2),
    ]).compute(site: _site, jdUt1: _jd, view: view);

    expect(result.milkywayScreenPoints, hasLength(2));
    expect(result.milkywayIntensities, <double>[0.72, 0.2]);
    final AzAlt altAz = altAzFromJ2000(
      raDeg: _visible.raDeg,
      decDeg: _visible.decDeg,
      latDeg: _site.latDeg,
      lonDeg: _site.lonDeg,
      jdUt1: _jd,
    );
    final ScreenPoint? expected = projectAzAlt(
      altAz.azDeg,
      altAz.altDeg,
      view,
    );
    expect(expected, isNotNull);
    expect(result.milkywayScreenPoints.first.x, closeTo(expected!.x, 1e-9));
    expect(result.milkywayScreenPoints.first.y, closeTo(expected.y, 1e-9));
  });

  test('地平线下的银河点不进入绘制结果', () {
    const MilkyWayPoint below = MilkyWayPoint(
      raDeg: 0.0,
      decDeg: -80.0,
      intensity: 1.0,
    );
    final AzAlt altAz = altAzFromJ2000(
      raDeg: below.raDeg,
      decDeg: below.decDeg,
      latDeg: _site.latDeg,
      lonDeg: _site.lonDeg,
      jdUt1: _jd,
    );
    expect(altAz.altDeg, lessThan(0));

    final OverlayResult result = _engine(const <MilkyWayPoint>[
      below,
      _visible,
    ]).compute(site: _site, jdUt1: _jd, view: _viewAt(_visible));

    expect(result.milkywayScreenPoints, hasLength(1));
    expect(result.milkywayIntensities, <double>[0.72]);
  });

  test('视场外的银河点被裁掉，空点云保持空结果', () {
    final OverlayResult outside = _engine(const <MilkyWayPoint>[
      const MilkyWayPoint(raDeg: 280.0, decDeg: 70.0, intensity: 1.0),
    ]).compute(site: _site, jdUt1: _jd, view: _viewAt(_visible));
    expect(outside.milkywayScreenPoints, isEmpty);

    final OverlayResult empty = _engine(const <MilkyWayPoint>[]).compute(
      site: _site,
      jdUt1: _jd,
      view: _viewAt(_visible),
    );
    expect(empty.milkywayScreenPoints, isEmpty);
    expect(empty.milkywayIntensities, isEmpty);
  });
}
