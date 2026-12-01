// ============================================================================
// SkyFrameSolver —— 手机把一帧夜空照片交给桌面唯一解算入口 `/sky/frame`。
// ----------------------------------------------------------------------------
// * 只负责「上传 + 解析回执」：星点检测与解算都在桌面完成，顺序是
//   外部 ASTAP → tetra3 → 仓库内置 quad；回执的 `solver` 说明实际用了哪级。
//   手机端不自己造一个「看起来在解」的结果。
// * 回执只有两种：`solved=true` 带天区中心/旋转/残差/星点数与解算器；
//   或 `solved=false` 带统一词表的机读原因（too_few_stars / no_match /
//   timeout / binary_missing / catalog_missing / frame_unreadable /
//   solver_unavailable / solver_error 等）。
// * 解算先验（粗指向、站址、时刻、相机视场）缺任何一项都本地拒绝，
//   不用 0° 或默认坐标顶替。
// * 客户端可注入，单测完全离线。
// ============================================================================

import 'dart:convert';

import 'device_gateway_client.dart';
import 'settings_service.dart';

/// 解算得到的中心天区（赤道与地平两套坐标都来自桌面同一份解算结果）。
class SkyFrameCenter {
  const SkyFrameCenter({
    required this.raDeg,
    required this.decDeg,
    required this.azDeg,
    required this.altDeg,
  });

  final double? raDeg;
  final double? decDeg;
  final double? azDeg;
  final double? altDeg;
}

/// 桌面 `/sky/frame` 的解算回执（schema `mbdsdr.capture-solve/1`）。
class SkyFrameSolveResult {
  const SkyFrameSolveResult({
    required this.solved,
    required this.reason,
    required this.error,
    this.solver,
    this.detectedStars = 0,
    this.matchedStars = 0,
    this.center,
    this.rotationDeg,
    this.residualDeg,
    this.residualArcsec,
    this.withinTolerance = false,
  });

  /// 只有桌面真的解出结果才为 true；失败一律 false。
  final bool solved;

  /// 具体原因；成功为空串。
  final String reason;

  /// 机读错误码（与后端统一词表一致）；成功为空串。
  final String error;

  /// 实际使用的解算器（`astap` / `tetra3` / `builtin`）；失败为 null。
  final String? solver;
  final int detectedStars;
  final int matchedStars;
  final SkyFrameCenter? center;
  final double? rotationDeg;
  final double? residualDeg;
  final double? residualArcsec;
  final bool withinTolerance;

  factory SkyFrameSolveResult.fromJson(Map<String, dynamic> data) {
    final Object? solved = data['solved'];
    if (solved is! bool) {
      throw const DeviceGatewayException(
        '解算回执缺少 solved 布尔字段',
        status: 200,
      );
    }
    double? number(Object? value) =>
        value is num && value.isFinite ? value.toDouble() : null;
    int integer(Object? value) =>
        value is num && value.isFinite ? value.toInt() : 0;

    final Object? rawCenter = data['center'];
    SkyFrameCenter? center;
    if (rawCenter is Map<String, dynamic>) {
      center = SkyFrameCenter(
        raDeg: number(rawCenter['ra_deg']),
        decDeg: number(rawCenter['dec_deg']),
        azDeg: number(rawCenter['az_deg']),
        altDeg: number(rawCenter['alt_deg']),
      );
    }
    return SkyFrameSolveResult(
      solved: solved,
      reason: '${data['reason'] ?? ''}'.trim(),
      error: '${data['error'] ?? ''}'.trim(),
      solver: data['solver'] is String ? data['solver'] as String : null,
      detectedStars: integer(data['detected_stars']),
      matchedStars: integer(data['matched_stars']),
      center: center,
      rotationDeg: number(data['rotation_deg']),
      residualDeg: number(data['residual_deg']),
      residualArcsec: number(data['residual_arcsec']),
      withinTolerance: data['within_tolerance'] == true,
    );
  }
}

class SkyFrameSolver {
  SkyFrameSolver({
    required SettingsService settings,
    DeviceGatewayClient Function(String host, int port)? clientBuilder,
    DateTime Function()? clock,
  }) : _settings = settings,
       _clientBuilder = clientBuilder,
       _clock = clock ?? DateTime.now;

  final SettingsService _settings;
  final DeviceGatewayClient Function(String host, int port)? _clientBuilder;
  final DateTime Function() _clock;

  SettingsService get settings => _settings;

  /// 是否具备上传条件；与位姿上报同一套配对/角色/主机要求。
  bool get available => unavailableReason == null;

  String? get unavailableReason {
    final SettingsService s = _settings;
    if (s.deviceGatewayAuthorizationInvalid) return '鉴权失效：请在设置页重新配对';
    if (!s.deviceGatewayPaired) return '未配对：先在设置页完成多设备网关配对';
    if (s.deviceGatewayDeviceId.isEmpty) return '缺少设备 id：请重新配对一次';
    if (s.controlHubHost.trim().isEmpty) return '未填写桌面主机地址';
    if (!s.deviceGatewayPairingConfirmed) {
      return '配对角色未获服务端确认：请在设置页重新配对';
    }
    if (!kPoseRoles.contains(s.deviceGatewayRole)) {
      return '当前角色为 ${s.deviceGatewayRole}（只读），只有 lens/eyepiece 能上传夜空帧';
    }
    return null;
  }

  /// 上传一帧夜空照片并等待桌面解算。
  ///
  /// [imageBytes] 是相机/相册里的原始帧字节；[imageFormat] 只用于说明格式，
  /// 桌面按图像内容解码。先验缺项（视场/粗指向/站址/时刻）直接抛错，
  /// 不补 0°、不补默认站址。
  Future<SkyFrameSolveResult> solve({
    required List<int> imageBytes,
    required String imageFormat,
    required double fovDeg,
    required double azDeg,
    required double altDeg,
    required double rollDeg,
    required double latDeg,
    required double lonDeg,
    DateTime? atUtc,
  }) async {
    final String? why = unavailableReason;
    if (why != null) throw DeviceGatewayException(why);
    if (imageBytes.isEmpty) {
      throw const DeviceGatewayException('没有取的图像字节，拒绝上传');
    }
    if (!fovDeg.isFinite || fovDeg <= 0.0 || fovDeg > 180.0) {
      throw DeviceGatewayException('相机视场必须在 (0, 180] 度内，收到 $fovDeg');
    }
    if (!azDeg.isFinite || !altDeg.isFinite || !rollDeg.isFinite) {
      throw const DeviceGatewayException('粗指向含非有限值，拒绝上传');
    }
    if (altDeg < -90.0 || altDeg > 90.0) {
      throw DeviceGatewayException('俯仰角越界（$altDeg°），拒绝上传');
    }
    if (!latDeg.isFinite || latDeg < -90.0 || latDeg > 90.0) {
      throw const DeviceGatewayException('站址纬度非法，拒绝上传');
    }
    if (!lonDeg.isFinite || lonDeg < -360.0 || lonDeg > 360.0) {
      throw const DeviceGatewayException('站址经度非法，拒绝上传');
    }

    final SettingsService s = _settings;
    final DeviceGatewayClient client = _clientBuilder != null
        ? _clientBuilder(s.controlHubHost.trim(), s.deviceGatewayPort)
        : DeviceGatewayClient(
            host: s.controlHubHost.trim(),
            port: s.deviceGatewayPort,
            timeout: const Duration(seconds: 30),
          );
    final String token = s.deviceGatewayToken;
    final DateTime at = (atUtc ?? _clock()).toUtc();
    try {
      final Map<String, dynamic> data = await client.solveSkyFrame(
        token,
        imageBase64: base64Encode(imageBytes),
        imageFormat: imageFormat,
        fovDeg: fovDeg,
        azDeg: azDeg,
        altDeg: altDeg,
        rollDeg: rollDeg,
        latDeg: latDeg,
        lonDeg: lonDeg,
        atUtc: at,
      );
      return SkyFrameSolveResult.fromJson(data);
    } on DeviceGatewayException catch (error) {
      if (error.status == 401 && s.deviceGatewayToken == token) {
        s.invalidateDeviceGatewayAuthorization();
      }
      rethrow;
    }
  }
}
