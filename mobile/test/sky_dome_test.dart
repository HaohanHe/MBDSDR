// SPDX-License-Identifier: MIT
// Stellarium 风格全天星图（SkyDome）测试：立体投影几何、B−V 星色、真实数据渲染与点选。
import 'dart:async';
import 'dart:math' as math;

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:mbdsdr_mobile/astro/asterism_overlay.dart';
import 'package:mbdsdr_mobile/astro/dso.dart';
import 'package:mbdsdr_mobile/astro/sky_assets.dart';
import 'package:mbdsdr_mobile/astro/star_names.dart';
import 'package:mbdsdr_mobile/astro/sky_transform.dart' show SkySite;
import 'package:mbdsdr_mobile/astro/tle.dart';
import 'package:mbdsdr_mobile/l10n/gen/app_localizations.dart';
import 'package:mbdsdr_mobile/models/satellite.dart';
import 'package:mbdsdr_mobile/services/orientation_service.dart';
import 'package:mbdsdr_mobile/services/light_sensor.dart';
import 'package:mbdsdr_mobile/widgets/sky_dome.dart';

void main() {
  const Offset center = Offset(150, 150);
  const double radius = 150;

  test('立体投影：视线中心落在画布中心；东/西/上方向符号正确', () {
    final Offset? c = skyDomeProject(
      azDeg: 180,
      altDeg: 28,
      centerAzDeg: 180,
      centerAltDeg: 28,
      fovDeg: 96,
      center: center,
      radius: radius,
    );
    expect(c, isNotNull);
    expect((c! - center).distance, lessThan(1e-6));

    // 面朝南（az=180）时，东（az=90）在左手边 → dx < 0。
    final Offset? east = skyDomeProject(
      azDeg: 90,
      altDeg: 28,
      centerAzDeg: 180,
      centerAltDeg: 28,
      fovDeg: 96,
      center: center,
      radius: radius,
    );
    expect(east, isNotNull);
    expect(east!.dx, lessThan(center.dx));

    // 更高仰角在屏幕上方（dy < center.dy）。
    final Offset? higher = skyDomeProject(
      azDeg: 180,
      altDeg: 50,
      centerAzDeg: 180,
      centerAltDeg: 28,
      fovDeg: 96,
      center: center,
      radius: radius,
    );
    expect(higher, isNotNull);
    expect(higher!.dy, lessThan(center.dy));

    // 相机背后的点不可投影（返回 null，不画到画布上）。
    final Offset? behind = skyDomeProject(
      azDeg: 0,
      altDeg: -40,
      centerAzDeg: 180,
      centerAltDeg: 28,
      fovDeg: 60,
      center: center,
      radius: radius,
    );
    expect(behind, isNull);
  });

  test('投影/反投影往返：多点误差 < 0.2°', () {
    const List<(double, double)> pts = <(double, double)>[
      (180.0, 28.0),
      (150.0, 45.0),
      (220.0, 10.0),
      (95.0, 60.0),
      (270.0, 5.0),
    ];
    for (final (double az, double alt) in pts) {
      final Offset? p = skyDomeProject(
        azDeg: az,
        altDeg: alt,
        centerAzDeg: 180,
        centerAltDeg: 30,
        fovDeg: 96,
        center: center,
        radius: radius,
      );
      expect(p, isNotNull, reason: '($az,$alt) 应可投影');
      final ({double azDeg, double altDeg})? back = skyDomeUnproject(
        pos: p!,
        centerAzDeg: 180,
        centerAltDeg: 30,
        fovDeg: 96,
        center: center,
        radius: radius,
      );
      expect(back, isNotNull);
      double dAz = (back!.azDeg - az) % 360.0;
      if (dAz > 180) dAz -= 360;
      if (dAz < -180) dAz += 360;
      expect(dAz.abs(), lessThan(0.2), reason: 'az 往返 ($az → ${back.azDeg})');
      expect(
        (back.altDeg - alt).abs(),
        lessThan(0.2),
        reason: 'alt 往返 ($alt → ${back.altDeg})',
      );
    }
  });

  test('B−V 星色：蓝星偏蓝、红星偏暖；NaN 回落中性白', () {
    final Color blue = skyDomeStarColor(-0.3);
    expect(blue.b, greaterThan(blue.r));
    final Color red = skyDomeStarColor(1.8);
    expect(red.r, greaterThan(red.b));
    final Color neutral = skyDomeStarColor(double.nan);
    expect(neutral.r, greaterThan(0.9));
    expect(neutral.b, greaterThan(0.9));
  });

  testWidgets('真实星表数据渲染：不抛异常、可点选在视卫星并触发回调', (tester) async {
    const String l1 =
        '1 25544U 98067A   26300.50000000  .00016717  00000-0  10270-3 0  0864';
    const String l2 =
        '2 25544  51.6400 247.4627 0006703 130.5360 325.0288 15.72125391563537';
    final Tle tle = Tle.fromLines(l1, l2);
    final SkyAssets assets = SkyAssets(
      stars: const <SkyStar>[
        SkyStar(raDeg: 10, decDeg: -10, vmag: 0.5, bv: -0.2, hip: 1),
        SkyStar(raDeg: 12, decDeg: -8, vmag: 2.0, bv: 0.8, hip: 2),
        SkyStar(raDeg: 14, decDeg: -12, vmag: 5.5, bv: 1.5, hip: 3),
      ],
      catalog: const AsterismCatalog(
        asterisms: <Asterism>[
          Asterism(
            name: '测试星官',
            regionName: '测试',
            polylines: <List<int>>[
              <int>[1, 2, 3],
            ],
          ),
        ],
        regionNames: <String, String>{},
        singleStarNames: <String>[],
        license: 'test',
      ),
      license: 'test',
      milkyway: const <MilkyWayPoint>[
        MilkyWayPoint(raDeg: 11, decDeg: -9, intensity: 0.6),
        MilkyWayPoint(raDeg: 12, decDeg: -8, intensity: 0.2),
      ],
    );
    final DateTime utc = DateTime.utc(2026, 1, 1, 0, 0);
    final Station station = const Station(lat: 0, lon: 0, alt: 0);
    final List<SatVisibility> visible = <SatVisibility>[
      SatVisibility(
        name: 'ISS',
        az: 180,
        el: 45,
        range: 500,
        altitudeKm: 420,
        tle: tle,
      ),
    ];
    final List<String> selected = <String>[];
    await tester.pumpWidget(
      MaterialApp(
        home: Scaffold(
          body: SizedBox(
            width: 300,
            height: 300,
            child: SkyDome(
              assets: assets,
              station: station,
              now: utc,
              visible: visible,
              selectedName: null,
              onSelect: selected.add,
            ),
          ),
        ),
      ),
    );
    await tester.pump();
    expect(tester.takeException(), isNull);
    expect(find.byType(CustomPaint), findsWidgets);

    // 卫星在默认视角（az=180, alt=28, fov=96）下的投影位置点按 → 选中。
    final Offset satScreen = skyDomeProject(
      azDeg: 180,
      altDeg: 45,
      centerAzDeg: 180,
      centerAltDeg: 28,
      fovDeg: kSkyDomeFovDefault,
      center: const Offset(150, 150),
      radius: 150,
    )!;
    final Offset topLeft = tester.getTopLeft(find.byType(SkyDome));
    await tester.tapAt(topLeft + satScreen);
    await tester.pump();
    expect(selected, <String>['ISS']);

    // 拖动环视（带惯性）不应抛异常；随后卸载释放 Ticker。
    await tester.drag(find.byType(SkyDome), const Offset(-60, 30));
    await tester.pump(const Duration(milliseconds: 100));
    expect(tester.takeException(), isNull);
    await tester.pumpWidget(const SizedBox.shrink());
    await tester.pump(const Duration(milliseconds: 600));
  });

  test('SkySite 仅作坐标值（避免未使用告警的编译期锚点）', () {
    const SkySite site = SkySite(latDeg: 0, lonDeg: 0);
    expect(math.cos(site.latDeg), 1.0);
  });
  _registerSensorFollowTest();
  _registerAmbientLightTest();
  _registerSunMoonTest();
  _registerStarLabelTest();
  _registerAsterismLabelTest();
  _registerInfoCardTest();
  _registerPlanetTest();
  _registerPlanetTrailTest();
  _registerSearchTest();
  _registerDsoCardTest();
  _registerDaySkyTest();
  _registerDsoRadiusTest();
}

class _FakeOrientation implements OrientationService {
  final StreamController<DeviceOrientation> controller =
      StreamController<DeviceOrientation>.broadcast();
  @override
  Stream<DeviceOrientation> get stream => controller.stream;
  @override
  void dispose() {
    controller.close();
  }
}

DeviceOrientation _ori(double heading, double pitch) => DeviceOrientation(
  heading: heading,
  pitch: pitch,
  roll: 0,
  hasCompass: true,
  hasImu: true,
);

void _registerSensorFollowTest() {
  testWidgets('跟随朝向：罗盘/俯仰驱动视角并低通平滑；拖动即回手动', (tester) async {
    final _FakeOrientation fake = _FakeOrientation();
    final SkyAssets assets = SkyAssets(
      stars: const <SkyStar>[],
      catalog: const AsterismCatalog(
        asterisms: <Asterism>[],
        regionNames: <String, String>{},
        singleStarNames: <String>[],
        license: 'test',
      ),
      license: 'test',
    );
    await tester.pumpWidget(
      MaterialApp(
        home: Scaffold(
          body: SizedBox(
            width: 300,
            height: 300,
            child: SkyDome(
              assets: assets,
              station: const Station(lat: 0, lon: 0, alt: 0),
              now: DateTime.utc(2026, 1, 1),
              visible: const <SatVisibility>[],
              selectedName: null,
              onSelect: (_) {},
              orientationService: fake,
            ),
          ),
        ),
      ),
    );
    await tester.pump();
    expect(find.textContaining('AZ 180° · ALT 28°'), findsOneWidget);

    await tester.tap(find.byKey(const Key('sky-dome-follow')));
    await tester.pump();
    expect(find.textContaining('朝向跟随中'), findsOneWidget);

    fake.controller.add(_ori(120, 40));
    await tester.pump();
    expect(find.textContaining('AZ 120° · ALT 40°'), findsOneWidget);

    // 第二拍走 α=0.22 低通：120 + 180*0.22 = 159.6° → 160°，40 + (10-40)*0.22 = 33.4° → 33°。
    fake.controller.add(_ori(300, 10));
    await tester.pump();
    expect(find.textContaining('AZ 160° · ALT 33°'), findsOneWidget);

    // 手指拖动星图 → 立即停止跟随（图标回到未选中的 outlined），后续传感器事件不再改视角。
    await tester.drag(find.byType(SkyDome), const Offset(40, 0));
    await tester.pump();
    expect(find.byIcon(Icons.explore_outlined), findsOneWidget);
    expect(find.byIcon(Icons.explore), findsNothing);
    fake.controller.add(_ori(10, 5));
    await tester.pump();
    expect(find.textContaining('AZ 10°'), findsNothing);

    await tester.pumpWidget(const SizedBox.shrink());
    await tester.pump(const Duration(milliseconds: 600));
    fake.dispose();
  });
}

class _FakeLight extends LightSensorService {
  _FakeLight();
  final StreamController<double> controller =
      StreamController<double>.broadcast();

  @override
  Stream<double> lux() => controller.stream;

  void dispose() {
    controller.close();
  }
}

void _registerAmbientLightTest() {
  testWidgets('环境光夜间模式：暗环境叠加红滤色，回差退出', (tester) async {
    final _FakeLight light = _FakeLight();
    final SkyAssets assets = SkyAssets(
      stars: const <SkyStar>[],
      catalog: const AsterismCatalog(
        asterisms: <Asterism>[],
        regionNames: <String, String>{},
        singleStarNames: <String>[],
        license: 'test',
      ),
      license: 'test',
    );
    await tester.pumpWidget(
      MaterialApp(
        home: Scaffold(
          body: SizedBox(
            width: 300,
            height: 300,
            child: SkyDome(
              assets: assets,
              station: const Station(lat: 0, lon: 0, alt: 0),
              now: DateTime.utc(2026, 1, 1),
              visible: const <SatVisibility>[],
              selectedName: null,
              onSelect: (_) {},
              lightSensor: light,
            ),
          ),
        ),
      ),
    );
    await tester.pump();
    expect(find.byKey(const Key('sky-dome-night')), findsNothing);

    // 白天：正常亮度。
    light.controller.add(120);
    await tester.pump();
    expect(find.byKey(const Key('sky-dome-night')), findsNothing);

    // 暗环境（<8 lux）：进入夜间模式。
    light.controller.add(3);
    await tester.pump();
    expect(find.byKey(const Key('sky-dome-night')), findsOneWidget);
    expect(find.textContaining('夜间（环境光）'), findsOneWidget);

    // 回差：12 lux 仍保持夜间（≥20 才退出）。
    light.controller.add(12);
    await tester.pump();
    expect(find.byKey(const Key('sky-dome-night')), findsOneWidget);

    // 光照恢复到 30 lux：退出夜间模式。
    light.controller.add(30);
    await tester.pump();
    expect(find.byKey(const Key('sky-dome-night')), findsNothing);

    await tester.pumpWidget(const SizedBox.shrink());
    await tester.pump(const Duration(milliseconds: 600));
    light.dispose();
  });
}

void _registerSunMoonTest() {
  testWidgets('太阳/月亮：正午与午夜渲染不抛异常', (tester) async {
    final SkyAssets assets = SkyAssets(
      stars: const <SkyStar>[],
      catalog: const AsterismCatalog(
        asterisms: <Asterism>[],
        regionNames: <String, String>{},
        singleStarNames: <String>[],
        license: 'test',
      ),
      license: 'test',
    );
    Widget build(DateTime utc) => MaterialApp(
      home: Scaffold(
        body: SizedBox(
          width: 300,
          height: 300,
          child: SkyDome(
            assets: assets,
            station: const Station(lat: 0, lon: 0, alt: 0),
            now: utc,
            visible: const <SatVisibility>[],
            selectedName: null,
            onSelect: (_) {},
          ),
        ),
      ),
    );
    // 赤道春分正午：太阳在天顶附近。
    await tester.pumpWidget(build(DateTime.utc(2024, 3, 20, 12)));
    await tester.pump();
    expect(tester.takeException(), isNull);
    // 午夜：太阳在地平下不画，月亮按低精度历表绘制。
    await tester.pumpWidget(build(DateTime.utc(2024, 3, 20, 0)));
    await tester.pump();
    expect(tester.takeException(), isNull);
    await tester.pumpWidget(const SizedBox.shrink());
    await tester.pump(const Duration(milliseconds: 600));
  });
}

void _registerStarLabelTest() {
  testWidgets('亮星名标签：有星名层时传给画笔并按语言取中文/西名', (tester) async {
    final SkyAssets assets = SkyAssets(
      stars: <SkyStar>[
        // 春分正午 UTC、赤道测站：RA 0h Dec +28° 位于正南仰角 ~62°，在默认视场（AZ180/ALT28/FOV96）内。
        SkyStar(raDeg: 0, decDeg: 28, vmag: 0.1, bv: 0.0, hip: 100),
        SkyStar(raDeg: 0, decDeg: 28.5, vmag: 2.5, bv: 0.0, hip: 101),
      ],
      catalog: const AsterismCatalog(
        asterisms: <Asterism>[],
        regionNames: <String, String>{},
        singleStarNames: <String>[],
        license: 'test',
      ),
      license: 'test',
      names: const <int, StarNameEntry>{
        100: StarNameEntry(zh: '测试亮星', en: 'TestStar'),
        101: StarNameEntry(zh: '暗星不该显示', en: 'Faint'),
      },
    );
    await tester.pumpWidget(
      MaterialApp(
        home: Scaffold(
          body: SizedBox(
            width: 300,
            height: 300,
            child: SkyDome(
              assets: assets,
              station: const Station(lat: 0, lon: 0, alt: 0),
              now: DateTime.utc(2024, 3, 20, 12),
              visible: const <SatVisibility>[],
              selectedName: null,
              onSelect: (_) {},
            ),
          ),
        ),
      ),
    );
    await tester.pump();
    expect(tester.takeException(), isNull);
    List<({double az, double alt, String text})>? found;
    for (final CustomPaint cp in tester.widgetList<CustomPaint>(
      find.byType(CustomPaint),
    )) {
      final dynamic p = cp.painter;
      try {
        final dynamic labels = p.starLabels;
        if (labels is List &&
            labels.isNotEmpty &&
            labels.first.toString().contains('TestStar')) {
          found = labels.cast<({double az, double alt, String text})>();
          break;
        }
      } catch (_) {}
    }
    expect(found, isNotNull, reason: '亮星名应传给画笔（默认 en 环境取西名）');
    expect(found!.length, 1, reason: '2.5 等暗星不显示星名');
    expect(found.first.text, 'TestStar');
    await tester.pumpWidget(const SizedBox.shrink());
    await tester.pump(const Duration(milliseconds: 600));
  });
}

void _registerAsterismLabelTest() {
  test('星官名称标签阈值：默认全景不显示，放大到 ≤60° 才显示', () {
    expect(skyDomeShowAsterismLabels(96), isFalse);
    expect(skyDomeShowAsterismLabels(61), isFalse);
    expect(skyDomeShowAsterismLabels(60), isTrue);
    expect(skyDomeShowAsterismLabels(26), isTrue);
  });

  testWidgets('星官名称：成员星平均方向生成标签并传给画笔', (tester) async {
    final SkyAssets assets = SkyAssets(
      stars: <SkyStar>[
        SkyStar(raDeg: 0, decDeg: 28, vmag: 0.5, bv: 0.0, hip: 100),
        SkyStar(raDeg: 0, decDeg: 29, vmag: 0.6, bv: 0.0, hip: 101),
      ],
      catalog: const AsterismCatalog(
        asterisms: <Asterism>[
          Asterism(
            name: '测试星官',
            enName: 'Test Asterism',
            regionName: '测试垣',
            polylines: <List<int>>[
              <int>[100, 101],
            ],
          ),
          Asterism(
            name: '单星不标',
            regionName: '测试垣',
            polylines: <List<int>>[
              <int>[100],
            ],
          ),
        ],
        regionNames: <String, String>{'测试垣': '测试垣'},
        singleStarNames: <String>[],
        license: 'test',
      ),
      license: 'test',
    );
    await tester.pumpWidget(
      MaterialApp(
        home: Scaffold(
          body: SizedBox(
            width: 300,
            height: 300,
            child: SkyDome(
              assets: assets,
              station: const Station(lat: 0, lon: 0, alt: 0),
              now: DateTime.utc(2024, 3, 20, 12),
              visible: const <SatVisibility>[],
              selectedName: null,
              onSelect: (_) {},
            ),
          ),
        ),
      ),
    );
    await tester.pump();
    expect(tester.takeException(), isNull);
    List<({double az, double alt, String text})>? found;
    for (final CustomPaint cp in tester.widgetList<CustomPaint>(
      find.byType(CustomPaint),
    )) {
      final dynamic p = cp.painter;
      try {
        final dynamic labels = p.asterismLabels;
        if (labels is List && labels.isNotEmpty) {
          found = labels.cast<({double az, double alt, String text})>();
          break;
        }
      } catch (_) {}
    }
    expect(found, isNotNull, reason: '星官名称应传给画笔');
    expect(found!.length, 1, reason: '单成员星官不标注、不重复');
    // 默认测试环境 locale 为 en → 取英文译名；空 enName 时回退中文。
    expect(found.first.text, 'Test Asterism');
    expect(found.first.alt, greaterThan(0));
    await tester.pumpWidget(const SizedBox.shrink());
    await tester.pump(const Duration(milliseconds: 600));
  });
}

void _registerInfoCardTest() {
  testWidgets('点选亮星弹信息卡：名称/星等/星官/高度方位，可关闭', (tester) async {
    final SkyAssets assets = SkyAssets(
      stars: <SkyStar>[
        // 春分正午 UTC、赤道测站：RA 0h Dec −52° 位于正南仰角 ~38°，避开顶部提示条。
        SkyStar(raDeg: 0, decDeg: -52, vmag: 0.1, bv: 0.0, hip: 100),
      ],
      catalog: const AsterismCatalog(
        asterisms: <Asterism>[],
        regionNames: <String, String>{},
        singleStarNames: <String>[],
        license: 'test',
      ),
      license: 'test',
      names: const <int, StarNameEntry>{
        100: StarNameEntry(
          zh: '测试亮星',
          en: 'TestStar',
          con: 'Tst',
          asterisms: <String>['测试官'],
        ),
      },
    );
    await tester.pumpWidget(
      MaterialApp(
        localizationsDelegates: AppLocalizations.localizationsDelegates,
        supportedLocales: AppLocalizations.supportedLocales,
        locale: const Locale('zh'),
        home: Scaffold(
          body: SizedBox(
            width: 300,
            height: 300,
            child: SkyDome(
              assets: assets,
              station: const Station(lat: 0, lon: 0, alt: 0),
              now: DateTime.utc(2024, 3, 20, 12),
              visible: const <SatVisibility>[],
              selectedName: null,
              onSelect: (_) {},
            ),
          ),
        ),
      ),
    );
    await tester.pump();
    // 用画笔拿到的亮星名实际方位（LST 有几十角分漂移，不写死 180/38）。
    ({double az, double alt, String text})? label;
    for (final CustomPaint cp in tester.widgetList<CustomPaint>(
      find.byType(CustomPaint),
    )) {
      final dynamic p = cp.painter;
      try {
        final dynamic labels = p.starLabels;
        if (labels is List && labels.isNotEmpty) {
          final dynamic first = labels.first;
          label = (
            az: first.az as double,
            alt: first.alt as double,
            text: first.text as String,
          );
          break;
        }
      } catch (_) {}
    }
    expect(label, isNotNull, reason: '测试星应生成星名标签');
    final Offset topLeft = tester.getTopLeft(find.byType(SkyDome));
    final Offset starPoint = skyDomeProject(
      azDeg: label!.az,
      altDeg: label.alt,
      centerAzDeg: 180,
      centerAltDeg: 28,
      fovDeg: 96,
      center: const Offset(150, 150),
      radius: 150,
    )!;
    await tester.tapAt(topLeft + starPoint);
    await tester.pump();
    expect(find.byKey(const Key('sky-dome-info-card')), findsOneWidget);
    expect(find.textContaining('测试亮星'), findsOneWidget);
    expect(find.textContaining('视星等 0.1'), findsOneWidget);
    expect(find.textContaining('星座 Tst'), findsOneWidget);
    expect(find.textContaining('星官 测试官'), findsOneWidget);
    expect(find.textContaining('高度'), findsOneWidget);

    await tester.tap(find.byKey(const Key('sky-dome-info-close')));
    await tester.pump();
    expect(find.byKey(const Key('sky-dome-info-card')), findsNothing);
    await tester.pumpWidget(const SizedBox.shrink());
    await tester.pump(const Duration(milliseconds: 600));
  });
}

void _registerPlanetTrailTest() {
  testWidgets('行星轨迹：±5 天逐日采样传给画笔（5 条 × 11 点）', (tester) async {
    const SkyAssets assets = SkyAssets(
      stars: <SkyStar>[],
      catalog: AsterismCatalog(
        asterisms: <Asterism>[],
        regionNames: <String, String>{},
        singleStarNames: <String>[],
        license: 'test',
      ),
      license: 'test',
    );
    await tester.pumpWidget(
      MaterialApp(
        home: Scaffold(
          body: SizedBox(
            width: 300,
            height: 300,
            child: SkyDome(
              assets: assets,
              station: const Station(lat: 0, lon: 0, alt: 0),
              now: DateTime.utc(2024, 3, 20, 12),
              visible: const <SatVisibility>[],
              selectedName: null,
              onSelect: (_) {},
            ),
          ),
        ),
      ),
    );
    await tester.pump();
    expect(tester.takeException(), isNull);
    List<List<({double az, double alt, int color})>>? found;
    for (final CustomPaint cp in tester.widgetList<CustomPaint>(
      find.byType(CustomPaint),
    )) {
      final dynamic p = cp.painter;
      try {
        final dynamic trails = p.planetTrails;
        if (trails is List && trails.isNotEmpty) {
          found = trails.cast<List<({double az, double alt, int color})>>();
          break;
        }
      } catch (_) {}
    }
    expect(found, isNotNull, reason: '行星轨迹应传给画笔');
    expect(found!.length, 5, reason: '五大行星各一条轨迹');
    for (final List<({double az, double alt, int color})> trail in found) {
      expect(trail.length, 11, reason: '±5 天逐日采样共 11 点');
      expect(
        trail.every(
          (q) => q.az.isFinite && q.alt.isFinite && q.alt >= -90 && q.alt <= 90,
        ),
        isTrue,
      );
    }
    await tester.pumpWidget(const SizedBox.shrink());
    await tester.pump(const Duration(milliseconds: 600));
  });
}

void _registerPlanetTest() {
  testWidgets('行星：渲染不抛异常且地平上行星传给画笔', (tester) async {
    final SkyAssets assets = SkyAssets(
      stars: const <SkyStar>[],
      catalog: const AsterismCatalog(
        asterisms: <Asterism>[],
        regionNames: <String, String>{},
        singleStarNames: <String>[],
        license: 'test',
      ),
      license: 'test',
    );
    await tester.pumpWidget(
      MaterialApp(
        home: Scaffold(
          body: SizedBox(
            width: 300,
            height: 300,
            child: SkyDome(
              assets: assets,
              station: const Station(lat: 0, lon: 0, alt: 0),
              // 2024-12-07 木星冲日：木星整夜在地平上。
              now: DateTime.utc(2024, 12, 7, 12),
              visible: const <SatVisibility>[],
              selectedName: null,
              onSelect: (_) {},
            ),
          ),
        ),
      ),
    );
    await tester.pump();
    expect(tester.takeException(), isNull);
    int planetCount = 0;
    for (final CustomPaint cp in tester.widgetList<CustomPaint>(
      find.byType(CustomPaint),
    )) {
      final dynamic p = cp.painter;
      try {
        final dynamic planets = p.planets;
        if (planets is List) planetCount = planets.length;
      } catch (_) {}
    }
    expect(planetCount, greaterThan(0), reason: '木星冲日应有地平上行星');
    await tester.pumpWidget(const SizedBox.shrink());
    await tester.pump(const Duration(milliseconds: 600));
  });
}

void _registerSearchTest() {
  testWidgets('搜索亮星：输入名称出结果、点结果聚焦并弹信息卡；无匹配如实提示', (tester) async {
    final SkyAssets assets = SkyAssets(
      stars: <SkyStar>[
        SkyStar(raDeg: 0, decDeg: -52, vmag: 0.1, bv: 0.0, hip: 100),
      ],
      catalog: const AsterismCatalog(
        asterisms: <Asterism>[],
        regionNames: <String, String>{},
        singleStarNames: <String>[],
        license: 'test',
      ),
      license: 'test',
      names: const <int, StarNameEntry>{
        100: StarNameEntry(
          zh: '测试亮星',
          en: 'TestStar',
          con: 'Tst',
          asterisms: <String>['测试官'],
        ),
      },
    );
    await tester.pumpWidget(
      MaterialApp(
        localizationsDelegates: AppLocalizations.localizationsDelegates,
        supportedLocales: AppLocalizations.supportedLocales,
        locale: const Locale('zh'),
        home: Scaffold(
          body: SizedBox(
            width: 300,
            height: 300,
            child: SkyDome(
              assets: assets,
              station: const Station(lat: 0, lon: 0, alt: 0),
              now: DateTime.utc(2024, 3, 20, 12),
              visible: const <SatVisibility>[],
              selectedName: null,
              onSelect: (_) {},
            ),
          ),
        ),
      ),
    );
    await tester.pump();
    await tester.tap(find.byKey(const Key('sky-dome-search')));
    await tester.pump();
    expect(find.byKey(const Key('sky-dome-search-field')), findsOneWidget);

    await tester.enterText(
      find.byKey(const Key('sky-dome-search-field')),
      '测试亮星',
    );
    await tester.pump();
    final Finder hit = find.byKey(
      const ValueKey<String>('sky-dome-search-hit-star-测试亮星-TestStar'),
    );
    expect(hit, findsOneWidget);

    await tester.tap(hit);
    await tester.pump();
    await tester.pump(const Duration(milliseconds: 500));
    expect(find.byKey(const Key('sky-dome-search-field')), findsNothing);
    expect(find.byKey(const Key('sky-dome-info-card')), findsOneWidget);
    expect(find.textContaining('测试亮星'), findsOneWidget);

    // 再开搜索输入不存在对象 → 如实提示无匹配。
    await tester.tap(find.byKey(const Key('sky-dome-search')));
    await tester.pump();
    await tester.enterText(
      find.byKey(const Key('sky-dome-search-field')),
      'zzzz-no-such',
    );
    await tester.pump();
    expect(find.textContaining('没有匹配的亮星/行星'), findsOneWidget);
    await tester.pumpWidget(const SizedBox.shrink());
    await tester.pump(const Duration(milliseconds: 600));
  });
}

void _registerDaySkyTest() {
  test('天空配色与星点可见度：夜/晨昏/昼三段且随太阳高度单调淡出', () {
    final List<Color> night = skyDomeBackgroundColors(-30);
    final List<Color> twi = skyDomeBackgroundColors(-6);
    final List<Color> day = skyDomeBackgroundColors(30);
    expect(night.first, const Color(0xFF03070F));
    expect(day.first, const Color(0xFF12335E));
    expect(twi.first, isNot(night.first));
    expect(twi.first, isNot(day.first));
    // 天顶应比地平更暗（亮度递增）。
    expect(
      night.first.computeLuminance(),
      lessThan(night.last.computeLuminance()),
    );
    expect(
      day.first.computeLuminance(),
      greaterThan(night.first.computeLuminance()),
    );

    expect(skyDomeStarVisibilityFactor(-20), 1.0);
    expect(skyDomeStarVisibilityFactor(-6), 1.0);
    expect(skyDomeStarVisibilityFactor(0), closeTo(0.25, 1e-9));
    expect(skyDomeStarVisibilityFactor(2), 0.0);
    expect(skyDomeStarVisibilityFactor(30), 0.0);
    expect(
      skyDomeStarVisibilityFactor(-10),
      greaterThan(skyDomeStarVisibilityFactor(-2)),
    );
  });
}

void _registerDsoCardTest() {
  testWidgets('点选深空天体环弹信息卡：名称/星等/星座/视大小', (tester) async {
    final DsoCatalog catalog = DsoCatalog(
      meta: const DsoMetadata(
        schema: 'test',
        source: 'test',
        sourceUrl: '',
        license: 'test',
        attribution: 'test',
        count: 2,
        generatedUtc: '2026-01-01T00:00:00Z',
      ),
      objects: const <DsoObject>[
        DsoObject(
          name: 'TST1',
          dsoType: 'cluster',
          raDeg: 0,
          decDeg: -52,
          constellation: 'Tst',
          zhName: '测试星团',
          magnitude: 5.8,
          sizeArcmin: 20,
        ),
        DsoObject(
          name: 'GX1',
          dsoType: 'galaxy',
          raDeg: 350,
          decDeg: -52,
          constellation: 'Tst',
          zhName: '测试星系',
          magnitude: 7.5,
          sizeArcmin: 30,
          sizeMinorArcmin: 12,
          axisRatio: 0.4,
          positionAngleDeg: 35,
        ),
      ],
    );
    final SkyAssets assets = SkyAssets(
      stars: const <SkyStar>[],
      catalog: const AsterismCatalog(
        asterisms: <Asterism>[],
        regionNames: <String, String>{},
        singleStarNames: <String>[],
        license: 'test',
      ),
      license: 'test',
      dsoCatalog: catalog,
    );
    await tester.pumpWidget(
      MaterialApp(
        localizationsDelegates: AppLocalizations.localizationsDelegates,
        supportedLocales: AppLocalizations.supportedLocales,
        locale: const Locale('zh'),
        home: Scaffold(
          body: SizedBox(
            width: 300,
            height: 300,
            child: SkyDome(
              assets: assets,
              station: const Station(lat: 0, lon: 0, alt: 0),
              now: DateTime.utc(2024, 3, 20, 12),
              visible: const <SatVisibility>[],
              selectedName: null,
              onSelect: (_) {},
            ),
          ),
        ),
      ),
    );
    await tester.pump();
    expect(tester.takeException(), isNull);
    // RA 0h Dec −52° 在赤道测站春分正午：正南仰角约 38°。
    final Offset p = skyDomeProject(
      azDeg: 180,
      altDeg: 38,
      centerAzDeg: 180,
      centerAltDeg: 28,
      fovDeg: 96,
      center: const Offset(150, 150),
      radius: 150,
    )!;
    final Offset topLeft = tester.getTopLeft(find.byType(SkyDome));
    await tester.tapAt(topLeft + p);
    await tester.pump();
    expect(find.byKey(const Key('sky-dome-info-card')), findsOneWidget);
    expect(find.textContaining('测试星团'), findsOneWidget);
    expect(find.textContaining('星团'), findsWidgets);
    expect(find.textContaining('视星等 5.8'), findsOneWidget);
    expect(find.textContaining('星座 Tst'), findsOneWidget);
    expect(find.textContaining('视大小 20′'), findsOneWidget);
    await tester.tap(find.byKey(const Key('sky-dome-info-close')));
    await tester.pump();
    expect(find.byKey(const Key('sky-dome-info-card')), findsNothing);
    await tester.pumpWidget(const SizedBox.shrink());
    await tester.pump(const Duration(milliseconds: 600));
  });
}

void _registerDsoRadiusTest() {
  test('DSO 标记半径：小角径保持基础符号，放大视场时大天体变大并封顶 14', () {
    const double dome = 150;
    // 默认 FOV 96°：1′ 目标仍用基础符号半径。
    expect(
      skyDomeDsoRadiusPx(
        baseRadius: 2.9,
        sizeArcmin: 1,
        domeRadius: dome,
        fovDeg: 96,
      ),
      closeTo(2.9, 1e-6),
    );
    // FOV 26° 放大到 10° 视直径：半径显著大于基础值且不超过 14。
    final double big = skyDomeDsoRadiusPx(
      baseRadius: 2.9,
      sizeArcmin: 600,
      domeRadius: dome,
      fovDeg: 26,
    );
    expect(big, greaterThan(2.9));
    expect(big, lessThanOrEqualTo(14.0));
    // 同角径下 FOV 越小（越放大）半径单调不减。
    final double mid = skyDomeDsoRadiusPx(
      baseRadius: 2.9,
      sizeArcmin: 600,
      domeRadius: dome,
      fovDeg: 60,
    );
    expect(mid, lessThanOrEqualTo(big));
    expect(mid, greaterThanOrEqualTo(2.9));
  });

  test('DSO 名称标签阈值：默认全景不显示，放大到 ≤72° 才显示', () {
    expect(skyDomeShowDsoLabels(96), isFalse);
    expect(skyDomeShowDsoLabels(73), isFalse);
    expect(skyDomeShowDsoLabels(72), isTrue);
    expect(skyDomeShowDsoLabels(26), isTrue);
  });
}
