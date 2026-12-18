// UI 轴验收：应用内帮助页（sdroxide F1 手册模式）+ 首跑引导横幅
// （OnAir 首跑向导轻量版）。
//
// 钉死：
//   * 帮助页五个分块齐全，且从外壳 AppBar 帮助图标可达；
//   * 帮助页分区默认折叠（仅「快速开始」展开），表头可展开/收起；
//   * 首跑引导：未看过时挂出、可消除、消除写持久化标记、再看不再现；
//   * 「去设置」把外壳切到设置页；
//   * 看过引导后 AppBar 帮助入口仍在（帮助随时可查）。
import 'package:flutter/material.dart';
import 'package:flutter/semantics.dart';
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

    // 分区默认折叠：先滚到表头、确保进视口，再点开看正文。
    Future<void> expandSection(String title) async {
      final Finder header = find.text(title);
      await reveal(header);
      await tester.ensureVisible(header);
      await tester.pumpAndSettle();
      await tester.tap(header);
      await tester.pumpAndSettle();
    }

    Future<void> backToTop() async {
      await tester.drag(find.byType(ListView), const Offset(0, 4000));
      await tester.pump();
    }

    // 六个分区表头始终可见（折叠态也保留标题）。
    for (final String section in <String>[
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
    await expandSection('常见问题');
    expect(find.textContaining('连不上电台？'), findsOneWidget);
    await expandSection('术语速查');
    expect(find.textContaining('多普勒'), findsWidgets);

    // 新功能入口必须能在帮助页查到：远程天空、过境提醒排障、设备网关。
    // 「远程天空」在「每个页面做什么」；「过境提醒没响？」在已展开的
    // 「常见问题」；「设备网关」是已展开的「术语速查」条目。
    expect(find.text('远程天空'), findsNothing);
    await backToTop();
    await expandSection('每个页面做什么');
    expect(find.text('远程天空'), findsOneWidget);
    await reveal(find.textContaining('过境提醒没响？'));
    expect(find.textContaining('过境提醒没响？'), findsOneWidget);
    await reveal(find.text('设备网关'));
    expect(find.text('设备网关'), findsOneWidget);
  });

  testWidgets('帮助页分区默认只展开快速开始，点表头可展开/收起', (tester) async {
    final SemanticsHandle handle = tester.ensureSemantics();
    await tester.pumpWidget(const MaterialApp(home: HelpPage()));
    await tester.pump();

    Future<void> reveal(Finder target) async {
      for (int i = 0; i < 30 && target.evaluate().isEmpty; i++) {
        await tester.drag(find.byType(ListView), const Offset(0, -240));
        await tester.pump();
      }
      expect(target, findsOneWidget);
    }

    Future<void> toggleSection(String title) async {
      final Finder header = find.text(title);
      await reveal(header);
      await tester.ensureVisible(header);
      await tester.pumpAndSettle();
      await tester.tap(header);
      await tester.pumpAndSettle();
    }

    // 表头语义节点：button + expanded 状态（页内只有折叠表头设了 expanded）。
    SemanticsData headerData(String title) => tester
        .getSemantics(
          find.ancestor(
            of: find.text(title),
            matching: find.byWidgetPredicate(
              (Widget w) => w is Semantics && w.properties.expanded != null,
            ),
          ),
        )
        .getSemanticsData();

    // 默认：仅「快速开始」展开，其余分区正文不构建。
    expect(find.textContaining('rtl_tcp 接收机'), findsOneWidget);
    expect(find.text('连不上电台？'), findsNothing);
    expect(find.text('多普勒'), findsNothing);
    expect(find.text('远程天空'), findsNothing);

    // 折叠态语义：button=true，expanded=false。
    await reveal(find.text('常见问题'));
    expect(headerData('常见问题').flagsCollection.isButton, isTrue);
    expect(
      headerData('常见问题').flagsCollection.isExpanded.toBoolOrNull(),
      isFalse,
    );

    // 点「常见问题」表头 → 展开，FAQ 出现，语义 expanded=true。
    await toggleSection('常见问题');
    expect(find.text('连不上电台？'), findsOneWidget);
    expect(
      headerData('常见问题').flagsCollection.isExpanded.toBoolOrNull(),
      isTrue,
    );

    // 再点一次 → 收起，FAQ 重新隐藏，语义 expanded=false。
    await toggleSection('常见问题');
    expect(find.text('连不上电台？'), findsNothing);
    expect(
      headerData('常见问题').flagsCollection.isExpanded.toBoolOrNull(),
      isFalse,
    );

    // 「术语速查」同样可展开，术语条目出现。
    await toggleSection('术语速查');
    expect(find.text('多普勒'), findsOneWidget);

    handle.dispose();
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
