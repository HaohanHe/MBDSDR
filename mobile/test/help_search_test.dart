// 帮助页内容搜索回归。
//
// 钉死：
//   * 搜索框位于列表顶部首屏可见，空查询保持既有默认折叠（仅快速开始展开）；
//   * 输入「NFM」「多普勒」只显示命中分区并强制展开、只保留命中条目；
//   * 搜索不改写用户的展开偏好；清除后恢复原折叠状态；
//   * 无命中显示空态文案 +「清除筛选」，后缀清除与空态按钮都能恢复原状。
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:mbdsdr_mobile/l10n/gen/app_localizations.dart';
import 'package:mbdsdr_mobile/pages/help_page.dart';

Widget _wrap() => const MaterialApp(
  debugShowCheckedModeBanner: false,
  localizationsDelegates: AppLocalizations.localizationsDelegates,
  supportedLocales: AppLocalizations.supportedLocales,
  locale: Locale('zh'),
  home: HelpPage(),
);

const List<String> _allSections = <String>[
  '快速开始',
  '每个页面做什么',
  '解调模式怎么选',
  '主动值守（本地 Agent）',
  '常见问题',
  '术语速查',
];

Future<void> _pumpHelp(WidgetTester tester) async {
  // 视口拉高：未过滤时所有分区表头都会构建，隐藏断言才有效。
  tester.view.physicalSize = const Size(400, 3000);
  tester.view.devicePixelRatio = 1.0;
  addTearDown(tester.view.reset);
  await tester.pumpWidget(_wrap());
  await tester.pump();
}

Finder _searchField() =>
    find.byKey(const ValueKey<String>('help-search-field'));

/// 匹配页面内文本，排除搜索框自身输入文本对应的 Text 节点
/// （输入值等于断言文案时 find.text 会多算一个）。
Finder _helpText(String text) => find.byElementPredicate((Element e) {
  final Widget w = e.widget;
  if (w is! Text || w.data != text) return false;
  return e.findAncestorWidgetOfExactType<TextField>() == null;
});

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();

  testWidgets('搜索框在列表顶部；空查询保持仅快速开始展开', (tester) async {
    await _pumpHelp(tester);

    final Finder search = _searchField();
    expect(search, findsOneWidget);
    // 搜索框位于列表首个子项：紧贴 AppBar 下方首屏可见。
    expect(tester.getTopLeft(search).dy, lessThan(120));
    expect(find.text('搜索帮助内容…'), findsOneWidget);
    // 空查询：不出现清除按钮，六个分区表头齐全。
    expect(
      find.byKey(const ValueKey<String>('help-search-clear')),
      findsNothing,
    );
    for (final String title in _allSections) {
      expect(find.text(title), findsOneWidget, reason: '缺少分区表头 $title');
    }
    // 默认仅「快速开始」展开，其余分区正文不构建。
    expect(find.textContaining('rtl_tcp 接收机'), findsOneWidget);
    expect(find.text('连不上电台？'), findsNothing);
    expect(find.text('多普勒'), findsNothing);
    expect(find.text('远程天空'), findsNothing);
    expect(find.text('没有匹配的帮助内容'), findsNothing);
  });

  testWidgets('搜索「NFM」只保留命中条目并强制展开，隐藏无关分区', (tester) async {
    await _pumpHelp(tester);

    await tester.enterText(_searchField(), 'NFM');
    await tester.pumpAndSettle();

    // 命中的解调分区强制展开：NFM 条目可见，同分区未命中的模式条目隐藏。
    expect(find.text('解调模式怎么选'), findsOneWidget);
    expect(_helpText('NFM'), findsOneWidget);
    expect(find.text('WFM'), findsNothing);
    expect(find.text('CW / LSB / USB'), findsNothing);
    // 常见问题里「连接了但没声音？」提到 NFM，也命中并只保留该条。
    expect(find.text('常见问题'), findsOneWidget);
    expect(find.text('连接了但没声音？'), findsOneWidget);
    expect(find.text('连不上电台？'), findsNothing);
    // 无关分区整卡隐藏。
    expect(find.text('快速开始'), findsNothing);
    expect(find.text('每个页面做什么'), findsNothing);
    expect(find.text('主动值守（本地 Agent）'), findsNothing);
    expect(find.text('术语速查'), findsNothing);
    expect(find.textContaining('rtl_tcp 接收机'), findsNothing);
    expect(find.text('没有匹配的帮助内容'), findsNothing);
    // 非空查询时出现后缀清除按钮。
    expect(
      find.byKey(const ValueKey<String>('help-search-clear')),
      findsOneWidget,
    );

    // 大小写不敏感：小写 nfm 同样命中。
    await tester.enterText(_searchField(), 'nfm');
    await tester.pumpAndSettle();
    expect(_helpText('NFM'), findsOneWidget);

    await tester.pumpWidget(const SizedBox.shrink());
  });

  testWidgets('搜索「多普勒」命中页面与术语分区，正文按条目过滤', (tester) async {
    await _pumpHelp(tester);

    await tester.enterText(_searchField(), '多普勒');
    await tester.pumpAndSettle();

    expect(find.text('每个页面做什么'), findsOneWidget);
    expect(find.text('天空'), findsOneWidget);
    // 术语速查里「多普勒」词条本身。
    expect(find.text('术语速查'), findsOneWidget);
    expect(_helpText('多普勒'), findsOneWidget);
    expect(find.textContaining('多普勒'), findsWidgets);
    // 同分区未命中条目隐藏：页面分区只留「天空」一行。
    expect(find.text('频谱'), findsNothing);
    expect(find.text('采样率'), findsNothing);
    // 无关分区整卡隐藏。
    expect(find.text('快速开始'), findsNothing);
    expect(find.text('解调模式怎么选'), findsNothing);
    expect(find.text('主动值守（本地 Agent）'), findsNothing);
    expect(find.text('常见问题'), findsNothing);
    expect(find.textContaining('rtl_tcp 接收机'), findsNothing);
    expect(find.text('没有匹配的帮助内容'), findsNothing);

    await tester.pumpWidget(const SizedBox.shrink());
  });

  testWidgets('搜索不改写展开偏好，清除后缀按钮恢复原折叠状态', (tester) async {
    await _pumpHelp(tester);

    // 先手动展开「常见问题」。
    await tester.tap(find.text('常见问题'));
    await tester.pumpAndSettle();
    expect(find.text('连不上电台？'), findsOneWidget);
    expect(find.text('多普勒'), findsNothing);

    // 搜索期间：无关分区隐藏，命中分区强制展开。
    await tester.enterText(_searchField(), '多普勒');
    await tester.pumpAndSettle();
    expect(find.text('常见问题'), findsNothing);
    expect(find.text('术语速查'), findsOneWidget);
    expect(_helpText('多普勒'), findsOneWidget);

    // 点后缀清除：查询清空，回到用户此前的展开状态。
    await tester.tap(find.byKey(const ValueKey<String>('help-search-clear')));
    await tester.pumpAndSettle();
    expect(tester.widget<TextField>(_searchField()).controller!.text, isEmpty);
    expect(
      find.byKey(const ValueKey<String>('help-search-clear')),
      findsNothing,
    );
    for (final String title in _allSections) {
      expect(find.text(title), findsOneWidget, reason: '清除后缺少分区表头 $title');
    }
    // 快速开始仍展开；用户的「常见问题」展开偏好保留；术语速查仍折叠。
    expect(find.textContaining('rtl_tcp 接收机'), findsOneWidget);
    expect(find.text('连不上电台？'), findsOneWidget);
    expect(_helpText('多普勒'), findsNothing);
    expect(find.text('远程天空'), findsNothing);
    expect(tester.takeException(), isNull);

    await tester.pumpWidget(const SizedBox.shrink());
  });

  testWidgets('无命中显示空态文案与「清除筛选」，点击后恢复默认状态', (tester) async {
    await _pumpHelp(tester);

    await tester.enterText(_searchField(), 'zzz');
    await tester.pumpAndSettle();

    expect(find.text('没有匹配的帮助内容'), findsOneWidget);
    expect(find.byIcon(Icons.search_off_outlined), findsOneWidget);
    expect(find.text('清除筛选'), findsOneWidget);
    final Finder clearFilters = find.byKey(
      const ValueKey<String>('help-search-clear-filters'),
    );
    expect(clearFilters, findsOneWidget);
    // 空态下不渲染任何分区卡片。
    for (final String title in _allSections) {
      expect(find.text(title), findsNothing, reason: '无命中时不该出现分区 $title');
    }
    expect(find.textContaining('rtl_tcp 接收机'), findsNothing);
    // 后缀清除按钮仍在。
    expect(
      find.byKey(const ValueKey<String>('help-search-clear')),
      findsOneWidget,
    );

    await tester.tap(clearFilters);
    await tester.pumpAndSettle();

    expect(find.text('没有匹配的帮助内容'), findsNothing);
    expect(find.text('清除筛选'), findsNothing);
    expect(tester.widget<TextField>(_searchField()).controller!.text, isEmpty);
    expect(
      find.byKey(const ValueKey<String>('help-search-clear')),
      findsNothing,
    );
    // 恢复既有默认：仅「快速开始」展开，其余折叠。
    for (final String title in _allSections) {
      expect(find.text(title), findsOneWidget, reason: '恢复后缺少分区表头 $title');
    }
    expect(find.textContaining('rtl_tcp 接收机'), findsOneWidget);
    expect(find.text('连不上电台？'), findsNothing);
    expect(find.text('多普勒'), findsNothing);
    expect(find.text('远程天空'), findsNothing);
    expect(tester.takeException(), isNull);

    await tester.pumpWidget(const SizedBox.shrink());
  });

  testWidgets('分区标题命中时整段保留并展开（快速开始）', (tester) async {
    await _pumpHelp(tester);

    await tester.enterText(_searchField(), '快速开始');
    await tester.pumpAndSettle();

    expect(_helpText('快速开始'), findsOneWidget);
    expect(find.textContaining('rtl_tcp 接收机'), findsOneWidget);
    expect(find.textContaining('瀑布图开始实时绘制'), findsOneWidget);
    expect(find.text('每个页面做什么'), findsNothing);
    expect(find.text('常见问题'), findsNothing);
    expect(find.text('没有匹配的帮助内容'), findsNothing);

    await tester.pumpWidget(const SizedBox.shrink());
  });
}
