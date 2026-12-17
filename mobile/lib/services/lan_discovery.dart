// SPDX-License-Identifier: MIT
//
// 局域网无感发现（手机侧）：UDP 广播探针找同一 Wi-Fi 下已启动「多设备网关」的电脑。
//
// 协议（与 mbdsdr_ai/lan_discovery.py 对应）：
//   * 手机 → 255.255.255.255:8772  文本 `MBDSDR_DISCOVER_V1`
//   * 电脑 → 手机 JSON {"service":"mbdsdr-gateway","version":1,"name":...,"http_port":8771,"pair_path":"/pair"}
// 诚实与安全：应答里没有配对码/token（配对仍由用户在电脑端看 6 位码输入）；
// 超时/无网卡/无应答返回空列表，不伪造设备。
library;

import 'dart:async';
import 'dart:convert';
import 'dart:io';

const String kLanDiscoveryProbe = 'MBDSDR_DISCOVER_V1';
const int kLanDiscoveryPort = 8772;
const String kLanDiscoveryService = 'mbdsdr-gateway';

/// 发现到的一台桌面（仅地址/端口/友好名）。
class DiscoveredDesktop {
  const DiscoveredDesktop({
    required this.host,
    required this.port,
    required this.name,
  });

  final String host;
  final int port;
  final String name;

  @override
  String toString() => 'DiscoveredDesktop($name $host:$port)';
}

/// 纯函数：解析一条发现应答；非本服务/坏 JSON/端口越界返回 null。
DiscoveredDesktop? parseDiscoveryReply(String data, String fromHost) {
  try {
    final Object? decoded = jsonDecode(data);
    if (decoded is! Map) return null;
    if (decoded['service'] != kLanDiscoveryService) return null;
    final Object? rawPort = decoded['http_port'];
    final int? port = rawPort is int
        ? rawPort
        : (rawPort is num ? rawPort.toInt() : int.tryParse('$rawPort'));
    if (port == null || port < 1 || port > 65535) return null;
    final String host = fromHost.trim();
    if (host.isEmpty) return null;
    final String name = (decoded['name'] is String &&
            (decoded['name'] as String).trim().isNotEmpty)
        ? (decoded['name'] as String).trim()
        : 'MBDSDR Desktop';
    return DiscoveredDesktop(host: host, port: port, name: name);
  } catch (_) {
    return null;
  }
}

/// UDP 发现器：可注入目标地址/端口/超时（测试用回环），默认全网段广播。
class LanDesktopDiscovery {
  LanDesktopDiscovery({
    this.probePort = kLanDiscoveryPort,
    this.timeout = const Duration(milliseconds: 2200),
    List<InternetAddress>? targets,
    InternetAddress? bindAddress,
    this.bindPort = 0,
  }) : targets = targets ?? const <InternetAddress>[],
       _bindAddress = bindAddress;

  final int probePort;
  final Duration timeout;
  final List<InternetAddress> targets;
  final InternetAddress? _bindAddress;
  final int bindPort;

  Future<List<DiscoveredDesktop>> discover() async {
    RawDatagramSocket? socket;
    try {
      socket = await RawDatagramSocket.bind(
        _bindAddress ?? InternetAddress.anyIPv4,
        bindPort,
      );
      try {
        socket.broadcastEnabled = true;
      } catch (_) {}
      final Map<String, DiscoveredDesktop> seen = <String, DiscoveredDesktop>{};
      final StreamSubscription<RawSocketEvent> sub = socket.listen((
        RawSocketEvent event,
      ) {
        if (event != RawSocketEvent.read) return;
        Datagram? d;
        while ((d = socket!.receive()) != null) {
          final String text = utf8.decode(d!.data, allowMalformed: true);
          final DiscoveredDesktop? item = parseDiscoveryReply(
            text,
            d.address.address,
          );
          if (item != null) {
            seen['${item.host}:${item.port}'] = item;
          }
        }
      });
      final List<int> payload = utf8.encode(kLanDiscoveryProbe);
      final List<InternetAddress> sendTo = targets.isNotEmpty
          ? targets
          : <InternetAddress>[InternetAddress('255.255.255.255')];
      for (final InternetAddress t in sendTo) {
        try {
          socket.send(payload, t, probePort);
        } catch (_) {
          // 某个目标不可达不影响其它目标。
        }
      }
      await Future<void>.delayed(timeout);
      await sub.cancel();
      return seen.values.toList(growable: false);
    } catch (_) {
      return const <DiscoveredDesktop>[];
    } finally {
      socket?.close();
    }
  }
}
