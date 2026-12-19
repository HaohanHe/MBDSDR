import 'package:flutter/material.dart';

import '../app/tokens.dart';
import '../gnss/usb_gnss_controller.dart';
import '../l10n/gen/app_localizations.dart';

/// 外接 USB GNSS 的安静状态行；只显示链路/定位状态，不显示坐标。
class UsbGnssStatusLine extends StatefulWidget {
  const UsbGnssStatusLine({required this.controller, super.key});

  final UsbGnssController? controller;

  @override
  State<UsbGnssStatusLine> createState() => _UsbGnssStatusLineState();
}

class _UsbGnssStatusLineState extends State<UsbGnssStatusLine> {
  bool _expanded = false;

  @override
  Widget build(BuildContext context) {
    final source = widget.controller;
    if (source == null) return const SizedBox.shrink();
    return AnimatedBuilder(
      animation: source,
      builder: (BuildContext context, Widget? child) {
        final AppLocalizations? l10n = AppLocalizations.of(context);
        final fix = source.fix;
        final (
          String text,
          Color color,
          IconData icon,
        ) = switch (source.status) {
          UsbGnssStatus.unsupported => (
            l10n?.usbGnssUnsupported ?? '当前平台不支持外接 USB GNSS',
            AppTokens.textSecondary,
            Icons.usb_off,
          ),
          UsbGnssStatus.noDevice => (
            l10n?.usbGnssNoDevice ?? '未检测到 USB GNSS',
            AppTokens.textSecondary,
            Icons.usb,
          ),
          UsbGnssStatus.waitingPermission => (
            l10n?.usbGnssWaitingPermission ?? 'USB GNSS 等待授权',
            AppTokens.warning,
            Icons.usb,
          ),
          UsbGnssStatus.permissionDenied => (
            l10n?.usbGnssPermissionDenied ?? 'USB GNSS 授权被拒 · 去系统设置允许后返回，或重新插拔',
            AppTokens.warning,
            Icons.usb_off,
          ),
          UsbGnssStatus.connected => (
            // 「已连接」有三种：刚上电在搜星（可能等几十秒）、口开着却一字节
            // 都没来（接错口/模块不输出 NMEA）、以及会话中数据中断（线松动/
            // 模块停推）。后两种要动手，不能混成「等待定位」。
            source.noDataReason != null
                ? (l10n?.usbGnssConnectedNoData ??
                      'USB GNSS 已连接 · 串口开着但没数据')
                : source.dataStalled
                      ? (l10n?.usbGnssDataStalled ?? 'USB GNSS 已连接 · 数据中断')
                      : (fix.hasFix
                            ? (l10n?.usbGnssFix ?? 'USB GNSS 已定位')
                            : (l10n?.usbGnssConnectedWaitingFix ??
                                  'USB GNSS 已连接 · 等待定位')),
            (source.noDataReason != null || source.dataStalled)
                ? AppTokens.warning
                : (fix.hasFix ? AppTokens.success : AppTokens.textSecondary),
            (source.noDataReason != null || source.dataStalled)
                ? Icons.gps_off
                : (fix.hasFix ? Icons.gps_fixed : Icons.gps_not_fixed),
          ),
          UsbGnssStatus.readFailed => (
            l10n?.usbGnssReadFailedReconnecting ?? 'USB GNSS 读失败 · 重连中',
            AppTokens.warning,
            Icons.gps_off,
          ),
          UsbGnssStatus.reconnecting => (
            l10n?.usbGnssReconnecting ?? 'USB GNSS 重连中',
            AppTokens.warning,
            Icons.gps_not_fixed,
          ),
          UsbGnssStatus.stopping => (
            l10n?.usbGnssStopping ?? 'USB GNSS 正在释放串口',
            AppTokens.warning,
            Icons.usb_off,
          ),
          UsbGnssStatus.stopFailed => (
            l10n?.usbGnssStopFailed ?? 'USB GNSS 关闭失败 · 硬件未确认释放',
            AppTokens.warning,
            Icons.usb_off,
          ),
          UsbGnssStatus.stopped => (
            l10n?.usbGnssStopped ?? 'USB GNSS 已停止',
            AppTokens.textSecondary,
            Icons.usb_off,
          ),
          UsbGnssStatus.idle => (
            l10n?.usbGnssIdle ?? 'USB GNSS 未启动',
            AppTokens.textSecondary,
            Icons.usb,
          ),
        };
        final details = <String>[
          if (source.error != null && source.error!.isNotEmpty)
            l10n?.usbGnssErrorDetail ?? source.error!,
          if (source.noDataReason != null)
            l10n?.usbGnssNoDataDetail ?? source.noDataReason!,
          if (source.stallReason != null)
            l10n?.usbGnssStallDetail ?? source.stallReason!,
          if (source.session?.limitation != null)
            l10n?.usbGnssLimitationDetail ?? source.session!.limitation!,
        ].join('\n');
        // 错误详情不能只藏在 Tooltip 里（手机长按难发现）：点一下展开/收起。
        final hasDetails = details.isNotEmpty;
        return Tooltip(
          message: hasDetails ? '$text\n$details' : text,
          child: InkWell(
            onTap: hasDetails
                ? () => setState(() => _expanded = !_expanded)
                : null,
            child: Column(
              mainAxisSize: MainAxisSize.min,
              crossAxisAlignment: CrossAxisAlignment.start,
              children: <Widget>[
                Row(
                  mainAxisSize: MainAxisSize.min,
                  children: <Widget>[
                    Icon(
                      icon,
                      size: AppTokens.annotationFontSize,
                      color: color,
                    ),
                    const SizedBox(width: AppTokens.spacingS),
                    Flexible(
                      child: Text(
                        text,
                        maxLines: 1,
                        overflow: TextOverflow.ellipsis,
                        style: AppTokens.auxiliary.copyWith(
                          fontSize: AppTokens.annotationFontSize,
                          color: color,
                        ),
                      ),
                    ),
                  ],
                ),
                // 授权被拒：应用内直接「重试」（等同从系统设置返回前台），
                // 用户在设置里打开权限后无需重新插拔即可重连；仍无权限会重新置位。
                if (source.status == UsbGnssStatus.permissionDenied)
                  TextButton(
                    onPressed: source.onAppResumed,
                    style: TextButton.styleFrom(
                      minimumSize: const Size(0, AppTokens.touchMin),
                      padding: const EdgeInsets.symmetric(
                        horizontal: AppTokens.spacingS,
                      ),
                    ),
                    child: Text(
                      l10n?.emptyRetry ?? '重试',
                      style: AppTokens.auxiliary.copyWith(
                        fontSize: AppTokens.annotationFontSize,
                      ),
                    ),
                  ),
                if (_expanded && hasDetails)
                  Text(
                    details,
                    style: AppTokens.auxiliary.copyWith(
                      fontSize: AppTokens.annotationFontSize,
                      color: AppTokens.textSecondary,
                    ),
                  ),
              ],
            ),
          ),
        );
      },
    );
  }
}
