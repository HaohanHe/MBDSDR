// SPDX-License-Identifier: MIT
//
// 环境光传感器（EventChannel `mbdsdr/light`）：lux 流，仅用于星图「夜间模式」
// 亮度自适应。无光线传感器/未开启时流报错或静默，界面保持正常亮度，不伪造读数。
library;

import 'dart:async';

import 'package:flutter/services.dart';

const String kLightChannelName = 'mbdsdr/light';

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
