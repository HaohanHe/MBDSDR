import 'package:flutter/material.dart';

import '../app/tokens.dart';
import '../l10n/gen/app_localizations.dart';
import '../models/radio_state.dart';
import '../services/radio_controller.dart';
import '../services/reconnect_copy.dart';

// ============================================================================
// 安静的连接状态行：小字号次要文字 + 中性微点。
// ----------------------------------------------------------------------------
// 对齐桌面端本轮语义与 Figma「状态是安静信息」：
//   * 连接中（connecting）→「连接中…」；
//   * 已连接（connected）→ 低调「rtl_tcp 已连接」，不抢视觉；
//   * 运行中掉线（reconnecting，自动重连进行中）→「设备断开，等待重插」，
//     中性文字，禁用红黄警示大贴纸；底层由 RadioController 按指数退避真实
//     重连（每轮新建 Socket 握手），重连成功后本状态自动更新为已连接；
//   * 失败（error）→ 直接展示真实原因（RadioApi.errorMessage），无文案时
//     回退通用「连接失败」。
// ============================================================================
class ConnectionStatusLine extends StatelessWidget {
  const ConnectionStatusLine({required this.radio, super.key});

  final RadioApi radio;

  /// 错误文案截断长度：AppBar 空间有限，过长（含 Socket 地址）截短展示。
  static const int _errorMaxChars = 48;

  @override
  Widget build(BuildContext context) {
    final AppLocalizations l10n = AppLocalizations.of(context)!;
    final liveAudioErrorMessage = radio is LiveAudioStatusSource
        ? (radio as LiveAudioStatusSource).liveAudioErrorMessage
        : null;
    final hasLiveAudioError =
        radio.status == ConnectionStatus.connected &&
        liveAudioErrorMessage != null;
    final bool connectFailureRetry =
        radio.status == ConnectionStatus.reconnecting &&
        radio is ReconnectStatusSource &&
        (radio as ReconnectStatusSource).reconnectCause ==
            ReconnectCause.connectFailed;
    // Audio output health is not transport health. Always derive the primary line from
    // transport; a connected stream may add a separate warning without replacing it.
    final (String text, Color dotColor) = switch (radio.status) {
      ConnectionStatus.connected => (
        l10n.statusConnected,
        AppTokens.success.withValues(alpha: 0.8),
      ),
      ConnectionStatus.connecting => (
        l10n.statusConnecting,
        AppTokens.textSecondary,
      ),
      ConnectionStatus.reconnecting => (
        connectFailureRetry
            ? l10n.statusConnectRetrying
            : l10n.statusReconnecting,
        AppTokens.textSecondary,
      ),
      ConnectionStatus.error => (
        _trimmedError(l10n, radio.errorMessage),
        AppTokens.warning,
      ),
      ConnectionStatus.disconnected => (
        l10n.statusDisconnected,
        AppTokens.textAt(AppTokens.textAlphaFaint),
      ),
    };

    // 状态行被截断时，完整原因仍须可读：失败/重连把原文放进点按可见的 Tooltip。
    final String rawReason = (radio.errorMessage ?? '')
        .replaceAll('\n', ' ')
        .trim();
    final String? reconnectDetail = localizedReconnectDetail(l10n, radio);
    final String? fullReason = switch (radio.status) {
      ConnectionStatus.error => _fullError(l10n, radio.errorMessage),
      ConnectionStatus.reconnecting
          when (reconnectDetail ?? rawReason).isNotEmpty =>
        reconnectDetail ?? rawReason,
      _ => null,
    };
    final Widget primaryLabel = Text(
      text,
      maxLines: 1,
      overflow: TextOverflow.ellipsis,
      style: AppTokens.auxiliary.copyWith(
        fontSize: AppTokens.annotationFontSize,
        color: radio.status == ConnectionStatus.disconnected
            ? AppTokens.textAt(AppTokens.textAlphaTertiary)
            : AppTokens.textSecondary,
      ),
    );
    return Row(
      mainAxisSize: MainAxisSize.min,
      children: <Widget>[
        Container(
          width: AppTokens.statusDotSize,
          height: AppTokens.statusDotSize,
          decoration: BoxDecoration(color: dotColor, shape: BoxShape.circle),
        ),
        const SizedBox(width: AppTokens.statusDotSize),
        Flexible(
          child: fullReason == null
              ? primaryLabel
              : Tooltip(
                  message: fullReason,
                  triggerMode: TooltipTriggerMode.tap,
                  showDuration: const Duration(seconds: 6),
                  child: primaryLabel,
                ),
        ),
        if (hasLiveAudioError) ...<Widget>[
          const SizedBox(width: AppTokens.spacingM),
          const Icon(
            Icons.warning_amber_rounded,
            size: AppTokens.annotationFontSize,
            color: AppTokens.warning,
          ),
          const SizedBox(width: AppTokens.spacingS),
          Flexible(
            child: Tooltip(
              message: _fullError(l10n, liveAudioErrorMessage, fallback: l10n.statusLiveAudioFailed),
              child: Text(
                _trimmedError(l10n, liveAudioErrorMessage, fallback: l10n.statusLiveAudioFailed),
                maxLines: 1,
                overflow: TextOverflow.ellipsis,
                style: AppTokens.auxiliary.copyWith(
                  fontSize: AppTokens.annotationFontSize,
                  color: AppTokens.warning,
                ),
              ),
            ),
          ),
        ],
      ],
    );
  }

  String _fullError(AppLocalizations l10n, String? msg, {String? fallback}) {
    if (msg == null || msg.isEmpty) return fallback ?? l10n.statusConnectFailed;
    return msg.replaceAll('\n', ' ').trim();
  }

  String _trimmedError(AppLocalizations l10n, String? msg, {String? fallback}) {
    if (msg == null || msg.isEmpty) return fallback ?? l10n.statusConnectFailed;
    final String oneLine = msg.replaceAll('\n', ' ').trim();
    // 按 Unicode 码点截断，不把 emoji 等代理对劈成半个字符。
    final List<int> runes = oneLine.runes.toList(growable: false);
    return runes.length > _errorMaxChars
        ? '${String.fromCharCodes(runes.take(_errorMaxChars))}…'
        : oneLine;
  }
}
