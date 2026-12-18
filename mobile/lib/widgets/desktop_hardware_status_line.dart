import 'package:flutter/material.dart';
import 'package:provider/provider.dart';

import '../app/tokens.dart';
import '../l10n/gen/app_localizations.dart';
import '../services/device_gateway_status_controller.dart';

/// AppBar 内的桌面硬件状态行；与本机 rtl_tcp 状态行并列但数据源完全独立。
class DesktopHardwareStatusLine extends StatelessWidget {
  const DesktopHardwareStatusLine({super.key, this.onTap});

  /// 可选点击动作：未配对文案里写着「去设置」，整行应可点并真的进设置页。
  final VoidCallback? onTap;

  @override
  Widget build(BuildContext context) {
    return Consumer<DeviceGatewayStatusController>(
      builder: (BuildContext context, DeviceGatewayStatusController status, _) {
        final String? summary = status.summary;
        final bool authorizationExpired = status.authorizationExpired;
        // 未配对/还没有摘要时不再整行藏掉：给一条「桌面未配对 · 去设置」占位，
        // 让「桌面硬件常驻在线」在界面上看得见，而不是一片空白。
        final bool unpaired =
            !authorizationExpired && (summary == null || summary.isEmpty);
        final AppLocalizations l10n = AppLocalizations.of(context)!;
        final String text = unpaired
            ? l10n.desktopUnpairedHint
            : authorizationExpired
            ? l10n.settingsGatewayAuthorizationExpired
            : status.stale
            ? '${l10n.settingsGatewayStatusStale} · $summary'
            : summary!;
        final Widget row = Row(
          mainAxisSize: MainAxisSize.min,
          children: <Widget>[
            Container(
              width: AppTokens.statusDotSize,
              height: AppTokens.statusDotSize,
              decoration: BoxDecoration(
                color: unpaired
                    ? AppTokens.textSecondary
                    : switch (status.health) {
                        DeviceGatewayHealth.online =>
                          AppTokens.success.withValues(alpha: 0.8),
                        DeviceGatewayHealth.warning => AppTokens.warning,
                        DeviceGatewayHealth.offline ||
                        DeviceGatewayHealth.unknown => AppTokens.textSecondary,
                      },
                shape: BoxShape.circle,
              ),
            ),
            const SizedBox(width: AppTokens.statusDotSize),
            Flexible(
              child: Text(
                text,
                maxLines: 1,
                overflow: TextOverflow.ellipsis,
                style: AppTokens.auxiliary.copyWith(
                  fontSize: AppTokens.annotationFontSize,
                  color: authorizationExpired
                      ? AppTokens.danger
                      : unpaired
                      ? AppTokens.textSecondary
                      : status.stale
                      ? AppTokens.warning
                      : AppTokens.textSecondary,
                ),
              ),
            ),
          ],
        );
        final VoidCallback? tap = onTap;
        if (tap == null) return row;
        return Semantics(
          button: true,
          label: text,
          child: GestureDetector(
            behavior: HitTestBehavior.opaque,
            onTap: tap,
            child: row,
          ),
        );
      },
    );
  }
}
