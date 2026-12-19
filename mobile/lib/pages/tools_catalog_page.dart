// AI 工具能力清单（只读页）：对照桌面端 90 个 Agent 工具，逐项展示
// 名称 / 一句话说明 / read|write 标记，并诚实标注哪些是移动端当前已接入。
//
// 诚实性：本页**不构造 AiTool、不发请求、不执行任何动作**，纯只读展示。
// 「已接入」仅指与移动端 buildRadioTools() 同名的工具；其余条目标注
// 「桌面端提供 / 移动端未接入」——诚实缺口，绝不冒充。无数据时（catalog 为空）
// 走 EmptyState。目录非空但搜索/筛选无命中时走独立的「无匹配」空态，
// 可一键清除筛选，不改动目录本身与 implemented 语义。
library;

import 'package:flutter/material.dart';
import 'package:flutter/services.dart';

import '../app/tokens.dart';
import '../app/tool_catalog.dart';
import '../l10n/gen/app_localizations.dart';
import '../widgets/app_toast.dart';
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
    required this.searchHint,
    required this.filterAll,
    required this.filterRead,
    required this.filterWrite,
    required this.noMatchTitle,
    required this.noMatchMessage,
    required this.clearFilters,
    required this.clearSearch,
    AppLocalizations? l10n,
  }) : _l10n = l10n;

  final String title;
  final String emptyTitle;
  final String emptyMessage;
  final String implementedTag;
  final String desktopOnlyTag;
  final String mobileMissingTag;
  final String searchHint;
  final String filterAll;
  final String filterRead;
  final String filterWrite;
  final String noMatchTitle;
  final String noMatchMessage;
  final String clearFilters;
  final String clearSearch;

  /// 非 null 时，带插值的方法直接委托给生成的 l10n 方法。
  final AppLocalizations? _l10n;

  static const ToolsCatalogStrings zh = ToolsCatalogStrings(
    title: 'AI 工具清单',
    emptyTitle: '暂无工具目录',
    emptyMessage: '工具清单数据为空。',
    implementedTag: '已接入',
    desktopOnlyTag: '桌面端提供',
    mobileMissingTag: '移动端未接入',
    searchHint: '搜索工具名称或说明…',
    filterAll: '全部',
    filterRead: '只读',
    filterWrite: '写动作',
    noMatchTitle: '没有匹配的工具',
    noMatchMessage: '当前搜索或筛选没有命中任何工具。',
    clearFilters: '清除筛选',
    clearSearch: '清除',
  );

  factory ToolsCatalogStrings.of(AppLocalizations l10n) => ToolsCatalogStrings(
    title: l10n.chatToolsTooltip,
    emptyTitle: l10n.toolsCatalogEmptyTitle,
    emptyMessage: l10n.toolsCatalogEmptyMessage,
    implementedTag: l10n.toolsCatalogImplemented,
    desktopOnlyTag: l10n.toolsCatalogDesktopOnly,
    mobileMissingTag: l10n.toolsCatalogMobileMissing,
    searchHint: l10n.toolsCatalogSearchHint,
    filterAll: l10n.skyPassesFilterAll,
    filterRead: l10n.toolsCatalogFilterRead,
    filterWrite: l10n.toolsCatalogFilterWrite,
    noMatchTitle: l10n.toolsCatalogNoMatchTitle,
    noMatchMessage: l10n.toolsCatalogNoMatchMessage,
    clearFilters: l10n.skyPassesClearFilters,
    clearSearch: l10n.spectrumClear,
    l10n: l10n,
  );

  String intro(String count) =>
      _l10n?.toolsCatalogIntro(count) ??
      '桌面端共 $count 个 Agent 工具，本页只读对照。'
          '「已接入」可在手机端 AI 里使用；标「桌面端提供」的手机端暂不可用。'
          'read = 只读，write = 写动作（手动模式会被拦截）。';
}

/// 接入状态筛选（与 read/write 维度独立，可叠加）。
enum _CatalogAccessFilter { all, implemented, desktopOnly }

/// 读/写属性筛选；null = 不限。
enum _CatalogKindFilter { read, write }

class ToolsCatalogPage extends StatefulWidget {
  const ToolsCatalogPage({super.key, this.implemented = kMobileImplementedToolNames});

  /// 移动端当前已接入的工具名集合（默认 = buildRadioTools 同名子集）。
  final Set<String> implemented;

  @override
  State<ToolsCatalogPage> createState() => _ToolsCatalogPageState();
}

class _ToolsCatalogPageState extends State<ToolsCatalogPage> {
  final TextEditingController _searchCtrl = TextEditingController();
  String _query = '';
  _CatalogAccessFilter _access = _CatalogAccessFilter.all;
  _CatalogKindFilter? _kind;

  @override
  void dispose() {
    _searchCtrl.dispose();
    super.dispose();
  }

  void _clearFilters() {
    setState(() {
      _searchCtrl.clear();
      _query = '';
      _access = _CatalogAccessFilter.all;
      _kind = null;
    });
  }

  void _clearSearch() {
    setState(() {
      _searchCtrl.clear();
      _query = '';
    });
  }

  bool _matches(ToolCatalogEntry e) {
    final bool okAccess = switch (_access) {
      _CatalogAccessFilter.all => true,
      _CatalogAccessFilter.implemented => widget.implemented.contains(e.name),
      _CatalogAccessFilter.desktopOnly => !widget.implemented.contains(e.name),
    };
    if (!okAccess) return false;
    if (_kind == _CatalogKindFilter.read && e.write) return false;
    if (_kind == _CatalogKindFilter.write && !e.write) return false;
    final String q = _query.trim().toLowerCase();
    if (q.isEmpty) return true;
    return e.name.toLowerCase().contains(q) ||
        e.description.toLowerCase().contains(q);
  }

  Widget _header(ToolsCatalogStrings t) {
    return Padding(
      padding: const EdgeInsets.fromLTRB(
        AppTokens.spacingM,
        AppTokens.spacingM,
        AppTokens.spacingM,
        AppTokens.spacingS,
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        mainAxisSize: MainAxisSize.min,
        children: <Widget>[
          TextField(
            key: const ValueKey<String>('tools-catalog-search'),
            controller: _searchCtrl,
            style: AppTokens.body,
            textInputAction: TextInputAction.search,
            decoration: InputDecoration(
              isDense: true,
              hintText: t.searchHint,
              prefixIcon: const Icon(
                Icons.search,
                size: AppTokens.iconSizeInlineLg,
                color: AppTokens.textSecondary,
              ),
              suffixIcon: _query.isEmpty
                  ? null
                  : IconButton(
                      key: const ValueKey<String>('tools-catalog-search-clear'),
                      tooltip: t.clearSearch,
                      icon: const Icon(
                        Icons.close,
                        size: AppTokens.iconSizeInlineLg,
                      ),
                      onPressed: _clearSearch,
                    ),
            ),
            onChanged: (String v) => setState(() => _query = v),
          ),
          const SizedBox(height: AppTokens.spacingS),
          Wrap(
            spacing: AppTokens.spacingS,
            runSpacing: AppTokens.spacingS,
            children: <Widget>[
              ChoiceChip(
                key: const ValueKey<String>('tools-filter-all'),
                label: Text(t.filterAll),
                selected: _access == _CatalogAccessFilter.all,
                visualDensity: VisualDensity.compact,
                onSelected: (_) =>
                    setState(() => _access = _CatalogAccessFilter.all),
              ),
              ChoiceChip(
                key: const ValueKey<String>('tools-filter-implemented'),
                label: Text(t.implementedTag),
                selected: _access == _CatalogAccessFilter.implemented,
                visualDensity: VisualDensity.compact,
                onSelected: (_) =>
                    setState(() => _access = _CatalogAccessFilter.implemented),
              ),
              ChoiceChip(
                key: const ValueKey<String>('tools-filter-desktop-only'),
                label: Text(t.desktopOnlyTag),
                selected: _access == _CatalogAccessFilter.desktopOnly,
                visualDensity: VisualDensity.compact,
                onSelected: (_) =>
                    setState(() => _access = _CatalogAccessFilter.desktopOnly),
              ),
              FilterChip(
                key: const ValueKey<String>('tools-filter-read'),
                label: Text(t.filterRead),
                selected: _kind == _CatalogKindFilter.read,
                visualDensity: VisualDensity.compact,
                onSelected: (bool v) => setState(
                  () => _kind = v ? _CatalogKindFilter.read : null,
                ),
              ),
              FilterChip(
                key: const ValueKey<String>('tools-filter-write'),
                label: Text(t.filterWrite),
                selected: _kind == _CatalogKindFilter.write,
                visualDensity: VisualDensity.compact,
                onSelected: (bool v) => setState(
                  () => _kind = v ? _CatalogKindFilter.write : null,
                ),
              ),
            ],
          ),
        ],
      ),
    );
  }

  @override
  Widget build(BuildContext context) {
    final AppLocalizations? l10n = AppLocalizations.of(context);
    final ToolsCatalogStrings t =
        l10n == null ? ToolsCatalogStrings.zh : ToolsCatalogStrings.of(l10n);
    const List<ToolCatalogEntry> all = kDesktopToolCatalog;
    final List<ToolCatalogEntry> filtered = all
        .where(_matches)
        .toList(growable: false);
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
          : Column(
              children: <Widget>[
                _header(t),
                const Divider(height: 1, color: AppTokens.cardEdge),
                Expanded(
                  child: filtered.isEmpty
                      ? EmptyState(
                          key: const ValueKey<String>('tools-catalog-no-match'),
                          icon: Icons.search_off_outlined,
                          title: t.noMatchTitle,
                          message: t.noMatchMessage,
                          actionLabel: t.clearFilters,
                          onAction: _clearFilters,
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
                            const Divider(
                              height: 1,
                              color: AppTokens.cardEdge,
                            ),
                            for (final e in filtered)
                              _ToolTile(
                                entry: e,
                                implemented: widget.implemented.contains(e.name),
                              ),
                          ],
                        ),
                ),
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
      onTap: () => _showToolDetail(context, entry, implemented, t),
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

/// 工具详情底部弹层：展示完整说明/读写属性/接入状态，并可复制工具名。
Future<void> _showToolDetail(
  BuildContext context,
  ToolCatalogEntry entry,
  bool implemented,
  ToolsCatalogStrings t,
) async {
  final AppLocalizations? l10n = AppLocalizations.of(context);
  await showModalBottomSheet<void>(
    context: context,
    backgroundColor: AppTokens.bgBar,
    showDragHandle: true,
    builder: (BuildContext sheetCtx) => SafeArea(
      child: Padding(
        padding: const EdgeInsets.fromLTRB(
          AppTokens.spacingL,
          AppTokens.spacingS,
          AppTokens.spacingL,
          AppTokens.spacingL,
        ),
        child: Column(
          mainAxisSize: MainAxisSize.min,
          crossAxisAlignment: CrossAxisAlignment.start,
          children: <Widget>[
            Text(
              l10n?.toolsCatalogDetailTitle ?? '工具详情',
              style: AppTokens.sectionTitle,
            ),
            const SizedBox(height: AppTokens.spacingM),
            SelectableText(entry.name, style: AppTokens.mono),
            const SizedBox(height: AppTokens.spacingS),
            Text(entry.description, style: AppTokens.body),
            const SizedBox(height: AppTokens.spacingM),
            Wrap(
              spacing: AppTokens.spacingS,
              runSpacing: AppTokens.spacingS,
              children: <Widget>[
                _detailChip(
                  entry.write ? 'write' : 'read',
                  entry.write ? AppTokens.warning : AppTokens.success,
                ),
                _detailChip(
                  implemented
                      ? t.implementedTag
                      : '${t.desktopOnlyTag} / ${t.mobileMissingTag}',
                  implemented ? AppTokens.success : AppTokens.textSecondary,
                ),
              ],
            ),
            const SizedBox(height: AppTokens.spacingL),
            Row(
              children: <Widget>[
                Expanded(
                  child: OutlinedButton.icon(
                    key: const ValueKey<String>('tools-catalog-detail-copy'),
                    onPressed: () async {
                      await Clipboard.setData(ClipboardData(text: entry.name));
                      if (!sheetCtx.mounted) return;
                      AppToast.show(
                        sheetCtx,
                        l10n?.toolsCatalogNameCopied ?? '已复制工具名',
                      );
                    },
                    icon: const Icon(
                      Icons.copy_outlined,
                      size: AppTokens.iconSizeInline,
                    ),
                    label: Text(l10n?.toolsCatalogCopyName ?? '复制工具名'),
                  ),
                ),
                const SizedBox(width: AppTokens.spacingM),
                TextButton(
                  onPressed: () => Navigator.of(sheetCtx).pop(),
                  child: Text(l10n?.skyDomeInfoClose ?? '关闭'),
                ),
              ],
            ),
          ],
        ),
      ),
    ),
  );
}

Widget _detailChip(String text, Color color) => Container(
  padding: const EdgeInsets.symmetric(
    horizontal: AppTokens.spacingM,
    vertical: AppTokens.spacingS,
  ),
  decoration: BoxDecoration(
    color: color.withValues(alpha: 0.14),
    borderRadius: BorderRadius.circular(AppTokens.radiusPill),
    border: Border.all(color: color.withValues(alpha: 0.35)),
  ),
  child: Text(
    text,
    style: AppTokens.auxiliary.copyWith(color: color),
  ),
);
