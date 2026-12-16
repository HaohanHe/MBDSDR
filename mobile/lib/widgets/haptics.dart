import 'package:flutter/services.dart';

/// 关键动作的轻触觉反馈（此前全 app 零触觉）。
///
/// 口径：配对成功 / 连接成功用 [success]（mediumImpact）；
/// 录音起停用 [recordToggle]（lightImpact，低频振动不打扰）；
/// 系统过境提醒在页内同步提示时用 [passAlert]。
/// 失败/不可用平台由系统静默忽略，调用方不必 await。
class AppHaptics {
  const AppHaptics._();

  static Future<void> light() => HapticFeedback.lightImpact();

  static Future<void> medium() => HapticFeedback.mediumImpact();

  static Future<void> success() => HapticFeedback.mediumImpact();

  static Future<void> recordToggle() => HapticFeedback.lightImpact();

  static Future<void> passAlert() => HapticFeedback.mediumImpact();
}
