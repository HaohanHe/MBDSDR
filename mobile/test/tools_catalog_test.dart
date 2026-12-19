// G5 AI 工具能力清单（只读页）：对照桌面 tool_schema.cpp 的 90 工具。
//
// 诚实性断言：
//   * 目录恰为 90 条，名称唯一、说明非空；
//   * write=true 才显示「write」标记，read 显示「read」；
//   * 「已接入」只打在与移动端同名的子集上，其余逐条标注
//     「桌面端提供 / 移动端未接入」，绝不冒充；
//   * 页面只读渲染：不构造 AiTool、不发请求。
//   * 与真实注册工具的同真值同步由 ai_tools_real_link_test 的
//     tool-count-sync 断言钉死。
library;

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:mbdsdr_mobile/app/ai_tools.dart';
import 'package:mbdsdr_mobile/app/tool_catalog.dart';
import 'package:mbdsdr_mobile/pages/tools_catalog_page.dart';
import 'package:mbdsdr_mobile/services/radio_controller.dart';

class _UnusedRadio implements RadioApi {
  @override
  dynamic noSuchMethod(Invocation invocation) =>
      throw UnimplementedError('目录测试只读取工具名');
}

void main() {
  test('桌面目录恰为 90 条、名称唯一、说明非空', () {
    expect(kDesktopToolCatalog.length, 90);
    final names = kDesktopToolCatalog.map((e) => e.name).toList();
    expect(names.toSet().length, 90, reason: '工具名不得重复');
    for (final e in kDesktopToolCatalog) {
      expect(e.name, isNotEmpty);
      expect(e.description, isNotEmpty);
    }
  });

  test('目录标注与真实注册工具一致，不把桌面连接工具冒充移动端能力', () {
    final registered = buildRadioTools(
      _UnusedRadio(),
    ).map((t) => t.name).toSet();
    final desktop = kDesktopToolCatalog.map((e) => e.name).toSet();
    expect(kMobileImplementedToolNames, registered.intersection(desktop));
    expect(kMobileOnlyToolNames, registered.difference(desktop));
    expect(
      kMobileImplementedToolNames.intersection(kMobileOnlyToolNames),
      isEmpty,
    );
    expect(registered.contains('connect_network_source'), isFalse);
    expect(
      kMobileImplementedToolNames.contains('connect_network_source'),
      isFalse,
    );
  });

  test('已接入子集是桌面目录的子集，不含名字拼写错误', () {
    final names = kDesktopToolCatalog.map((e) => e.name).toSet();
    for (final n in kMobileImplementedToolNames) {
      expect(names.contains(n), isTrue, reason: '已接入名 $n 必须是桌面目录里的真名');
    }
    // 只读与写的总数自洽（这里只断言存在两类即可）。
    expect(kDesktopToolCatalog.where((e) => e.write).length, greaterThan(0));
    expect(kDesktopToolCatalog.where((e) => !e.write).length, greaterThan(0));
  });

  testWidgets('点工具行弹出详情弹层：说明/标记/复制按钮/关闭', (tester) async {
    await tester.pumpWidget(const MaterialApp(home: ToolsCatalogPage()));
    await tester.pump();
    await tester.tap(find.text('tune_frequency'));
    await tester.pumpAndSettle();
    expect(find.text('工具详情'), findsOneWidget);
    expect(find.text('把接收机调到指定中心频率（Hz）。'), findsWidgets);
    expect(
      find.byKey(const ValueKey<String>('tools-catalog-detail-copy')),
      findsOneWidget,
    );
    expect(find.text('复制工具名'), findsOneWidget);
    await tester.tap(find.text('关闭'));
    await tester.pumpAndSettle();
    expect(find.text('工具详情'), findsNothing);
  });

  testWidgets('只读清单页渲染：头部诚实说明 + 已接入标记，不冒充', (tester) async {
    await tester.pumpWidget(const MaterialApp(home: ToolsCatalogPage()));
    await tester.pump();

    // 头部诚实说明（标注桌面 90 个、只读对照；文案取 all.length 动态值）。
    expect(find.textContaining('桌面端共 90 个'), findsOneWidget);
    // 顶部几个工具名渲染。
    expect(find.text('tune_frequency'), findsOneWidget);
    expect(find.text('set_mode'), findsOneWidget);
    // 顶部可见区里「已接入」至少出现（set_mode 等）。
    expect(find.text('已接入'), findsWidgets);
    // 滚动一下不抛异常（列表懒加载可滚动）。
    await tester.drag(find.byType(ListView), const Offset(0, -500));
    await tester.pumpAndSettle();
    expect(tester.takeException(), isNull);
  });

  testWidgets('未接入条目诚实标注「桌面端提供 / 移动端未接入」，绝不冒充', (tester) async {
    await tester.pumpWidget(const MaterialApp(home: ToolsCatalogPage()));
    await tester.pump();

    // 未接入条目（tune_frequency 是桌面工具，移动端未接）：明示缺口。
    final Finder tuneTile = find.ancestor(
      of: find.text('tune_frequency'),
      matching: find.byType(ListTile),
    );
    expect(
      find.descendant(of: tuneTile, matching: find.text('桌面端提供')),
      findsOneWidget,
    );
    expect(
      find.descendant(of: tuneTile, matching: find.text('移动端未接入')),
      findsOneWidget,
    );
    expect(
      find.descendant(of: tuneTile, matching: find.text('已接入')),
      findsNothing,
      reason: '未接入条目不得标「已接入」',
    );

    // 已接入条目（set_mode）：标「已接入」，不带缺口标注。
    final Finder modeTile = find.ancestor(
      of: find.text('set_mode'),
      matching: find.byType(ListTile),
    );
    expect(
      find.descendant(of: modeTile, matching: find.text('已接入')),
      findsOneWidget,
    );
    expect(
      find.descendant(of: modeTile, matching: find.text('桌面端提供')),
      findsNothing,
    );

    // read/write 属性标记与接入状态并存（列宽两层，不互相顶替）。
    expect(find.text('read'), findsWidgets);
    expect(find.text('write'), findsWidgets);
  });

  testWidgets('搜索：按名称/说明不区分大小写过滤，清除按钮恢复完整目录', (tester) async {
    await tester.pumpWidget(const MaterialApp(home: ToolsCatalogPage()));
    await tester.pump();

    final Finder search = _searchField;
    // 按名称大写搜索命中 tune_frequency。
    await tester.enterText(search, 'TUNE_FREQ');
    await tester.pump();
    expect(find.text('tune_frequency'), findsOneWidget);
    expect(find.text('set_mode'), findsNothing);
    expect(find.textContaining('桌面端共 90 个'), findsOneWidget);

    // 按中文说明搜索命中 set_mode（说明含「解调模式」）。
    await tester.enterText(search, '解调模式');
    await tester.pump();
    expect(find.text('set_mode'), findsOneWidget);
    expect(find.text('tune_frequency'), findsNothing);

    // 清除按钮随非空查询出现，点按清空并恢复完整目录。
    expect(find.byKey(const ValueKey<String>('tools-catalog-search-clear')), findsOneWidget);
    await tester.tap(find.byKey(const ValueKey<String>('tools-catalog-search-clear')));
    await tester.pump();
    expect(find.text('tune_frequency'), findsOneWidget);
    expect(find.text('set_mode'), findsOneWidget);
    expect(
      tester.widget<TextField>(search).controller?.text ?? '',
      isEmpty,
    );
    expect(
      find.byKey(const ValueKey<String>('tools-catalog-search-clear')),
      findsNothing,
    );
  });

  testWidgets('筛选芯片：已接入 / 桌面端提供 / 只读 / 写动作组合过滤', (tester) async {
    await tester.pumpWidget(const MaterialApp(home: ToolsCatalogPage()));
    await tester.pump();

    // 已接入：set_mode 在列，未接入的 tune_frequency 被过滤。
    await tester.tap(find.byKey(const ValueKey<String>('tools-filter-implemented')));
    await tester.pump();
    expect(find.text('set_mode'), findsOneWidget);
    expect(find.text('tune_frequency'), findsNothing);

    // 切到桌面端提供：tune_frequency 回来，set_mode 离开。
    await tester.tap(find.byKey(const ValueKey<String>('tools-filter-desktop-only')));
    await tester.pump();
    expect(find.text('tune_frequency'), findsOneWidget);
    expect(find.text('set_mode'), findsNothing);

    // 回到全部 + 只读：写了 write 的 tune_frequency 不出现，只读的 get_status 出现。
    await tester.tap(find.byKey(const ValueKey<String>('tools-filter-all')));
    await tester.pump();
    await tester.tap(find.byKey(const ValueKey<String>('tools-filter-read')));
    await tester.pump();
    expect(find.text('tune_frequency'), findsNothing);
    expect(find.text('get_status'), findsOneWidget);

    // 切到写动作：tune_frequency 回来，get_status 离开。
    await tester.tap(find.byKey(const ValueKey<String>('tools-filter-write')));
    await tester.pump();
    expect(find.text('tune_frequency'), findsOneWidget);
    expect(find.text('get_status'), findsNothing);
  });

  testWidgets('目录非空但无命中：独立空态文案 + 清除筛选恢复，不冒充目录为空', (tester) async {
    await tester.pumpWidget(const MaterialApp(home: ToolsCatalogPage()));
    await tester.pump();

    await tester.enterText(_searchField, 'zzz-no-such-tool');
    await tester.pump();
    expect(find.text('没有匹配的工具'), findsOneWidget);
    expect(find.text('当前搜索或筛选没有命中任何工具。'), findsOneWidget);
    // 不复用「工具清单数据为空」的目录空态文案。
    expect(find.text('暂无工具目录'), findsNothing);
    expect(find.text('工具清单数据为空。'), findsNothing);
    expect(find.text('tune_frequency'), findsNothing);

    await tester.tap(find.text('清除筛选'));
    await tester.pump();
    expect(find.text('没有匹配的工具'), findsNothing);
    expect(find.text('tune_frequency'), findsOneWidget);
    expect(
      tester.widget<TextField>(_searchField).controller?.text ?? '',
      isEmpty,
    );
  });
}

Finder get _searchField =>
    find.byKey(const ValueKey<String>('tools-catalog-search'));
