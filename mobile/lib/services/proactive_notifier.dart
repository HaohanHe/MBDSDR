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

  /// 应用启动时调用一次：若本次是从主动值守通知点击冷启动，触发内部 onTap。
  Future<void> handleLaunchTap();
}

/// 插件调用的最小宿主接口：便于测试注入替身；生产由 [_PluginHost] 包真实插件。
abstract class ProactiveNotificationHost {
  Future<bool?> initialize({
    required InitializationSettings settings,
    DidReceiveNotificationResponseCallback? onDidReceiveNotificationResponse,
  });
  Future<NotificationAppLaunchDetails?> getNotificationAppLaunchDetails();
  Future<bool?> requestPermission();
  Future<void> show({
    required int id,
    required String title,
    required String body,
    required NotificationDetails details,
  });
}

class _PluginHost implements ProactiveNotificationHost {
  _PluginHost(this._plugin);
  final FlutterLocalNotificationsPlugin _plugin;

  @override
  Future<bool?> initialize({
    required InitializationSettings settings,
    DidReceiveNotificationResponseCallback? onDidReceiveNotificationResponse,
  }) => _plugin.initialize(
    settings: settings,
    onDidReceiveNotificationResponse: onDidReceiveNotificationResponse,
  );

  @override
  Future<NotificationAppLaunchDetails?> getNotificationAppLaunchDetails() =>
      _plugin.getNotificationAppLaunchDetails();

  @override
  Future<bool?> requestPermission() {
    final AndroidFlutterLocalNotificationsPlugin? android = _plugin
        .resolvePlatformSpecificImplementation<
            AndroidFlutterLocalNotificationsPlugin>();
    if (android == null) return Future<bool?>.value(null);
    return android.requestNotificationsPermission();
  }

  @override
  Future<void> show({
    required int id,
    required String title,
    required String body,
    required NotificationDetails details,
  }) => _plugin.show(
    id: id,
    title: title,
    body: body,
    notificationDetails: details,
  );
}

/// 真机实现：flutter_local_notifications 23.x，独立渠道「主动值守」。
/// 初始化与 Android 13+ 通知权限延迟到第一次真正要提醒时。
class LocalProactiveNotifier implements ProactiveNotifier {
  LocalProactiveNotifier({
    FlutterLocalNotificationsPlugin? plugin,
    ProactiveNotificationHost? host,
    void Function()? onTap,
  }) : _host = host ?? _PluginHost(plugin ?? FlutterLocalNotificationsPlugin()),
       _onTap = onTap;

  /// 用户点通知时回调（外壳注入：切到 AI 值守页）。应用存活期间由
  /// onDidReceiveNotificationResponse 触发；进程被杀后由 [handleLaunchTap]
  /// 查询 launch details 触发。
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

  final ProactiveNotificationHost _host;
  bool _pluginReady = false;
  bool _permissionChecked = false;
  bool _available = false;

  Future<bool> _ensurePlugin() async {
    if (_pluginReady) return true;
    try {
      final bool? ok = await _host.initialize(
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
      _pluginReady = ok != false;
      return _pluginReady;
    } catch (_) {
      _pluginReady = false;
      return false;
    }
  }

  Future<bool> _ensureReady() async {
    if (_permissionChecked) return _available;
    _permissionChecked = true;
    if (!await _ensurePlugin()) {
      _available = false;
      return false;
    }
    try {
      final bool? granted = await _host.requestPermission();
      _available = granted ?? true;
      return _available;
    } catch (_) {
      _available = false;
      return false;
    }
  }

  /// 应用启动时调用一次：若本次是从主动值守通知点击冷启动，触发 [onTap]。
  /// 不在此处请求通知权限（避免启动即弹权限框）。
  @override
  Future<void> handleLaunchTap() async {
    if (!await _ensurePlugin()) return;
    try {
      final NotificationAppLaunchDetails? launch =
          await _host.getNotificationAppLaunchDetails();
      if (launch?.didNotificationLaunchApp ?? false) {
        _onTap?.call();
      }
    } catch (_) {
      // 查询失败按非通知启动处理。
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
      await _host.show(
        id: id,
        title: title,
        body: body,
        details: _details,
      );
      return true;
    } catch (_) {
      return false;
    }
  }
}
