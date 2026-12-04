import 'dart:async';
import 'dart:convert';
import 'dart:io';

import 'package:flutter/material.dart';
import 'package:flutter_localizations/flutter_localizations.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:mbdsdr_mobile/app/station_controller.dart';
import 'package:mbdsdr_mobile/astro/asterism_overlay.dart';
import 'package:mbdsdr_mobile/astro/sgp4.dart';
import 'package:mbdsdr_mobile/astro/sky_assets.dart';
import 'package:mbdsdr_mobile/astro/sky_transform.dart';
import 'package:mbdsdr_mobile/astro/star_names.dart';
import 'package:mbdsdr_mobile/l10n/gen/app_localizations.dart';
import 'package:mbdsdr_mobile/models/satellite.dart';
import 'package:mbdsdr_mobile/pages/sky_calibration_page.dart';
import 'package:mbdsdr_mobile/services/orientation_service.dart';
import 'package:mbdsdr_mobile/services/settings_service.dart';

class _MemoryKv implements KvStore {
  final Map<String, String> values = <String, String>{};
  @override
  String? getString(String key) => values[key];
  @override
  Future<void> setString(String key, String value) async {
    values[key] = value;
  }
  @override
  double? getDouble(String key) => null;
  @override
  Future<void> setDouble(String key, double value) async {}
  @override
  int? getInt(String key) => null;
  @override
  Future<void> setInt(String key, int value) async {}
  @override
  bool? getBool(String key) => null;
  @override
  Future<void> setBool(String key, bool value) async {}
  @override
  Future<void> remove(String key) async {
    values.remove(key);
  }
}

class _MemorySecure implements SecureStore {
  @override
  Future<String?> get(String key) async => null;
  @override
  Future<void> set(String key, String value) async {}
  @override
  Future<void> delete(String key) async {}
}

class _Assets implements SkyAssetSource {
  _Assets(this.assets);
  final SkyAssets assets;
  @override
  Future<SkyAssets> load() async => assets;
}

class _Orientation implements OrientationService {
  final StreamController<DeviceOrientation> controller =
      StreamController<DeviceOrientation>.broadcast(sync: true);
  @override
  Stream<DeviceOrientation> get stream => controller.stream;
  @override
  void dispose() {
    unawaited(controller.close());
  }
}

SkyAssets _assets(List<SkyStar> stars) => SkyAssets(
  stars: stars,
  catalog: const AsterismCatalog(
    asterisms: <Asterism>[],
    regionNames: <String, String>{},
    singleStarNames: <String>[],
    license: '',
  ),
  license: '',
);

SkyStar _starAt(int hip, double az, double alt, double vmag,
    DateTime at, Station station) {
  final ({double raDeg, double decDeg}) equatorial = j2000FromAltAz(
    azDeg: az,
    altDeg: alt,
    latDeg: station.lat,
    lonDeg: station.lon,
    jdUt1: Sgp4.julianDate(at.toUtc()),
  );
  return SkyStar(
    raDeg: equatorial.raDeg,
    decDeg: equatorial.decDeg,
    vmag: vmag,
    bv: 0,
    hip: hip,
  );
}

void main() {
  final DateTime now = DateTime.utc(2026, 11, 30);
  const Station station = Station(lat: 0, lon: 0, alt: 0);

  test('校准页中英日文案齐全', () async {
    final AppLocalizations zh = await AppLocalizations.delegate.load(const Locale('zh'));
    final AppLocalizations en = await AppLocalizations.delegate.load(const Locale('en'));
    final AppLocalizations ja = await AppLocalizations.delegate.load(const Locale('ja'));
    expect(zh.calibrationTitle, '两星校准');
    expect(en.calibrationTitle, 'Two-star calibration');
    expect(ja.calibrationTitle, '2星キャリブレーション');
    expect(en.calibrationCaptureFirst, 'Record first star');
    expect(ja.calibrationSave, 'プロファイルを保存');
  });

  test('三语校准键集合与占位符契约一致', () {
    Map<String, dynamic> readArb(String locale) => jsonDecode(
      File('lib/l10n/app_$locale.arb').readAsStringSync(),
    ) as Map<String, dynamic>;
    Set<String> calibrationKeys(Map<String, dynamic> arb) => arb.keys
        .where((String key) => key.startsWith('calibration'))
        .toSet();
    Map<String, String> placeholders(Map<String, dynamic> arb, String key) {
      final Object? meta = arb['@$key'];
      if (meta is! Map) return <String, String>{};
      final Object? raw = meta['placeholders'];
      if (raw is! Map) return <String, String>{};
      return <String, String>{
        for (final MapEntry<Object?, Object?> entry in raw.entries)
          entry.key.toString(): (entry.value as Map)['type'].toString(),
      };
    }

    final Map<String, dynamic> zh = readArb('zh');
    final Map<String, dynamic> en = readArb('en');
    final Map<String, dynamic> ja = readArb('ja');
    final Set<String> zhKeys = calibrationKeys(zh);
    expect(zhKeys, hasLength(47));
    expect(calibrationKeys(en), zhKeys);
    expect(calibrationKeys(ja), zhKeys);
    for (final String key in zhKeys) {
      expect(placeholders(en, key), placeholders(zh, key), reason: key);
      expect(placeholders(ja, key), placeholders(zh, key), reason: key);
    }
  });

  test('亮星选择复用坐标链并要求足够夹角', () {
    final List<SkyStar> stars = <SkyStar>[
      _starAt(1, 10, 40, 1, now, station),
      _starAt(2, 100, 45, 2, now, station),
      _starAt(3, 11, 41, 0.5, now, station),
    ];
    final List<CalibrationTarget> targets = selectCalibrationTargets(
      stars, <int, StarNameEntry>{}, station, now,
    );
    expect(targets, hasLength(2));
    expect(targets[0].hip, 3);
    expect(targets[1].hip, 1);
    expect(targets[0].azDeg, closeTo(11, 1e-6));
    expect(targets[0].altDeg, closeTo(41, 1e-6));
    expect(selectCalibrationTargets(stars.sublist(0, 1), <int, StarNameEntry>{},
        station, now), isEmpty);
    final List<List<CalibrationTarget>> pairs = calibrationTargetPairs(
      stars, <int, StarNameEntry>{}, station, now,
    );
    expect(pairs, hasLength(2));
    expect(pairs[0].map((CalibrationTarget target) => target.hip), <int>[3, 2]);
    expect(pairs[1].map((CalibrationTarget target) => target.hip), <int>[1, 2]);
  });

  testWidgets('两颗真实姿态记录后预览并确认保存', (WidgetTester tester) async {
    final SemanticsHandle semantics = tester.ensureSemantics();
    // 新版 flutter_test 在测试体结束时就校验 SemanticsHandle，addTearDown
    // 已经太晚；改为本体内 finally 释放，断言失败时也不会掩盖真实错误。
    try {
    final List<SkyStar> stars = <SkyStar>[
      _starAt(1, 10, 40, 1, now, station),
      _starAt(2, 100, 45, 2, now, station),
      _starAt(3, 200, 45, 3, now, station),
    ];
    final List<CalibrationTarget> targets = selectCalibrationTargets(
      stars, <int, StarNameEntry>{}, station, now,
    );
    final SettingsService settings = SettingsService(
      kv: _MemoryKv(), secure: _MemorySecure(),
    );
    await settings.load();
    final StationController stations = StationController(
      usbGnss: null,
      manualStationProvider: () => station,
      clock: () => now,
    );
    final _Orientation orientation = _Orientation();
    await tester.pumpWidget(MaterialApp(
      locale: const Locale('zh'),
      localizationsDelegates: AppLocalizations.localizationsDelegates,
      supportedLocales: AppLocalizations.supportedLocales,
      home: SkyCalibrationPage(
        settings: settings,
        stationController: stations,
        orientationService: orientation,
        assetSource: _Assets(_assets(stars)),
        clock: () => now,
      ),
    ));
    await tester.pumpAndSettle();
    await tester.enterText(find.byKey(const Key('calibration-fov')), '0.3');
    await tester.tap(find.byKey(const Key('calibration-next-pair')));
    await tester.pump();
    expect(find.text('换一对亮星（2/3）'), findsOneWidget);
    await tester.tap(find.byKey(const Key('calibration-next-pair')));
    await tester.pump();
    await tester.tap(find.byKey(const Key('calibration-next-pair')));
    await tester.pump();
    expect(find.text('换一对亮星（1/3）'), findsOneWidget);

    expect(find.byKey(const Key('calibration-capture')), findsOneWidget);
    expect(find.byKey(const Key('calibration-aim-dial')), findsOneWidget);
    expect(find.bySemanticsLabel(RegExp('当前姿态不可用')), findsOneWidget);
    expect(tester.widget<FilledButton>(
        find.byKey(const Key('calibration-capture'))).onPressed, isNull);

    orientation.controller.add(const DeviceOrientation(
      heading: double.nan,
      pitch: double.nan,
      roll: double.nan,
      hasCompass: true,
      hasImu: true,
    ));
    await tester.pump();
    expect(tester.widget<FilledButton>(
        find.byKey(const Key('calibration-capture'))).onPressed, isNull);
    expect(find.textContaining('NaN'), findsNothing);

    orientation.controller.add(DeviceOrientation(
      heading: targets[0].azDeg,
      pitch: targets[0].altDeg,
      roll: 0,
      hasCompass: true,
      hasImu: true,
    ));
    await tester.pump();
    expect(find.bySemanticsLabel(RegExp('当前方位')), findsOneWidget);
    await tester.tap(find.byKey(const Key('calibration-capture')));
    await tester.pump();
    expect(find.byKey(const Key('calibration-next-pair')), findsNothing);

    orientation.controller.add(DeviceOrientation(
      heading: targets[1].azDeg,
      pitch: targets[1].altDeg,
      roll: 0,
      hasCompass: true,
      hasImu: true,
    ));
    await tester.pump();
    await tester.tap(find.byKey(const Key('calibration-capture')));
    await tester.pumpAndSettle();

    expect(find.text('校准被拒绝'), findsOneWidget);
    expect(find.byKey(const Key('calibration-save')), findsNothing);
    expect(settings.skyCalibration, isNull);

    await tester.tap(find.byKey(const Key('calibration-restart')));
    await tester.pump();
    await tester.enterText(find.byKey(const Key('calibration-fov')), '2.3');
    for (final CalibrationTarget target in targets) {
      orientation.controller.add(DeviceOrientation(
        heading: target.azDeg,
        pitch: target.altDeg,
        roll: 0,
        hasCompass: true,
        hasImu: true,
      ));
      await tester.pump();
      await tester.tap(find.byKey(const Key('calibration-capture')));
      await tester.pumpAndSettle();
    }

    expect(find.text('残差预览通过'), findsOneWidget);
    expect(settings.skyCalibration, isNull);
    await tester.tap(find.byKey(const Key('calibration-save')));
    await tester.pumpAndSettle();
    expect(settings.skyCalibration, isNotNull);
    expect(settings.skyCalibration!.deviceId, '我的手机');

    await tester.pumpWidget(const SizedBox.shrink());
    orientation.dispose();
    stations.dispose();
    settings.dispose();
    } finally {
      semantics.dispose();
    }
  });
}
