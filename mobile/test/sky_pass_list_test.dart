import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:mbdsdr_mobile/astro/passes.dart';
import 'package:mbdsdr_mobile/astro/tle.dart';
import 'package:mbdsdr_mobile/models/satellite.dart';
import 'package:mbdsdr_mobile/pages/sky_page.dart';
import 'package:mbdsdr_mobile/services/location_service.dart';
import 'package:mbdsdr_mobile/services/orientation_service.dart';
import 'package:mbdsdr_mobile/services/tle_client.dart';

class _DeniedLocation implements LocationService {
  @override
  Stream<void> get stationUnavailableStream => const Stream<void>.empty();
  @override
  LocationStatus get status => LocationStatus.deniedForever;
  @override
  Station? get station => null;
  @override
  Stream<Station> get stationStream => const Stream.empty();
  @override
  Future<LocationStatus> resolve() async => LocationStatus.deniedForever;
  @override
  Future<void> openSettings() async {}
  @override
  void dispose() {}
}

class _UnavailableOrientation implements OrientationService {
  @override
  Stream<DeviceOrientation> get stream =>
      Stream.value(DeviceOrientation.unavailable);
  @override
  void dispose() {}
}

class _EmptyTleClient extends TleClient {
  @override
  Future<List<Tle>> fetch(TleGroup group) async => const <Tle>[];
}

/// 给定过境与下行集合的控制器 fake：用于筛选 / 空态测试。
class _PassFakeController extends SkyController {
  _PassFakeController(
    List<Pass> passes,
    this._downlinks, {
    this.toggleRefreshing = false,
  }) : _passes = passes,
       super(
         tleClient: _EmptyTleClient(),
         locationService: _DeniedLocation(),
         orientationService: _UnavailableOrientation(),
       );

  final List<Pass> _passes;
  final Set<int> _downlinks;
  final bool toggleRefreshing;
  int refreshCalls = 0;
  bool _busy = false;

  @override
  void start() {}

  @override
  Future<void> refresh() async {
    refreshCalls += 1;
    if (toggleRefreshing) {
      _busy = true;
      notifyListeners();
    }
  }

  @override
  bool get refreshing => _busy;

  @override
  List<Pass> get passes => _passes;

  @override
  Station? get station => const Station(lat: 40, lon: -100);

  @override
  LocationStatus get locStatus => LocationStatus.available;

  @override
  bool get hasTle => true;

  @override
  bool hasDownlink(Pass p) => _downlinks.contains(p.catalogNumber);
}

Pass _pass(String name, int catalog, double maxEl) {
  final DateTime t0 = DateTime.utc(2026, 10, 27, 12);
  return Pass(
    name: name,
    catalogNumber: catalog,
    riseTime: t0,
    riseAz: 20,
    setTime: t0.add(const Duration(minutes: 10)),
    setAz: 300,
    maxEl: maxEl,
    maxTime: t0.add(const Duration(minutes: 5)),
  );
}

Widget _wrap(Widget child) => MaterialApp(home: child);

Finder _tile(String name) => find.widgetWithText(ListTile, name);

void main() {
  testWidgets('最低仰角筛选隐藏低仰角过境，切回全部恢复', (tester) async {
    tester.view.physicalSize = const Size(800, 2400);
    tester.view.devicePixelRatio = 1.0;
    addTearDown(tester.view.reset);

    final controller = _PassFakeController(
      <Pass>[
        _pass('SAT LOW', 11111, 8),
        _pass('SAT MID', 22222, 25),
        _pass('SAT HIGH', 33333, 45),
      ],
      <int>{11111, 22222, 33333},
    );
    await tester.pumpWidget(_wrap(SkyPage(controller: controller)));
    await tester.pump();
    await tester.pump(const Duration(seconds: 1));

    expect(_tile('SAT LOW'), findsOneWidget);
    expect(_tile('SAT MID'), findsOneWidget);
    expect(_tile('SAT HIGH'), findsOneWidget);
    expect(find.text('全部'), findsOneWidget);

    await tester.tap(find.byKey(const ValueKey<String>('pass-min-el-30')));
    await tester.pump();
    expect(_tile('SAT LOW'), findsNothing);
    expect(_tile('SAT MID'), findsNothing);
    expect(_tile('SAT HIGH'), findsOneWidget);
    expect(find.text('显示 1 / 3 场'), findsOneWidget);

    await tester.tap(find.byKey(const ValueKey<String>('pass-min-el-0')));
    await tester.pump();
    expect(_tile('SAT LOW'), findsOneWidget);
    expect(_tile('SAT MID'), findsOneWidget);
    expect(_tile('SAT HIGH'), findsOneWidget);
    expect(find.textContaining('显示'), findsNothing);
  });

  testWidgets('只看可捕获隐藏无下行频率的过境', (tester) async {
    tester.view.physicalSize = const Size(800, 2400);
    tester.view.devicePixelRatio = 1.0;
    addTearDown(tester.view.reset);

    final controller = _PassFakeController(
      <Pass>[
        _pass('SAT LOW', 11111, 8),
        _pass('SAT MID', 22222, 25),
        _pass('SAT HIGH', 33333, 45),
      ],
      <int>{11111, 22222},
    );
    await tester.pumpWidget(_wrap(SkyPage(controller: controller)));
    await tester.pump();
    await tester.pump(const Duration(seconds: 1));

    await tester.tap(find.byKey(const ValueKey<String>('pass-only-downlink')));
    await tester.pump();
    expect(_tile('SAT LOW'), findsOneWidget);
    expect(_tile('SAT MID'), findsOneWidget);
    expect(_tile('SAT HIGH'), findsNothing);
    expect(find.text('显示 2 / 3 场'), findsOneWidget);

    await tester.tap(find.byKey(const ValueKey<String>('pass-only-downlink')));
    await tester.pump();
    expect(_tile('SAT HIGH'), findsOneWidget);
  });

  testWidgets('筛选后无匹配：显示筛选空态与清除筛选，不显示通用空态', (tester) async {
    tester.view.physicalSize = const Size(800, 2400);
    tester.view.devicePixelRatio = 1.0;
    addTearDown(tester.view.reset);

    final controller = _PassFakeController(
      <Pass>[_pass('SAT MID', 22222, 25), _pass('SAT HIGH', 33333, 45)],
      <int>{22222},
    );
    await tester.pumpWidget(_wrap(SkyPage(controller: controller)));
    await tester.pump();
    await tester.pump(const Duration(seconds: 1));

    await tester.tap(find.byKey(const ValueKey<String>('pass-min-el-30')));
    await tester.pump();
    await tester.tap(find.byKey(const ValueKey<String>('pass-only-downlink')));
    await tester.pump();

    expect(find.text('没有符合筛选条件的过境'), findsOneWidget);
    expect(find.text('清除筛选'), findsOneWidget);
    expect(find.text('未来 24 小时无可见过境'), findsNothing);
    expect(find.text('显示 0 / 2 场'), findsOneWidget);

    await tester.tap(find.byKey(const ValueKey<String>('pass-clear-filters')));
    await tester.pump();
    expect(find.text('没有符合筛选条件的过境'), findsNothing);
    expect(_tile('SAT MID'), findsOneWidget);
    expect(_tile('SAT HIGH'), findsOneWidget);
  });

  testWidgets('过境为空：保留原空态文案并给出刷新按钮', (tester) async {
    tester.view.physicalSize = const Size(800, 2400);
    tester.view.devicePixelRatio = 1.0;
    addTearDown(tester.view.reset);

    final controller = _PassFakeController(const <Pass>[], const <int>{});
    await tester.pumpWidget(_wrap(SkyPage(controller: controller)));
    await tester.pump();
    await tester.pump(const Duration(seconds: 1));

    expect(find.text('未来 24 小时无可见过境'), findsOneWidget);
    final Finder refreshBtn = find.widgetWithText(TextButton, '刷新');
    expect(refreshBtn, findsOneWidget);
    final int before = controller.refreshCalls;
    await tester.tap(refreshBtn);
    await tester.pump();
    expect(controller.refreshCalls, before + 1);
  });

  testWidgets('刷新中：空态刷新按钮禁用', (tester) async {
    tester.view.physicalSize = const Size(800, 2400);
    tester.view.devicePixelRatio = 1.0;
    addTearDown(tester.view.reset);

    final controller = _PassFakeController(
      const <Pass>[],
      const <int>{},
      toggleRefreshing: true,
    );
    await tester.pumpWidget(_wrap(SkyPage(controller: controller)));
    await tester.pump();
    await tester.pump(const Duration(seconds: 1));

    final Finder refreshBtn = find.widgetWithText(TextButton, '刷新');
    expect(refreshBtn, findsOneWidget);
    expect(tester.widget<TextButton>(refreshBtn).onPressed, isNull);
  });
}
