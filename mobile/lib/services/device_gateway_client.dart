import 'dart:async';
import 'dart:convert';
import 'dart:io';

/// 可注入 HTTP 传输缝。请求/响应均为内存对象，测试不联网。
class GatewayRequest {
  const GatewayRequest({
    required this.method,
    required this.path,
    required this.body,
    this.token,
  });

  final String method;
  final String path;
  final Map<String, Object?> body;

  /// 凭证仅存在于请求头，不参与 toString。
  final String? token;
}

class GatewayResponse {
  const GatewayResponse({required this.statusCode, required this.body});

  final int statusCode;
  final String body;
}

typedef DeviceGatewayTransport =
    Future<GatewayResponse> Function(GatewayRequest request);

enum GatewayErrorKind {
  timeout,
  unauthorized,
  conflict,
  badRequest,
  disconnected,
  server,
  protocol,
}

/// 面向用户的诚实错误；绝不附带请求体、token 或配对码。
class DeviceGatewayException implements Exception {
  const DeviceGatewayException(this.kind, this.message, {this.statusCode});

  final GatewayErrorKind kind;
  final String message;
  final int? statusCode;

  bool get requiresRepair =>
      kind == GatewayErrorKind.unauthorized ||
      kind == GatewayErrorKind.badRequest;

  @override
  String toString() => message;
}

class PairResult {
  const PairResult({required this.token, required this.deviceId});
  final String token;
  final String deviceId;
}

/// DeviceGateway JSON 客户端。基址只允许 http(s)，拒绝 URL 内嵌凭证。
class DeviceGatewayClient {
  DeviceGatewayClient({
    required String baseUrl,
    DeviceGatewayTransport? transport,
    this.timeout = const Duration(seconds: 5),
    HttpClient Function()? httpClientFactory,
  }) : _transport = transport,
       _httpClientFactory = httpClientFactory ?? HttpClient.new {
    _baseUrl = _validateBaseUrl(baseUrl);
  }

  late final Uri _baseUrl;
  final DeviceGatewayTransport? _transport;
  final HttpClient Function()? _httpClientFactory;
  final Duration timeout;

  static Uri _validateBaseUrl(String raw) {
    final value = raw.trim();
    if (value.isEmpty) {
      throw const DeviceGatewayException(
        GatewayErrorKind.badRequest,
        '请先填写电脑 DeviceGateway 地址',
      );
    }
    final Uri? uri = Uri.tryParse(value);
    if (uri == null ||
        (uri.scheme != 'http' && uri.scheme != 'https') ||
        uri.host.isEmpty ||
        uri.userInfo.isNotEmpty ||
        uri.hasQuery ||
        uri.hasFragment) {
      throw const DeviceGatewayException(
        GatewayErrorKind.badRequest,
        '网关地址须为 http://电脑IP:端口，且不能包含账号、查询或片段',
      );
    }
    return uri;
  }

  String get baseUrl => _baseUrl.toString();

  Future<PairResult> pair({
    required String code,
    required String deviceName,
    required String role,
  }) async {
    final decoded = await _post('/pair', <String, Object?>{
      'code': code,
      'device_name': deviceName,
      'role': role,
    });
    final token = decoded['token'];
    final device = decoded['device'];
    final id = device is Map ? device['id'] : null;
    if (token is! String || token.isEmpty || id is! String || id.isEmpty) {
      throw const DeviceGatewayException(
        GatewayErrorKind.protocol,
        '配对响应缺少 token 或 device.id',
      );
    }
    return PairResult(token: token, deviceId: id);
  }

  Future<void> sendImu(
    Map<String, Object?> envelope, {
    required String token,
  }) => _post('/sensor/imu', envelope, token: token);

  Future<void> sendPose(
    Map<String, Object?> envelope, {
    required String token,
  }) => _post('/sensor/pose', envelope, token: token);

  /// 上传一帧 `mbdsdr.camera-capture/1`；原图可达 1 MiB，默认给更长超时。
  Future<Map<String, Object?>> sendCapture(
    Map<String, Object?> capture, {
    required String token,
    Duration? timeout,
  }) => _post(
    '/capture',
    <String, Object?>{
      'schema': 'mbdsdr.camera-capture/1',
      'capture': capture,
    },
    token: token,
    timeout: timeout,
  );

  Future<Map<String, Object?>> _post(
    String path,
    Map<String, Object?> body, {
    String? token,
    Duration? timeout,
  }) async {
    final request = GatewayRequest(
      method: 'POST',
      path: path,
      body: body,
      token: token,
    );
    final response = await _send(request, timeout: timeout);
    return _decode(request.path, response);
  }

  Future<GatewayResponse> _send(
    GatewayRequest request, {
    Duration? timeout,
  }) async {
    try {
      final response = await _dispatch(request).timeout(timeout ?? this.timeout);
      return response;
    } on DeviceGatewayException {
      rethrow;
    } on TimeoutException {
      throw const DeviceGatewayException(
        GatewayErrorKind.timeout,
        '网关请求超时，请检查 Wi-Fi 与电脑服务',
      );
    } on SocketException {
      throw const DeviceGatewayException(
        GatewayErrorKind.disconnected,
        '无法连接电脑网关，请检查 Wi-Fi 与网关地址',
      );
    } on HttpException {
      throw const DeviceGatewayException(
        GatewayErrorKind.disconnected,
        '与电脑网关的连接已中断',
      );
    } on HandshakeException {
      throw const DeviceGatewayException(
        GatewayErrorKind.disconnected,
        '与电脑网关的安全连接失败',
      );
    }
  }

  Future<GatewayResponse> _dispatch(GatewayRequest request) async {
    if (_transport != null) return _transport(request);
    final client = _httpClientFactory!();
    try {
      final req = await client.postUrl(_baseUrl.resolve(request.path));
      req.headers.contentType = ContentType.json;
      req.headers.set(HttpHeaders.acceptHeader, 'application/json');
      if (request.token != null && request.token!.isNotEmpty) {
        req.headers.set(
          HttpHeaders.authorizationHeader,
          'Bearer ${request.token}',
        );
      }
      req.write(jsonEncode(request.body));
      final response = await req.close();
      final text = await response.transform(utf8.decoder).join();
      return GatewayResponse(statusCode: response.statusCode, body: text);
    } finally {
      client.close(force: true);
    }
  }

  Map<String, Object?> _decode(String path, GatewayResponse response) {
    final status = response.statusCode;
    if (status == 401) {
      throw DeviceGatewayException(
        GatewayErrorKind.unauthorized,
        '网关认证失败，请重新配对',
        statusCode: status,
      );
    }
    if (status == 409) {
      throw DeviceGatewayException(
        GatewayErrorKind.conflict,
        '配对冲突或设备已被占用，请确认配对码和角色',
        statusCode: status,
      );
    }
    if (status == 400) {
      throw DeviceGatewayException(
        GatewayErrorKind.badRequest,
        '网关拒绝了请求，请检查配对码、角色或样本格式',
        statusCode: status,
      );
    }
    if (status < 200 || status >= 300) {
      throw DeviceGatewayException(
        GatewayErrorKind.server,
        '电脑网关返回 HTTP $status',
        statusCode: status,
      );
    }
    try {
      final decoded = jsonDecode(response.body);
      if (decoded is Map<String, dynamic>) return decoded;
    } on FormatException {
      // 下方统一报告协议错误。
    }
    throw DeviceGatewayException(
      GatewayErrorKind.protocol,
      '$path 返回了非 JSON 对象',
    );
  }
}
