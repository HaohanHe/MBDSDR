// 夜空帧解算客户端：只信桌面真实回执，不预设成功。
//
// 全部离线：假传输不出网；覆盖可用性门槛、载荷字段、成功/失败回执映射、
// 先验缺项本地拒绝与 401 鉴权失效。
import 'dart:async';
import 'dart:convert';

import 'package:flutter_test/flutter_test.dart';
import 'package:mbdsdr_mobile/services/device_gateway_client.dart';
import 'package:mbdsdr_mobile/services/settings_service.dart';
import 'package:mbdsdr_mobile/services/sky_frame_solver.dart';

class _MemKv implements KvStore {
  final Map<String, Object?> d = <String, Object?>{};

  @override
  String? getString(String k) => d[k] as String?;
  @override
  Future<void> setString(String k, String v) async => d[k] = v;
  @override
  double? getDouble(String k) => d[k] as double?;
  @override
  Future<void> setDouble(String k, double v) async => d[k] = v;
  @override
  int? getInt(String k) => d[k] as int?;
  @override
  Future<void> setInt(String k, int v) async => d[k] = v;
  @override
  bool? getBool(String k) => d[k] as bool?;
  @override
  Future<void> setBool(String k, bool v) async => d[k] = v;
  @override
  Future<void> remove(String k) async => d.remove(k);
}

class _MemSecure implements SecureStore {
  final Map<String, String> d = <String, String>{};
  @override
  Future<String?> get(String k) async => d[k];
  @override
  Future<void> set(String k, String v) async => d[k] = v;
  @override
  Future<void> delete(String k) async => d.remove(k);
}

class _Call {
  _Call(this.url, this.method, this.headers, this.body);
  final Uri url;
  final String method;
  final Map<String, String> headers;
  final String? body;

  Map<String, dynamic> get json => jsonDecode(body!) as Map<String, dynamic>;
}

class _FakeGateway {
  _FakeGateway(this.respond);
  final FutureOr<GatewayHttpResponse> Function(_Call call) respond;
  final List<_Call> calls = <_Call>[];

  Future<GatewayHttpResponse> call(
    Uri url,
    String method,
    Map<String, String> headers,
    String? body,
  ) async {
    final _Call c = _Call(url, method, headers, body);
    calls.add(c);
    return await respond(c);
  }
}

Future<SettingsService> _pairedSettings({String role = 'lens'}) async {
  final SettingsService s = SettingsService(kv: _MemKv(), secure: _MemSecure());
  s.controlHubHost = '10.0.0.5';
  s.deviceGatewayPort = 8771;
  s.deviceGatewayRole = role;
  s.deviceGatewayName = '手机A';
  s.deviceGatewayToken = 'tok-1';
  s.deviceGatewayDeviceId = 'dev-1';
  await s.confirmDeviceGatewayPairing(
    token: 'tok-1',
    deviceId: 'dev-1',
    deviceName: '手机A',
    role: role,
  );
  return s;
}

SkyFrameSolver _solver(SettingsService s, _FakeGateway fake) => SkyFrameSolver(
  settings: s,
  clock: () => DateTime.utc(2026, 1, 1),
  clientBuilder: (String host, int port) =>
      DeviceGatewayClient(host: host, port: port, transport: fake.call),
);

Future<SkyFrameSolveResult> _solve(SkyFrameSolver solver) => solver.solve(
  imageBytes: const <int>[1, 2, 3, 4],
  imageFormat: 'png',
  fovDeg: 60.0,
  azDeg: 120.0,
  altDeg: 45.0,
  rollDeg: 0.0,
  latDeg: 31.2,
  lonDeg: 121.5,
);

void main() {
  test('unpaired or read-only role refuses before any request', () async {
    final SettingsService unpaired =
        SettingsService(kv: _MemKv(), secure: _MemSecure());
    final _FakeGateway fake = _FakeGateway(
      (_) => const GatewayHttpResponse(200, '{}'),
    );
    final SkyFrameSolver a = _solver(unpaired, fake);
    expect(a.available, isFalse);
    expect(a.unavailableReason, contains('未配对'));
    await expectLater(_solve(a), throwsA(isA<DeviceGatewayException>()));

    final SettingsService readOnly = await _pairedSettings(role: 'handheld');
    final SkyFrameSolver b = _solver(readOnly, fake);
    expect(b.available, isFalse);
    expect(b.unavailableReason, contains('只读'));
    expect(fake.calls, isEmpty);
  });

  test('success receipt maps center/rotation/residual/stars from server',
      () async {
    final SettingsService s = await _pairedSettings();
    final _FakeGateway fake = _FakeGateway(
      (_) => GatewayHttpResponse(200, jsonEncode(<String, dynamic>{
        'ok': true,
        'solved': true,
        'solver': 'builtin',
        'detected_stars': 16,
        'matched_stars': 12,
        'center': <String, dynamic>{
          'ra_deg': 83.5,
          'dec_deg': -5.4,
          'az_deg': 120.1,
          'alt_deg': 45.2,
        },
        'rotation_deg': 1.5,
        'residual_deg': 0.02,
        'residual_arcsec': 72.0,
        'within_tolerance': true,
        'reason': '',
        'error': '',
      })),
    );
    final SkyFrameSolveResult result = await _solve(_solver(s, fake));

    expect(result.solved, isTrue);
    expect(result.solver, 'builtin');
    expect(result.detectedStars, 16);
    expect(result.matchedStars, 12);
    expect(result.center!.raDeg, 83.5);
    expect(result.rotationDeg, 1.5);
    expect(result.residualArcsec, 72.0);

    final _Call call = fake.calls.single;
    expect(call.url.path, '/sky/frame');
    expect(call.headers['Authorization'], 'Bearer tok-1');
    final Map<String, dynamic> body = call.json;
    expect(body['schema'], 'mbdsdr.sky-frame/1');
    expect(base64Decode(body['image_base64'] as String), <int>[1, 2, 3, 4]);
    final Map<String, dynamic> camera = body['camera'] as Map<String, dynamic>;
    final Map<String, dynamic> prior = body['prior'] as Map<String, dynamic>;
    final Map<String, dynamic> observer =
        body['observer'] as Map<String, dynamic>;
    expect(camera['fov_deg'], 60.0);
    expect(prior['az_deg'], 120.0);
    expect(observer['lat_deg'], 31.2);
    expect(observer['at_utc'], '2026-01-01T00:00:00.000Z');
  });

  test('solved=false keeps concrete reason and never fabricates center',
      () async {
    final SettingsService s = await _pairedSettings();
    final _FakeGateway fake = _FakeGateway(
      (_) => GatewayHttpResponse(200, jsonEncode(<String, dynamic>{
        'ok': false,
        'solved': false,
        'solver': null,
        'detected_stars': 3,
        'matched_stars': 0,
        'center': <String, dynamic>{
          'ra_deg': null,
          'dec_deg': null,
          'az_deg': null,
          'alt_deg': null,
        },
        'rotation_deg': null,
        'residual_deg': null,
        'residual_arcsec': null,
        'reason': '星点不足：检测到 3 颗，解算至少需要 8 颗',
        'error': 'too_few_stars',
      })),
    );
    final SkyFrameSolveResult result = await _solve(_solver(s, fake));

    expect(result.solved, isFalse);
    expect(result.error, 'too_few_stars');
    expect(result.reason, contains('星点不足'));
    expect(result.center!.raDeg, isNull);
    expect(result.matchedStars, 0);
  });

  test('local prior validation rejects empty frame and bad fov', () async {
    final SettingsService s = await _pairedSettings();
    final _FakeGateway fake = _FakeGateway(
      (_) => const GatewayHttpResponse(200, '{}'),
    );
    final SkyFrameSolver solver = _solver(s, fake);

    await expectLater(
      solver.solve(
        imageBytes: const <int>[],
        imageFormat: 'png',
        fovDeg: 60.0,
        azDeg: 0.0,
        altDeg: 45.0,
        rollDeg: 0.0,
        latDeg: 0.0,
        lonDeg: 0.0,
      ),
      throwsA(isA<DeviceGatewayException>()),
    );
    await expectLater(
      solver.solve(
        imageBytes: const <int>[1],
        imageFormat: 'png',
        fovDeg: 0.0,
        azDeg: 0.0,
        altDeg: 45.0,
        rollDeg: 0.0,
        latDeg: 0.0,
        lonDeg: 0.0,
      ),
      throwsA(isA<DeviceGatewayException>()),
    );
    expect(fake.calls, isEmpty);
  });

  test('401 invalidates stored authorization and surfaces reason', () async {
    final SettingsService s = await _pairedSettings();
    final _FakeGateway fake = _FakeGateway(
      (_) => GatewayHttpResponse(401, jsonEncode(<String, dynamic>{
        'ok': false,
        'error': 'unauthorized',
        'reason': 'token 已失效',
      })),
    );
    await expectLater(
      _solve(_solver(s, fake)),
      throwsA(isA<DeviceGatewayException>()),
    );
    expect(s.deviceGatewayAuthorizationInvalid, isTrue);
  });
}
