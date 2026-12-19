// 主动值守通知封装：通知点击回调与冷启动 launch details 判定（注入假宿主，不碰平台通道）。
import 'package:flutter_local_notifications/flutter_local_notifications.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:mbdsdr_mobile/services/proactive_notifier.dart';

class _FakeHost
    implements ProactiveNotificationHost, ProactiveNotificationPermissionProbe {
  DidReceiveNotificationResponseCallback? onResponse;
  bool launchFromNotification = false;
  int initCalls = 0;
  int launchDetailCalls = 0;
  int permissionCalls = 0;
  int enabledCalls = 0;
  bool permissionGranted = true;
  bool? notificationsEnabledValue = true;
  final List<String> shownTitles = <String>[];
  final List<int> cancelledIds = <int>[];

  @override
  Future<bool?> initialize({
    required InitializationSettings settings,
    DidReceiveNotificationResponseCallback? onDidReceiveNotificationResponse,
  }) async {
    initCalls += 1;
    onResponse = onDidReceiveNotificationResponse;
    return true;
  }

  @override
  Future<NotificationAppLaunchDetails?> getNotificationAppLaunchDetails() async {
    launchDetailCalls += 1;
    return NotificationAppLaunchDetails(launchFromNotification);
  }

  @override
  Future<bool?> requestPermission() async {
    permissionCalls += 1;
    return permissionGranted;
  }

  @override
  Future<bool?> areNotificationsEnabled() async {
    enabledCalls += 1;
    return notificationsEnabledValue;
  }

  @override
  Future<void> show({
    required int id,
    required String title,
    required String body,
    required NotificationDetails details,
  }) async {
    shownTitles.add(title);
  }

  @override
  Future<void> cancel({required int id}) async {
    cancelledIds.add(id);
  }
}

void main() {
  test('通知点击回调触发 onTap；handleLaunchTap 不请求通知权限', () async {
    final host = _FakeHost();
    var taps = 0;
    final notifier = LocalProactiveNotifier(host: host, onTap: () => taps++);
    await notifier.handleLaunchTap(); // 初始化宿主（非通知启动）
    expect(host.initCalls, 1);
    expect(host.permissionCalls, 0);
    expect(taps, 0);
    host.onResponse!(
      const NotificationResponse(
        notificationResponseType: NotificationResponseType.selectedNotification,
      ),
    );
    expect(taps, 1);
  });

  test('进程被杀后从通知冷启动：handleLaunchTap 触发 onTap 且不重复初始化', () async {
    final host = _FakeHost()..launchFromNotification = true;
    var taps = 0;
    final notifier = LocalProactiveNotifier(host: host, onTap: () => taps++);
    await notifier.handleLaunchTap();
    expect(taps, 1);
    expect(host.initCalls, 1);
    expect(host.permissionCalls, 0);
    await notifier.handleLaunchTap();
    expect(host.initCalls, 1);
    expect(host.launchDetailCalls, 2);
  });

  test('非通知启动：handleLaunchTap 不触发 onTap', () async {
    final host = _FakeHost();
    var taps = 0;
    final notifier = LocalProactiveNotifier(host: host, onTap: () => taps++);
    await notifier.handleLaunchTap();
    expect(taps, 0);
  });

  test('首次权限被拒后，在系统设置打开通知并回前台可恢复，且不重复请求权限', () async {
    final host = _FakeHost()
      ..permissionGranted = false
      ..notificationsEnabledValue = false;
    final notifier = LocalProactiveNotifier(host: host);
    expect(
      await notifier.show(id: 1, title: 't', body: 'b'),
      isFalse,
    );
    expect(host.permissionCalls, 1);
    expect(host.shownTitles, isEmpty);

    // 用户去系统设置打开了通知开关后回到应用：只查询不再次弹授权框。
    host.notificationsEnabledValue = true;
    await notifier.onAppResumed();
    expect(host.enabledCalls, 1);
    expect(host.permissionCalls, 1);
    expect(
      await notifier.show(id: 1, title: 't2', body: 'b2'),
      isTrue,
    );
    expect(host.permissionCalls, 1, reason: '回前台复检不得再次触发授权请求');
    expect(host.shownTitles, ['t2']);
  });
}
