import 'package:flutter_local_notifications/flutter_local_notifications.dart';
import 'package:timezone/data/latest.dart' as tzdata;
import 'package:timezone/timezone.dart' as tz;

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

  /// 预约一条未来提醒（应用关闭也由系统闹钟触发）；[at] 是绝对时刻。
  Future<bool> scheduleNextPass({
    required int id,
    required DateTime at,
    required String title,
    required String body,
  });

  /// 清除指定 id 的提醒与尚未触发的预约（过境已开始/数据不可用/离开窗口）。
  Future<void> cancel(int id);

  /// 应用回到前台：只查询系统通知开关（不再次弹授权框）；查到已开启时
  /// 解除首次被拒留下的不可用缓存，让下一次预约可以成功。
  Future<void> onAppResumed();
}

/// 真机实现：flutter_local_notifications 23.x。
///
/// 初始化与 Android 13+ 通知权限都延迟到第一次真正要提醒时，避免进页面
/// 就弹权限；失败后不再重试，按「系统通知不可用」处理。
class LocalPassAlertNotifier implements PassAlertNotifier {
  LocalPassAlertNotifier({
    FlutterLocalNotificationsPlugin? plugin,
    Future<bool?> Function()? notificationsEnabled,
  }) : _plugin = plugin ?? FlutterLocalNotificationsPlugin(),
       _notificationsEnabled = notificationsEnabled;

  static const String channelId = 'mbdsdr-passes';
  static const NotificationDetails _details = NotificationDetails(
    android: AndroidNotificationDetails(
      channelId,
      '过境提醒',
      channelDescription: '下一过境开始前的系统提醒',
      importance: Importance.high,
      priority: Priority.high,
      onlyAlertOnce: true,
    ),
  );

  final FlutterLocalNotificationsPlugin _plugin;
  final Future<bool?> Function()? _notificationsEnabled;
  bool _initialized = false;
  bool _available = false;
  static bool _timezoneReady = false;

  @override
  Future<void> onAppResumed() async {
    if (!_initialized || _available) return;
    try {
      final bool? enabled = _notificationsEnabled != null
          ? await _notificationsEnabled()
          : await _plugin
                .resolvePlatformSpecificImplementation<
                    AndroidFlutterLocalNotificationsPlugin>()
                ?.areNotificationsEnabled();
      if (enabled != null) _available = enabled;
    } catch (_) {
      // 查询失败保持不可用，不假装提醒会响。
    }
  }

  Future<bool> _ensureReady() async {
    if (_initialized) return _available;
    _initialized = true;
    try {
      final bool? ok = await _plugin.initialize(
        settings: const InitializationSettings(
          // 小图标必须透明底单色（系统按 alpha 着色）；用带底色的启动图标
          // 会在通知栏显示成一块白色实心方块。
          android: AndroidInitializationSettings('@drawable/ic_stat_pass'),
          iOS: DarwinInitializationSettings(
            requestAlertPermission: true,
            requestBadgePermission: true,
            requestSoundPermission: true,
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
        notificationDetails: _details,
      );
      return true;
    } catch (_) {
      return false;
    }
  }

  @override
  Future<bool> scheduleNextPass({
    required int id,
    required DateTime at,
    required String title,
    required String body,
  }) async {
    if (!await _ensureReady()) return false;
    try {
      if (!_timezoneReady) {
        tzdata.initializeTimeZones();
        _timezoneReady = true;
      }
      // 用绝对时刻换算到 tz.local（默认 UTC）；不按墙上时钟猜本地时区。
      final tz.TZDateTime scheduled =
          tz.TZDateTime.from(at.toUtc(), tz.local);
      await _plugin.zonedSchedule(
        id: id,
        title: title,
        body: body,
        scheduledDate: scheduled,
        notificationDetails: _details,
        // 非精确闹钟不需要 SCHEDULE_EXACT_ALARM；系统可能延迟数分钟，
        // 对 30 分钟窗口的提醒可接受，且不会因权限缺失静默失败。
        androidScheduleMode: AndroidScheduleMode.inexactAllowWhileIdle,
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
