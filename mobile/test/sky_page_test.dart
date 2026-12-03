import 'dart:async';

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:mbdsdr_mobile/astro/tle.dart';
import 'package:mbdsdr_mobile/models/satellite.dart';
import 'package:mbdsdr_mobile/pages/sky_page.dart';
import 'package:mbdsdr_mobile/services/location_service.dart';
import 'package:mbdsdr_mobile/services/orientation_service.dart';
import 'package:mbdsdr_mobile/services/tle_client.dart';

class _DeniedLocation implements LocationService {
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

class _FixedOrientation implements OrientationService {
  _FixedOrientation(this.reading);

  final DeviceOrientation reading;

  @override
  Stream<DeviceOrientation> get stream => Stream.value(reading);
  @override
  void dispose() {}
}

class _FakeTleClient extends TleClient {
  @override
  Future<List<Tle>> fetch(TleGroup group) async {
    const l1 =
        '1 25544U 98067A   08264.51782472  .00016717  00000-0  10270-3 0  0864';
    const l2 =
        '2 25544  51.6400 247.4627 0006703 130.5360 325.0288 15.72125391563537';
    return [Tle.fromLines(l1, l2)];
  }

  @override
  DateTime? lastUpdated(TleGroup group) => DateTime.utc(2024);
}

Widget _wrap(Widget child) => MaterialApp(home: child);

void main() {
  testWidgets('无定位权限：显示定位说明文案', (tester) async {
    await tester.pumpWidget(
      _wrap(
        SkyPage(
          locationService: _DeniedLocation(),
          orientationService: _UnavailableOrientation(),
          tleClient: _FakeTleClient(),
        ),
      ),
    );
    await tester.pump();
    expect(find.textContaining('定位权限被永久拒绝'), findsOneWidget);
    expect(find.text('开启定位'), findsOneWidget);
  });

  testWidgets('手填站 + fake TLE：页面渲染过境列表', (tester) async {
    await tester.pumpWidget(
      _wrap(
        SkyPage(
          manualStation: const Station(lat: 40, lon: -100),
          orientationService: _UnavailableOrientation(),
          tleClient: _FakeTleClient(),
          // locationService 不会被用到（manualStation 非空）。
          locationService: _DeniedLocation(),
        ),
      ),
    );
    await tester.pump();
    await tester.pump(const Duration(seconds: 1));
    expect(find.byType(SkyPage), findsOneWidget);
    // 分组 chip 出现。
    expect(find.text('stations'), findsOneWidget);
  });

  testWidgets('目标卡：主动作交接真实几何，高级参数默认折叠', (tester) async {
    const l1 =
        '1 25544U 98067A   08264.51782472  .00016717  00000-0  10270-3 0  0864';
    const l2 =
        '2 25544  51.6400 247.4627 0006703 130.5360 325.0288 15.72125391563537';
    final tle = Tle.fromLines(l1, l2);
    DateTime clock() => tle.epoch.add(const Duration(hours: 2));
    final controller = SkyController(
      tleClient: _FakeTleClient(),
      locationService: _DeniedLocation(),
      orientationService: _UnavailableOrientation(),
      manualStation: const Station(lat: 40, lon: -100),
      clock: clock,
    );
    controller.start();
    await controller.refresh();
    controller.select(tle.name);
    AgentTargetRequest? request;
    await tester.pumpWidget(
      MaterialApp(
        home: Scaffold(
          body: SatTargetCard(
            controller: controller,
            dopplerEnabled: false,
            onRequestAgent: (r) => request = r,
          ),
        ),
      ),
    );
    expect(find.text('让 Agent 接收'), findsOneWidget);
    expect(find.textContaining('磁航向未校准'), findsOneWidget);
    expect(find.text('已对准 ✓'), findsNothing);
    expect(find.textContaining('高级参数'), findsOneWidget);
    expect(find.textContaining('实时多普勒补偿'), findsNothing);
    await tester.tap(find.text('让 Agent 接收'));
    expect(request, isNotNull);
    expect(request!.prompt, contains(tle.name));
    expect(request!.prompt, contains('真实预测几何'));
    await tester.tap(find.text('高级参数'));
    await tester.pumpAndSettle();
    expect(find.textContaining('实时多普勒补偿'), findsOneWidget);
    controller.dispose();
  });

  testWidgets('未校准航向即使数值重合也不显示已对准', (tester) async {
    const l1 =
        '1 25544U 98067A   08264.51782472  .00016717  00000-0  10270-3 0  0864';
    const l2 =
        '2 25544  51.6400 247.4627 0006703 130.5360 325.0288 15.72125391563537';
    final tle = Tle.fromLines(l1, l2);
    DateTime clock() => tle.epoch.add(const Duration(hours: 2));

    final probe = SkyController(
      tleClient: _FakeTleClient(),
      locationService: _DeniedLocation(),
      orientationService: _UnavailableOrientation(),
      manualStation: const Station(lat: 40, lon: -100),
      clock: clock,
    );
    probe.start();
    await probe.refresh();
    probe.select(tle.name);
    final target = probe.selectedVisibility!;
    probe.dispose();

    final controller = SkyController(
      tleClient: _FakeTleClient(),
      locationService: _DeniedLocation(),
      orientationService: _FixedOrientation(
        DeviceOrientation(
          heading: target.az,
          pitch: target.el,
          roll: 0,
          hasCompass: true,
          hasImu: true,
        ),
      ),
      manualStation: const Station(lat: 40, lon: -100),
      clock: clock,
    );
    controller.start();
    await controller.refresh();
    controller.select(tle.name);

    await tester.pumpWidget(
      _wrap(
        SatTargetCard(controller: controller, dopplerEnabled: false),
      ),
    );
    await tester.tap(find.text('高级参数'));
    await tester.pumpAndSettle();

    expect(find.textContaining('磁航向未校准'), findsOneWidget);
    expect(find.text('已对准 ✓'), findsNothing);
    controller.dispose();
  });
}
