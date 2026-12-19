// SPDX-License-Identifier: MIT
//
// 本地主动 Agent 简报面板（v1）：无需 API key 的常驻值守入口。
// 显示 Agent 正在观察的真实状态 + 待用户同意的建议动作；
// 不伪造数据、不自动发射、不落盘位置。
library;

import 'package:flutter/material.dart';

import '../app/tokens.dart';
import '../l10n/gen/app_localizations.dart';
import '../services/proactive_agent.dart';
import '../services/satellite_capture.dart';

/// 主动值守动作失败的用户可读原因：底层英文异常不直接糊到界面，
/// 原始错误仍保留在 controller.actionError / 审计记录里。
String friendlyAgentError(AppLocalizations l10n, String? raw) {
  return l10n.agentActionFailedHint;
}

class ProactiveBriefingPanel extends StatelessWidget {
  const ProactiveBriefingPanel({
    super.key,
    required this.controller,
    this.onOpenSettings,
    this.onOpenSky,
    this.onOpenSpectrum,
    this.compact = false,
  });

  final ProactiveAgentController controller;
  final VoidCallback? onOpenSettings;
  final VoidCallback? onOpenSky;
  final VoidCallback? onOpenSpectrum;
  final bool compact;

  @override
  Widget build(BuildContext context) {
    final AppLocalizations? l10n = AppLocalizations.of(context);
    if (l10n == null) return const SizedBox.shrink();
    return ListenableBuilder(
      listenable: controller,
      builder: (BuildContext context, _) {
        final bool enabled = controller.enabled;
        final List<ProactiveSuggestion> all = controller.suggestions;
        final List<ProactiveSuggestion> shown = compact
            ? all.take(1).toList(growable: false)
            : all;
        return Container(
          margin: EdgeInsets.fromLTRB(
            AppTokens.spacingL,
            AppTokens.spacingL,
            AppTokens.spacingL,
            compact ? AppTokens.spacingS : AppTokens.spacingL,
          ),
          padding: const EdgeInsets.all(AppTokens.spacingL),
          decoration: AppTokens.cardDecoration(),
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.start,
            children: <Widget>[
              Row(
                children: <Widget>[
                  const Icon(
                    Icons.online_prediction_outlined,
                    size: AppTokens.iconSizeInlineLg,
                    color: AppTokens.accent,
                  ),
                  const SizedBox(width: AppTokens.spacingM),
                  Expanded(
                    child: Text(
                      l10n.agentLocalTitle,
                      style: AppTokens.sectionTitle,
                    ),
                  ),
                  _StatusPill(
                    label: controller.chatConfigured
                        ? l10n.agentChatConfigured
                        : l10n.agentChatUnconfigured,
                    active: controller.chatConfigured,
                  ),
                ],
              ),
              const SizedBox(height: AppTokens.spacingS),
              Text(l10n.agentLocalSubtitle, style: AppTokens.auxiliary),
              if (!enabled)
                Padding(
                  padding: const EdgeInsets.only(top: AppTokens.spacingM),
                  child: Text(
                    l10n.agentLocalDisabled,
                    style: AppTokens.auxiliary.copyWith(
                      color: AppTokens.textSecondary,
                    ),
                  ),
                )
              else ...<Widget>[
              const SizedBox(height: AppTokens.spacingM),
              Wrap(
                spacing: AppTokens.spacingM,
                runSpacing: AppTokens.spacingS,
                children: <Widget>[
                  _WatchChip(
                    label: l10n.agentWatchingReceiver,
                    value: _receiverText(l10n),
                    color: controller.receiverConnected
                        ? AppTokens.success
                        : (controller.receiverConfigured
                              ? AppTokens.warning
                              : AppTokens.textAt(AppTokens.textAlphaFaint)),
                  ),
                  _WatchChip(
                    label: l10n.agentWatchingStation,
                    value: controller.stationReady
                        ? l10n.agentStationReady
                        : l10n.agentStationMissing,
                    color: controller.stationReady
                        ? AppTokens.success
                        : AppTokens.warning,
                  ),
                ],
              ),
              // 过境建议卡已在展示时不重复写「下一事件」行（同一信息只说一次）。
              // 紧凑模式也保留这一行：已配置模型时用户同样需要知道下一事件。
              if (controller.nextPass != null &&
                  !all.any((ProactiveSuggestion s) =>
                      s.action == ProactiveAction.openSky))
                Padding(
                  padding: const EdgeInsets.only(top: AppTokens.spacingM),
                  child: Row(
                    children: <Widget>[
                      const Icon(
                        Icons.event_outlined,
                        size: AppTokens.iconSizeInline,
                        color: AppTokens.textSecondary,
                      ),
                      const SizedBox(width: AppTokens.spacingS),
                      Expanded(
                        child: Text(
                          l10n.agentNextPassLine(
                            controller.nextPass!.name,
                            _formatHm(controller.nextPass!.riseTime),
                          ),
                          style: AppTokens.auxiliary,
                        ),
                      ),
                      if (onOpenSky != null)
                        TextButton(
                          onPressed: onOpenSky,
                          child: Text(l10n.agentOpenSky),
                        ),
                    ],
                  ),
                ),
              if (shown.isNotEmpty)
                for (final ProactiveSuggestion s in shown)
                  _SuggestionCard(
                    key: ValueKey<String>(s.id),
                    suggestion: s,
                    controller: controller,
                    l10n: l10n,
                    onOpenSettings: onOpenSettings,
                    onOpenSky: onOpenSky,
                    onOpenSpectrum: onOpenSpectrum,
                  )
              else if (!compact)
                Padding(
                  padding: const EdgeInsets.only(top: AppTokens.spacingM),
                  child: Text(
                    l10n.agentNoActionNow,
                    style: AppTokens.auxiliary,
                  ),
                ),
              if (controller.audit.isNotEmpty)
                _AuditSection(controller: controller, l10n: l10n),
              ],
            ],
          ),
        );
      },
    );
  }

  static String _formatHm(DateTime t) {
    final DateTime local = t.toLocal();
    String two(int v) => v.toString().padLeft(2, '0');
    return '${two(local.hour)}:${two(local.minute)}';
  }

  String _receiverText(AppLocalizations l10n) {
    if (controller.receiverConnected) return l10n.agentReceiverConnected;
    if (controller.receiverConnecting) return l10n.agentReceiverConnecting;
    if (!controller.receiverConfigured) {
      return l10n.agentReceiverUnconfigured;
    }
    return l10n.agentReceiverDisconnected;
  }
}

/// 最近动作/感知留痕（本次会话，新的在前，最多显示 4 条）。
/// 默认折叠为一行，点开才显示明细——不把主操作（如「去设置」）挤出首屏。
class _AuditSection extends StatefulWidget {
  const _AuditSection({required this.controller, required this.l10n});

  final ProactiveAgentController controller;
  final AppLocalizations l10n;

  @override
  State<_AuditSection> createState() => _AuditSectionState();
}

class _AuditSectionState extends State<_AuditSection> {
  bool _expanded = false;

  static String _actionTitle(AppLocalizations l10n, ProactiveAction a) {
    switch (a) {
      case ProactiveAction.reconnectReceiver:
        return l10n.agentSuggestionReconnectTitle;
      case ProactiveAction.openSettings:
        return l10n.agentSuggestionStationTitle;
      case ProactiveAction.openSky:
        return l10n.agentSuggestionPassTitle;
      case ProactiveAction.openSpectrum:
        return l10n.agentSuggestionSignalTitle;
    }
  }

  static String _hm(DateTime t) {
    final DateTime local = t.toLocal();
    String two(int v) => v.toString().padLeft(2, '0');
    return '${two(local.hour)}:${two(local.minute)}';
  }

  static String _verb(AppLocalizations l10n, ProactiveAuditEntry e) {
    switch (e.kind) {
      case ProactiveAuditKind.proposed:
        return l10n.agentAuditProposed;
      case ProactiveAuditKind.accepted:
        return l10n.agentAuditAccepted;
      case ProactiveAuditKind.dismissed:
        return l10n.agentAuditDismissed;
      case ProactiveAuditKind.succeeded:
        return l10n.agentAuditSucceeded;
      case ProactiveAuditKind.failed:
        return l10n.agentAuditFailed(friendlyAgentError(l10n, e.error));
    }
  }

  @override
  Widget build(BuildContext context) {
    final AppLocalizations l10n = widget.l10n;
    final ProactiveAgentController controller = widget.controller;
    final List<ProactiveAuditEntry> entries =
        controller.audit.take(4).toList(growable: false);
    return Padding(
      padding: const EdgeInsets.only(top: AppTokens.spacingS),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: <Widget>[
          const Divider(height: 1, color: AppTokens.cardEdge),
          Semantics(
            button: true,
            expanded: _expanded,
            child: InkWell(
              onTap: () => setState(() => _expanded = !_expanded),
              child: Padding(
                padding: const EdgeInsets.symmetric(vertical: 6),
                child: Row(
                  children: <Widget>[
                    const Icon(
                      Icons.history,
                      size: AppTokens.iconSizeInline,
                      color: AppTokens.textSecondary,
                    ),
                    const SizedBox(width: AppTokens.spacingS),
                    Expanded(
                      child: Text(
                        l10n.agentAuditTitle,
                        style: AppTokens.auxiliary.copyWith(
                          color: AppTokens.textSecondary,
                        ),
                      ),
                    ),
                    Icon(
                      _expanded
                          ? Icons.expand_less
                          : Icons.expand_more,
                      size: AppTokens.iconSizeInline,
                      color: AppTokens.textSecondary,
                    ),
                  ],
                ),
              ),
            ),
          ),
          if (_expanded) ...<Widget>[
            for (final ProactiveAuditEntry e in entries)
              Padding(
                padding: const EdgeInsets.only(top: 2),
                child: Text(
                  '${_hm(e.at)} · ${_verb(l10n, e)} · '
                  '${_actionTitle(l10n, e.action)}',
                  style: AppTokens.auxiliary.copyWith(
                    fontSize: AppTokens.annotationFontSize,
                    color: e.kind == ProactiveAuditKind.failed
                        ? AppTokens.danger
                        : AppTokens.textSecondary,
                  ),
                ),
              ),
            Align(
              alignment: Alignment.centerRight,
              child: TextButton(
                onPressed: controller.clearAudit,
                child: Text(l10n.agentAuditClear),
              ),
            ),
          ],
        ],
      ),
    );
  }
}

class _StatusPill extends StatelessWidget {
  const _StatusPill({required this.label, required this.active});

  final String label;
  final bool active;

  @override
  Widget build(BuildContext context) {
    return Container(
      padding: const EdgeInsets.symmetric(
        horizontal: AppTokens.spacingM,
        vertical: AppTokens.spacingS,
      ),
      decoration: BoxDecoration(
        color: active ? AppTokens.selectedFill : AppTokens.card1,
        borderRadius: BorderRadius.circular(AppTokens.radiusPill),
        border: Border.all(color: AppTokens.cardEdge),
      ),
      child: Text(
        label,
        style: AppTokens.auxiliary.copyWith(
          fontSize: AppTokens.annotationFontSize,
          color: active ? AppTokens.selectedText : AppTokens.textSecondary,
        ),
      ),
    );
  }
}

class _WatchChip extends StatelessWidget {
  const _WatchChip({
    required this.label,
    required this.value,
    required this.color,
  });

  final String label;
  final String value;
  final Color color;

  @override
  Widget build(BuildContext context) {
    return Container(
      padding: const EdgeInsets.symmetric(
        horizontal: AppTokens.spacingM,
        vertical: AppTokens.spacingS,
      ),
      decoration: BoxDecoration(
        color: AppTokens.card1,
        borderRadius: BorderRadius.circular(AppTokens.radiusPill),
        border: Border.all(color: AppTokens.cardEdge),
      ),
      child: Row(
        mainAxisSize: MainAxisSize.min,
        children: <Widget>[
          Container(
            width: AppTokens.statusDotSize,
            height: AppTokens.statusDotSize,
            decoration: BoxDecoration(color: color, shape: BoxShape.circle),
          ),
          const SizedBox(width: AppTokens.spacingS),
          Text(
            '$label · $value',
            style: AppTokens.auxiliary.copyWith(
              fontSize: AppTokens.annotationFontSize,
            ),
          ),
        ],
      ),
    );
  }
}

class _SuggestionCard extends StatelessWidget {
  const _SuggestionCard({
    super.key,
    required this.suggestion,
    required this.controller,
    required this.l10n,
    required this.onOpenSettings,
    required this.onOpenSky,
    required this.onOpenSpectrum,
  });

  final ProactiveSuggestion suggestion;
  final ProactiveAgentController controller;
  final AppLocalizations l10n;
  final VoidCallback? onOpenSettings;
  final VoidCallback? onOpenSky;
  final VoidCallback? onOpenSpectrum;

  bool get _isReconnect =>
      suggestion.action == ProactiveAction.reconnectReceiver;
  bool get _isPass => suggestion.action == ProactiveAction.openSky;
  bool get _isSignal => suggestion.action == ProactiveAction.openSpectrum;

  String _formatRise(DateTime t) {
    final DateTime local = t.toLocal();
    String two(int v) => v.toString().padLeft(2, '0');
    return '${two(local.hour)}:${two(local.minute)}';
  }

  String get _title => _isPass
      ? l10n.agentSuggestionPassTitle
      : (_isSignal
            ? l10n.agentSuggestionSignalTitle
            : (_isReconnect
                  ? l10n.agentSuggestionReconnectTitle
                  : l10n.agentSuggestionStationTitle));

  String get _detail => _isPass
      ? l10n.agentPassDetail(
          suggestion.passName ?? '',
          suggestion.passRise == null
              ? '—'
              : _formatRise(suggestion.passRise!),
          (suggestion.passMaxEl ?? 0).toStringAsFixed(0),
        )
      : (_isSignal
            ? l10n.agentSignalDetail(
                ((suggestion.signalFreqHz ?? 0) / 1e6).toStringAsFixed(4),
                (suggestion.signalMode ?? '').isEmpty
                    ? '—'
                    : (suggestion.signalMode ?? '').toUpperCase(),
                suggestion.signalLevelDbfs == null
                    ? '—'
                    : suggestion.signalLevelDbfs!.toStringAsFixed(1),
              )
            : (_isReconnect
                  ? l10n.agentReconnectReceiverDetail(
                      suggestion.host ?? '',
                      suggestion.port ?? 0,
                    )
                  : l10n.agentSetStationDetail));

  String get _actionLabel => _isPass
      ? l10n.agentOpenSky
      : (_isSignal
            ? l10n.agentOpenSpectrum
            : (_isReconnect
                  ? (_isBusy ? l10n.agentBusyReconnect : l10n.agentReconnectReceiver)
                  : l10n.agentSetStation));

  bool get _isBusy => _isReconnect && controller.busyReconnect;

  Future<void> _runCapture(BuildContext context) async {
    final CaptureOutcome? outcome = await controller.capturePassFor(suggestion);
    if (!context.mounted || outcome == null) return;
    final String text = switch (outcome) {
      CaptureApplied() => outcome.describe(),
      CaptureUnavailable(:final String reason) => reason,
    };
    ScaffoldMessenger.maybeOf(context)?.showSnackBar(
      SnackBar(content: Text(text)),
    );
  }

  Future<void> _run(BuildContext context) async {
    if (_isSignal) {
      onOpenSpectrum?.call();
      return;
    }
    if (_isPass) {
      onOpenSky?.call();
      return;
    }
    if (!_isReconnect) {
      onOpenSettings?.call();
      return;
    }
    final bool ok = await controller.perform(ProactiveAction.reconnectReceiver);
    if (!ok &&
        controller.actionError != null &&
        context.mounted) {
      final ScaffoldMessengerState? messenger = ScaffoldMessenger.maybeOf(
        context,
      );
      messenger?.showSnackBar(
        SnackBar(
          content: Text(
            l10n.agentActionFailed(
              friendlyAgentError(l10n, controller.actionError!),
            ),
          ),
        ),
      );
    }
  }

  @override
  Widget build(BuildContext context) {
    final String? error = _isReconnect ? controller.actionError : null;
    return TweenAnimationBuilder<double>(
      tween: Tween<double>(begin: 0.0, end: 1.0),
      duration: const Duration(milliseconds: 260),
      curve: Curves.easeOutCubic,
      builder: (BuildContext context, double t, Widget? child) {
        return Opacity(
          opacity: t.clamp(0.0, 1.0),
          child: Transform.translate(
            offset: Offset(0, 12.0 * (1.0 - t)),
            child: child,
          ),
        );
      },
      child: Container(
      margin: const EdgeInsets.only(top: AppTokens.spacingM),
      padding: const EdgeInsets.all(AppTokens.spacingM),
      decoration: BoxDecoration(
        color: AppTokens.card1,
        borderRadius: BorderRadius.circular(AppTokens.radiusCard),
        border: Border.all(color: AppTokens.cardEdge),
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: <Widget>[
          Text(_title, style: AppTokens.body),
          const SizedBox(height: AppTokens.spacingS),
          Text(_detail, style: AppTokens.auxiliary),
          if (suggestion.passOffline)
            Padding(
              padding: const EdgeInsets.only(top: AppTokens.spacingS),
              child: Row(
                children: <Widget>[
                  const Icon(
                    Icons.cloud_off_outlined,
                    size: 12,
                    color: AppTokens.warning,
                  ),
                  const SizedBox(width: AppTokens.spacingS),
                  Text(
                    l10n.skyPassOfflineBadge,
                    style: AppTokens.auxiliary.copyWith(
                      fontSize: AppTokens.annotationFontSize,
                      color: AppTokens.warning,
                    ),
                  ),
                ],
              ),
            ),
          const SizedBox(height: AppTokens.spacingM),
          Wrap(
            spacing: AppTokens.spacingS,
            runSpacing: AppTokens.spacingS,
            crossAxisAlignment: WrapCrossAlignment.center,
            children: <Widget>[
              FilledButton.tonal(
                onPressed: _isBusy ? null : () => _run(context),
                child: Text(_actionLabel),
              ),
              if (_isPass && controller.canCapturePass(suggestion))
                OutlinedButton(
                  onPressed: () => _runCapture(context),
                  child: Text(l10n.skyCapture),
                ),
              TextButton(
                onPressed: () => controller.dismiss(suggestion.id),
                child: Text(l10n.agentDismiss),
              ),
            ],
          ),
          if (error != null)
            Padding(
              padding: const EdgeInsets.only(top: AppTokens.spacingS),
              child: Text(
                l10n.agentActionFailed(friendlyAgentError(l10n, error)),
                style: AppTokens.auxiliary.copyWith(color: AppTokens.danger),
              ),
            ),
        ],
      ),
      ),
    );
  }
}
