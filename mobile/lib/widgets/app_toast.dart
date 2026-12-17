import 'package:flutter/material.dart';

import '../app/tokens.dart';

/// 统一的底部提示条（SnackBar）：成功用中性底，错误用危险色底。
///
/// 从设置页私有 `_toast` 抽出，供各页共用同一套样式与时长口径；
/// `maybeOf` 为空（无 Scaffold 祖先）时安全忽略，不抛错。
class AppToast {
  static void show(
    BuildContext context,
    String message, {
    bool error = false,
    Duration? duration,
  }) {
    showOn(
      ScaffoldMessenger.maybeOf(context),
      message,
      error: error,
      duration: duration,
    );
  }

  /// 异步流程里 context 可能已卸载时，用 await 之前捕获的 messenger。
  static void showOn(
    ScaffoldMessengerState? messenger,
    String message, {
    bool error = false,
    Duration? duration,
  }) {
    if (messenger == null) return;
    messenger.showSnackBar(
      SnackBar(
        content: Text(message),
        backgroundColor: error ? AppTokens.danger : AppTokens.bgBar,
        behavior: SnackBarBehavior.floating,
        duration: duration ?? const Duration(milliseconds: 4000),
      ),
    );
  }
}
