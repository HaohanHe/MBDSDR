// SPDX-License-Identifier: MIT
//
// NFC 碰一碰互联（手机侧服务）：读取/写入 NDEF 标签里的 MBDSDR 网关地址。
//
// URI 约定（与 android/.../NfcGatewayBridge.kt 对应）：
//   * `mbdsdr://gateway?host=10.0.0.5&port=8771` → 自动填网关地址与端口
//   * `mbdsdr://discover` → 直接触发局域网 UDP 发现
// 安全边界：标签只携带地址/端口（或 discover 开关），**不携带配对码/token**；
// 配对码仍由用户在电脑端查看后手动输入。无 NFC 硬件/未开启/超时/标签内容不符
// 都如实返回状态，不伪造成功。
library;

import 'dart:async';
import 'dart:convert';

import 'package:flutter/services.dart';

const String kNfcChannelName = 'mbdsdr/nfc';
const String kNfcGatewayScheme = 'mbdsdr';

/// 从 NFC 标签解析出的网关配置（host/port 或仅 discover 开关）。
class NfcGatewayConfig {
  const NfcGatewayConfig({
    required this.host,
    required this.port,
    this.name,
    this.discover = false,
  });

  final String host;
  final int port;
  final String? name;
  final bool discover;

  @override
  String toString() =>
      'NfcGatewayConfig(discover=$discover host=$host port=$port name=$name)';
}

/// 纯函数：解析标签原文（URI 或 JSON）；非网关地址/端口越界/坏格式返回 null。
NfcGatewayConfig? parseNfcGatewayUri(String raw) {
  final String s = raw.trim();
  if (s.isEmpty) return null;
  final String lower = s.toLowerCase();
  if (lower.startsWith('$kNfcGatewayScheme://')) {
    final Uri? uri = Uri.tryParse(s);
    if (uri == null) return null;
    final String action = uri.host.toLowerCase();
    if (action == 'discover') {
      return const NfcGatewayConfig(host: '', port: 0, discover: true);
    }
    if (action != 'gateway' && action != 'connect') return null;
    final String host = (uri.queryParameters['host'] ?? '').trim();
    final int? port = int.tryParse((uri.queryParameters['port'] ?? '').trim());
    if (!_validHost(host) || port == null || port < 1 || port > 65535) {
      return null;
    }
    final String? name = uri.queryParameters['name'];
    return NfcGatewayConfig(
      host: host,
      port: port,
      name: (name != null && name.trim().isNotEmpty) ? name.trim() : null,
    );
  }
  // 兼容纯 JSON 记录：{"host":"10.0.0.5","port":8771}
  if (s.startsWith('{')) {
    try {
      final Object? decoded = jsonDecode(s);
      if (decoded is! Map) return null;
      final String host = '${decoded['host'] ?? ''}'.trim();
      final int? port = int.tryParse('${decoded['port'] ?? ''}'.trim());
      if (!_validHost(host) || port == null || port < 1 || port > 65535) {
        return null;
      }
      return NfcGatewayConfig(host: host, port: port);
    } catch (_) {
      return null;
    }
  }
  return null;
}

bool _validHost(String host) {
  if (host.isEmpty || host.length > 253) return false;
  return RegExp(r'^[A-Za-z0-9._-]+$').hasMatch(host);
}

/// 构造写入标签的 URI（不含配对码/token）。
String buildNfcGatewayUri({required String host, required int port}) {
  final String h = Uri.encodeQueryComponent(host.trim());
  return '$kNfcGatewayScheme://gateway?host=$h&port=$port';
}

/// 一次 NFC 操作的结果：status ∈ unavailable/disabled/timeout/cancelled/
/// read/empty/written/write_failed。
class NfcConnectResult {
  const NfcConnectResult({required this.status, this.text, this.uri});

  final String status;
  final String? text;
  final String? uri;

  bool get ok => status == 'read' || status == 'written';

  @override
  String toString() => 'NfcConnectResult($status, text=$text, uri=$uri)';
}

/// MethodChannel 封装（可被测试子类覆盖；默认走真实 `mbdsdr/nfc` 通道）。
class NfcGatewayService {
  const NfcGatewayService({MethodChannel channel = const MethodChannel(kNfcChannelName)})
    : _channel = channel;

  final MethodChannel _channel;

  Future<bool> isAvailable() async {
    try {
      return await _channel.invokeMethod<bool>('isAvailable') ?? false;
    } on MissingPluginException {
      return false;
    } on PlatformException {
      return false;
    }
  }

  Future<NfcConnectResult> read({
    Duration timeout = const Duration(seconds: 30),
  }) async {
    return _invoke('startRead', <String, Object?>{
      'timeoutMs': timeout.inMilliseconds,
    });
  }

  Future<NfcConnectResult> write(
    String uri, {
    Duration timeout = const Duration(seconds: 30),
  }) async {
    return _invoke('startWrite', <String, Object?>{
      'uri': uri,
      'timeoutMs': timeout.inMilliseconds,
    });
  }

  Future<void> cancel() async {
    try {
      await _channel.invokeMethod<void>('cancel');
    } catch (_) {
      // 取消失败不影响界面状态。
    }
  }

  Future<NfcConnectResult> _invoke(
    String method,
    Map<String, Object?> args,
  ) async {
    try {
      final Map<Object?, Object?>? raw = await _channel.invokeMapMethod<
        Object?,
        Object?
      >(method, args);
      if (raw == null) {
        return const NfcConnectResult(status: 'cancelled');
      }
      return NfcConnectResult(
        status: '${raw['status'] ?? 'cancelled'}',
        text: raw['text'] is String ? raw['text'] as String : null,
        uri: raw['uri'] is String ? raw['uri'] as String : null,
      );
    } on MissingPluginException {
      return const NfcConnectResult(status: 'unavailable');
    } on PlatformException {
      return const NfcConnectResult(status: 'error');
    }
  }
}
