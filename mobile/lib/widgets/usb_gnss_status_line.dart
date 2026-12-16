import 'package:flutter/material.dart';

import '../app/tokens.dart';
import '../gnss/usb_gnss_controller.dart';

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
        final fix = source.fix;
        final (
          String text,
          Color color,
          IconData icon,
        ) = switch (source.status) {
          UsbGnssStatus.unsupported => (
            '当前平台不支持外接 USB GNSS',
            AppTokens.textSecondary,
            Icons.usb_off,
          ),
          UsbGnssStatus.noDevice => (
            '未检测到 USB GNSS',
            AppTokens.textSecondary,
            Icons.usb,
          ),
          UsbGnssStatus.waitingPermission => (
            'USB GNSS 等待授权',
            AppTokens.warning,
            Icons.usb,
          ),
          UsbGnssStatus.permissionDenied => (
            'USB GNSS 授权被拒 · 请重新插拔或重启',
            AppTokens.warning,
            Icons.usb_off,
          ),
          UsbGnssStatus.connected => (
            fix.hasFix ? 'USB GNSS 已定位' : 'USB GNSS 已连接 · 等待定位',
            fix.hasFix ? AppTokens.success : AppTokens.textSecondary,
            Icons.gps_fixed,
          ),
          UsbGnssStatus.readFailed => (
            'USB GNSS 读失败 · 重连中',
            AppTokens.warning,
            Icons.gps_off,
          ),
          UsbGnssStatus.reconnecting => (
            'USB GNSS 重连中',
            AppTokens.warning,
            Icons.gps_not_fixed,
          ),
          UsbGnssStatus.stopping => (
            'USB GNSS 正在释放串口',
            AppTokens.warning,
            Icons.usb_off,
          ),
          UsbGnssStatus.stopFailed => (
            'USB GNSS 关闭失败 · 硬件未确认释放',
            AppTokens.warning,
            Icons.usb_off,
          ),
          UsbGnssStatus.stopped => (
            'USB GNSS 已停止',
            AppTokens.textSecondary,
            Icons.usb_off,
          ),
          UsbGnssStatus.idle => (
            'USB GNSS 未启动',
            AppTokens.textSecondary,
            Icons.usb,
          ),
        };
        final details = <String>[
          if (source.error != null && source.error!.isNotEmpty) source.error!,
          if (source.session?.limitation != null) source.session!.limitation!,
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
