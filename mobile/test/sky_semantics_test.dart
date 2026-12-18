// SPDX-License-Identifier: MIT
// 天空页无障碍语义：全天星图与时间预览滑条的 Screen Reader 标签。
import 'package:flutter/material.dart';
import 'package:flutter/semantics.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:mbdsdr_mobile/astro/asterism_overlay.dart';
import 'package:mbdsdr_mobile/astro/sky_assets.dart';
import 'package:mbdsdr_mobile/astro/tle.dart';
import 'package:mbdsdr_mobile/l10n/gen/app_localizations.dart';
import 'package:mbdsdr_mobile/models/satellite.dart';
import 'package:mbdsdr_mobile/pages/sky_page.dart';
import 'package:mbdsdr_mobile/services/location_service.dart';
import 'package:mbdsdr_mobile/services/orientation_service.dart';
import 'package:mbdsdr_mobile/services/tle_client.dart';
import 'package:mbdsdr_mobile/widgets/sky_dome.dart';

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

Widget _domeApp({
  required Locale locale,
  String? selectedName,
}) {
  return MaterialApp(
    locale: locale,
    localizationsDelegates: AppLocalizations.localizationsDelegates,
    supportedLocales: AppLocalizations.supportedLocales,
    home: Scaffold(
      body: SizedBox(
        width: 300,
        height: 300,
        child: SkyDome(
          assets: const SkyAssets(
            stars: <SkyStar>[],
            catalog: AsterismCatalog(
              asterisms: <Asterism>[],
              regionNames: <String, String>{},
              singleStarNames: <String>[],
              license: 'test',
            ),
            license: 'test',
          ),
          station: const Station(lat: 0, lon: 0, alt: 0),
          now: DateTime.utc(2024, 3, 20, 12),
          visible: const <SatVisibility>[],
          selectedName: selectedName,
          onSelect: (_) {},
        ),
      ),
    ),
  );
}

void main() {
  testWidgets('全天星图：语义节点暴露本地化说明与当前选中卫星', (tester) async {
    final SemanticsHandle handle = tester.ensureSemantics();
    await tester.pumpWidget(_domeApp(locale: const Locale('zh')));
    await tester.pump();
    expect(tester.takeException(), isNull);

    final Finder labelFinder = find.bySemanticsLabel(RegExp('全天星图'));
    expect(labelFinder, findsOneWidget);
    final SemanticsNode node = tester.getSemantics(labelFinder);
    expect(node.label, contains('全天星图'));
    expect(node.label, contains('拖动'));
    expect(node.label, contains('点选'));

    // 顶部提示胶囊与搜索/跟随/回中控件仍可读（不被星图容器吞掉）。
    expect(find.bySemanticsLabel(RegExp('拖动环视')), findsOneWidget);
    expect(
      tester
          .getSemantics(find.byKey(const Key('sky-dome-search')))
          .getSemanticsData()
          .tooltip,
      '搜索',
    );

    // 选中卫星作为状态值暴露。
    await tester.pumpWidget(
      _domeApp(locale: const Locale('zh'), selectedName: 'ISS'),
    );
    await tester.pump();
    final SemanticsNode selected = tester.getSemantics(
      find.bySemanticsLabel(RegExp('全天星图')),
    );
    expect(selected.value, 'ISS');

    await tester.pumpWidget(const SizedBox.shrink());
    await tester.pump(const Duration(milliseconds: 600));
    handle.dispose();
  });

  testWidgets('全天星图：英文环境给出英文说明', (tester) async {
    final SemanticsHandle handle = tester.ensureSemantics();
    await tester.pumpWidget(_domeApp(locale: const Locale('en')));
    await tester.pump();
    final Finder labelFinder = find.bySemanticsLabel(
      RegExp('All-sky star map'),
    );
    expect(labelFinder, findsOneWidget);
    expect(
      tester.getSemantics(labelFinder).label,
      contains('drag to rotate'),
    );
    await tester.pumpWidget(const SizedBox.shrink());
    await tester.pump(const Duration(milliseconds: 600));
    handle.dispose();
  });

  testWidgets('时间预览滑条：语义标签 + 实时/预览徽标值，Slider 可调节语义保留', (tester) async {
    final SemanticsHandle handle = tester.ensureSemantics();
    await tester.pumpWidget(
      MaterialApp(
        locale: const Locale('zh'),
        localizationsDelegates: AppLocalizations.localizationsDelegates,
        supportedLocales: AppLocalizations.supportedLocales,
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

    final Finder scrubber = find.bySemanticsLabel(RegExp('时间预览'));
    expect(scrubber, findsOneWidget);
    final SemanticsNode node = tester.getSemantics(scrubber);
    expect(node.label, contains('时间预览'));
    expect(node.value, '实时');
    final SemanticsData data = node.getSemanticsData();
    expect(data.hasAction(SemanticsAction.increase), isTrue);
    expect(data.hasAction(SemanticsAction.decrease), isTrue);

    // 锁定后拖动进入预览：语义值跟随徽标变成「预览 +…」。
    await tester.tap(find.byKey(const Key('sky-preview-lock')));
    await tester.pump();
    await tester.drag(find.byType(Slider), const Offset(120, 0));
    await tester.pump();
    await tester.pump(const Duration(milliseconds: 400));
    final SemanticsNode preview = tester.getSemantics(
      find.bySemanticsLabel(RegExp('时间预览')),
    );
    expect(preview.label, contains('时间预览'));
    expect(preview.value, contains('预览 +'));

    handle.dispose();
  });
}
