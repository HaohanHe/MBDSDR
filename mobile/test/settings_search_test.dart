// 设置页分区搜索回归。
//
// 钉死：
//   * 搜索框位于顶部分区索引下方首屏可见，空查询不改变既有分区渲染；
//   * 输入「测站」仅保留命中分区（测站），隐藏外观 / rtl_tcp 等无关分区；
//   * 后缀清除按钮与无命中态「清除筛选」都能恢复全部分区；
//   * 查询无命中时显示空态文案且不渲染任何分区卡片；
//   * 顶部分区索引（jump menu）始终保留。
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

Future<void> _pumpSettings(WidgetTester tester) async {
  tester.view.physicalSize = const Size(400, 800);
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
    _wrap(
      Scaffold(
        body: SettingsPage(settings: settings, radio: radio),
      ),
    ),
  );
  await tester.pump();
}

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();

  testWidgets('搜索「测站」只保留本站位置分区，清除后恢复全部分区', (tester) async {
    await _pumpSettings(tester);

    final Finder search = find.byKey(
      const ValueKey<String>('settings-search-field'),
    );
    expect(search, findsOneWidget);
    // 搜索框位于列表顶部：紧贴分区索引下方首屏可见。
    expect(tester.getTopLeft(search).dy, lessThan(120));
    // 空查询：分区原样渲染，后缀清除按钮不出现。
    expect(find.text('rtl_tcp 接收机'), findsOneWidget);
    expect(
      find.byKey(const ValueKey<String>('settings-search-clear')),
      findsNothing,
    );
    // 顶部分区索引保留。
    expect(
      find.byKey(const ValueKey<String>('settings-section-jump')),
      findsOneWidget,
    );

    await tester.enterText(search, '测站');
    await tester.pump();

    // 仅命中「本站位置」：标题可见，无关分区被隐藏。
    expect(find.text('本站位置'), findsOneWidget);
    expect(find.text('rtl_tcp 接收机'), findsNothing);
    expect(find.text('外观'), findsNothing);
    expect(find.text('没有匹配的设置项'), findsNothing);
    // 有查询时出现后缀清除按钮。
    expect(
      find.byKey(const ValueKey<String>('settings-search-clear')),
      findsOneWidget,
    );
    // 分区索引仍在。
    expect(
      find.byKey(const ValueKey<String>('settings-section-jump')),
      findsOneWidget,
    );

    // 点后缀清除：查询清空，分区列表恢复（回到顶部可见 rtl_tcp，
    // 懒构建的末尾「外观」滚到可见）。
    await tester.tap(
      find.byKey(const ValueKey<String>('settings-search-clear')),
    );
    await tester.pump();
    expect(tester.widget<TextField>(search).controller!.text, isEmpty);
    expect(find.text('rtl_tcp 接收机'), findsOneWidget);
    expect(
      find.byKey(const ValueKey<String>('settings-search-clear')),
      findsNothing,
    );
    await tester.scrollUntilVisible(
      find.text('外观'),
      400,
      scrollable: find.byType(Scrollable).first,
    );
    expect(find.text('外观'), findsOneWidget);
    expect(tester.takeException(), isNull);

    await tester.pumpWidget(const SizedBox.shrink());
  });

  testWidgets('查询大小写不敏感：AUDIO 命中音频分区', (tester) async {
    await _pumpSettings(tester);

    final Finder search = find.byKey(
      const ValueKey<String>('settings-search-field'),
    );
    await tester.enterText(search, 'AUDIO');
    await tester.pump();

    expect(find.text('音频'), findsOneWidget);
    expect(find.text('rtl_tcp 接收机'), findsNothing);
    expect(tester.takeException(), isNull);

    await tester.pumpWidget(const SizedBox.shrink());
  });

  testWidgets('无命中显示空态文案与「清除筛选」，点击后恢复分区', (tester) async {
    await _pumpSettings(tester);

    final Finder search = find.byKey(
      const ValueKey<String>('settings-search-field'),
    );
    await tester.enterText(search, 'zzz');
    await tester.pump();

    // 空态文案 + 清除筛选按钮；任何分区卡片都不渲染。
    expect(find.text('没有匹配的设置项'), findsOneWidget);
    expect(find.text('清除筛选'), findsOneWidget);
    final Finder clearFilters = find.byKey(
      const ValueKey<String>('settings-search-clear-filters'),
    );
    expect(clearFilters, findsOneWidget);
    expect(find.text('rtl_tcp 接收机'), findsNothing);
    expect(find.text('外观'), findsNothing);
    expect(
      find.byKey(const ValueKey<String>('settings-search-clear')),
      findsOneWidget,
    );

    await tester.tap(clearFilters);
    await tester.pump();

    expect(find.text('没有匹配的设置项'), findsNothing);
    expect(find.text('清除筛选'), findsNothing);
    expect(tester.widget<TextField>(search).controller!.text, isEmpty);
    expect(find.text('rtl_tcp 接收机'), findsOneWidget);
    expect(tester.takeException(), isNull);

    await tester.pumpWidget(const SizedBox.shrink());
  });
}
