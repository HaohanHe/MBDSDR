// ============================================================================
// DeviceGatewayClient —— 桌面「多设备网关」的只读客户端（M2.2 数据层）。
// ----------------------------------------------------------------------------
// * 端点与桌面 mbdsdr_ai/device_gateway.py 一一对应：
//     POST /pair  GET /roster  GET /panorama  GET /passes  GET /status
//     GET /spectrum  GET /fuse  POST /pose  GET /poses
// * 只读：唯一写动作是 /pair（换 token）与 /pose（自己的位姿）。
//   没有调谐/录音/改站址端点——那些仍归桌面权威端。
// * 传输缝可注入（与 ControlHubClient / AiClient 同范式），测试完全离线。
// * 失败一律抛 [DeviceGatewayException]，文案优先取服务端 reason；
//   不把「不可达」渲染成成功，也不造假数据。
// ============================================================================

import 'dart:async';
import 'dart:convert';
import 'dart:io';

/// 角色白名单，与桌面 `device_gateway.ROLES` 一致。
const List<String> kDeviceRoles = <String>[
  'lens',
  'eyepiece',
  'handheld',
  'headset',
];

/// 允许上报位姿的角色。
const List<String> kPoseRoles = <String>['lens', 'eyepiece'];

/// HTTP 结果（状态码 + 响应体）。
class GatewayHttpResponse {
  final int status;
  final String body;
  const GatewayHttpResponse(this.status, this.body);
}

/// 请求缝：[url] 已含 host/port/path；[headers] 含 Content-Type 与 Bearer。
typedef GatewayTransport =
    Future<GatewayHttpResponse> Function(
      Uri url,
      String method,
      Map<String, String> headers,
      String? body,
    );

class DeviceGatewayException implements Exception {
  final String message;
  final int? status;
  const DeviceGatewayException(this.message, {this.status});

  @override
  String toString() => 'DeviceGatewayException($status): $message';
}

/// 已校验的配对回执字段；设备名可能缺席，由设置页在落盘前再次要求。
typedef DeviceGatewayPairReceipt = ({
  String token,
  String deviceId,
  String role,
  String? deviceName,
});

/// 校验配对回执，并拒绝服务端确认了另一个有效角色的成功响应。
///
/// 客户端与设置页各调用一次：即使注入了自定义客户端，设置页也不信任回执。
DeviceGatewayPairReceipt validateDeviceGatewayPairReceipt(
  Map<String, dynamic> data, {
  required String requestedRole,
}) {
  final Object? token = data['token'];
  if (token is! String || token.trim().isEmpty) {
    throw const DeviceGatewayException('配对回执缺少 token，未保存任何凭据');
  }
  final Object? device = data['device'];
  final Object? deviceId = device is Map<String, dynamic> ? device['id'] : null;
  if (deviceId is! String || deviceId.trim().isEmpty) {
    throw const DeviceGatewayException('配对回执缺少有效的设备 id，未保存任何凭据', status: 200);
  }
  final Object? serverRole = device is Map<String, dynamic>
      ? device['role']
      : null;
  if (serverRole is! String || !kDeviceRoles.contains(serverRole)) {
    throw const DeviceGatewayException('配对回执缺少支持的设备角色，未保存任何凭据', status: 200);
  }
  if (serverRole != requestedRole) {
    throw DeviceGatewayException(
      '服务端确认角色 $serverRole 与请求角色 $requestedRole 不一致，未保存任何凭据',
      status: 200,
    );
  }
  final Object? rawName = (device as Map<String, dynamic>)['name'];
  return (
    token: token.trim(),
    deviceId: deviceId.trim(),
    role: serverRole,
    deviceName: rawName is String && rawName.trim().isNotEmpty
        ? rawName.trim()
        : null,
  );
}

/// `/status` 的完整信封；截断回执不得进入健康状态。
bool isDeviceGatewayStatusEnvelope(Map<String, dynamic> data) {
  bool nullableObject(String key) {
    final Object? value = data[key];
    return value == null || value is Map<String, dynamic>;
  }

  return data['schema'] == 'mbdsdr.desktop-status/1' &&
      data['authority'] == 'desktop' &&
      DateTime.tryParse('${data['at_utc'] ?? ''}') != null &&
      data.containsKey('station') &&
      data.containsKey('sdr') &&
      data.containsKey('gnss') &&
      nullableObject('station') &&
      nullableObject('sdr') &&
      nullableObject('gnss') &&
      data['missing'] is List;
}

/// `POST /pose` 回执里的观测帧状态。
///
/// [stored] 表示网关真的把帧字节存进了捕获存储；[solveReported] 表示回执
/// 带了 `capture.solve` 块；[solved] 只在 `capture.solve.solved == true`
/// 时为真。缺字段一律按「未存/未解算」处理，绝不把上传成功当成解算成功。
/// [deltaDeg] 是解算方向与 IMU 上报方向的球面角距（度）；只有网关同时
/// 拿到了站址/时刻与 IMU 才可能出现，缺失就是 null，不补 0。
typedef CaptureReportState = ({
  bool stored,
  bool solveReported,
  bool solved,
  String? reason,
  double? deltaDeg,
});

CaptureReportState readCaptureReport(Map<String, dynamic> response) {
  final Object? pose = response['pose'];
  final Object? capture = pose is Map ? pose['capture'] : null;
  final Object? image = capture is Map ? capture['image'] : null;
  final Object? solve = capture is Map ? capture['solve'] : null;
  final String? reason = solve is Map && solve['reason'] is String
      ? (solve['reason'] as String).trim()
      : null;
  final Object? delta = solve is Map ? solve['delta_deg'] : null;
  return (
    stored: image is Map && image['stored'] == true,
    solveReported: solve is Map,
    solved: solve is Map && solve['solved'] == true,
    reason: reason == null || reason.isEmpty ? null : reason,
    deltaDeg: delta is num ? delta.toDouble() : null,
  );
}

/// 把回执翻成界面上一句话：明确「已存帧/未存帧」与「已解算/未解算」。
///
/// 已解算时优先给「偏差 x.x°」（解算方向与 IMU 的球面角距）；网关没有
/// 站址/时刻算不出偏差时如实写「偏差未知」，不补 0。
String captureReportNote(Map<String, dynamic> response) {
  final CaptureReportState state = readCaptureReport(response);
  if (!state.stored) return '已发送 · 网关未存帧 · 未解算';
  // 解算唯一入口是 `/sky/frame`：/pose 只存帧，不再附带解算结果。
  if (!state.solveReported) return '已存帧 · 未解算（请用夜空帧解算）';
  if (!state.solved) {
    final String reason = state.reason ?? '网关未给出原因';
    return '未解算：$reason';
  }
  final double? delta = state.deltaDeg;
  if (delta == null) return '已解算 · 偏差未知（缺站址或 IMU）';
  return '已解算 · 偏差 ${delta.toStringAsFixed(1)}°';
}

class DeviceGatewayClient {
  final String host;
  final int port;
  final Duration timeout;
  final GatewayTransport _transport;

  DeviceGatewayClient({
    required this.host,
    required this.port,
    GatewayTransport? transport,
    this.timeout = const Duration(seconds: 6),
  }) : _transport = transport ?? _defaultTransport;

  Uri _uri(String path) => Uri.parse('http://$host:$port$path');

  String get baseUrl => 'http://$host:$port';

  // ------------------------------------------------------------------ 配对
  /// 用 6 位配对码换 token。成功返回 {'token': ..., 'device': {...}}。
  Future<Map<String, dynamic>> pair({
    required String code,
    required String deviceName,
    required String role,
  }) async {
    if (!kDeviceRoles.contains(role)) {
      throw DeviceGatewayException('角色必须是 ${kDeviceRoles.join('/')} 之一');
    }
    final Map<String, dynamic> data = await _post('/pair', <String, dynamic>{
      'code': code,
      'device_name': deviceName,
      'role': role,
    });
    validateDeviceGatewayPairReceipt(data, requestedRole: role);
    return data;
  }

  // ------------------------------------------------------------------ 只读
  Future<Map<String, dynamic>> roster(String token) => _get('/roster', token);

  Future<Map<String, dynamic>> panorama(String token) =>
      _get('/panorama', token);

  Future<Map<String, dynamic>> poses(String token) => _get('/poses', token);

  /// 权威端过境预报（`mbdsdr.sat-passes/1`）。
  Future<Map<String, dynamic>> passes(String token) => _get('/passes', token);

  /// 权威端状态快照（`mbdsdr.desktop-status/1`）：站址 + SDR + GNSS + 缺项。
  ///
  /// 实时 SDR 以 `connected`/`stalled`/`last_read_reason`/`last_update_utc`
  /// 表达收数状态，`reconnect` 表达自动重连；`rtl_tcp` 与租约字段继续保留。
  /// 旧配置源可没有 connected，只有 `dongle_probed=false`，不能据此判断在线。
  /// GNSS 的 `connected` 与 `fix` 必须分开显示；坐标只来自顶层 `station`，
  /// `gnss` 段不包含 lat_deg/lon_deg/alt_m。
  Future<Map<String, dynamic>> status(String token) async {
    final Map<String, dynamic> data = await _get('/status', token);
    if (!isDeviceGatewayStatusEnvelope(data)) {
      throw const DeviceGatewayException(
        '桌面状态回执缺 schema/at_utc/authority/station/sdr/gnss/missing 字段',
        status: 200,
      );
    }
    return data;
  }

  /// 权威端频谱快照（`mbdsdr.spectrum-snapshot/1`）：**单帧只读**，不是流。
  ///
  /// 只在桌面 SDR 正在出帧时成立；没有可读帧时服务端回 503，这里如实抛，
  /// 不拿示例谱/旧谱补位。`powers_db` 是相对幅度（非 dBm），非有限 bin 为 null。
  Future<Map<String, dynamic>> spectrum(String token) =>
      _get('/spectrum', token);

  /// 权威端融合位姿（`mbdsdr.pose-fusion/1`）：任意已配对角色可读。
  ///
  /// `valid=false` 时 `az_deg`/`alt_deg` 为 null，必须按不可用处理——
  /// 消费端不得用旧值或猜测补位（本方法只原样返回信封）。
  Future<Map<String, dynamic>> fuse(String token) => _get('/fuse', token);

  /// 上报一条 `sky-pose/1`。桌面会校验 source/role/时钟/边界，失败如实抛。
  ///
  /// [identification] 仅目镜角色可带（星名/HIP/角距残差），桌面按独立字段存。
  /// [capture] 是可选观测帧（`mbdsdr.camera-capture/1`）；桌面校验后把
  /// 图像字节移入捕获存储，`/poses` 只回元数据，避免轮询被大帧拖死。
  Future<Map<String, dynamic>> postPose(
    String token, {
    required String deviceId,
    required String role,
    required double tUtcSeconds,
    required double azDeg,
    required double altDeg,
    required double accuracyDeg,
    double rollDeg = 0.0,
    double? fovDeg,
    Map<String, dynamic>? identification,
    Map<String, dynamic>? capture,
  }) async {
    if (!kPoseRoles.contains(role)) {
      throw DeviceGatewayException('角色 $role 只读，不能上报位姿');
    }
    return _post('/pose', <String, dynamic>{
      'schema': 'sky-pose/1',
      'source': deviceId,
      'role': role,
      't_utc': tUtcSeconds,
      'az_deg': azDeg,
      'alt_deg': altDeg,
      'accuracy_deg': accuracyDeg,
      'roll_deg': rollDeg,
      'fov_deg': ?fovDeg,
      'identification': ?identification,
      'capture': ?capture,
    }, token: token);
  }

  /// 上传一帧夜空照片到唯一解算入口 `/sky/frame`。
  ///
  /// 桌面内部按 ASTAP → tetra3 → 内置 quad 依次回退，回执 `solver` 是
  /// 实际成功的那一级；`solved=false` 时 `error` 是统一词表的机读原因。
  /// 图像以 base64 放 JSON，桌面限制单帧 8 MiB / 16M 像素。
  Future<Map<String, dynamic>> solveSkyFrame(
    String token, {
    required String imageBase64,
    required String imageFormat,
    required double fovDeg,
    required double azDeg,
    required double altDeg,
    required double rollDeg,
    required double latDeg,
    required double lonDeg,
    required DateTime atUtc,
  }) {
    return _post('/sky/frame', <String, dynamic>{
      'schema': 'mbdsdr.sky-frame/1',
      'image_base64': imageBase64,
      'image_format': imageFormat,
      'camera': <String, dynamic>{'fov_deg': fovDeg},
      'prior': <String, dynamic>{
        'az_deg': azDeg,
        'alt_deg': altDeg,
        'roll_deg': rollDeg,
      },
      'observer': <String, dynamic>{
        'lat_deg': latDeg,
        'lon_deg': lonDeg,
        'at_utc': atUtc.toUtc().toIso8601String(),
      },
    }, token: token);
  }

  // ------------------------------------------------------------------ 传输
  Future<Map<String, dynamic>> _get(String path, String token) async {
    final GatewayHttpResponse r = await _send(path, 'GET', null, token);
    return _decode(r);
  }

  Future<Map<String, dynamic>> _post(
    String path,
    Map<String, dynamic> payload, {
    String? token,
  }) async {
    final GatewayHttpResponse r = await _send(
      path,
      'POST',
      jsonEncode(payload),
      token,
    );
    return _decode(r);
  }

  Future<GatewayHttpResponse> _send(
    String path,
    String method,
    String? body,
    String? token,
  ) async {
    final Map<String, String> headers = <String, String>{
      'Content-Type': 'application/json',
      if (token != null && token.isNotEmpty) 'Authorization': 'Bearer $token',
    };
    try {
      return await _transport(
        _uri(path),
        method,
        headers,
        body,
      ).timeout(timeout);
    } on DeviceGatewayException {
      rethrow;
    } catch (e) {
      throw DeviceGatewayException('连不上桌面网关 $baseUrl：$e');
    }
  }

  Map<String, dynamic> _decode(GatewayHttpResponse r) {
    Map<String, dynamic>? data;
    try {
      final Object? parsed = jsonDecode(r.body);
      if (parsed is Map<String, dynamic>) data = parsed;
    } catch (_) {
      data = null;
    }
    if (r.status >= 200 && r.status < 300) {
      if (data == null) {
        throw DeviceGatewayException('网关返回不是 JSON 对象', status: r.status);
      }
      return data;
    }
    final String reason = (data?['reason'] ?? data?['error'] ?? r.body)
        .toString();
    throw DeviceGatewayException(
      reason.trim().isEmpty ? 'HTTP ${r.status}' : reason,
      status: r.status,
    );
  }

  /// 默认走 dart:io HttpClient；测试注入 fake 即可离线。
  static Future<GatewayHttpResponse> _defaultTransport(
    Uri url,
    String method,
    Map<String, String> headers,
    String? body,
  ) async {
    final HttpClient client = HttpClient();
    try {
      final HttpClientRequest req = await client.openUrl(method, url);
      headers.forEach(req.headers.set);
      if (body != null) {
        // 必须显式定长：Dart 的 write() 不设 content-length 时走 chunked 传输，
        // 而桌面网关（Python http.server）只按 Content-Length 读请求体。
        // 实测症状：真假 HTTP 配对时网关把 role/code 读成空串并回
        // 「角色必须是 …，收到 ''」；注入 fake 传输的用例抓不到。
        final List<int> bytes = utf8.encode(body);
        req.contentLength = bytes.length;
        req.add(bytes);
      }
      final HttpClientResponse resp = await req.close();
      final String text = await resp.transform(utf8.decoder).join();
      return GatewayHttpResponse(resp.statusCode, text);
    } finally {
      client.close(force: true);
    }
  }
}
