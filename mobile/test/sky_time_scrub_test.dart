import 'dart:async';

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:mbdsdr_mobile/astro/coordinates.dart';
import 'package:mbdsdr_mobile/astro/sgp4.dart';
import 'package:mbdsdr_mobile/astro/tle.dart';
import 'package:mbdsdr_mobile/models/satellite.dart';
import 'package:mbdsdr_mobile/pages/sky_page.dart';
import 'package:mbdsdr_mobile/services/location_service.dart';
import 'package:mbdsdr_mobile/services/orientation_service.dart';
import 'package:mbdsdr_mobile/services/tle_client.dart';

// 国际空间站 TLE（与 passes_test / sgp4_test 同一颗）。
const _issL1 =
    '1 25544U 98067A   08264.51782472  .00016717  00000-0  10270-3 0  0864';
const _issL2 =
    '2 25544  51.6400 247.4627 0006703 130.5360 325.0288 15.72125391563537';
const Station _station = Station(lat: 40.0, lon: -100.0);

class _FakeTle extends TleClient {
  @override
  Future<List<Tle>> fetch(TleGroup group) async => [
    Tle.fromLines(_issL1, _issL2),
  ];

  @override
  DateTime? lastUpdated(TleGroup group) => DateTime.utc(2024);
}

class _EmptyTle extends TleClient {
  @override
  Future<List<Tle>> fetch(TleGroup group) async => const [];
  @override
  DateTime? lastUpdated(TleGroup group) => DateTime.utc(2024);
}

class _NoopLocation implements LocationService {
  @override
  Stream<void> get stationUnavailableStream => const Stream<void>.empty();
  @override
  LocationStatus get status => LocationStatus.available;
  @override
  Station? get station => _station;
  @override
  Stream<Station> get stationStream => const Stream.empty();
  @override
  Future<LocationStatus> resolve() async => LocationStatus.available;
  @override
  Future<void> openSettings() async {}
  @override
  void dispose() {}
}

class _NoopOrientation implements OrientationService {
  @override
  Stream<DeviceOrientation> get stream =>
      Stream.value(DeviceOrientation.unavailable);
  @override
  void dispose() {}
}

SkyController _makeController(DateTime fixedNow, {TleClient? tle}) {
  final c = SkyController(
    tleClient: tle ?? _FakeTle(),
    locationService: _NoopLocation(),
    orientationService: _NoopOrientation(),
    manualStation: _station,
    clock: () => fixedNow,
  );
  c.start();
  return c;
}

void main() {
  final iss = Tle.fromLines(_issL1, _issL2);
  final fixedNow = iss.epoch.add(const Duration(hours: 2)).toUtc();
  // 等待节流窗口（trailing timer）触发。
  final settle =
      SkyController.previewThrottle + const Duration(milliseconds: 40);

  group('时间预览滑条', () {
    test('默认实时：geometryTime == now，isPreview 为假', () async {
      final c = _makeController(fixedNow);
      await c.refresh();
      expect(c.isPreview, isFalse);
      expect(c.previewOffset, Duration.zero);
      expect(c.geometryTime, fixedNow);
      expect(c.hasTle, isTrue);
    });

    test('拖拽到预览时刻：卫星位置 == 独立 SGP4 传播结果', () async {
      final c = _makeController(fixedNow);
      await c.refresh();

      c.seekPreview(const Duration(minutes: -10));
      // 节流窗口内尚未重算。
      expect(c.isPreview, isFalse);
      await Future<void>.delayed(settle);

      expect(c.isPreview, isTrue);
      final previewTime = fixedNow.subtract(const Duration(minutes: 10));
      expect(c.geometryTime, previewTime);

      // 独立传播：不走 controller 的 visibleAt，直接 Sgp4 + azElAt。
      final expected = azElAt(Sgp4(iss), previewTime, _station);
      final v = c.visible.singleWhere((v) => v.name == iss.name);
      expect(v.az, moreOrLessEquals(expected.az, epsilon: 1e-6));
      expect(v.el, moreOrLessEquals(expected.el, epsilon: 1e-6));
      expect(v.range, moreOrLessEquals(expected.range, epsilon: 1e-6));
    });

    test('节流：连续拖拽合并，窗口后只取最新偏移', () async {
      final c = _makeController(fixedNow);
      await c.refresh();

      c.seekPreview(const Duration(minutes: -5));
      c.seekPreview(const Duration(minutes: -10));
      c.seekPreview(const Duration(minutes: -20));
      // 立即：timer 未触发，仍停留在实时。
      expect(c.isPreview, isFalse);
      expect(c.geometryTime, fixedNow);

      await Future<void>.delayed(settle);
      expect(c.isPreview, isTrue);
      // 应用的是最后一次 -20，而非中间的 -5/-10。
      expect(c.geometryTime, fixedNow.subtract(const Duration(minutes: 20)));
    });

    test('松手：endPreview 回到实时并按 now 重算', () async {
      final c = _makeController(fixedNow);
      await c.refresh();

      c.seekPreview(const Duration(minutes: -10));
      await Future<void>.delayed(settle);
      expect(c.isPreview, isTrue);

      c.endPreview();
      expect(c.isPreview, isFalse);
      expect(c.previewOffset, Duration.zero);
      expect(c.geometryTime, fixedNow);

      final live = azElAt(Sgp4(iss), fixedNow, _station);
      final v = c.visible.singleWhere((v) => v.name == iss.name);
      expect(v.az, moreOrLessEquals(live.az, epsilon: 1e-6));
      expect(v.el, moreOrLessEquals(live.el, epsilon: 1e-6));
    });

    test('无 TLE：seek/end 不崩溃，hasTle 为假', () async {
      final c = _makeController(fixedNow, tle: _EmptyTle());
      await c.refresh();
      expect(c.hasTle, isFalse);
      expect(c.visible, isEmpty);
      // 无 TLE 时星图仍有时刻（恒星/行星不依赖 TLE），只有卫星层为空。
      expect(c.geometryTime, fixedNow);

      c.seekPreview(const Duration(minutes: -10));
      await Future<void>.delayed(settle);
      expect(c.visible, isEmpty);
      c.endPreview();
    });

    test('预览偏移被夹到 ±12 小时（720 分）窗口', () async {
      final c = _makeController(fixedNow);
      await c.refresh();
      c.seekPreview(const Duration(minutes: 1000)); // 超出 +720
      await Future<void>.delayed(settle);
      expect(c.previewOffset, const Duration(minutes: 720));
      c.endPreview();
    });
  });

  group('过境预测窗口', () {
    test('默认 24h，切 48h 重算更长窗口，非法值忽略，刷新保留选择', () async {
      final c = _makeController(fixedNow);
      await c.refresh();
      expect(c.passWindowHours, 24);
      final int n24 = c.passes.length;
      expect(n24, greaterThan(0));
      final DateTime end24 = fixedNow.add(const Duration(hours: 24));
      expect(
        c.passes.any((p) => p.riseTime.toUtc().isAfter(end24)),
        isFalse,
      );

      c.setPassWindowHours(48);
      expect(c.passWindowHours, 48);
      expect(c.passes.length, greaterThan(n24));
      expect(
        c.passes.any((p) => p.riseTime.toUtc().isAfter(end24)),
        isTrue,
      );

      // 非法值忽略，保持 48。
      c.setPassWindowHours(12);
      expect(c.passWindowHours, 48);
      c.setPassWindowHours(72);
      expect(c.passWindowHours, 48);

      // 刷新沿用当前窗口（48h），不悄悄重置回 24h。
      await c.refresh();
      expect(c.passWindowHours, 48);
      expect(c.passes.length, greaterThan(n24));
      expect(
        c.passes.any((p) => p.riseTime.toUtc().isAfter(end24)),
        isTrue,
      );

      // 切回 24h 与默认窗口一致。
      c.setPassWindowHours(24);
      expect(c.passWindowHours, 24);
      expect(c.passes.length, n24);
    });
  });

  testWidgets('手填站 + fake TLE：滑条渲染实时徽标与 Slider', (tester) async {
    await tester.pumpWidget(
      MaterialApp(
        home: SkyPage(
          manualStation: _station,
          orientationService: _NoopOrientation(),
          tleClient: _FakeTle(),
          locationService: _NoopLocation(),
        ),
      ),
    );
    await tester.pump();
    await tester.pump(const Duration(seconds: 1));
    expect(find.byType(Slider), findsOneWidget);
    expect(find.text('实时'), findsOneWidget);
  });

  testWidgets('锁定时刻：拖滑块松手不回实时，解锁后回实时', (tester) async {
    await tester.pumpWidget(
      MaterialApp(
        home: SkyPage(
          manualStation: _station,
          orientationService: _NoopOrientation(),
          tleClient: _FakeTle(),
          locationService: _NoopLocation(),
        ),
      ),
    );
    await tester.pump();
    await tester.pump(const Duration(seconds: 1));
    expect(find.text('实时'), findsOneWidget);
    expect(find.byKey(const Key('sky-preview-lock')), findsOneWidget);

    await tester.tap(find.byKey(const Key('sky-preview-lock')));
    await tester.pump();
    await tester.drag(find.byType(Slider), const Offset(120, 0));
    await tester.pump();
    await tester.pump(const Duration(milliseconds: 400));
    // 锁定后松手仍保持预览，并显示「预览 +…」徽标。
    expect(find.textContaining('预览 +'), findsOneWidget);

    // 解锁：回实时。
    await tester.tap(find.byKey(const Key('sky-preview-lock')));
    await tester.pump();
    await tester.pump(const Duration(milliseconds: 400));
    expect(find.textContaining('预览 +'), findsNothing);
    expect(find.text('实时'), findsOneWidget);
  });

  testWidgets('窄屏 360×640 dp：滑条独占第二行整宽（≥200 dp），锁定按钮仍可点',
      (tester) async {
    tester.view.physicalSize = const Size(360 * 3, 640 * 3);
    tester.view.devicePixelRatio = 3.0;
    addTearDown(tester.view.resetPhysicalSize);
    addTearDown(tester.view.resetDevicePixelRatio);

    await tester.pumpWidget(
      MaterialApp(
        home: SkyPage(
          manualStation: _station,
          orientationService: _NoopOrientation(),
          tleClient: _FakeTle(),
          locationService: _NoopLocation(),
        ),
      ),
    );
    await tester.pump();
    await tester.pump(const Duration(seconds: 1));
    expect(tester.takeException(), isNull);
    expect(find.text('实时'), findsOneWidget);

    final Slider slider = tester.widget<Slider>(find.byType(Slider));
    expect(slider.divisions, 48);
    final Rect sliderRect = tester.getRect(find.byType(Slider));
    // 窄屏单行布局里图标/时间/锁定/徽标把滑条挤到 ~100 dp；两行后
    // 滑条独占第二行（360 - 2×8 内边距 = 344 dp）。
    expect(sliderRect.width, greaterThanOrEqualTo(200));

    final Finder lock = find.byKey(const Key('sky-preview-lock'));
    expect(lock, findsOneWidget);
    final Rect lockRect = tester.getRect(lock);
    expect(lockRect.width, greaterThanOrEqualTo(43.99));
    expect(lockRect.height, greaterThanOrEqualTo(43.99));
    // 锁定按钮在第一行、滑条在第二行（上下关系）。
    expect(sliderRect.center.dy, greaterThan(lockRect.center.dy));
    expect(find.byTooltip('锁定时刻'), findsOneWidget);

    // 锁定按钮在窄屏仍可点：点后 tooltip 切到「回实时」。
    await tester.tap(lock);
    await tester.pump();
    expect(find.byTooltip('回实时'), findsOneWidget);
    expect(tester.takeException(), isNull);
  });

  testWidgets('宽屏 800×600 dp：仍为单行布局，滑条宽度 > 200 dp',
      (tester) async {
    tester.view.physicalSize = const Size(800, 600);
    tester.view.devicePixelRatio = 1.0;
    addTearDown(tester.view.resetPhysicalSize);
    addTearDown(tester.view.resetDevicePixelRatio);

    await tester.pumpWidget(
      MaterialApp(
        home: SkyPage(
          manualStation: _station,
          orientationService: _NoopOrientation(),
          tleClient: _FakeTle(),
          locationService: _NoopLocation(),
        ),
      ),
    );
    await tester.pump();
    await tester.pump(const Duration(seconds: 1));
    expect(tester.takeException(), isNull);

    final Rect sliderRect = tester.getRect(find.byType(Slider));
    final Rect lockRect =
        tester.getRect(find.byKey(const Key('sky-preview-lock')));
    expect(sliderRect.width, greaterThan(200));
    // 宽屏保持单行：滑条与锁定按钮同一水平中线。
    expect((sliderRect.center.dy - lockRect.center.dy).abs(), lessThan(1.0));
    expect(find.byTooltip('锁定时刻'), findsOneWidget);
  });

  test('预览中 refresh：保留预览偏移与预览时刻几何（锁定不因刷新被拉回实时）', () async {
    final c = _makeController(fixedNow);
    await c.refresh();
    c.seekPreview(const Duration(minutes: 60));
    await Future<void>.delayed(settle);
    expect(c.previewOffset, const Duration(minutes: 60));
    final DateTime geoBefore = c.geometryTime!;
    await c.refresh();
    expect(c.previewOffset, const Duration(minutes: 60));
    expect(c.geometryTime, geoBefore);
    expect(c.geometryTime, fixedNow.add(const Duration(minutes: 60)));
    c.endPreview();
    expect(c.geometryTime, fixedNow);
  });
}
