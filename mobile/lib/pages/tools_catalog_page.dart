// AI 工具能力清单（只读页）：对照桌面端 90 个 Agent 工具，逐项展示
// 名称 / 一句话说明 / read|write 标记，并诚实标注哪些是移动端当前已接入。
//
// 诚实性：本页**不构造 AiTool、不发请求、不执行任何动作**，纯只读展示。
// 「已接入」仅指与移动端 buildRadioTools() 同名的工具；其余条目标注
// 「桌面端提供 / 移动端未接入」——诚实缺口，绝不冒充。无数据时（catalog 为空）
// 走 EmptyState。
library;

import 'package:flutter/material.dart';

import '../app/tokens.dart';
import '../app/tool_catalog.dart';
import '../l10n/gen/app_localizations.dart';
import '../widgets/empty_state.dart';

/// 工具清单页文案束：纯模型默认中文（与历史钉扎字面量逐字一致），
/// widget 侧从 AppLocalizations 注入其他语言；无 l10n 祖先时回落中文。
class ToolsCatalogStrings {
  const ToolsCatalogStrings({
    required this.title,
    required this.emptyTitle,
    required this.emptyMessage,
    required this.implementedTag,
    required this.desktopOnlyTag,
    required this.mobileMissingTag,
    AppLocalizations? l10n,
  }) : _l10n = l10n;

  final String title;
  final String emptyTitle;
  final String emptyMessage;
  final String implementedTag;
  final String desktopOnlyTag;
  final String mobileMissingTag;

  /// 非 null 时，带插值的方法直接委托给生成的 l10n 方法。
  final AppLocalizations? _l10n;

  static const ToolsCatalogStrings zh = ToolsCatalogStrings(
    title: 'AI 工具清单',
    emptyTitle: '暂无工具目录',
    emptyMessage: '工具清单数据为空。',
    implementedTag: '已接入',
    desktopOnlyTag: '桌面端提供',
    mobileMissingTag: '移动端未接入',
  );

  factory ToolsCatalogStrings.of(AppLocalizations l10n) => ToolsCatalogStrings(
    title: l10n.chatToolsTooltip,
    emptyTitle: l10n.toolsCatalogEmptyTitle,
    emptyMessage: l10n.toolsCatalogEmptyMessage,
    implementedTag: l10n.toolsCatalogImplemented,
    desktopOnlyTag: l10n.toolsCatalogDesktopOnly,
    mobileMissingTag: l10n.toolsCatalogMobileMissing,
    l10n: l10n,
  );

  String intro(String count) =>
      _l10n?.toolsCatalogIntro(count) ??
      '桌面端共 $count 个 Agent 工具；本页只读对照。'
          '「已接入」表示与移动端 AI 当前注册工具同名；其余标注'
          '「桌面端提供 / 移动端未接入」，是诚实缺口而非能力声明。'
          'read=只读 / write=写动作（手动模式被拦截）。';
}

class ToolsCatalogPage extends StatelessWidget {
  const ToolsCatalogPage({super.key, this.implemented = kMobileImplementedToolNames});

  /// 移动端当前已接入的工具名集合（默认 = buildRadioTools 同名子集）。
  final Set<String> implemented;

  @override
  Widget build(BuildContext context) {
    final AppLocalizations? l10n = AppLocalizations.of(context);
    final ToolsCatalogStrings t =
        l10n == null ? ToolsCatalogStrings.zh : ToolsCatalogStrings.of(l10n);
    const all = kDesktopToolCatalog;
    return Scaffold(
      backgroundColor: AppTokens.bgMain,
      appBar: AppBar(
        backgroundColor: AppTokens.bgBar,
        title: Text(t.title, style: AppTokens.appTitle),
      ),
      body: all.isEmpty
          ? EmptyState(
              icon: Icons.build_circle_outlined,
              title: t.emptyTitle,
              message: t.emptyMessage,
            )
          : ListView(
              children: [
                // 顶部诚实说明：这是桌面端参考目录，不是移动端能力声明。
                Padding(
                  padding: const EdgeInsets.all(AppTokens.spacingM),
                  child: Text(
                    t.intro('${all.length}'),
                    style: AppTokens.auxiliary,
                  ),
                ),
                const Divider(height: 1, color: AppTokens.cardEdge),
                for (final e in all) _ToolTile(entry: e, implemented: implemented.contains(e.name)),
              ],
            ),
    );
  }
}

class _ToolTile extends StatelessWidget {
  const _ToolTile({required this.entry, required this.implemented});

  final ToolCatalogEntry entry;
  final bool implemented;

  @override
  Widget build(BuildContext context) {
    final AppLocalizations? l10n = AppLocalizations.of(context);
    final ToolsCatalogStrings t =
        l10n == null ? ToolsCatalogStrings.zh : ToolsCatalogStrings.of(l10n);
    return ListTile(
      dense: true,
      leading: Icon(
        entry.write ? Icons.edit_note_outlined : Icons.visibility_outlined,
        size: AppTokens.iconSizeInlineLg,
        color: entry.write ? AppTokens.warning : AppTokens.success,
      ),
      title: Text(entry.name, style: AppTokens.mono),
      subtitle: Text(entry.description, style: AppTokens.auxiliary),
      // 右侧两层诚实标注：read/write 属性 + 接入状态。
      // 未接入条目明示「桌面端提供 / 移动端未接入」，绝不只留一个 read/write
      // 标记让读者误以为移动端也能调。
      trailing: SizedBox(
        width: 96,
        child: Column(
          mainAxisAlignment: MainAxisAlignment.center,
          mainAxisSize: MainAxisSize.min,
          crossAxisAlignment: CrossAxisAlignment.end,
          children: <Widget>[
            Text(
              entry.write ? 'write' : 'read',
              style: AppTokens.auxiliary.copyWith(
                height: 1.0,
                color: entry.write ? AppTokens.warning : AppTokens.success,
              ),
            ),
            if (implemented)
              Text(
                t.implementedTag,
                style: AppTokens.auxiliary.copyWith(
                  height: 1.0,
                  color: AppTokens.success,
                ),
              )
            else ...<Widget>[
              Text(
                t.desktopOnlyTag,
                style: AppTokens.auxiliary.copyWith(
                  height: 1.0,
                  color: AppTokens.textSecondary,
                ),
              ),
              Text(
                t.mobileMissingTag,
                style: AppTokens.auxiliary.copyWith(
                  height: 1.0,
                  color: AppTokens.textSecondary,
                ),
              ),
            ],
          ],
        ),
      ),
    );
  }
}
