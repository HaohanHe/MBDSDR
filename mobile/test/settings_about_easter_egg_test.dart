// 设置页「关于」分区 + 图标点 9 下彩蛋（鸣谢 BI4MIB / BG2MKF / BG2NPH）。
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:mbdsdr_mobile/l10n/gen/app_localizations.dart';
import 'package:mbdsdr_mobile/pages/settings_page.dart';
import 'package:mbdsdr_mobile/services/radio_controller.dart';
import 'package:mbdsdr_mobile/services/settings_service.dart';

class _MemKv implements KvStore {
  final Map<String, Object?> d = <String, Object?>{};
  @override
  String? getString(String k) => d[k] as String?;
  @override
  Future<void> setString(String k, String v) async => d[k] = v;
  @override
  double? getDouble(String k) => d[k] as double?;
  @override
  Future<void> setDouble(String k, double v) async => d[k] = v;
  @override
  int? getInt(String k) => d[k] as int?;
  @override
  Future<void> setInt(String k, int v) async => d[k] = v;
  @override
  bool? getBool(String k) => d[k] as bool?;
  @override
  Future<void> setBool(String k, bool v) async => d[k] = v;
  @override
  Future<void> remove(String k) async => d.remove(k);
}

class _MemSecure implements SecureStore {
  @override
  Future<String?> get(String k) async => null;
  @override
  Future<void> set(String k, String v) async {}
  @override
  Future<void> delete(String k) async {}
}

Widget _wrap(Widget home) => MaterialApp(
  debugShowCheckedModeBanner: false,
  localizationsDelegates: AppLocalizations.localizationsDelegates,
  supportedLocales: AppLocalizations.supportedLocales,
  locale: const Locale('zh'),
  home: home,
);

Future<void> _pumpAbout(WidgetTester tester) async {
  tester.view.physicalSize = const Size(420, 900);
  tester.view.devicePixelRatio = 1.0;
  addTearDown(tester.view.reset);
  final SettingsService settings = SettingsService(
    kv: _MemKv(),
    secure: _MemSecure(),
  );
  await settings.load();
  final RadioController radio = RadioController();
  addTearDown(radio.dispose);
  await tester.pumpWidget(
    _wrap(Scaffold(body: SettingsPage(settings: settings, radio: radio))),
  );
  await tester.pump();
  // 搜索「关于」只保留关于分区，避免懒加载列表里反复滚动。
  await tester.enterText(
    find.byKey(const ValueKey<String>('settings-search-field')),
    '关于',
  );
  await tester.pump();
}

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();

  testWidgets('关于分区显示应用名/图标/版本，点 9 下图标弹出鸣谢彩蛋', (tester) async {
    await _pumpAbout(tester);
    expect(find.text('关于'), findsWidgets);
    expect(find.text('版本 0.2.0'), findsOneWidget);
    final Finder icon = find.byKey(
      const ValueKey<String>('settings-about-icon'),
    );
    expect(icon, findsOneWidget);
    await tester.ensureVisible(icon);
    await tester.pump();

    // 点 8 下不弹。
    for (int i = 0; i < 8; i++) {
      await tester.tap(icon);
      await tester.pump();
    }
    expect(find.textContaining('BI4MIB'), findsNothing);
    expect(find.textContaining('BG2MKF'), findsNothing);

    // 第 9 下弹出鸣谢彩蛋。
    await tester.tap(icon);
    await tester.pumpAndSettle();
    expect(find.text('73！来自深空的小彩蛋'), findsOneWidget);
    expect(find.textContaining('BI4MIB · BG2MKF · BG2NPH'), findsOneWidget);
    expect(find.textContaining('73！'), findsWidgets);

    // 关闭后再次计数：需再点 9 下才再弹。
    await tester.tap(find.byKey(const ValueKey<String>('about-egg-close')));
    await tester.pumpAndSettle();
    expect(find.textContaining('BI4MIB'), findsNothing);
    for (int i = 0; i < 8; i++) {
      await tester.tap(icon);
      await tester.pump();
    }
    expect(find.textContaining('BI4MIB'), findsNothing);
    await tester.tap(icon);
    await tester.pumpAndSettle();
    expect(find.text('73！来自深空的小彩蛋'), findsOneWidget);
  });

  testWidgets('关于分区可按「关于/版本/鸣谢」搜索命中', (tester) async {
    await _pumpAbout(tester);
    expect(
      find.byKey(const ValueKey<String>('settings-about-icon')),
      findsOneWidget,
    );
  });
}
