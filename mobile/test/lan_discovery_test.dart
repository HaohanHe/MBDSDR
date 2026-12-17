// 局域网无感发现（手机侧）：解析函数 + 真实回环 UDP 收发（无外网）。
import 'dart:async';
import 'dart:convert';
import 'dart:io';

import 'package:flutter_test/flutter_test.dart';
import 'package:mbdsdr_mobile/services/lan_discovery.dart';

void main() {
  test('parseDiscoveryReply：只认 mbdsdr-gateway，端口越界/坏 JSON 返回 null', () {
    final DiscoveredDesktop? ok = parseDiscoveryReply(
      '{"service":"mbdsdr-gateway","version":1,"name":"书房电脑","http_port":8771,"pair_path":"/pair"}',
      '192.168.1.77',
    );
    expect(ok, isNotNull);
    expect(ok!.host, '192.168.1.77');
    expect(ok.port, 8771);
    expect(ok.name, '书房电脑');

    expect(parseDiscoveryReply('not json', '1.2.3.4'), isNull);
    expect(
      parseDiscoveryReply('{"service":"other","http_port":8771}', '1.2.3.4'),
      isNull,
    );
    expect(
      parseDiscoveryReply('{"service":"mbdsdr-gateway","http_port":70000}', '1.2.3.4'),
      isNull,
    );
    expect(
      parseDiscoveryReply('{"service":"mbdsdr-gateway","http_port":8771}', ''),
      isNull,
    );
    // 名称缺失回落默认值；不含任何配对码字段。
    final DiscoveredDesktop? unnamed = parseDiscoveryReply(
      '{"service":"mbdsdr-gateway","http_port":"8771"}',
      '10.0.0.2',
    );
    expect(unnamed!.name, 'MBDSDR Desktop');
  });

  test('真实 UDP 回环：发现同一端口上的网关应答器，忽略错误服务', () async {
    final RawDatagramSocket server = await RawDatagramSocket.bind(
      InternetAddress.loopbackIPv4,
      0,
    );
    final int serverPort = server.port;
    final StreamSubscription<RawSocketEvent> sub = server.listen((RawSocketEvent e) {
      if (e != RawSocketEvent.read) return;
      Datagram? d;
      while ((d = server.receive()) != null) {
        final String text = utf8.decode(d!.data, allowMalformed: true);
        if (text.trim() != kLanDiscoveryProbe) continue;
        final List<int> reply = utf8.encode(
          jsonEncode(<String, dynamic>{
            'service': kLanDiscoveryService,
            'version': 1,
            'name': 'MBDSDR Desktop',
            'http_port': 8771,
            'pair_path': '/pair',
          }),
        );
        server.send(reply, d.address, d.port);
        // 再发一条别的服务，客户端必须忽略。
        server.send(
          utf8.encode('{"service":"other-service","http_port":9999}'),
          d.address,
          d.port,
        );
      }
    });
    try {
      final List<DiscoveredDesktop> found = await LanDesktopDiscovery(
        probePort: serverPort,
        timeout: const Duration(milliseconds: 500),
        targets: <InternetAddress>[InternetAddress.loopbackIPv4],
        bindAddress: InternetAddress.loopbackIPv4,
      ).discover();
      expect(found.length, 1);
      expect(found.first.host, '127.0.0.1');
      expect(found.first.port, 8771);
      expect(found.first.name, 'MBDSDR Desktop');
    } finally {
      await sub.cancel();
      server.close();
    }
  });
}
