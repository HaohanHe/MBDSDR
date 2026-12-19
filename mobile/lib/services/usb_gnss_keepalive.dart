import 'dart:async';

import 'package:flutter/foundation.dart';
import 'package:flutter/services.dart';

import '../gnss/usb_gnss_controller.dart';

/// USB GNSS 后台守护（Android 前台服务）的 Dart 侧桥。
///
/// USB GNSS 曾经连上后开启：应用退到后台仍保持串口读取与自动重连。原生端
/// 无实现（非 Android / 测试环境）时静默降级，不影响 GNSS 读取本身。
class UsbGnssKeepAlive {
  UsbGnssKeepAlive({Future<bool?> Function(String method)? invoke})
      : _invoke = invoke ?? _channelInvoke;

  static const MethodChannel _channel = MethodChannel('mbdsdr/gnss_keepalive');

  final Future<bool?> Function(String method) _invoke;
  bool? _wanted;
  bool _nativeStarted = false;
  bool _unavailable = false;
  bool _everActive = false;

  /// 哪些状态代表「USB GNSS 正在工作或正在自动重连」。
  bool shouldRun(UsbGnssStatus status) =>
      status == UsbGnssStatus.connected ||
      status == UsbGnssStatus.readFailed ||
      status == UsbGnssStatus.reconnecting;

  static Future<bool?> _channelInvoke(String method) =>
      _channel.invokeMethod<bool>(method);

  /// 同步原生前台服务开关；重复同态不重复调用原生方法。
  Future<void> sync(bool active) async {
    if (_unavailable || _wanted == active) return;
    _wanted = active;
    if (!active && !_nativeStarted) return;
    try {
      await _invoke(active ? 'start' : 'stop');
      _nativeStarted = active;
    } on MissingPluginException {
      _unavailable = true;
    } catch (e) {
      debugPrint('UsbGnssKeepAlive: $e');
      _wanted = null; // 允许下一次状态变化时重试
    }
  }

  /// 绑定控制器：首次进入 connected/readFailed/reconnecting 后常驻守护
  /// （设备拔出后在后台继续扫描重连，不因暂时 noDevice 停掉服务）。
  void attach(UsbGnssController controller) {
    void update() {
      if (shouldRun(controller.status)) _everActive = true;
      unawaited(sync(_everActive));
    }

    update();
    controller.addListener(update);
  }
}
