import 'package:flutter/material.dart';
import 'package:provider/provider.dart';

import '../app/tokens.dart';
import '../l10n/gen/app_localizations.dart';
import '../services/device_gateway_status_controller.dart';

/// AppBar 内的桌面硬件状态行；与本机 rtl_tcp 状态行并列但数据源完全独立。
class DesktopHardwareStatusLine extends StatelessWidget {
  const DesktopHardwareStatusLine({super.key});

  @override
  Widget build(BuildContext context) {
    return Consumer<DeviceGatewayStatusController>(
      builder: (BuildContext context, DeviceGatewayStatusController status, _) {
        final String? summary = status.summary;
        final bool authorizationExpired = status.authorizationExpired;
        if (!authorizationExpired && (summary == null || summary.isEmpty)) {
          return const SizedBox.shrink();
        }
        final AppLocalizations l10n = AppLocalizations.of(context)!;
        final String text = authorizationExpired
            ? l10n.settingsGatewayAuthorizationExpired
            : status.stale
            ? '${l10n.settingsGatewayStatusStale} · $summary'
            : summary!;
        return Row(
          mainAxisSize: MainAxisSize.min,
          children: <Widget>[
            Container(
              width: AppTokens.statusDotSize,
              height: AppTokens.statusDotSize,
              decoration: BoxDecoration(
                color: switch (status.health) {
                  DeviceGatewayHealth.online => AppTokens.success.withValues(
                    alpha: 0.8,
                  ),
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
                      : status.stale
                      ? AppTokens.warning
                      : AppTokens.textSecondary,
                ),
              ),
            ),
          ],
        );
      },
    );
  }
}
