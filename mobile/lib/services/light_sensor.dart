// SPDX-License-Identifier: MIT
//
// 环境光传感器（EventChannel `mbdsdr/light`）：lux 流，仅用于星图「夜间模式」
// 亮度自适应。无光线传感器/未开启时流报错或静默，界面保持正常亮度，不伪造读数。
library;

import 'dart:async';
import 'dart:io' show Platform;

import 'package:flutter/foundation.dart' show kIsWeb;
import 'package:flutter/services.dart';

const String kLightChannelName = 'mbdsdr/light';

/// 自动化测试环境（flutter test）不自动订阅真实平台通道，避免无插件宿主
/// 在 EventChannel.onListen 抛出 MissingPluginException；测试须注入假服务。
final bool kLightSensorAutoStart =
    kIsWeb || !Platform.environment.containsKey('FLUTTER_TEST');

class LightSensorService {
  const LightSensorService({
    EventChannel channel = const EventChannel(kLightChannelName),
  }) : _channel = channel;

  final EventChannel _channel;

  /// 环境光照度（lux）流；错误由调用方通过 onError 处理。
  Stream<double> lux() {
    return _channel.receiveBroadcastStream().map((Object? e) {
      if (e is num) return e.toDouble();
      throw StateError('bad lux payload');
    });
  }
}
