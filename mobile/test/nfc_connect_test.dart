// NFC 碰一碰互联：URI/JSON 解析纯函数 + MethodChannel 封装（mock 通道，离线）。
import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:mbdsdr_mobile/services/nfc_connect.dart';

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();

  group('parseNfcGatewayUri', () {
    test('标准网关 URI：解析 host/port/name', () {
      final NfcGatewayConfig? c = parseNfcGatewayUri(
        'mbdsdr://gateway?host=10.0.0.5&port=8771&name=%E4%B9%A6%E6%88%BF',
      );
      expect(c, isNotNull);
      expect(c!.discover, isFalse);
      expect(c.host, '10.0.0.5');
      expect(c.port, 8771);
      expect(c.name, '书房');
    });

    test('connect 别名与大小写 scheme/host 均可', () {
      final NfcGatewayConfig? c = parseNfcGatewayUri(
        'MBDSDR://Connect?host=192.168.1.20&port=9000',
      );
      expect(c?.host, '192.168.1.20');
      expect(c?.port, 9000);
    });

    test('discover 触发局域网发现', () {
      final NfcGatewayConfig? c = parseNfcGatewayUri('mbdsdr://discover');
      expect(c?.discover, isTrue);
      expect(c?.host, isEmpty);
    });

    test('兼容纯 JSON 记录', () {
      final NfcGatewayConfig? c = parseNfcGatewayUri(
        '{"host":"10.64.225.87","port":8771}',
      );
      expect(c?.host, '10.64.225.87');
      expect(c?.port, 8771);
    });

    test('非法输入全部返回 null（不伪造配置）', () {
      expect(parseNfcGatewayUri(''), isNull);
      expect(parseNfcGatewayUri('https://example.com/?host=1.2.3.4'), isNull);
      expect(parseNfcGatewayUri('mbdsdr://gateway?host=10.0.0.5'), isNull);
      expect(
        parseNfcGatewayUri('mbdsdr://gateway?host=10.0.0.5&port=70000'),
        isNull,
      );
      expect(
        parseNfcGatewayUri('mbdsdr://gateway?host=10.0.0.5&port=0'),
        isNull,
      );
      expect(parseNfcGatewayUri('mbdsdr://gateway?port=8771'), isNull);
      expect(
        parseNfcGatewayUri('mbdsdr://gateway?host=bad%20host&port=8771'),
        isNull,
      );
      expect(parseNfcGatewayUri('mbdsdr://other?host=1.2.3.4&port=1'), isNull);
      expect(parseNfcGatewayUri('{"host":"1.2.3.4","port":"x"}'), isNull);
      expect(parseNfcGatewayUri('{broken'), isNull);
      expect(parseNfcGatewayUri('just some text'), isNull);
    });

    test('不携带配对码：解析结果里没有 code/token 字段', () {
      final NfcGatewayConfig? c = parseNfcGatewayUri(
        'mbdsdr://gateway?host=10.0.0.5&port=8771&code=123456',
      );
      expect(c, isNotNull);
      expect(c!.toString().contains('123456'), isFalse);
      final String uri = buildNfcGatewayUri(host: '10.0.0.5', port: 8771);
      expect(uri.contains('code='), isFalse);
      expect(uri.contains('token'), isFalse);
    });
  });

  test('buildNfcGatewayUri 与解析互逆', () {
    final String uri = buildNfcGatewayUri(host: '10.64.225.87', port: 8771);
    expect(uri, 'mbdsdr://gateway?host=10.64.225.87&port=8771');
    final NfcGatewayConfig? c = parseNfcGatewayUri(uri);
    expect(c?.host, '10.64.225.87');
    expect(c?.port, 8771);
  });

  group('NfcGatewayService（mock 通道）', () {
    const MethodChannel channel = MethodChannel(kNfcChannelName);
    final List<MethodCall> calls = <MethodCall>[];

    setUp(() {
      calls.clear();
      TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger
          .setMockMethodCallHandler(channel, (MethodCall call) async {
            calls.add(call);
            switch (call.method) {
              case 'isAvailable':
                return true;
              case 'startRead':
                final Map<Object?, Object?> args =
                    call.arguments as Map<Object?, Object?>;
                if (args['timeoutMs'] == 1111) {
                  return <String, Object?>{'status': 'timeout'};
                }
                return <String, Object?>{
                  'status': 'read',
                  'text': 'mbdsdr://gateway?host=10.0.0.9&port=8771',
                };
              case 'startWrite':
                final Map<Object?, Object?> args =
                    call.arguments as Map<Object?, Object?>;
                return <String, Object?>{
                  'status': 'written',
                  'uri': args['uri'],
                };
              case 'cancel':
                return null;
            }
            return null;
          });
    });

    tearDown(() {
      TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger
          .setMockMethodCallHandler(channel, null);
    });

    test('isAvailable / read / write / cancel 走约定通道参数', () async {
      final NfcGatewayService svc = const NfcGatewayService();
      expect(await svc.isAvailable(), isTrue);

      final NfcConnectResult r = await svc.read(
        timeout: const Duration(seconds: 2),
      );
      expect(r.ok, isTrue);
      expect(r.status, 'read');
      expect(r.text, 'mbdsdr://gateway?host=10.0.0.9&port=8771');
      expect(
        (calls.last.arguments as Map<Object?, Object?>)['timeoutMs'],
        2000,
      );

      final NfcConnectResult timeout = await svc.read(
        timeout: const Duration(milliseconds: 1111),
      );
      expect(timeout.status, 'timeout');
      expect(timeout.ok, isFalse);

      final NfcConnectResult w = await svc.write(
        'mbdsdr://gateway?host=10.0.0.9&port=8771',
      );
      expect(w.ok, isTrue);
      expect(w.status, 'written');
      expect(w.uri, 'mbdsdr://gateway?host=10.0.0.9&port=8771');
      expect(calls.last.method, 'startWrite');

      await svc.cancel();
      expect(calls.last.method, 'cancel');
    });

    test('没有原生通道时如实返回 unavailable（不伪装成功）', () async {
      const NfcGatewayService svc = NfcGatewayService(
        channel: MethodChannel('mbdsdr/nfc_absent'),
      );
      expect(await svc.isAvailable(), isFalse);
      final NfcConnectResult r = await svc.read();
      expect(r.status, 'unavailable');
      expect(r.ok, isFalse);
    });
  });
}
