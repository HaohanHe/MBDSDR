// SPDX-License-Identifier: MIT
//
// Stellarium 风格全天星图（SkyDome）。
//
// 和旧极坐标雷达（SkyRadar = 一个圆 + 30°/60° 圈 + 卫星点）不同，这里画的是
// 「抬头真正看到的天」：
//   * 球面立体投影（stereographic）：中心 (az0, alt0) 可拖、视场 FOV 可双指缩放；
//   * 地平线与地面、四正方位（N 强调色）、大气渐层；
//   * 真实星表（stars.bin：视星等 → 半径/亮度，B−V → 黑体近似色，60fps 闪烁）、
//     星官连线（asterisms.json）、银河点云（milkyway.json）、亮深空天体（dso.json）；
//   * 在视卫星来自调用方传入的真实 SGP4 几何（visible/navVisible），选中卫星画真实
//     传播轨迹（前后 ±10 分钟）与脉冲准星，不自己造轨道。
//
// 诚实边界：缺站址 / 缺星表时不画假星，只显示原因；卫星点与轨迹全部来自真实数据。
// 动效：闪烁相位由 Ticker 驱动（repaint 驱动，不重建整棵树）；拖动带惯性；星图/雷达
// 切换由外层 AnimatedSwitcher 完成。

import 'dart:async';
import 'dart:math' as math;
import 'dart:ui' show PointMode;

import 'package:flutter/material.dart';
import 'package:flutter/scheduler.dart' show Ticker;

import '../app/tokens.dart';
import '../astro/asterism_overlay.dart';
import '../astro/coordinates.dart';
import '../astro/planets.dart';
import '../astro/sgp4.dart';
import '../astro/sky_assets.dart';
import '../astro/sky_search.dart';
import '../astro/sky_transform.dart';
import '../astro/star_names.dart';
import '../astro/sun_moon.dart';
import '../astro/tle.dart';
import '../l10n/gen/app_localizations.dart';
import '../models/satellite.dart';
import '../services/light_sensor.dart';
import '../services/orientation_service.dart';

/// 立体投影默认视场（度）。
const double kSkyDomeFovDefault = 96.0;
const double kSkyDomeFovMin = 26.0;
const double kSkyDomeFovMax = 140.0;

/// 按太阳高度（度）给出天空 4 段渐层色：夜 → 晨昏 → 昼（线性插值）。
List<Color> skyDomeBackgroundColors(double sunAltDeg) {
  const List<Color> night = <Color>[
    Color(0xFF03070F),
    Color(0xFF071226),
    Color(0xFF0C1E3A),
    Color(0xFF142B4A),
  ];
  const List<Color> twilight = <Color>[
    Color(0xFF0A1730),
    Color(0xFF16294D),
    Color(0xFF3A3560),
    Color(0xFF8A5A4A),
  ];
  const List<Color> day = <Color>[
    Color(0xFF12335E),
    Color(0xFF1D4E86),
    Color(0xFF3C74AC),
    Color(0xFF7FAED2),
  ];
  List<Color> mix(List<Color> a, List<Color> b, double k) => <Color>[
    for (int i = 0; i < 4; i++) Color.lerp(a[i], b[i], k)!,
  ];
  final double t = ((sunAltDeg + 14.0) / 16.0).clamp(0.0, 1.0);
  final double d = (sunAltDeg / 12.0).clamp(0.0, 1.0);
  return mix(mix(night, twilight, t), day, d);
}

/// 星点/银河可见度系数：太阳 ≤ −6° 完全可见（1），≥ +2° 完全不可见（0），中间线性。
double skyDomeStarVisibilityFactor(double sunAltDeg) {
  return ((2.0 - sunAltDeg) / 8.0).clamp(0.0, 1.0);
}

/// 全天星图投影：方位/仰角 → 画布偏移（立体投影；在相机背后返回 null）。
///
/// 坐标系：东-北-天右手系。以 [centerAzDeg]/[centerAltDeg] 为视线中心，
/// 角距 θ 的点落在距 [center] 为 radius * tan(θ/2) / tan(fov/4) 的位置。
Offset? skyDomeProject({
  required double azDeg,
  required double altDeg,
  required double centerAzDeg,
  required double centerAltDeg,
  required double fovDeg,
  required Offset center,
  required double radius,
}) {
  double rad(double d) => d * math.pi / 180.0;
  final az = rad(azDeg);
  final alt = rad(altDeg);
  final vx = math.cos(alt) * math.sin(az);
  final vy = math.cos(alt) * math.cos(az);
  final vz = math.sin(alt);
  final caz = rad(centerAzDeg);
  final calt = rad(centerAltDeg);
  final fx = math.cos(calt) * math.sin(caz);
  final fy = math.cos(calt) * math.cos(caz);
  final fz = math.sin(calt);
  var rx = fy;
  var ry = -fx;
  var rz = 0.0;
  final rl = math.sqrt(rx * rx + ry * ry);
  if (rl < 1e-9) {
    rx = 1.0;
    ry = 0.0;
  } else {
    rx /= rl;
    ry /= rl;
  }
  // up = r × f
  final ux = ry * fz - rz * fy;
  final uy = rz * fx - rx * fz;
  final uz = rx * fy - ry * fx;
  final x = vx * rx + vy * ry + vz * rz;
  final y = vx * ux + vy * uy + vz * uz;
  final z = vx * fx + vy * fy + vz * fz;
  if (z <= -0.08) return null;
  final fov = fovDeg.clamp(kSkyDomeFovMin, 160.0);
  final halfFov = rad(fov / 2.0);
  final k = radius / math.tan(halfFov / 2.0);
  final d = 1.0 + z;
  if (d.abs() < 1e-6) return null;
  return center + Offset(k * x / d, -k * y / d);
}

/// 反投影：画布偏移 → 方位/仰角（用于将来点选恒星/DSO；本轮只用于调试/测试）。
({double azDeg, double altDeg})? skyDomeUnproject({
  required Offset pos,
  required double centerAzDeg,
  required double centerAltDeg,
  required double fovDeg,
  required Offset center,
  required double radius,
}) {
  double rad(double d) => d * math.pi / 180.0;
  final fov = fovDeg.clamp(kSkyDomeFovMin, 160.0);
  final k = radius / math.tan(rad(fov / 2.0) / 2.0);
  final px = (pos.dx - center.dx) / k;
  final py = -(pos.dy - center.dy) / k;
  // 立体投影逆变换：单位球面上的点 (2px, 2py, 1 - px² - py²)/(1 + px² + py²)
  final r2 = px * px + py * py;
  final nx = 2 * px / (1 + r2);
  final ny = 2 * py / (1 + r2);
  final nz = (1 - r2) / (1 + r2);
  final caz = rad(centerAzDeg);
  final calt = rad(centerAltDeg);
  final fx = math.cos(calt) * math.sin(caz);
  final fy = math.cos(calt) * math.cos(caz);
  final fz = math.sin(calt);
  var rx = fy;
  var ry = -fx;
  var rz = 0.0;
  final rl = math.sqrt(rx * rx + ry * ry);
  if (rl < 1e-9) {
    rx = 1.0;
    ry = 0.0;
  } else {
    rx /= rl;
    ry /= rl;
  }
  final ux = ry * fz - rz * fy;
  final uy = rz * fx - rx * fz;
  final uz = rx * fy - ry * fx;
  final vx = nx * rx + ny * ux + nz * fx;
  final vy = nx * ry + ny * uy + nz * fy;
  final vz = nx * rz + ny * uz + nz * fz;
  final alt = math.asin(vz.clamp(-1.0, 1.0)) * 180.0 / math.pi;
  var az = math.atan2(vx, vy) * 180.0 / math.pi;
  az = az % 360.0;
  if (az < 0) az += 360.0;
  return (azDeg: az, altDeg: alt);
}

/// B−V 色指数 → 星色（近似黑体：蓝白 → 白 → 暖橙）。
Color skyDomeStarColor(double bv) {
  if (bv.isNaN) return const Color(0xFFF2F5FF);
  final t = bv.clamp(-0.4, 2.0);
  if (t < 0.0) {
    return Color.lerp(
      const Color(0xFF9BB8FF),
      const Color(0xFFFFFFFF),
      (t + 0.4) / 0.4,
    )!;
  }
  if (t < 0.8) {
    return Color.lerp(
      const Color(0xFFFFFFFF),
      const Color(0xFFFFF1D0),
      t / 0.8,
    )!;
  }
  return Color.lerp(
    const Color(0xFFFFF1D0),
    const Color(0xFFFFAE63),
    ((t - 0.8) / 1.2).clamp(0.0, 1.0),
  )!;
}

class _DomeStar {
  const _DomeStar(this.az, this.alt, this.vmag, this.bv, this.seed);
  final double az;
  final double alt;
  final double vmag;
  final double bv;
  final int seed;
}

/// 点选到的天空对象（星 / 太阳 / 月亮）——只存事实字段，文案在 build 按语言生成。
class _SkyInfo {
  const _SkyInfo({
    required this.kind,
    required this.nameZh,
    required this.nameEn,
    required this.az,
    required this.alt,
    this.vmag,
    this.con = '',
    this.asterism = '',
    this.moonIllum,
    this.moonWaxing = true,
    this.distAu,
    this.sizeArcmin,
    this.dsoType = '',
  });

  final String kind; // 'star' | 'sun' | 'moon'
  final String nameZh;
  final String nameEn;
  final double az;
  final double alt;
  final double? vmag;
  final String con;
  final String asterism;
  final double? moonIllum;
  final bool moonWaxing;
  final double? distAu;
  final double? sizeArcmin;
  final String dsoType;
}

/// 深空天体类型 → 本地化短标签；未知类型返回空串（不硬译）。
String _dsoTypeLabel(String type, AppLocalizations? l10n) {
  switch (type) {
    case 'cluster':
      return l10n?.skyDsoTypeCluster ?? '星团';
    case 'galaxy':
      return l10n?.skyDsoTypeGalaxy ?? '星系';
    case 'nebula':
      return l10n?.skyDsoTypeNebula ?? '星云';
    case 'supernova_remnant':
      return l10n?.skyDsoTypeSnr ?? '超新星遗迹';
    case 'double_star':
      return l10n?.skyDsoTypeDouble ?? '双星';
    case 'cluster_nebula':
      return l10n?.skyDsoTypeClusterNebula ?? '星团+星云';
    default:
      return '';
  }
}

class _DomePoint {
  const _DomePoint(
    this.az,
    this.alt,
    this.intensity,
    this.size, [
    this.dsoType = '',
    this.axisRatio,
    this.positionAngleDeg,
    this.sizeMinor,
    this.dsoZh = '',
    this.dsoEn = '',
  ]);
  final double az;
  final double alt;
  final double intensity;

  /// DSO 为视大小（角分）；银河点云为 1.0。
  final double size;

  /// DSO 类型（cluster/galaxy/nebula/supernova_remnant/double_star）；银河为空串。
  final String dsoType;

  /// 轴比（短/长，OpenNGC 提供时）；位置角（度，自北向东）；短轴角分（可选）。
  final double? axisRatio;
  final double? positionAngleDeg;
  final double? sizeMinor;

  /// DSO 中文名/西名（放大到标签阈值内显示）。
  final String dsoZh;
  final String dsoEn;
}

/// DSO 标记半径：基础符号半径与真实角径取大者（放大视场时大天体自然变大，封顶 14 逻辑像素）。
double skyDomeDsoRadiusPx({
  required double baseRadius,
  required double sizeArcmin,
  required double domeRadius,
  required double fovDeg,
}) {
  final double f = domeRadius / math.tan(fovDeg * math.pi / 720.0);
  final double angular = f * (sizeArcmin / 120.0) * (math.pi / 180.0);
  return math.max(baseRadius, angular.clamp(baseRadius, 14.0));
}

/// DSO 名称标签只在放大到 FOV ≤72° 时显示（默认 96° 全景不堆名字）。
bool skyDomeShowDsoLabels(double fovDeg) => fovDeg <= 72.0;

/// 星官名称只在进一步放大（FOV ≤60°）时显示，默认全景不堆名字。
bool skyDomeShowAsterismLabels(double fovDeg) => fovDeg <= 60.0;

class _DomeSegment {
  const _DomeSegment(this.azA, this.altA, this.azB, this.altB);
  final double azA;
  final double altA;
  final double azB;
  final double altB;
}

/// Stellarium 风格全天星图组件。
class SkyDome extends StatefulWidget {
  const SkyDome({
    super.key,
    required this.visible,
    required this.selectedName,
    required this.onSelect,
    this.station,
    this.now,
    this.navVisible = const <SatVisibility>[],
    this.assets,
    this.orientationService,
    this.lightSensor,
  });

  final List<SatVisibility> visible;
  final List<SatVisibility> navVisible;
  final String? selectedName;
  final ValueChanged<String> onSelect;
  final Station? station;
  final DateTime? now;

  /// 可注入星表（测试用）；null 时从打包资产加载（BundleSkyAssetSource）。
  final SkyAssets? assets;

  /// 可注入朝向源（测试用）；null 时在首次开启「跟随朝向」时自建
  /// ImuOrientationService（罗盘 + 加速度/陀螺仪，不带注入不启动传感器）。
  final OrientationService? orientationService;

  /// 可注入环境光服务（测试用）；null 时用真实 `mbdsdr/light`（无传感器则静默保持正常亮度）。
  final LightSensorService? lightSensor;

  @override
  State<SkyDome> createState() => _SkyDomeState();
}

class _SkyDomeState extends State<SkyDome> with TickerProviderStateMixin {
  SkyAssets? _assets;
  bool _assetError = false;

  // 视角：中心方位/仰角（度）与视场（度）。
  double _centerAz = 180.0;
  double _centerAlt = 28.0;
  double _fov = kSkyDomeFovDefault;

  // 手势起点快照。
  double _gAz = 180.0, _gAlt = 28.0, _gFov = kSkyDomeFovDefault;
  Offset _gFocal = Offset.zero;
  Size _lastSize = Size.zero;

  late final Ticker _twinkleTicker;
  final ValueNotifier<double> _phase = ValueNotifier<double>(0.0);
  late final AnimationController _flingCtl;
  late final AnimationController _moveCtl;
  double _fAz0 = 180, _fAlt0 = 28, _fFov0 = kSkyDomeFovDefault;
  double _tAz = 180, _tAlt = 28, _tFov = kSkyDomeFovDefault;

  // 天文缓存（每秒/站址/星表变化时重算；动画 tick 只重投影）。
  List<_DomeStar> _stars = const <_DomeStar>[];
  List<_DomeSegment> _segments = const <_DomeSegment>[];
  List<List<({double az, double alt, int color})>> _planetTrails =
      const <List<({double az, double alt, int color})>>[];
  List<({double az, double alt, String zh, String en, int stars})>
  _asterismLabels =
      const <({double az, double alt, String zh, String en, int stars})>[];
  List<_DomePoint> _mw = const <_DomePoint>[];
  List<_DomePoint> _dsos = const <_DomePoint>[];
  List<
    ({
      double az,
      double alt,
      double vmag,
      String zh,
      String en,
      String con,
      String asterism,
    })
  >
  _starLabels =
      const <
        ({
          double az,
          double alt,
          double vmag,
          String zh,
          String en,
          String con,
          String asterism,
        })
      >[];
  List<
    ({
      double az,
      double alt,
      String name,
      String zhName,
      String con,
      double? mag,
      double? size,
      String type,
    })
  >
  _dsoInfos =
      const <
        ({
          double az,
          double alt,
          String name,
          String zhName,
          String con,
          double? mag,
          double? size,
          String type,
        })
      >[];
  List<
    ({
      String id,
      String zh,
      String en,
      double az,
      double alt,
      double distAu,
      int color,
    })
  >
  _planets =
      const <
        ({
          String id,
          String zh,
          String en,
          double az,
          double alt,
          double distAu,
          int color,
        })
      >[];
  ({double az, double alt})? _sunPos;
  ({double az, double alt})? _moonPos;
  double _moonIllum = 0;
  bool _moonWaxing = true;
  int _astroKeySiteLat = 1 << 30;
  int _astroKeySiteLon = 1 << 30;
  int _astroKeyMs = -1;
  bool _astroDirty = true;

  // 传感器朝向跟随（罗盘航向 + 俯仰；α=0.22 低通，跨 0/360 走最短弧）。
  bool _followSensors = false;
  bool _hasSensorFix = false;
  bool _sensorFailed = false;
  StreamSubscription<DeviceOrientation>? _oriSub;
  ImuOrientationService? _ownOrientation;
  Timer? _followTimeout;
  double? _smoothAz;
  double? _smoothAlt;

  // 环境光夜间模式：lux < 8 进入、≥ 20 退出（回差避免闪烁）。
  bool _nightMode = false;
  StreamSubscription<double>? _lightSub;

  // 点选对象信息卡（星/日/月）；null 不显示。
  _SkyInfo? _info;

  // 搜索面板（亮星名 / 行星 / 月亮 / 太阳）。
  bool _searchOpen = false;
  final TextEditingController _searchCtrl = TextEditingController();

  @override
  void initState() {
    super.initState();
    _twinkleTicker = createTicker((Duration elapsed) {
      // 4s 周期内相位 0..2π。
      _phase.value = (elapsed.inMilliseconds % 4000) / 4000.0;
    })..start();
    _flingCtl = AnimationController(
      vsync: this,
      duration: const Duration(milliseconds: 520),
    )..addListener(_onFlingTick);
    _moveCtl = AnimationController(
      vsync: this,
      duration: const Duration(milliseconds: 420),
    )..addListener(_onMoveTick);
    if (widget.assets != null) {
      _assets = widget.assets;
      _astroDirty = true;
    } else {
      _loadAssets();
    }
    _startLightWatch();
  }

  void _startLightWatch() {
    if (_lightSub != null) return;
    if (widget.lightSensor == null && !kLightSensorAutoStart) return;
    final LightSensorService svc =
        widget.lightSensor ?? const LightSensorService();
    try {
      _lightSub = svc.lux().listen(
        (double lux) {
          if (!mounted) return;
          final bool dark = _nightMode ? lux < 20.0 : lux < 8.0;
          if (dark != _nightMode) setState(() => _nightMode = dark);
        },
        onError: (Object _) {
          // 无光线传感器/未授权：保持正常亮度。
        },
      );
    } catch (_) {
      _lightSub = null;
    }
  }

  Future<void> _loadAssets() async {
    try {
      final SkyAssets loaded = await const BundleSkyAssetSource().load();
      if (!mounted) return;
      setState(() {
        _assets = loaded;
        _astroDirty = true;
      });
    } catch (e) {
      // 原始异常只进调试日志；界面只显示通用可操作提示，不暴露类名/路径。
      debugPrint('SkyDome: asset load failed: $e');
      if (!mounted) return;
      setState(() => _assetError = true);
    }
  }

  @override
  void didUpdateWidget(covariant SkyDome oldWidget) {
    super.didUpdateWidget(oldWidget);
    if (widget.assets != null && !identical(widget.assets, _assets)) {
      _assets = widget.assets;
      _astroDirty = true;
    }
    final Station? st = widget.station;
    final int ms = widget.now?.toUtc().millisecondsSinceEpoch ?? -1;
    final int latKey = st == null ? (1 << 30) : (st.lat * 1e5).round();
    final int lonKey = st == null ? (1 << 30) : (st.lon * 1e5).round();
    if (latKey != _astroKeySiteLat ||
        lonKey != _astroKeySiteLon ||
        ms != _astroKeyMs) {
      _astroDirty = true;
    }
  }

  void _stopFollow() {
    _oriSub?.cancel();
    _oriSub = null;
    _followTimeout?.cancel();
    _followTimeout = null;
    _followSensors = false;
    _hasSensorFix = false;
    _sensorFailed = false;
  }

  /// 开/关「跟随朝向」：开启后视图中心跟着手机航向/俯仰走；拖动星图或再点一次即停。
  void _toggleFollow() {
    if (_followSensors) {
      setState(_stopFollow);
      return;
    }
    final OrientationService svc =
        widget.orientationService ??
        (_ownOrientation ??= ImuOrientationService());
    _flingCtl.stop();
    _moveCtl.stop();
    _smoothAz = null;
    _smoothAlt = null;
    _oriSub?.cancel();
    _followTimeout?.cancel();
    setState(() {
      _followSensors = true;
      _hasSensorFix = false;
      _sensorFailed = false;
    });
    _oriSub = svc.stream.listen(
      (DeviceOrientation o) {
        final double? h = o.heading;
        if (h == null || !mounted) return;
        // 手机平放桌面时俯仰约为负（指向地面）：跟随模式下限钳到 0°（地平线居中），
        // 避免一开跟随就整屏看地面；抬头到 82° 封顶（不翻转）。
        final double targetAlt = (o.pitch ?? 20.0).clamp(0.0, 82.0);
        setState(() {
          if (_smoothAz == null || _smoothAlt == null) {
            _smoothAz = _normAz(h);
            _smoothAlt = targetAlt;
          } else {
            double d = (h - _smoothAz!) % 360.0;
            if (d > 180.0) d -= 360.0;
            if (d < -180.0) d += 360.0;
            _smoothAz = _normAz(_smoothAz! + d * 0.22);
            _smoothAlt = _smoothAlt! + (targetAlt - _smoothAlt!) * 0.22;
          }
          _centerAz = _smoothAz!;
          _centerAlt = _smoothAlt!;
          _hasSensorFix = true;
          _sensorFailed = false;
        });
      },
      onError: (Object _) {
        if (!mounted) return;
        setState(() => _sensorFailed = true);
      },
    );
    _followTimeout = Timer(const Duration(seconds: 3), () {
      if (!mounted || !_followSensors || _hasSensorFix) return;
      setState(() {
        _stopFollow();
        _sensorFailed = true;
      });
    });
  }

  @override
  void dispose() {
    _searchCtrl.dispose();
    _lightSub?.cancel();
    _lightSub = null;
    _oriSub?.cancel();
    _followTimeout?.cancel();
    _ownOrientation?.dispose();
    _twinkleTicker.dispose();
    _phase.dispose();
    _flingCtl.dispose();
    _moveCtl.dispose();
    super.dispose();
  }

  void _recomputeAstro() {
    final SkyAssets? assets = _assets;
    final Station? st = widget.station;
    final DateTime? now = widget.now;
    if (assets == null || st == null || now == null) {
      _stars = const <_DomeStar>[];
      _segments = const <_DomeSegment>[];
      _planetTrails = const <List<({double az, double alt, int color})>>[];
      _asterismLabels =
          const <({double az, double alt, String zh, String en, int stars})>[];
      _mw = const <_DomePoint>[];
      _dsos = const <_DomePoint>[];
      _starLabels =
          const <
            ({
              double az,
              double alt,
              double vmag,
              String zh,
              String en,
              String con,
              String asterism,
            })
          >[];
      _dsoInfos =
          const <
            ({
              double az,
              double alt,
              String name,
              String zhName,
              String con,
              double? mag,
              double? size,
              String type,
            })
          >[];
      _planets =
          const <
            ({
              String id,
              String zh,
              String en,
              double az,
              double alt,
              double distAu,
              int color,
            })
          >[];
      _sunPos = null;
      _moonPos = null;
      return;
    }
    final double jd = Sgp4.julianDate(now.toUtc());
    final Map<int, ({double az, double alt})> byHip =
        <int, ({double az, double alt})>{};

    ({double az, double alt}) altAz(double ra, double dec) {
      final aa = altAzFromJ2000(
        raDeg: ra,
        decDeg: dec,
        latDeg: st.lat,
        lonDeg: st.lon,
        jdUt1: jd,
      );
      return (az: aa.azDeg, alt: aa.altDeg);
    }

    // 1) 星表：只算肉眼极限内且有星官引用或亮于 6.5 等的星。
    final List<_DomeStar> stars = <_DomeStar>[];
    for (final SkyStar s in assets.stars) {
      if (s.vmag > 6.6) continue;
      final aa = altAz(s.raDeg, s.decDeg);
      if (s.hip != 0) byHip[s.hip] = aa;
      if (aa.alt > -2.0) {
        stars.add(
          _DomeStar(
            aa.az,
            aa.alt,
            s.vmag,
            s.bv,
            (s.hip != 0 ? s.hip : s.raDeg.round() * 31 + s.decDeg.round()) &
                0x7fffffff,
          ),
        );
      }
    }

    // 2) 星官连线（端点星缺失或在地平下则跳过该段）。
    final List<_DomeSegment> segs = <_DomeSegment>[];
    for (final Asterism a in assets.catalog.asterisms) {
      for (final List<int> poly in a.polylines) {
        for (int i = 0; i + 1 < poly.length; i++) {
          final p0 = byHip[poly[i]];
          final p1 = byHip[poly[i + 1]];
          if (p0 == null || p1 == null) continue;
          if (p0.alt <= -1.0 || p1.alt <= -1.0) continue;
          segs.add(_DomeSegment(p0.az, p0.alt, p1.az, p1.alt));
        }
      }
    }

    // 2.4) 星官名称：取星官成员星（地平以上）的水平坐标单位向量平均方向，
    //      跨 0/360° 不失真；至少 2 颗可见成员才标注，按成员数排序最多 16 个。
    final List<({double az, double alt, String zh, String en, int stars})>
    astLabels = <({double az, double alt, String zh, String en, int stars})>[];
    for (final Asterism a in assets.catalog.asterisms) {
      if (a.name.isEmpty) continue;
      final Set<int> hips = <int>{};
      for (final List<int> poly in a.polylines) {
        hips.addAll(poly);
      }
      double x = 0, y = 0, z = 0;
      int n = 0;
      for (final int hip in hips) {
        final ({double az, double alt})? aa = byHip[hip];
        if (aa == null || aa.alt <= 0) continue;
        final double azr = aa.az * math.pi / 180.0;
        final double altr = aa.alt * math.pi / 180.0;
        x += math.cos(altr) * math.cos(azr);
        y += math.cos(altr) * math.sin(azr);
        z += math.sin(altr);
        n++;
      }
      if (n < 2) continue;
      final double len = math.sqrt(x * x + y * y + z * z);
      if (len <= 1e-6) continue;
      final double alt =
          math.asin((z / len).clamp(-1.0, 1.0)) * 180.0 / math.pi;
      final double az =
          ((math.atan2(y, x) * 180.0 / math.pi) % 360.0 + 360.0) % 360.0;
      astLabels.add((az: az, alt: alt, zh: a.name, en: a.enName, stars: n));
    }
    astLabels.sort((a, b) => b.stars.compareTo(a.stars));
    final List<({double az, double alt, String zh, String en, int stars})>
    asterismLabels = astLabels.length > 16
        ? astLabels.sublist(0, 16)
        : astLabels;

    // 2.5) 亮星名（星名层）：只取亮于 1.8 等且有名字的星，最多 16 颗，按亮度排序。
    final List<
      ({
        double az,
        double alt,
        double vmag,
        String zh,
        String en,
        String con,
        String asterism,
      })
    >
    starLabels =
        <
          ({
            double az,
            double alt,
            double vmag,
            String zh,
            String en,
            String con,
            String asterism,
          })
        >[];
    if (assets.names.isNotEmpty) {
      for (final SkyStar s in assets.stars) {
        if (s.vmag > 1.8 || s.hip == 0) continue;
        final StarNameEntry? ne = assets.names[s.hip];
        if (ne == null || !ne.hasName) continue;
        final aa = altAz(s.raDeg, s.decDeg);
        if (aa.alt <= 0) continue;
        starLabels.add((
          az: aa.az,
          alt: aa.alt,
          vmag: s.vmag,
          zh: ne.zh,
          en: ne.en,
          con: ne.con,
          asterism: ne.asterisms.isNotEmpty ? ne.asterisms.first : '',
        ));
      }
      starLabels.sort((a, b) => a.vmag.compareTo(b.vmag));
      if (starLabels.length > 16) {
        starLabels.removeRange(16, starLabels.length);
      }
    }

    // 3) 银河点云。
    final List<_DomePoint> mw = <_DomePoint>[];
    for (final MilkyWayPoint p in assets.milkyway) {
      final aa = altAz(p.raDeg, p.decDeg);
      if (aa.alt > -2.0) {
        mw.add(_DomePoint(aa.az, aa.alt, p.intensity, 1.0));
      }
    }

    // 4) 亮深空天体（星等可用的 M/NGC 亮目标，画小环）。
    final List<_DomePoint> dsos = <_DomePoint>[];
    final List<
      ({
        double az,
        double alt,
        String name,
        String zhName,
        String con,
        double? mag,
        double? size,
        String type,
      })
    >
    dsoInfos =
        <
          ({
            double az,
            double alt,
            String name,
            String zhName,
            String con,
            double? mag,
            double? size,
            String type,
          })
        >[];
    final DsoCatalog? dso = assets.dsoCatalog;
    if (dso != null) {
      for (final DsoObject o in dso.objects) {
        final double? mag = o.magnitude;
        if (mag == null || mag > 8.6) continue;
        final aa = altAz(o.raDeg, o.decDeg);
        if (aa.alt <= 0) continue;
        dsos.add(
          _DomePoint(
            aa.az,
            aa.alt,
            mag,
            o.sizeArcmin ?? 1.0,
            o.dsoType,
            o.axisRatio,
            o.positionAngleDeg,
            o.sizeMinorArcmin,
            o.zhName,
            o.name,
          ),
        );
        dsoInfos.add((
          az: aa.az,
          alt: aa.alt,
          name: o.name,
          zhName: o.zhName,
          con: o.constellation,
          mag: o.magnitude,
          size: o.sizeArcmin,
          type: o.dsoType,
        ));
      }
    }

    // 5) 太阳 / 月亮（当日赤道坐标低精度历表 → 地平坐标 + 月相照亮比）。
    final AzAlt sa = sunAltAz(jd: jd, latDeg: st.lat, lonDeg: st.lon);
    final AzAlt ma = moonAltAz(jd: jd, latDeg: st.lat, lonDeg: st.lon);
    final MoonPhase mp = moonPhase(jd);
    _sunPos = (az: sa.azDeg, alt: sa.altDeg);
    _moonPos = (az: ma.azDeg, alt: ma.altDeg);
    _moonIllum = mp.illuminated;
    _moonWaxing = mp.waxing;

    // 5.1) 五大行星（低精度历表 → 地平；只留地平上的）。
    final List<
      ({
        String id,
        String zh,
        String en,
        double az,
        double alt,
        double distAu,
        int color,
        double raDeg,
        double decDeg,
      })
    >
    planetsUp =
        <
          ({
            String id,
            String zh,
            String en,
            double az,
            double alt,
            double distAu,
            int color,
            double raDeg,
            double decDeg,
          })
        >[];
    for (final PlanetPosition p in planetPositions(jd)) {
      final AzAlt pa = planetAltAz(
        planet: p,
        jd: jd,
        latDeg: st.lat,
        lonDeg: st.lon,
      );
      if (pa.altDeg <= 0) continue;
      planetsUp.add((
        id: p.id,
        zh: p.nameZh,
        en: p.nameEn,
        az: pa.azDeg,
        alt: pa.altDeg,
        distAu: p.distanceAu,
        color: p.colorArgb,
        raDeg: p.raDeg,
        decDeg: p.decDeg,
      ));
    }
    _planets =
        <
          ({
            String id,
            String zh,
            String en,
            double az,
            double alt,
            double distAu,
            int color,
          })
        >[
          for (final p in planetsUp)
            (
              id: p.id,
              zh: p.zh,
              en: p.en,
              az: p.az,
              alt: p.alt,
              distAu: p.distAu,
              color: p.color,
            ),
        ];

    // 7.5) 行星轨迹：同一时刻 ±5 天、逐日采样（低精度历表），供星图背景弧线。
    final Map<String, List<({double az, double alt})>> trailPts =
        <String, List<({double az, double alt})>>{};
    for (int d = -5; d <= 5; d++) {
      final double jdD = jd + d;
      for (final PlanetPosition p in planetPositions(jdD)) {
        final AzAlt pa = planetAltAz(
          planet: p,
          jd: jdD,
          latDeg: st.lat,
          lonDeg: st.lon,
        );
        trailPts.putIfAbsent(p.id, () => <({double az, double alt})>[]).add((
          az: pa.azDeg,
          alt: pa.altDeg,
        ));
      }
    }
    final List<List<({double az, double alt, int color})>> planetTrails =
        <List<({double az, double alt, int color})>>[];
    for (final PlanetPosition p in planetPositions(jd)) {
      final List<({double az, double alt})>? pts = trailPts[p.id];
      if (pts == null) continue;
      planetTrails.add(<({double az, double alt, int color})>[
        for (final q in pts) (az: q.az, alt: q.alt, color: p.colorArgb),
      ]);
    }

    _stars = stars;
    _segments = segs;
    _planetTrails = planetTrails;
    _asterismLabels = asterismLabels;
    _mw = mw;
    _dsos = dsos;
    _dsoInfos = dsoInfos;
    _starLabels = starLabels;
  }

  void _onFlingTick() {
    final double t = Curves.decelerate.transform(_flingCtl.value);
    setState(() {
      _centerAz = _normAz(_fAz0 + (_tAz - _fAz0) * t);
      _centerAlt = _fAlt0 + (_tAlt - _fAlt0) * t;
      _fov = _fFov0 + (_tFov - _fFov0) * t;
    });
  }

  void _onMoveTick() {
    final double t = Curves.easeOutCubic.transform(_moveCtl.value);
    setState(() {
      _centerAz = _normAz(_fAz0 + (_tAz - _fAz0) * t);
      _centerAlt = _fAlt0 + (_tAlt - _fAlt0) * t;
      _fov = _fFov0 + (_tFov - _fFov0) * t;
    });
  }

  static double _normAz(double a) {
    var x = a % 360.0;
    if (x < 0) x += 360.0;
    return x;
  }

  void _animateViewTo(double az, double alt, double fov) {
    _fAz0 = _centerAz;
    _fAlt0 = _centerAlt;
    _fFov0 = _fov;
    // 走最短方位弧（避免从 350° 转到 10° 时绕大圈）。
    double d = (az - _centerAz) % 360.0;
    if (d > 180.0) d -= 360.0;
    if (d < -180.0) d += 360.0;
    _tAz = _centerAz + d;
    _tAlt = alt.clamp(-12.0, 82.0);
    _tFov = fov.clamp(kSkyDomeFovMin, kSkyDomeFovMax);
    _flingCtl.stop();
    _moveCtl.forward(from: 0);
  }

  void _focusSkyObject(_SkyInfo info) {
    setState(() {
      _info = info;
      _searchOpen = false;
    });
    _animateViewTo(info.az, info.alt, _fov);
  }

  void _onTapUp(TapUpDetails d) {
    final Size size = _lastSize;
    if (size.isEmpty) return;
    final Offset center = Offset(size.width / 2, size.height / 2);
    final double radius = math.min(size.width, size.height) * 0.5;
    String? best;
    double bestDist = 34.0;
    for (final SatVisibility v in widget.visible) {
      if (v.el <= 0) continue;
      final Offset? p = skyDomeProject(
        azDeg: v.az,
        altDeg: v.el,
        centerAzDeg: _centerAz,
        centerAltDeg: _centerAlt,
        fovDeg: _fov,
        center: center,
        radius: radius,
      );
      if (p == null) continue;
      final double dist = (p - d.localPosition).distance;
      if (dist < bestDist) {
        bestDist = dist;
        best = v.name;
      }
    }
    if (best != null) {
      widget.onSelect(best);
      if (_info != null) setState(() => _info = null);
      return;
    }

    Offset? proj(double az, double alt) => skyDomeProject(
      azDeg: az,
      altDeg: alt,
      centerAzDeg: _centerAz,
      centerAltDeg: _centerAlt,
      fovDeg: _fov,
      center: center,
      radius: radius,
    );

    _SkyInfo? pick;
    double pickDist = 26.0;
    final Offset tap = d.localPosition;

    void considerBody(
      ({double az, double alt})? pos,
      double threshold,
      _SkyInfo info,
    ) {
      if (pos == null || pos.alt <= 0) return;
      final Offset? p = proj(pos.az, pos.alt);
      if (p == null) return;
      final double dist = (p - tap).distance;
      if (dist < threshold && dist < pickDist) {
        pickDist = dist;
        pick = info;
      }
    }

    final ({double az, double alt})? sunPos = _sunPos;
    if (sunPos != null) {
      considerBody(
        sunPos,
        24.0,
        _SkyInfo(
          kind: 'sun',
          nameZh: '太阳',
          nameEn: 'Sun',
          az: sunPos.az,
          alt: sunPos.alt,
        ),
      );
    }
    final ({double az, double alt})? moonPos = _moonPos;
    if (moonPos != null) {
      considerBody(
        moonPos,
        24.0,
        _SkyInfo(
          kind: 'moon',
          nameZh: '月亮',
          nameEn: 'Moon',
          az: moonPos.az,
          alt: moonPos.alt,
          moonIllum: _moonIllum,
          moonWaxing: _moonWaxing,
        ),
      );
    }
    for (final p in _planets) {
      considerBody(
        (az: p.az, alt: p.alt),
        22.0,
        _SkyInfo(
          kind: 'planet',
          nameZh: p.zh,
          nameEn: p.en,
          az: p.az,
          alt: p.alt,
          distAu: p.distAu,
        ),
      );
    }
    for (final ({
          double az,
          double alt,
          double vmag,
          String zh,
          String en,
          String con,
          String asterism,
        })
        l
        in _starLabels) {
      considerBody(
        (az: l.az, alt: l.alt),
        20.0,
        _SkyInfo(
          kind: 'star',
          nameZh: l.zh,
          nameEn: l.en,
          az: l.az,
          alt: l.alt,
          vmag: l.vmag,
          con: l.con,
          asterism: l.asterism,
        ),
      );
    }
    for (final d in _dsoInfos) {
      considerBody(
        (az: d.az, alt: d.alt),
        15.0,
        _SkyInfo(
          kind: 'dso',
          nameZh: d.zhName.isNotEmpty ? d.zhName : d.name,
          nameEn: d.name,
          az: d.az,
          alt: d.alt,
          vmag: d.mag,
          con: d.con,
          sizeArcmin: d.size,
          dsoType: d.type,
        ),
      );
    }
    if (pick != null) {
      setState(() => _info = pick);
    } else if (_info != null) {
      setState(() => _info = null);
    }
  }

  @override
  Widget build(BuildContext context) {
    final AppLocalizations? l10n = AppLocalizations.of(context);
    final bool ready =
        _assets != null && widget.station != null && widget.now != null;
    return LayoutBuilder(
      builder: (BuildContext context, BoxConstraints constraints) {
        final Size size = Size(constraints.maxWidth, constraints.maxHeight);
        _lastSize = size;
        if (ready && _astroDirty) {
          _astroKeySiteLat = (widget.station!.lat * 1e5).round();
          _astroKeySiteLon = (widget.station!.lon * 1e5).round();
          _astroKeyMs = widget.now!.toUtc().millisecondsSinceEpoch;
          _astroDirty = false;
          _recomputeAstro();
        }
        final String lang = Localizations.localeOf(context).languageCode;
        final bool preferEn = lang != 'zh' && lang != 'ja';
        final List<({double az, double alt, String text})> starLabelTexts =
            _starLabels
                .map(
                  (l) => (
                    az: l.az,
                    alt: l.alt,
                    text: preferEn && l.en.isNotEmpty
                        ? l.en
                        : (l.zh.isNotEmpty ? l.zh : l.en),
                  ),
                )
                .where((l) => l.text.isNotEmpty)
                .toList(growable: false);
        final List<({double az, double alt, String text})> asterismLabelTexts =
            _asterismLabels
                .map(
                  (l) => (
                    az: l.az,
                    alt: l.alt,
                    text: preferEn && l.en.isNotEmpty
                        ? l.en
                        : (l.zh.isNotEmpty ? l.zh : l.en),
                  ),
                )
                .where((l) => l.text.isNotEmpty)
                .toList(growable: false);
        final String query = _searchCtrl.text.trim().toLowerCase();
        List<_SkyInfo> searchHits = const <_SkyInfo>[];
        if (query.isNotEmpty) {
          final List<_SkyInfo> all = <_SkyInfo>[];
          for (final l in _starLabels) {
            final bool match = skySearchMatches(
              query: query,
              nameZh: l.zh,
              nameEn: l.en,
              con: l.con,
              asterism: l.asterism,
            );
            if (!match || (l.zh.isEmpty && l.en.isEmpty)) continue;
            all.add(
              _SkyInfo(
                kind: 'star',
                nameZh: l.zh,
                nameEn: l.en,
                az: l.az,
                alt: l.alt,
                vmag: l.vmag,
                con: l.con,
                asterism: l.asterism,
              ),
            );
          }
          for (final p in _planets) {
            final bool match = skySearchMatches(
              query: query,
              nameZh: p.zh,
              nameEn: p.en,
            );
            if (!match) continue;
            all.add(
              _SkyInfo(
                kind: 'planet',
                nameZh: p.zh,
                nameEn: p.en,
                az: p.az,
                alt: p.alt,
                distAu: p.distAu,
              ),
            );
          }
          final ({double az, double alt})? mp = _moonPos;
          if (mp != null &&
              skySearchMatches(
                query: query,
                nameZh: '月亮',
                nameEn: 'Moon',
                extra: const <String>['lunar', '月球'],
              )) {
            all.add(
              _SkyInfo(
                kind: 'moon',
                nameZh: '月亮',
                nameEn: 'Moon',
                az: mp.az,
                alt: mp.alt,
                moonIllum: _moonIllum,
                moonWaxing: _moonWaxing,
              ),
            );
          }
          final ({double az, double alt})? sp = _sunPos;
          if (sp != null &&
              skySearchMatches(
                query: query,
                nameZh: '太阳',
                nameEn: 'Sun',
                extra: const <String>['sol'],
              )) {
            all.add(
              _SkyInfo(
                kind: 'sun',
                nameZh: '太阳',
                nameEn: 'Sun',
                az: sp.az,
                alt: sp.alt,
              ),
            );
          }
          if (all.length > 6) all.removeRange(6, all.length);
          searchHits = all;
        }
        final String domeSemanticsLabel =
            l10n?.skyDomeSemanticsLabel ??
            '全天星图：可拖动旋转、双指缩放、点选天体查看信息';
        final String? selectedName = widget.selectedName;
        return ClipRRect(
          borderRadius: BorderRadius.circular(AppTokens.radiusCard),
          child: Stack(
            fit: StackFit.expand,
            children: <Widget>[
              Semantics(
                container: true,
                label: domeSemanticsLabel,
                value: (selectedName != null && selectedName.isNotEmpty)
                    ? selectedName
                    : null,
                child: GestureDetector(
                behavior: HitTestBehavior.opaque,
                onTapUp: _onTapUp,
                onScaleStart: (ScaleStartDetails d) {
                  if (_followSensors) setState(_stopFollow);
                  _flingCtl.stop();
                  _moveCtl.stop();
                  _gAz = _centerAz;
                  _gAlt = _centerAlt;
                  _gFov = _fov;
                  _gFocal = d.localFocalPoint;
                },
                onScaleUpdate: (ScaleUpdateDetails d) {
                  if (size.isEmpty) return;
                  final double degPerPx =
                      _fov / math.max(80.0, math.min(size.width, size.height));
                  final Offset df = d.localFocalPoint - _gFocal;
                  setState(() {
                    if (d.pointerCount >= 2 && d.scale > 0.01) {
                      _fov = (_gFov / d.scale).clamp(
                        kSkyDomeFovMin,
                        kSkyDomeFovMax,
                      );
                    }
                    _centerAz = _normAz(_gAz - df.dx * degPerPx);
                    _centerAlt = (_gAlt + df.dy * degPerPx).clamp(-12.0, 82.0);
                  });
                },
                onScaleEnd: (ScaleEndDetails d) {
                  final Offset v = d.velocity.pixelsPerSecond;
                  if (v.distance < 80.0 || size.isEmpty) return;
                  final double degPerPx =
                      _fov / math.max(80.0, math.min(size.width, size.height));
                  _fAz0 = _centerAz;
                  _fAlt0 = _centerAlt;
                  _fFov0 = _fov;
                  _tAz = _centerAz - v.dx * degPerPx * 0.22;
                  _tAlt = (_centerAlt + v.dy * degPerPx * 0.22).clamp(
                    -12.0,
                    82.0,
                  );
                  _tFov = _fov;
                  _flingCtl.forward(from: 0);
                },
                child: CustomPaint(
                  painter: _SkyDomePainter(
                    stars: _stars,
                    segments: _segments,
                    milkyway: _mw,
                    dsos: _dsos,
                    sun: _sunPos,
                    moon: _moonPos,
                    moonIllum: _moonIllum,
                    moonWaxing: _moonWaxing,
                    sunLabel: l10n?.skyDomeSun ?? '太阳',
                    moonLabel: l10n?.skyDomeMoon ?? '月亮',
                    starLabels: starLabelTexts,
                    asterismLabels: asterismLabelTexts,
                    planets: _planets,
                    planetTrails: _planetTrails,
                    preferEn: preferEn,
                    sunAltDeg: _sunPos?.alt ?? -90.0,
                    visible: widget.visible,
                    navVisible: widget.navVisible,
                    selectedName: widget.selectedName,
                    station: widget.station,
                    now: widget.now,
                    centerAz: _centerAz,
                    centerAlt: _centerAlt,
                    fov: _fov,
                    phase: _phase,
                    repaint: _phase,
                  ),
                  child: const SizedBox.expand(),
                ),
              ),
              ),
              if (_nightMode)
                IgnorePointer(
                  child: DecoratedBox(
                    key: const Key('sky-dome-night'),
                    decoration: const BoxDecoration(color: Color(0x33FF2D2D)),
                  ),
                ),
              if (_searchOpen)
                Positioned(
                  left: AppTokens.spacingM,
                  right: AppTokens.spacingM,
                  top: AppTokens.spacingM,
                  child: Material(
                    color: const Color(0xF008121F),
                    borderRadius: BorderRadius.circular(AppTokens.radiusCard),
                    child: Padding(
                      padding: const EdgeInsets.all(AppTokens.spacingS),
                      child: Column(
                        mainAxisSize: MainAxisSize.min,
                        crossAxisAlignment: CrossAxisAlignment.start,
                        children: <Widget>[
                          TextField(
                            key: const Key('sky-dome-search-field'),
                            controller: _searchCtrl,
                            autofocus: true,
                            style: AppTokens.body.copyWith(
                              fontSize: 13,
                              color: const Color(0xFFE6F0FF),
                            ),
                            decoration: InputDecoration(
                              isDense: true,
                              hintText:
                                  l10n?.skyDomeSearchHint ?? '搜索亮星 / 行星 / 月亮…',
                              hintStyle: const TextStyle(
                                color: Color(0xFF7D93B2),
                                fontSize: 12,
                              ),
                              prefixIcon: const Icon(
                                Icons.search,
                                size: 16,
                                color: Color(0xFFA6C8FF),
                              ),
                              prefixIconConstraints: const BoxConstraints(
                                minWidth: 30,
                              ),
                              contentPadding: const EdgeInsets.symmetric(
                                horizontal: 4,
                                vertical: 8,
                              ),
                              border: OutlineInputBorder(
                                borderRadius: BorderRadius.circular(
                                  AppTokens.radiusPill,
                                ),
                                borderSide: const BorderSide(
                                  color: Color(0x557FB4E8),
                                ),
                              ),
                              enabledBorder: OutlineInputBorder(
                                borderRadius: BorderRadius.circular(
                                  AppTokens.radiusPill,
                                ),
                                borderSide: const BorderSide(
                                  color: Color(0x557FB4E8),
                                ),
                              ),
                            ),
                            onChanged: (_) => setState(() {}),
                            onSubmitted: (_) {
                              if (searchHits.isNotEmpty) {
                                _focusSkyObject(searchHits.first);
                              }
                            },
                          ),
                          if (query.isNotEmpty && searchHits.isEmpty)
                            Padding(
                              padding: const EdgeInsets.only(
                                top: AppTokens.spacingS,
                              ),
                              child: Text(
                                l10n?.skyDomeSearchNoResult ?? '没有匹配的亮星/行星',
                                style: AppTokens.auxiliary.copyWith(
                                  fontSize: AppTokens.annotationFontSize,
                                  color: const Color(0xFF9FB8D8),
                                ),
                              ),
                            ),
                          if (searchHits.isNotEmpty)
                            Padding(
                              padding: const EdgeInsets.only(
                                top: AppTokens.spacingS,
                              ),
                              child: Wrap(
                                spacing: AppTokens.spacingS,
                                runSpacing: AppTokens.spacingS,
                                children: <Widget>[
                                  for (final _SkyInfo h in searchHits)
                                    ActionChip(
                                      key: ValueKey<String>(
                                        'sky-dome-search-hit-${h.kind}-${h.nameZh}-${h.nameEn}',
                                      ),
                                      visualDensity: VisualDensity.compact,
                                      label: Text(
                                        preferEn && h.nameEn.isNotEmpty
                                            ? h.nameEn
                                            : (h.nameZh.isNotEmpty
                                                  ? h.nameZh
                                                  : h.nameEn),
                                        style: const TextStyle(fontSize: 12),
                                      ),
                                      onPressed: () => _focusSkyObject(h),
                                    ),
                                ],
                              ),
                            ),
                        ],
                      ),
                    ),
                  ),
                ),
              // 顶部提示：模式 + 手势（搜索面板展开时让位，避免盖住输入框）。
              if (!_searchOpen)
                Positioned(
                  left: AppTokens.spacingM,
                  top: AppTokens.spacingM,
                child: Container(
                  padding: const EdgeInsets.symmetric(
                    horizontal: AppTokens.spacingM,
                    vertical: AppTokens.spacingS,
                  ),
                  decoration: BoxDecoration(
                    color: const Color(0x9908121F),
                    borderRadius: BorderRadius.circular(AppTokens.radiusPill),
                    border: Border.all(color: const Color(0x337FB4E8)),
                  ),
                  child: Row(
                    mainAxisSize: MainAxisSize.min,
                    children: <Widget>[
                      const Icon(
                        Icons.auto_awesome,
                        size: 12,
                        color: Color(0xFFA6C8FF),
                      ),
                      const SizedBox(width: AppTokens.spacingS),
                      Text(
                        _followSensors && !_hasSensorFix
                            ? (l10n?.skyDomeFollowWaiting ?? '朝向跟随中：等待罗盘/姿态…')
                            : (_sensorFailed
                                  ? (l10n?.skyDomeFollowFailed ??
                                        '未取到罗盘/姿态：请检查传感器或校准后再试')
                                  : (l10n?.skyDomeHint ??
                                        '拖动环视 · 双指缩放 · 点选卫星')),
                        style: AppTokens.auxiliary.copyWith(
                          fontSize: AppTokens.annotationFontSize,
                          color: _sensorFailed
                              ? AppTokens.warning
                              : const Color(0xFFCFE0FA),
                        ),
                      ),
                    ],
                  ),
                ),
              ),
              if (_assetError)
                Center(
                  child: Text(
                    l10n == null
                        ? '星表不可用：读取失败，请重试或重装应用'
                        : l10n.skyDomeAssetUnavailable(l10n.skyDomeAssetErrorHint),
                    style: AppTokens.auxiliary.copyWith(
                      color: AppTokens.warning,
                    ),
                    textAlign: TextAlign.center,
                  ),
                ),
              Positioned(
                right: AppTokens.spacingM,
                bottom: AppTokens.spacingM,
                child: Column(
                  mainAxisSize: MainAxisSize.min,
                  children: <Widget>[
                    Material(
                      color: _searchOpen
                          ? const Color(0xCC1A3352)
                          : const Color(0x9908121F),
                      shape: const CircleBorder(
                        side: BorderSide(color: Color(0x337FB4E8)),
                      ),
                      child: IconButton(
                        key: const Key('sky-dome-search'),
                        tooltip: l10n?.skyDomeSearch ?? '搜索',
                        icon: const Icon(
                          Icons.search,
                          size: AppTokens.iconSizeInlineLg,
                          color: Color(0xFFA6C8FF),
                        ),
                        onPressed: () {
                          setState(() {
                            _searchOpen = !_searchOpen;
                            if (!_searchOpen) _searchCtrl.clear();
                          });
                        },
                      ),
                    ),
                    const SizedBox(height: AppTokens.spacingS),
                    Material(
                      color: _followSensors
                          ? const Color(0xCC16351F)
                          : const Color(0x9908121F),
                      shape: CircleBorder(
                        side: BorderSide(
                          color: _followSensors
                              ? const Color(0xAA7DCC7D)
                              : const Color(0x337FB4E8),
                        ),
                      ),
                      child: IconButton(
                        key: const Key('sky-dome-follow'),
                        tooltip: l10n?.skyDomeFollow ?? '跟随朝向',
                        icon: Icon(
                          _followSensors
                              ? Icons.explore
                              : Icons.explore_outlined,
                          size: AppTokens.iconSizeInlineLg,
                          color: _followSensors
                              ? const Color(0xFF9EF0A0)
                              : const Color(0xFFA6C8FF),
                        ),
                        onPressed: _toggleFollow,
                      ),
                    ),
                    const SizedBox(height: AppTokens.spacingS),
                    Material(
                      color: const Color(0x9908121F),
                      shape: const CircleBorder(
                        side: BorderSide(color: Color(0x337FB4E8)),
                      ),
                      child: IconButton(
                        key: const Key('sky-dome-reset'),
                        tooltip: l10n?.skyDomeReset ?? '回中',
                        icon: const Icon(
                          Icons.my_location,
                          size: AppTokens.iconSizeInlineLg,
                          color: Color(0xFFA6C8FF),
                        ),
                        onPressed: () {
                          if (_followSensors) setState(_stopFollow);
                          _animateViewTo(180.0, 28.0, kSkyDomeFovDefault);
                        },
                      ),
                    ),
                  ],
                ),
              ),
              if (_info != null)
                Positioned(
                  left: AppTokens.spacingM,
                  top: 52,
                  child: _SkyInfoCard(
                    key: const Key('sky-dome-info-card'),
                    info: _info!,
                    preferEn: preferEn,
                    lang: lang,
                    l10n: l10n,
                    onClose: () => setState(() => _info = null),
                  ),
                ),
              Positioned(
                left: AppTokens.spacingM,
                bottom: AppTokens.spacingM,
                child: Row(
                  children: <Widget>[
                    const Icon(
                      Icons.public,
                      size: 12,
                      color: Color(0xFF8FA9CA),
                    ),
                    const SizedBox(width: AppTokens.spacingS),
                    Text(
                      'AZ ${_centerAz.toStringAsFixed(0)}° · ALT ${_centerAlt.toStringAsFixed(0)}° · FOV ${_fov.toStringAsFixed(0)}°${_nightMode ? ' · ${l10n?.skyDomeNightOn ?? '夜间（环境光）'}' : ''}',
                      style: AppTokens.auxiliary.copyWith(
                        fontSize: AppTokens.annotationFontSize,
                        color: const Color(0xFF8FA9CA),
                      ),
                    ),
                  ],
                ),
              ),
            ],
          ),
        );
      },
    );
  }
}

({Rect rect, Offset anchor})? _placeLabelAvoiding({
  required Offset point,
  required double labelWidth,
  required double labelHeight,
  required Size canvasSize,
  required List<Rect> occupied,
  double pad = 2,
  double anchorRadius = 8,
}) {
  final List<Offset> anchors = <Offset>[
    Offset(
      point.dx - labelWidth / 2,
      point.dy - anchorRadius - pad - labelHeight,
    ),
    Offset(point.dx + anchorRadius, point.dy - labelHeight - pad),
    Offset(point.dx + anchorRadius + pad, point.dy - labelHeight / 2),
    Offset(point.dx + anchorRadius, point.dy + pad),
    Offset(point.dx - labelWidth / 2, point.dy + anchorRadius + pad),
    Offset(point.dx - anchorRadius - labelWidth, point.dy + pad),
    Offset(
      point.dx - anchorRadius - pad - labelWidth,
      point.dy - labelHeight / 2,
    ),
    Offset(point.dx - anchorRadius - labelWidth, point.dy - labelHeight - pad),
  ];
  for (final Offset a in anchors) {
    final Rect r = Rect.fromLTWH(a.dx, a.dy, labelWidth, labelHeight);
    if (r.left < 2 ||
        r.top < 2 ||
        r.right > canvasSize.width - 2 ||
        r.bottom > canvasSize.height - 2) {
      continue;
    }
    if (occupied.any((Rect o) => o.overlaps(r.inflate(1)))) continue;
    return (rect: r, anchor: a);
  }
  return null;
}

/// 月亮盈亏方向文案：按 waxing 取 skyDomeWaxing / skyDomeWaning；
/// 修复此前无论盈亏都取「盈」的问题。
String skyMoonTrendText({
  required bool waxing,
  required String lang,
  required bool preferEn,
  AppLocalizations? l10n,
}) {
  final String zh = waxing ? '盈' : '亏';
  final String en = waxing ? 'waxing' : 'waning';
  final String ja = waxing ? '満ちていく' : '欠けていく';
  final String fallback = lang == 'zh' ? zh : (preferEn ? en : ja);
  return waxing
      ? (l10n?.skyDomeWaxing ?? fallback)
      : (l10n?.skyDomeWaning ?? fallback);
}

class _SkyInfoCard extends StatelessWidget {
  const _SkyInfoCard({
    super.key,
    required this.info,
    required this.preferEn,
    required this.lang,
    required this.l10n,
    required this.onClose,
  });

  final _SkyInfo info;
  final bool preferEn;
  final String lang;
  final AppLocalizations? l10n;
  final VoidCallback onClose;

  @override
  Widget build(BuildContext context) {
    final int alt = info.alt.round();
    final int az = info.az.round() % 360;
    final String altAz =
        l10n?.skyDomeInfoAltAz('$alt', '$az') ?? '高度 $alt° · 方位 $az°';
    String title;
    final List<String> sub = <String>[];
    if (info.kind == 'star') {
      final String name = preferEn && info.nameEn.isNotEmpty
          ? info.nameEn
          : (info.nameZh.isNotEmpty ? info.nameZh : info.nameEn);
      title = name;
      if (info.vmag != null) {
        sub.add(
          l10n?.skyDomeInfoStarMag(info.vmag!.toStringAsFixed(1)) ??
              '视星等 ${info.vmag!.toStringAsFixed(1)}',
        );
      }
      if (info.con.isNotEmpty) {
        sub.add(l10n?.skyDomeInfoStarCon(info.con) ?? '星座 ${info.con}');
      }
      if (info.asterism.isNotEmpty) {
        sub.add(
          l10n?.skyDomeInfoStarAsterism(info.asterism) ?? '星官 ${info.asterism}',
        );
      }
      sub.add(altAz);
    } else if (info.kind == 'dso') {
      title = preferEn && info.nameEn.isNotEmpty
          ? info.nameEn
          : (info.nameZh.isNotEmpty ? info.nameZh : info.nameEn);
      final String typeLabel = _dsoTypeLabel(info.dsoType, l10n);
      if (typeLabel.isNotEmpty) sub.add(typeLabel);
      if (info.vmag != null) {
        sub.add(
          l10n?.skyDomeInfoStarMag(info.vmag!.toStringAsFixed(1)) ??
              '视星等 ${info.vmag!.toStringAsFixed(1)}',
        );
      }
      if (info.con.isNotEmpty) {
        sub.add(l10n?.skyDomeInfoStarCon(info.con) ?? '星座 ${info.con}');
      }
      if (info.sizeArcmin != null) {
        final double sz = info.sizeArcmin!;
        final String szText = sz >= 10
            ? sz.round().toString()
            : sz.toStringAsFixed(1);
        sub.add(l10n?.skyDomeInfoSizeArcmin(szText) ?? '视大小 $szText′');
      }
      sub.add(altAz);
    } else if (info.kind == 'planet') {
      title = preferEn && info.nameEn.isNotEmpty
          ? info.nameEn
          : (info.nameZh.isNotEmpty ? info.nameZh : info.nameEn);
      if (info.distAu != null) {
        final String au = info.distAu!.toStringAsFixed(2);
        sub.add(l10n?.skyDomeInfoDistanceAu(au) ?? '距离 $au AU');
      }
      sub.add(altAz);
      sub.add(l10n?.skyDomeInfoLowPrecision ?? '低精度历表');
    } else if (info.kind == 'moon') {
      final int pct = ((info.moonIllum ?? 0) * 100).round();
      final String trend = skyMoonTrendText(
        waxing: info.moonWaxing,
        lang: lang,
        preferEn: preferEn,
        l10n: l10n,
      );
      title =
          l10n?.skyDomeInfoMoonPhase('$pct', trend) ?? '月亮 · 照亮 $pct%（$trend）';
      sub.add(altAz);
      sub.add(l10n?.skyDomeInfoLowPrecision ?? '低精度历表');
    } else {
      title = l10n?.skyDomeSun ?? '太阳';
      sub.add(altAz);
      sub.add(l10n?.skyDomeInfoLowPrecision ?? '低精度历表');
    }
    return Container(
      constraints: const BoxConstraints(maxWidth: 250),
      padding: const EdgeInsets.fromLTRB(
        AppTokens.spacingM,
        AppTokens.spacingS,
        AppTokens.spacingS,
        AppTokens.spacingS,
      ),
      decoration: BoxDecoration(
        color: const Color(0xE008121F),
        borderRadius: BorderRadius.circular(AppTokens.radiusCard),
        border: Border.all(color: const Color(0x557FB4E8)),
      ),
      child: Row(
        mainAxisSize: MainAxisSize.min,
        crossAxisAlignment: CrossAxisAlignment.start,
        children: <Widget>[
          Flexible(
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              mainAxisSize: MainAxisSize.min,
              children: <Widget>[
                Text(
                  title,
                  style: AppTokens.body.copyWith(
                    fontSize: 13,
                    fontWeight: FontWeight.w600,
                    color: const Color(0xFFE6F0FF),
                  ),
                ),
                Text(
                  sub.join(' · '),
                  style: AppTokens.auxiliary.copyWith(
                    fontSize: AppTokens.annotationFontSize,
                    color: const Color(0xFF9FB8D8),
                  ),
                ),
              ],
            ),
          ),
          IconButton(
            key: const Key('sky-dome-info-close'),
            tooltip: l10n?.skyDomeInfoClose ?? '关闭',
            padding: EdgeInsets.zero,
            constraints: const BoxConstraints(
              minWidth: AppTokens.touchMin,
              minHeight: AppTokens.touchMin,
            ),
            iconSize: 14,
            icon: const Icon(Icons.close, color: Color(0xFF9FB8D8)),
            onPressed: onClose,
          ),
        ],
      ),
    );
  }
}

class _SkyDomePainter extends CustomPainter {
  _SkyDomePainter({
    required this.stars,
    required this.segments,
    required this.milkyway,
    required this.dsos,
    this.sun,
    this.moon,
    this.moonIllum = 0,
    this.moonWaxing = true,
    this.sunLabel = '太阳',
    this.moonLabel = '月亮',
    this.starLabels = const <({double az, double alt, String text})>[],
    this.asterismLabels = const <({double az, double alt, String text})>[],
    this.planetTrails = const <List<({double az, double alt, int color})>>[],
    this.planets =
        const <
          ({
            String id,
            String zh,
            String en,
            double az,
            double alt,
            double distAu,
            int color,
          })
        >[],
    this.preferEn = false,
    this.sunAltDeg = -90.0,
    required this.visible,
    required this.navVisible,
    required this.selectedName,
    required this.station,
    required this.now,
    required this.centerAz,
    required this.centerAlt,
    required this.fov,
    required this.phase,
    super.repaint,
  });

  final List<_DomeStar> stars;
  final List<_DomeSegment> segments;
  final List<_DomePoint> milkyway;
  final List<_DomePoint> dsos;
  final ({double az, double alt})? sun;
  final ({double az, double alt})? moon;
  final double moonIllum;
  final bool moonWaxing;
  final String sunLabel;
  final String moonLabel;
  final List<({double az, double alt, String text})> starLabels;
  final List<({double az, double alt, String text})> asterismLabels;
  final List<List<({double az, double alt, int color})>> planetTrails;
  final List<
    ({
      String id,
      String zh,
      String en,
      double az,
      double alt,
      double distAu,
      int color,
    })
  >
  planets;
  final bool preferEn;

  /// 当前太阳高度（度）；用于昼夜/晨昏背景与星点淡出。
  final double sunAltDeg;
  final List<SatVisibility> visible;
  final List<SatVisibility> navVisible;
  final String? selectedName;
  final Station? station;
  final DateTime? now;
  final double centerAz;
  final double centerAlt;
  final double fov;
  final ValueNotifier<double> phase;

  // 轨迹采样与 SkyRadar 同口径：±10 分钟、30 s 步长，只留真实传播的仰角>0 点。
  static const int _kTrajHalfMin = 10;
  static const int _kTrajStepS = 30;

  List<({double az, double el})> _sampleSelectedTrajectory(
    Tle tle,
    DateTime nowUtc,
  ) {
    final Station? st = station;
    if (st == null) return const <({double az, double el})>[];
    final List<({double az, double el})> out = <({double az, double el})>[];
    try {
      final Sgp4 sat = Sgp4(tle);
      final DateTime start = nowUtc.subtract(
        const Duration(minutes: _kTrajHalfMin),
      );
      final DateTime end = nowUtc.add(const Duration(minutes: _kTrajHalfMin));
      DateTime t = start;
      while (!t.isAfter(end)) {
        final AzEl a = azElAt(sat, t, st);
        if (a.el > 0) out.add((az: a.az, el: a.el));
        t = t.add(const Duration(seconds: _kTrajStepS));
      }
    } on Sgp4Exception {
      return const <({double az, double el})>[];
    }
    return out;
  }

  List<({double az, double el})> _sampleArc(Tle tle, DateTime nowUtc) {
    final Station? st = station;
    if (st == null) return const <({double az, double el})>[];
    final List<({double az, double el})> out = <({double az, double el})>[];
    try {
      final Sgp4 sat = Sgp4(tle);
      DateTime t = nowUtc;
      final DateTime end = t.add(const Duration(minutes: 20));
      while (t.isBefore(end)) {
        t = t.add(const Duration(seconds: 30));
        final AzEl a = azElAt(sat, t, st);
        out.add((az: a.az, el: a.el));
        if (a.el <= 0.0) break;
      }
    } on Sgp4Exception {
      return const <({double az, double el})>[];
    }
    return out;
  }

  void _paintSunMoon(
    Canvas canvas,
    Size size,
    Offset? Function(double az, double alt) proj,
  ) {
    bool onScreen(Offset o) =>
        o.dx > -60 &&
        o.dx < size.width + 60 &&
        o.dy > -60 &&
        o.dy < size.height + 60;

    final ({double az, double alt})? s = sun;
    if (s != null && s.alt > -0.5) {
      final Offset? o = proj(s.az, s.alt);
      if (o != null && onScreen(o)) {
        const Color warm = Color(0xFFFFB74D);
        canvas.drawCircle(
          o,
          46,
          Paint()
            ..color = warm.withValues(alpha: 0.06)
            ..blendMode = BlendMode.plus,
        );
        canvas.drawCircle(
          o,
          30,
          Paint()
            ..color = warm.withValues(alpha: 0.12)
            ..blendMode = BlendMode.plus,
        );
        canvas.drawCircle(
          o,
          18,
          Paint()
            ..color = warm.withValues(alpha: 0.22)
            ..blendMode = BlendMode.plus,
        );
        canvas.drawCircle(
          o,
          7.5,
          Paint()
            ..color = const Color(0xFFFFE9B8)
            ..blendMode = BlendMode.plus,
        );
        canvas.drawCircle(o, 4.2, Paint()..color = const Color(0xFFFFF8E1));
        _paintBodyText(
          canvas,
          size,
          o + const Offset(11, -7),
          sunLabel,
          const Color(0xFFFFE082),
        );
      }
    }

    final ({double az, double alt})? m = moon;
    if (m != null && m.alt > -0.5) {
      final Offset? o = proj(m.az, m.alt);
      if (o != null && onScreen(o)) {
        const double r = 8.5;
        canvas.drawCircle(
          o,
          r * 2.4,
          Paint()
            ..color = const Color(0xFFCFE3FF).withValues(alpha: 0.10)
            ..blendMode = BlendMode.plus,
        );
        canvas.drawCircle(
          o,
          r,
          Paint()..color = const Color(0xFFE9EEF8).withValues(alpha: 0.95),
        );
        final double f = moonIllum.clamp(0.0, 1.0);
        // 两个等半径圆错位近似月相：f=1 全亮，f=0 全暗，f=0.5 半亮。
        final double d = 2 * r * f;
        final Offset shadowCenter = o + Offset(moonWaxing ? -d : d, 0);
        canvas.drawCircle(
          shadowCenter,
          r,
          Paint()..color = const Color(0xFF06101F).withValues(alpha: 0.93),
        );
        canvas.drawCircle(
          o,
          r,
          Paint()
            ..color = const Color(0xFFB9CCE8).withValues(alpha: 0.55)
            ..style = PaintingStyle.stroke
            ..strokeWidth = 0.7,
        );
        _paintBodyText(
          canvas,
          size,
          o + const Offset(12, 1),
          '$moonLabel ${(f * 100).round()}%',
          const Color(0xFFD9E6FF),
        );
      }
    }
  }

  void _paintPlanetTrails(
    Canvas canvas,
    Size size,
    Offset? Function(double az, double alt) proj,
  ) {
    if (planetTrails.isEmpty) return;
    final double vis = skyDomeStarVisibilityFactor(sunAltDeg);
    if (vis <= 0.02) return;
    for (final List<({double az, double alt, int color})> trail
        in planetTrails) {
      for (int i = 0; i + 1 < trail.length; i++) {
        final ({double az, double alt, int color}) p0 = trail[i];
        final ({double az, double alt, int color}) p1 = trail[i + 1];
        if (p0.alt <= -1.0 || p1.alt <= -1.0) continue;
        final Offset? a = proj(p0.az, p0.alt);
        final Offset? b = proj(p1.az, p1.alt);
        if (a == null || b == null) continue;
        if ((a.dx - b.dx).abs() > size.width * 1.2 ||
            (a.dy - b.dy).abs() > size.height * 1.2) {
          continue;
        }
        canvas.drawLine(
          a,
          b,
          Paint()
            ..color = Color(p1.color).withValues(alpha: 0.26 * vis)
            ..strokeWidth = 1.1
            ..strokeCap = StrokeCap.round
            ..style = PaintingStyle.stroke,
        );
      }
    }
  }

  void _paintPlanets(
    Canvas canvas,
    Size size,
    Offset? Function(double az, double alt) proj,
    List<Rect> occupied,
  ) {
    if (planets.isEmpty) return;
    for (final p in planets) {
      final Offset? o = proj(p.az, p.alt);
      if (o == null) continue;
      if (o.dx < 6 ||
          o.dx > size.width - 6 ||
          o.dy < 6 ||
          o.dy > size.height - 6) {
        continue;
      }
      final Color c = Color(p.color);
      canvas.drawCircle(
        o,
        13,
        Paint()
          ..color = c.withValues(alpha: 0.16)
          ..blendMode = BlendMode.plus,
      );
      canvas.drawCircle(o, 7, Paint()..color = c.withValues(alpha: 0.28));
      canvas.drawCircle(o, 3.2, Paint()..color = c);
      canvas.drawCircle(
        o,
        5.8,
        Paint()
          ..color = c.withValues(alpha: 0.45)
          ..style = PaintingStyle.stroke
          ..strokeWidth = 0.8,
      );
      final TextPainter tp = TextPainter(
        text: TextSpan(
          text: preferEn ? p.en : p.zh,
          style: TextStyle(
            color: c.withValues(alpha: 0.96),
            fontSize: 10.5,
            fontWeight: FontWeight.w700,
          ),
        ),
        textDirection: TextDirection.ltr,
      )..layout();
      final ({Rect rect, Offset anchor})? placed = _placeLabelAvoiding(
        point: o,
        labelWidth: tp.width,
        labelHeight: tp.height,
        canvasSize: size,
        occupied: occupied,
        pad: 2,
        anchorRadius: 7,
      );
      if (placed == null) continue;
      tp.paint(canvas, placed.rect.topLeft);
      occupied.add(placed.rect);
    }
  }

  void _paintStarLabels(
    Canvas canvas,
    Size size,
    Offset? Function(double az, double alt) proj,
    List<Rect> occupied,
  ) {
    if (starLabels.isEmpty) return;
    if (skyDomeStarVisibilityFactor(sunAltDeg) <= 0.05) return;
    for (final ({double az, double alt, String text}) l in starLabels) {
      final Offset? o = proj(l.az, l.alt);
      if (o == null) continue;
      if (o.dx < 8 ||
          o.dx > size.width - 8 ||
          o.dy < 8 ||
          o.dy > size.height - 8) {
        continue;
      }
      final TextPainter tp = TextPainter(
        text: TextSpan(
          text: l.text,
          style: const TextStyle(
            color: Color(0xB8CFE0FA),
            fontSize: 9.5,
            fontWeight: FontWeight.w500,
          ),
        ),
        textDirection: TextDirection.ltr,
      )..layout();
      final ({Rect rect, Offset anchor})? placed = _placeLabelAvoiding(
        point: o,
        labelWidth: tp.width,
        labelHeight: tp.height,
        canvasSize: size,
        occupied: occupied,
        pad: 2,
        anchorRadius: 6,
      );
      if (placed == null) continue;
      tp.paint(canvas, placed.rect.topLeft);
      occupied.add(placed.rect);
    }
  }

  void _paintBodyText(
    Canvas canvas,
    Size size,
    Offset anchor,
    String text,
    Color color,
  ) {
    final TextPainter tp = TextPainter(
      text: TextSpan(
        text: text,
        style: TextStyle(
          color: color,
          fontSize: 10,
          fontWeight: FontWeight.w600,
        ),
      ),
      textDirection: TextDirection.ltr,
    )..layout();
    double dx = anchor.dx;
    double dy = anchor.dy;
    if (dx + tp.width > size.width - 4) dx = size.width - 4 - tp.width;
    if (dy < 4) dy = 4;
    if (dy + tp.height > size.height - 4) dy = size.height - 4 - tp.height;
    tp.paint(canvas, Offset(dx, dy));
  }

  @override
  void paint(Canvas canvas, Size size) {
    final Offset center = Offset(size.width / 2, size.height / 2);
    final double radius = math.min(size.width, size.height) * 0.5;
    final double ph = phase.value;

    Offset? proj(double az, double alt) => skyDomeProject(
      azDeg: az,
      altDeg: alt,
      centerAzDeg: centerAz,
      centerAltDeg: centerAlt,
      fovDeg: fov,
      center: center,
      radius: radius,
    );

    // 1) 天空大气渐层：随太阳高度在夜/晨昏/昼之间插值。
    final double starVis = skyDomeStarVisibilityFactor(sunAltDeg);
    final Rect all = Offset.zero & size;
    canvas.drawRect(
      all,
      Paint()
        ..shader = LinearGradient(
          begin: Alignment.topCenter,
          end: Alignment.bottomCenter,
          colors: skyDomeBackgroundColors(sunAltDeg),
          stops: const <double>[0.0, 0.42, 0.78, 1.0],
        ).createShader(all),
    );

    // 2) 银河：按强度分桶的加法混合点云（柔和不抢星点；白天按可见度淡出）。
    if (milkyway.isNotEmpty && starVis > 0.02) {
      final List<List<Offset>> buckets = List<List<Offset>>.generate(
        6,
        (_) => <Offset>[],
      );
      for (final _DomePoint p in milkyway) {
        final Offset? o = proj(p.az, p.alt);
        if (o == null) continue;
        if (o.dx < -40 ||
            o.dx > size.width + 40 ||
            o.dy < -40 ||
            o.dy > size.height + 40) {
          continue;
        }
        final int b = ((p.intensity.clamp(0.0, 1.0)) * 5).round();
        buckets[b].add(o);
      }
      for (int b = 0; b < buckets.length; b++) {
        if (buckets[b].isEmpty) continue;
        final double a =
            (0.035 + 0.055 * b / 5.0) * (0.85 + 0.15 * _wave(ph, b)) * starVis;
        canvas.drawPoints(
          PointMode.points,
          buckets[b],
          Paint()
            ..color = const Color(0xFFBFD4FF).withValues(alpha: a)
            ..strokeWidth = 2.4 + b * 0.35
            ..strokeCap = StrokeCap.round
            ..blendMode = BlendMode.plus,
        );
      }
    }

    // 3) 星官连线（青白细线，低透明度；白天淡出）。
    if (segments.isNotEmpty && starVis > 0.02) {
      final Paint linePaint = Paint()
        ..color = const Color(0xFFA6FFFF).withValues(alpha: 0.30 * starVis)
        ..strokeWidth = 0.85
        ..style = PaintingStyle.stroke;
      for (final _DomeSegment s in segments) {
        final Offset? a = proj(s.azA, s.altA);
        final Offset? b = proj(s.azB, s.altB);
        if (a == null || b == null) continue;
        if ((a.dx - b.dx).abs() > size.width * 1.6 ||
            (a.dy - b.dy).abs() > size.height * 1.6) {
          continue;
        }
        canvas.drawLine(a, b, linePaint);
      }
    }

    // 4) 地平线 / 地面 / 四正方位。
    _paintHorizon(canvas, size, proj);

    // 4.5) 星官名称（放大到 FOV ≤60°）：画在成员星平均方向；与 DSO 名 /
    //      亮星名 / 行星名 / 卫星标签共用同一避让表，放不下跳过。
    // 标签避让矩形跨层共享：星官名 → DSO 名 → 亮星名 → 行星名 → 卫星标签。
    final List<Rect> labelOccupied = <Rect>[];
    if (skyDomeShowAsterismLabels(fov) &&
        starVis > 0.02 &&
        asterismLabels.isNotEmpty) {
      for (final ({double az, double alt, String text}) l in asterismLabels) {
        final Offset? o = proj(l.az, l.alt);
        if (o == null) continue;
        if (o.dx < 12 ||
            o.dx > size.width - 12 ||
            o.dy < 12 ||
            o.dy > size.height - 12) {
          continue;
        }
        final TextPainter tp = TextPainter(
          text: TextSpan(
            text: l.text,
            style: TextStyle(
              color: const Color(0xFF9FB7D9).withValues(alpha: 0.62 * starVis),
              fontSize: 10,
              fontWeight: FontWeight.w500,
              letterSpacing: 1.2,
            ),
          ),
          textDirection: TextDirection.ltr,
        )..layout();
        final ({Rect rect, Offset anchor})? placed = _placeLabelAvoiding(
          point: o,
          labelWidth: tp.width + 6,
          labelHeight: tp.height + 3,
          canvasSize: size,
          occupied: labelOccupied,
          pad: 2,
          anchorRadius: 0,
        );
        if (placed == null) continue;
        tp.paint(canvas, placed.rect.topLeft + const Offset(3, 1));
        labelOccupied.add(placed.rect);
      }
    }

    // 5) 亮深空天体：按类型着色 + 角径随放大增长（白天淡出）。
    for (final _DomePoint d in dsos) {
      if (starVis <= 0.02) break;
      final Offset? o = proj(d.az, d.alt);
      if (o == null) continue;
      if (o.dx < -10 ||
          o.dx > size.width + 10 ||
          o.dy < -10 ||
          o.dy > size.height + 10) {
        continue;
      }
      final double base = (3.2 - (d.intensity - 5.0) * 0.35).clamp(1.4, 3.4);
      final double r = skyDomeDsoRadiusPx(
        baseRadius: base,
        sizeArcmin: d.size,
        domeRadius: radius,
        fovDeg: fov,
      );
      final Color c = switch (d.dsoType) {
        'cluster' => const Color(0xFF67D6C6),
        'galaxy' => const Color(0xFF9BC7FF),
        'nebula' => const Color(0xFFD58CFF),
        'supernova_remnant' => const Color(0xFFFF9E80),
        'double_star' => const Color(0xFFFFE08A),
        _ => const Color(0xFF67D6C6),
      };
      if (d.dsoType == 'nebula' || d.dsoType == 'supernova_remnant') {
        canvas.drawCircle(
          o,
          r,
          Paint()..color = c.withValues(alpha: 0.08 * starVis),
        );
      }
      final Paint stroke = Paint()
        ..color = c.withValues(alpha: 0.62 * starVis)
        ..style = PaintingStyle.stroke
        ..strokeWidth = r > 4 ? 1.1 : 0.9;
      // 星系/星云/星团+星云：有轴比时按椭圆画；位置角已知时按天球 PA（北起向东）
      // 通过投影小步长的屏幕方向旋转（未知 PA 取屏幕水平，不臆造角度）。
      final double? ar = d.axisRatio;
      final double minorRatio = (ar != null && ar > 0 && ar < 1)
          ? ar
          : (d.sizeMinor != null && d.size > 0
                ? (d.sizeMinor! / d.size).clamp(0.05, 1.0)
                : 1.0);
      final bool useEllipse =
          (d.dsoType == 'galaxy' ||
              d.dsoType == 'nebula' ||
              d.dsoType == 'cluster_nebula') &&
          minorRatio < 0.95;
      if (useEllipse) {
        double angle = 0.0;
        final double? pa = d.positionAngleDeg;
        if (pa != null) {
          const double deltaDeg = 0.5;
          final double paRad = pa * math.pi / 180.0;
          final double alt2 = (d.alt + deltaDeg * math.cos(paRad)).clamp(
            -89.9,
            89.9,
          );
          final double cosAlt = math
              .cos(d.alt * math.pi / 180.0)
              .abs()
              .clamp(0.05, 1.0);
          final double az2 = d.az + deltaDeg * math.sin(paRad) / cosAlt;
          final Offset? p2 = proj(az2, alt2);
          if (p2 != null && (p2 - o).distance > 0.01) {
            angle = math.atan2(p2.dy - o.dy, p2.dx - o.dx);
          }
        }
        canvas.save();
        canvas.translate(o.dx, o.dy);
        canvas.rotate(angle);
        canvas.drawOval(
          Rect.fromCenter(
            center: Offset.zero,
            width: r * 2,
            height: r * 2 * minorRatio,
          ),
          stroke,
        );
        canvas.restore();
      } else {
        canvas.drawCircle(o, r, stroke);
      }
      if (skyDomeShowDsoLabels(fov) &&
          (d.dsoZh.isNotEmpty || d.dsoEn.isNotEmpty)) {
        final String label = preferEn && d.dsoEn.isNotEmpty
            ? d.dsoEn
            : (d.dsoZh.isNotEmpty ? d.dsoZh : d.dsoEn);
        final TextPainter tp = TextPainter(
          text: TextSpan(
            text: label,
            style: TextStyle(
              color: c.withValues(alpha: 0.82 * starVis),
              fontSize: 9,
              fontWeight: FontWeight.w500,
            ),
          ),
          textDirection: TextDirection.ltr,
        )..layout();
        final ({Rect rect, Offset anchor})? placed = _placeLabelAvoiding(
          point: o,
          labelWidth: tp.width,
          labelHeight: tp.height,
          canvasSize: size,
          occupied: labelOccupied,
          pad: 2,
          anchorRadius: r + 2,
        );
        if (placed != null) {
          tp.paint(canvas, placed.rect.topLeft);
          labelOccupied.add(placed.rect);
        }
      }
    }

    // 6) 星点：视星等 → 半径/亮度；B−V → 颜色；60fps 闪烁；亮星带加法光晕；白天淡出。
    for (final _DomeStar s in stars) {
      if (starVis <= 0.02) break;
      final Offset? o = proj(s.az, s.alt);
      if (o == null) continue;
      if (o.dx < -6 ||
          o.dx > size.width + 6 ||
          o.dy < -6 ||
          o.dy > size.height + 6) {
        continue;
      }
      final double tw = 1.0 - 0.26 * _twinkle(s.seed, ph);
      final double r = (0.55 + (6.6 - s.vmag) * 0.42).clamp(0.55, 4.6);
      final Color base = skyDomeStarColor(s.bv);
      final double alpha =
          ((0.98 - s.vmag * 0.085).clamp(0.32, 0.98)) * tw * starVis;
      if (r > 1.25) {
        canvas.drawCircle(
          o,
          r * 2.6,
          Paint()
            ..color = base.withValues(alpha: 0.10 * tw * starVis)
            ..blendMode = BlendMode.plus,
        );
      }
      canvas.drawCircle(
        o,
        r,
        Paint()..color = base.withValues(alpha: alpha.clamp(0.0, 1.0)),
      );
    }

    // 6.5) 太阳 / 月亮（低精度历表；地平以下不画）。
    _paintSunMoon(canvas, size, proj);

    // 6.6) 亮星名：避让已占用标签，放不下就跳过。
    _paintStarLabels(canvas, size, proj, labelOccupied);

    // 6.7) 五大行星：彩色点 + 细环 + 名称。
    _paintPlanetTrails(canvas, size, proj);
    _paintPlanets(canvas, size, proj, labelOccupied);

    // 7) 导航卫星（预测）：暗空心圈，不抢真实轨道目标。
    final Paint navPaint = Paint()
      ..color = AppTokens.warning.withValues(alpha: 0.42)
      ..style = PaintingStyle.stroke
      ..strokeWidth = 1.0;
    for (final SatVisibility v in navVisible) {
      if (v.el <= 0) continue;
      final Offset? o = proj(v.az, v.el);
      if (o == null) continue;
      if (o.dx < -4 ||
          o.dx > size.width + 4 ||
          o.dy < -4 ||
          o.dy > size.height + 4) {
        continue;
      }
      canvas.drawCircle(o, 2.4, navPaint);
    }

    // 8) 过境轨迹（真实传播采样）：未来弧淡琥珀；选中轨迹绿高亮。
    final DateTime? nowUtc = now?.toUtc();
    if (nowUtc != null) {
      for (final SatVisibility v in visible) {
        if (v.el <= 0) continue;
        final bool sel = v.name == selectedName;
        if (!sel) continue;
        final List<({double az, double el})> traj = _sampleSelectedTrajectory(
          v.tle,
          nowUtc,
        );
        _paintTrack(
          canvas,
          size,
          proj,
          traj,
          const Color(0xFF7DCC7D),
          0.85,
          1.8,
        );
      }
      for (final SatVisibility v in visible) {
        if (v.el <= 0 || v.name == selectedName) continue;
        final List<({double az, double el})> arc = _sampleArc(v.tle, nowUtc);
        if (arc.length < 2) continue;
        _paintTrack(
          canvas,
          size,
          proj,
          arc,
          const Color(0xFFFFD166),
          0.22,
          1.1,
        );
      }
    }

    // 9) 卫星点 + 标签（选中优先；与星图标签共用避让表）。
    final List<Rect> occupied = labelOccupied;
    final List<SatVisibility> ordered = <SatVisibility>[
      ...visible.where((SatVisibility v) => v.name == selectedName),
      ...visible.where((SatVisibility v) => v.name != selectedName),
    ];
    int labelled = 0;
    for (final SatVisibility v in ordered) {
      if (v.el <= 0) continue;
      final Offset? o = proj(v.az, v.el);
      if (o == null) continue;
      if (o.dx < -6 ||
          o.dx > size.width + 6 ||
          o.dy < -6 ||
          o.dy > size.height + 6) {
        continue;
      }
      final bool sel = v.name == selectedName;
      if (sel) {
        final double pulse = 8.0 + 5.0 * _wave(ph, 2);
        canvas.drawCircle(
          o,
          pulse,
          Paint()
            ..color = const Color(0xFF7DCC7D).withValues(alpha: 0.45)
            ..style = PaintingStyle.stroke
            ..strokeWidth = 1.6,
        );
        canvas.drawCircle(o, 4.4, Paint()..color = const Color(0xFF9EF0A0));
      } else {
        canvas.drawCircle(o, 3.4, Paint()..color = const Color(0xFFF5F8FF));
        canvas.drawCircle(
          o,
          6.2,
          Paint()
            ..color = const Color(0xFFF5F8FF).withValues(alpha: 0.18)
            ..style = PaintingStyle.stroke
            ..strokeWidth = 1.0,
        );
      }
      if (sel || labelled < 5) {
        final TextPainter tp = TextPainter(
          text: TextSpan(
            text: v.name,
            style: TextStyle(
              color: sel ? const Color(0xFFB6F5B8) : const Color(0xFFDCE7F8),
              fontSize: 10.5,
              fontWeight: sel ? FontWeight.w600 : FontWeight.w400,
            ),
          ),
          textDirection: TextDirection.ltr,
        )..layout(maxWidth: 120);
        final double lw = tp.width + 8;
        final double lh = tp.height + 4;
        final ({Rect rect, Offset anchor})? placed = _placeLabelAvoiding(
          point: o,
          labelWidth: lw,
          labelHeight: lh,
          canvasSize: size,
          occupied: occupied,
          pad: 2,
          anchorRadius: 8,
        );
        if (placed != null) {
          occupied.add(placed.rect);
          canvas.drawRRect(
            RRect.fromRectAndRadius(placed.rect, const Radius.circular(4)),
            Paint()..color = const Color(0x9908121F),
          );
          tp.paint(canvas, Offset(placed.rect.left + 4, placed.rect.top + 2));
          if (!sel) labelled++;
        }
      }
    }
  }

  void _paintTrack(
    Canvas canvas,
    Size size,
    Offset? Function(double az, double alt) proj,
    List<({double az, double el})> pts,
    Color color,
    double alpha,
    double width,
  ) {
    if (pts.length < 2) return;
    final Paint paint = Paint()
      ..color = color.withValues(alpha: alpha)
      ..style = PaintingStyle.stroke
      ..strokeWidth = width
      ..strokeCap = StrokeCap.round;
    final Path path = Path();
    Offset? prev;
    for (final ({double az, double el}) p in pts) {
      final Offset? o = proj(p.az, p.el);
      if (o == null) {
        prev = null;
        continue;
      }
      if (o.dx < -size.width ||
          o.dx > size.width * 2 ||
          o.dy < -size.height ||
          o.dy > size.height * 2) {
        prev = null;
        continue;
      }
      if (prev != null && (o - prev).distance < size.width * 0.8) {
        path.moveTo(prev.dx, prev.dy);
        path.lineTo(o.dx, o.dy);
      }
      prev = o;
    }
    canvas.drawPath(path, paint);
  }

  void _paintHorizon(
    Canvas canvas,
    Size size,
    Offset? Function(double az, double alt) proj,
  ) {
    // 采样方位 0..360（含 360 以便收口），把地平线可见部分连成折线。
    final List<Offset?> samples = <Offset?>[];
    for (int a = 0; a <= 360; a += 2) {
      samples.add(proj(a.toDouble(), 0.0));
    }
    // 逐个连续段填地面（地平面以下）并画地平线亮边。
    int i = 0;
    while (i < samples.length) {
      if (samples[i] == null) {
        i++;
        continue;
      }
      final List<Offset> run = <Offset>[samples[i]!];
      int j = i + 1;
      while (j < samples.length && samples[j] != null) {
        final Offset p = samples[j]!;
        if ((p - run.last).distance > size.longestSide * 1.2) break;
        run.add(p);
        j++;
      }
      if (run.length >= 2 && run.first.dx <= size.width + 40) {
        final Path ground = Path()..moveTo(run.first.dx, run.first.dy);
        for (int k = 1; k < run.length; k++) {
          ground.lineTo(run[k].dx, run[k].dy);
        }
        ground
          ..lineTo(run.last.dx, size.height + 2)
          ..lineTo(run.first.dx, size.height + 2)
          ..close();
        final Rect bounds = ground.getBounds();
        canvas.drawPath(
          ground,
          Paint()
            ..shader = const LinearGradient(
              begin: Alignment.topCenter,
              end: Alignment.bottomCenter,
              colors: <Color>[Color(0xFF0A1220), Color(0xFF05080F)],
            ).createShader(bounds),
        );
        // 地平线辉光 + 亮边。
        final Path line = Path()..moveTo(run.first.dx, run.first.dy);
        for (int k = 1; k < run.length; k++) {
          line.lineTo(run[k].dx, run[k].dy);
        }
        canvas.drawPath(
          line,
          Paint()
            ..color = const Color(0xFF7FB4E8).withValues(alpha: 0.16)
            ..style = PaintingStyle.stroke
            ..strokeWidth = 7
            ..maskFilter = const MaskFilter.blur(BlurStyle.normal, 4),
        );
        canvas.drawPath(
          line,
          Paint()
            ..color = const Color(0xFF9CC4F2).withValues(alpha: 0.75)
            ..style = PaintingStyle.stroke
            ..strokeWidth = 1.6,
        );
      }
      i = j;
    }
    // 四正方位。
    const List<(double, String, bool)> cardinals = <(double, String, bool)>[
      (0.0, 'N', true),
      (90.0, 'E', false),
      (180.0, 'S', false),
      (270.0, 'W', false),
    ];
    for (final (double az, String label, bool north) in cardinals) {
      final Offset? o = proj(az, 0.0);
      if (o == null) continue;
      if (o.dx < 8 ||
          o.dx > size.width - 8 ||
          o.dy < 8 ||
          o.dy > size.height - 8) {
        continue;
      }
      final TextPainter tp = TextPainter(
        text: TextSpan(
          text: label,
          style: TextStyle(
            color: north ? const Color(0xFFFFD166) : const Color(0xFFB8D2F2),
            fontSize: north ? 15 : 13,
            fontWeight: north ? FontWeight.w700 : FontWeight.w500,
          ),
        ),
        textDirection: TextDirection.ltr,
      )..layout();
      tp.paint(canvas, Offset(o.dx - tp.width / 2, o.dy - tp.height - 6));
    }
  }

  static double _wave(double phase01, int seed) {
    return 0.5 + 0.5 * math.sin(phase01 * 2 * math.pi + seed * 1.7);
  }

  static double _twinkle(int seed, double phase01) {
    // 每颗星用自身种子取不同相位/频率，避免整屏同频呼吸。
    final double f1 = 1 + (seed % 3);
    final double p = phase01 * 2 * math.pi;
    return 0.5 +
        0.35 * math.sin(p * f1 + seed * 0.61) +
        0.15 * math.sin(p * (f1 + 1) + seed * 0.27);
  }

  @override
  bool shouldRepaint(covariant _SkyDomePainter old) {
    return old.stars != stars ||
        old.segments != segments ||
        old.planetTrails != planetTrails ||
        old.asterismLabels != asterismLabels ||
        old.milkyway != milkyway ||
        old.dsos != dsos ||
        old.visible != visible ||
        old.navVisible != navVisible ||
        old.selectedName != selectedName ||
        old.station != station ||
        old.now != now ||
        old.centerAz != centerAz ||
        old.centerAlt != centerAlt ||
        old.fov != fov;
  }
}
