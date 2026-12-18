// 设置页顶部分区索引（「跳到分区」）回归。
//
// 钉死：
//   * 索引控件在列表顶部，菜单未打开时不重复显示分区标题；
//   * 打开菜单列出全部 11 个分区标题；
//   * 选中末尾「外观」：懒构建 ListView 扫描到目标并滚动定位，无异常；
//   * 选中已构建分区（rtl_tcp）走 ensureVisible，无异常。
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:mbdsdr_mobile/l10n/gen/app_localizations.dart';
import 'package:mbdsdr_mobile/widgets/timing_panel.dart';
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

/// 逐步扫描 + ensureVisible 动画需跨多帧：有界 pump（同 home_shell 焦点测试）。
Future<void> _pumpFrames(WidgetTester tester, [int frames = 80]) async {
  for (int i = 0; i < frames; i++) {
    await tester.pump(const Duration(milliseconds: 50));
  }
}

const List<String> _ids = <String>[
  'rtl_tcp',
  'control_hub',
  'device_gateway',
  'device_info',
  'timing',
  'audio',
  'ai',
  'agent',
  'station',
  'language',
  'appearance',
];

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();

  testWidgets('顶部「跳到分区」列出全部分区，选外观可滚到目标且无异常', (tester) async {
    tester.view.physicalSize = const Size(400, 800);
    tester.view.devicePixelRatio = 1.0;
    addTearDown(tester.view.reset);

    final SettingsService settings =
        SettingsService(kv: _MemKv(), secure: _MemSecure());
    await settings.load();
    final RadioController radio = RadioController();
    addTearDown(radio.dispose);

    await tester.pumpWidget(_wrap(Scaffold(
      body: SettingsPage(settings: settings, radio: radio),
    )));
    await tester.pump();

    final Finder jump =
        find.byKey(const ValueKey<String>('settings-section-jump'));
    expect(jump, findsOneWidget);
    expect(find.text('跳到分区…'), findsOneWidget);
    // 索引位于列表顶部首屏；菜单未打开时底部「外观」标题不可见（不重复文案）。
    expect(tester.getTopLeft(jump).dy, lessThan(80));
    expect(find.text('外观'), findsNothing);

    // 打开菜单：11 个分区标题全部可用（隐藏到菜单里，不与页面标题重复）。
    await tester.tap(jump);
    await tester.pumpAndSettle();
    for (final String id in _ids) {
      expect(
        find.byKey(ValueKey<String>('settings-jump-$id')),
        findsOneWidget,
        reason: '菜单缺少分区项 $id',
      );
    }
    expect(find.text('外观'), findsOneWidget);

    // 选中末尾「外观」：菜单收起，ListView 懒构建扫描到目标并滚动定位。
    await tester.tap(
      find.byKey(const ValueKey<String>('settings-jump-appearance')),
    );
    await _pumpFrames(tester);

    expect(find.text('外观'), findsOneWidget);
    final ListView list = tester.widget<ListView>(find.byType(ListView));
    expect(list.controller!.offset, greaterThan(0));
    final Rect rect = tester.getRect(find.text('外观'));
    expect(rect.top, greaterThanOrEqualTo(0));
    expect(rect.bottom, lessThanOrEqualTo(800));

    // 回到顶部后选已构建分区（rtl_tcp）：走 ensureVisible，不抛异常。
    list.controller!.jumpTo(0);
    await tester.pump();
    await tester.tap(jump);
    await tester.pumpAndSettle();
    await tester.tap(
      find.byKey(const ValueKey<String>('settings-jump-rtl_tcp')),
    );
    await _pumpFrames(tester, 20);
    expect(find.text('rtl_tcp 接收机'), findsOneWidget);
    expect(tester.takeException(), isNull);

    // 选「时间与授时」：卡片默认折叠，跳转时自动展开（TimingPanel 才创建）。
    await tester.tap(jump);
    await tester.pumpAndSettle();
    await tester.tap(
      find.byKey(const ValueKey<String>('settings-jump-timing')),
    );
    await _pumpFrames(tester, 20);
    expect(find.byType(TimingPanel), findsOneWidget);
    expect(tester.takeException(), isNull);

    await tester.pumpWidget(const SizedBox.shrink());
  });
}
