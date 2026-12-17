// SPDX-License-Identifier: MIT
//
// 主动值守系统通知：把本地值守新出现的建议以系统通知呈现。
// 只负责「把一条通知交给系统」；是否该提醒、文案与去重由调用方
// （HomeShell）决定。权限被拒/插件不可用时返回 false，绝不假装提醒成功。
library;

import 'package:flutter_local_notifications/flutter_local_notifications.dart';

abstract class ProactiveNotifier {
  /// 显示/更新一条主动值守通知；true 表示系统通知可用并已提交。
  Future<bool> show({
    required int id,
    required String title,
    required String body,
  });
}

/// 真机实现：flutter_local_notifications 23.x，独立渠道「主动值守」。
/// 初始化与 Android 13+ 通知权限延迟到第一次真正要提醒时。
class LocalProactiveNotifier implements ProactiveNotifier {
  LocalProactiveNotifier({
    FlutterLocalNotificationsPlugin? plugin,
    void Function()? onTap,
  }) : _plugin = plugin ?? FlutterLocalNotificationsPlugin(),
       _onTap = onTap;

  /// 用户点通知时回调（外壳注入：切到 AI 值守页）。仅应用存活期间有效；
  /// 被杀进程后从通知冷启动仍走默认入口（未做 launch details 深链）。
  final void Function()? _onTap;

  static const String channelId = 'mbdsdr-agent';
  static const NotificationDetails _details = NotificationDetails(
    android: AndroidNotificationDetails(
      channelId,
      '主动值守',
      channelDescription: '本地值守检测到需要你处理的情况时提醒',
      importance: Importance.high,
      priority: Priority.high,
      onlyAlertOnce: true,
    ),
  );

  final FlutterLocalNotificationsPlugin _plugin;
  bool _initialized = false;
  bool _available = false;

  Future<bool> _ensureReady() async {
    if (_initialized) return _available;
    _initialized = true;
    try {
      final bool? ok = await _plugin.initialize(
        settings: const InitializationSettings(
          android: AndroidInitializationSettings('@drawable/ic_stat_pass'),
          iOS: DarwinInitializationSettings(
            requestAlertPermission: true,
            requestBadgePermission: true,
            requestSoundPermission: true,
          ),
        ),
        onDidReceiveNotificationResponse: (NotificationResponse response) {
          _onTap?.call();
        },
      );
      if (ok == false) {
        _available = false;
        return false;
      }
      final bool? granted = await _plugin
          .resolvePlatformSpecificImplementation<
              AndroidFlutterLocalNotificationsPlugin>()
          ?.requestNotificationsPermission();
      _available = granted ?? true;
      return _available;
    } catch (_) {
      _available = false;
      return false;
    }
  }

  @override
  Future<bool> show({
    required int id,
    required String title,
    required String body,
  }) async {
    if (!await _ensureReady()) return false;
    try {
      await _plugin.show(
        id: id,
        title: title,
        body: body,
        notificationDetails: _details,
      );
      return true;
    } catch (_) {
      return false;
    }
  }
}
