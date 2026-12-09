import 'package:flutter_local_notifications/flutter_local_notifications.dart';

/// 系统级过境提醒。
///
/// 只负责「把一条过境提醒交给系统通知」；是否该提醒、文案与去重由调用方
/// （远程天空页）决定。权限被拒、平台不支持或插件调用异常时返回 false，
/// 不假装提醒成功——页面仍保留应用内倒计时。
abstract class PassAlertNotifier {
  /// 显示/更新一条过境提醒；返回 true 表示系统通知确实可用并已提交。
  Future<bool> showNextPass({
    required int id,
    required String title,
    required String body,
  });

  /// 清除指定 id 的提醒（过境已开始/数据不可用/离开窗口）。
  Future<void> cancel(int id);
}

/// 真机实现：flutter_local_notifications 23.x。
///
/// 初始化与 Android 13+ 通知权限都延迟到第一次真正要提醒时，避免进页面
/// 就弹权限；失败后不再重试，按「系统通知不可用」处理。
class LocalPassAlertNotifier implements PassAlertNotifier {
  LocalPassAlertNotifier({FlutterLocalNotificationsPlugin? plugin})
      : _plugin = plugin ?? FlutterLocalNotificationsPlugin();

  static const String channelId = 'mbdsdr-passes';

  final FlutterLocalNotificationsPlugin _plugin;
  bool _initialized = false;
  bool _available = false;

  Future<bool> _ensureReady() async {
    if (_initialized) return _available;
    _initialized = true;
    try {
      final bool? ok = await _plugin.initialize(
        settings: const InitializationSettings(
          android: AndroidInitializationSettings('@drawable/ic_launcher'),
          iOS: DarwinInitializationSettings(
            requestAlertPermission: false,
            requestBadgePermission: false,
            requestSoundPermission: false,
          ),
        ),
      );
      if (ok == false) {
        _available = false;
        return false;
      }
      final bool? granted = await _plugin
          .resolvePlatformSpecificImplementation<
              AndroidFlutterLocalNotificationsPlugin>()
          ?.requestNotificationsPermission();
      // 非 Android 平台没有该实现：交给系统权限设置，先按可用尝试。
      _available = granted ?? true;
      return _available;
    } catch (_) {
      _available = false;
      return false;
    }
  }

  @override
  Future<bool> showNextPass({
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
        notificationDetails: const NotificationDetails(
          android: AndroidNotificationDetails(
            channelId,
            '过境提醒',
            channelDescription: '下一过境开始前的系统提醒',
            importance: Importance.high,
            priority: Priority.high,
            onlyAlertOnce: true,
          ),
        ),
      );
      return true;
    } catch (_) {
      return false;
    }
  }

  @override
  Future<void> cancel(int id) async {
    try {
      await _plugin.cancel(id: id);
    } catch (_) {
      // 取消失败不影响页面；下一次 show 会覆盖同一 id。
    }
  }
}
