// UI 轴验收：应用内帮助页（sdroxide F1 手册模式）+ 首跑引导横幅
// （OnAir 首跑向导轻量版）。
//
// 钉死：
//   * 帮助页五个分块齐全，且从外壳 AppBar 帮助图标可达；
//   * 首跑引导：未看过时挂出、可消除、消除写持久化标记、再看不再现；
//   * 「去设置」把外壳切到设置页；
//   * 看过引导后 AppBar 帮助入口仍在（帮助随时可查）。
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:mbdsdr_mobile/app/home_shell.dart';
import 'package:mbdsdr_mobile/l10n/gen/app_localizations.dart';
import 'package:mbdsdr_mobile/pages/help_page.dart';
import 'package:mbdsdr_mobile/services/radio_controller.dart';
import 'package:mbdsdr_mobile/services/settings_service.dart';
import 'package:mbdsdr_mobile/widgets/first_run_guide.dart';
import 'package:provider/provider.dart';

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

/// 测试壳固定源语言 zh（gen-l10n delegates + 显式 locale），
/// 既有引导文案断言与源语言真值一致。
Widget _wrap(SettingsService settings, RadioController radio) => MaterialApp(
  debugShowCheckedModeBanner: false,
  localizationsDelegates: AppLocalizations.localizationsDelegates,
  supportedLocales: AppLocalizations.supportedLocales,
  locale: const Locale('zh'),
  home: MultiProvider(
    providers: <ChangeNotifierProvider<ChangeNotifier>>[
      ChangeNotifierProvider<SettingsService>.value(value: settings),
      ChangeNotifierProvider<RadioController>.value(value: radio),
    ],
    child: const HomeShell(),
  ),
);

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();

  Future<SettingsService> settingsWith({bool guideSeen = false}) async {
    final kv = _MemKv();
    if (guideSeen) await kv.setBool('firstRunGuideSeen', true);
    final s = SettingsService(kv: kv, secure: _MemSecure());
    await s.load();
    return s;
  }

  // ---------------------------------------------------------------- 帮助页本体

  testWidgets('帮助页五分部齐全且诚实标注边界', (tester) async {
    await tester.pumpWidget(const MaterialApp(home: HelpPage()));
    await tester.pump();

    // ListView 懒加载：逐段滚到可见再断言（scrollUntilVisible 在部分
    // Flutter 版本上对未构建目标会抛 No element，这里用显式 drag 循环）。
    Future<void> reveal(Finder target) async {
      for (int i = 0; i < 30 && target.evaluate().isEmpty; i++) {
        await tester.drag(find.byType(ListView), const Offset(0, -240));
        await tester.pump();
      }
      expect(target, findsOneWidget);
    }

    for (final section in <String>[
      '快速开始',
      '每个页面做什么',
      '解调模式怎么选',
      '主动值守（本地 Agent）',
      '常见问题',
      '术语速查',
    ]) {
      await reveal(find.text(section));
    }
    // 关键内容抽查：FAQ 与术语是模型/用户最高频疑问，必须在页内自足回答。
    expect(find.textContaining('连不上电台？'), findsOneWidget);
    expect(find.textContaining('多普勒'), findsWidgets);
    // 新功能入口必须能在帮助页查到：远程天空、过境提醒排障、设备网关。
    // 先回到顶部，再往下找（上一轮已滚到底，目标在中段/底部）。
    await tester.drag(find.byType(ListView), const Offset(0, 4000));
    await tester.pump();
    await reveal(find.text('远程天空'));
    await reveal(find.textContaining('过境提醒没响？'));
    await reveal(find.text('设备网关'));
  });

  testWidgets('帮助页英文界面走英文文案（不再只显示中文）', (tester) async {
    await tester.pumpWidget(
      const MaterialApp(
        localizationsDelegates: AppLocalizations.localizationsDelegates,
        supportedLocales: AppLocalizations.supportedLocales,
        locale: Locale('en'),
        home: HelpPage(),
      ),
    );
    await tester.pump();

    expect(find.text('Help'), findsOneWidget);
    expect(find.text('Quick start'), findsOneWidget);
    expect(find.textContaining('Chinese only'), findsNothing);
    expect(find.text('帮助'), findsNothing);
    expect(find.text('快速开始'), findsNothing);
  });

  // ---------------------------------------------------------------- 入口可达性

  testWidgets('AppBar 帮助图标可达帮助页', (tester) async {
    tester.view.physicalSize = const Size(360, 800);
    tester.view.devicePixelRatio = 1.0;
    addTearDown(tester.view.reset);

    final settings = await settingsWith(guideSeen: true);
    final radio = RadioController();

    await tester.pumpWidget(_wrap(settings, radio));
    await tester.pump();

    expect(find.byIcon(Icons.help_outline), findsOneWidget);
    await tester.tap(find.byIcon(Icons.help_outline));
    await tester.pumpAndSettle();

    expect(find.byType(HelpPage), findsOneWidget);
    // 返回后外壳仍在（zh locale 下 Material 返回按钮 tooltip 为「返回」，
    // tester.pageBack 找 tooltip 'Back' 会 miss，直接点 BackButton 控件）。
    await tester.tap(find.byType(BackButton));
    // 这里不能用 pumpAndSettle：HomeShell 的 IndexedStack 保活了天空页，
    // 它的 1 Hz 真时钟 ticker（sky_page.dart `_clockTicker`）每秒 setState，
    // 假时钟下永远等不到静止——2026-11-23 实测直接吃满 10 分钟假时间后超时。
    // 改成有界推进，断言不变。
    await tester.pump();
    await tester.pump(const Duration(milliseconds: 400));
    expect(find.byType(HomeShell), findsOneWidget);
  });

  // ---------------------------------------------------------------- 首跑引导

  testWidgets('未看过引导：横幅挂出，「知道了」后永不再现', (tester) async {
    tester.view.physicalSize = const Size(360, 800);
    tester.view.devicePixelRatio = 1.0;
    addTearDown(tester.view.reset);

    final settings = await settingsWith(guideSeen: false);
    final radio = RadioController();

    await tester.pumpWidget(_wrap(settings, radio));
    await tester.pump();

    expect(find.text('第一次用？三步连上电脑'), findsOneWidget);

    await tester.tap(find.text('知道了'));
    await tester.pump();

    // 横幅消失 + 持久化标记落盘。
    expect(find.text('第一次用？三步连上电脑'), findsNothing);
    expect(settings.firstRunGuideSeen, isTrue);
  });

  testWidgets('看过引导（持久化）：不再挂横幅', (tester) async {
    tester.view.physicalSize = const Size(360, 800);
    tester.view.devicePixelRatio = 1.0;
    addTearDown(tester.view.reset);

    final settings = await settingsWith(guideSeen: true);
    final radio = RadioController();

    await tester.pumpWidget(_wrap(settings, radio));
    await tester.pump();

    expect(find.text('第一次用？三步连上电脑'), findsNothing);
    // 帮助入口不受引导状态影响，始终可达。
    expect(find.byIcon(Icons.help_outline), findsOneWidget);
  });

  testWidgets('引导「去设置」切到设置页', (tester) async {
    tester.view.physicalSize = const Size(360, 800);
    tester.view.devicePixelRatio = 1.0;
    addTearDown(tester.view.reset);

    final settings = await settingsWith(guideSeen: false);
    final radio = RadioController();

    await tester.pumpWidget(_wrap(settings, radio));
    await tester.pump();

    await tester.tap(
      find.descendant(
        of: find.byType(FirstRunGuide),
        matching: find.text('去设置'),
      ),
    );
    await tester.pump();

    // 离开频谱页后引导不再挤压其他页；标记未被清除（未点「知道了」），
    // 回到频谱页仍会出现；外壳已切到设置页（底栏设置项高亮）。
    expect(find.byType(FirstRunGuide), findsNothing);
    expect(settings.firstRunGuideSeen, isFalse);
    final bar = tester.widget<BottomNavigationBar>(
      find.byType(BottomNavigationBar),
    );
    expect(bar.items[bar.currentIndex].label, '设置');

    // 「去设置」直接把「多设备网关（配对）」分区滚进首屏（引导第 2 步的
    // 「发现电脑（局域网）|手填地址」入口就在这里），不用从顶部一路下滑。
    for (var i = 0; i < 40; i++) {
      await tester.pump(const Duration(milliseconds: 50));
    }
    final Finder gwTitle = find.text('多设备网关（配对）');
    expect(gwTitle, findsOneWidget);
    final Rect rect = tester.getRect(gwTitle);
    expect(rect.top, greaterThanOrEqualTo(0));
    expect(rect.top, lessThan(420));
    expect(find.byKey(const Key('settings-gateway-discover')), findsOneWidget);
  });

  testWidgets('引导「去看天空」：切到天空页且引导不再覆盖该页', (tester) async {
    tester.view.physicalSize = const Size(360, 800);
    tester.view.devicePixelRatio = 1.0;
    addTearDown(tester.view.reset);

    final settings = await settingsWith(guideSeen: false);
    final radio = RadioController();

    await tester.pumpWidget(_wrap(settings, radio));
    await tester.pump();

    await tester.tap(
      find.descendant(
        of: find.byType(FirstRunGuide),
        matching: find.text('去看天空'),
      ),
    );
    await tester.pump();

    expect(find.byType(FirstRunGuide), findsNothing);
    final bar = tester.widget<BottomNavigationBar>(
      find.byType(BottomNavigationBar),
    );
    expect(bar.items[bar.currentIndex].label, '天空');
  });
}
