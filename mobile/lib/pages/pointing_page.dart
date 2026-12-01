/// 指天视图：把手机举起来，天空按真实朝向铺在屏幕上。
///
/// 与「天空过境」页的分工
/// ----------------------
/// * 过境页回答「什么时候、朝哪个方向」——列表 + 雷达 + 时间滑条；
/// * 本页回答「我现在正对着什么」——透视视场随航向/俯仰/横滚实时转，
///   星点与星官线按当前站址/时刻现算，目标卫星给「向左/右转多少度」。
///
/// 口径
/// ----
/// * 投影、坐标链、叠加全部复用 `astro/` 下已有的唯一实现
///   （`sky_projection` / `sky_transform` / `asterism_overlay`），不另写一套；
/// * 朝向只来自真实传感器：没有航向角就**不画天空**（不用 0° 假装朝北）；
///   只有俯仰缺失时按水平视角显示并在状态条写明；
/// * 罗盘只承诺「大致天区」：状态条给最近 20 个航向样本的**观测波动**
///   （不是标称精度），并提供会话内手动对齐（+/-5°，退出即清零、不落盘）；
/// * 星表/星官目录来自打包资产，读不到就报真实原因（`SkyAssetException`）。
///
/// 性能
/// ----
/// 整帧重算约 9 千颗星的坐标换算，按传感器事件节流到 ~14 Hz（70 ms），
/// 不做空间索引——优化要等实测数字说话。
library;

import 'dart:async';
import 'dart:math' as math;
import 'dart:ui' as ui;

import 'package:flutter/material.dart';
import 'package:image_picker/image_picker.dart';

import '../app/station_controller.dart';
import '../app/tokens.dart';
import '../astro/asterism_overlay.dart';
import '../astro/coordinates.dart';
import '../astro/dso.dart';
import '../astro/sgp4.dart';
import '../camera/camera_capture_service.dart';
import '../camera/camera_scene.dart';
import '../camera/captured_frame.dart';
import '../astro/sky_assets.dart';
import '../astro/sky_projection.dart';
import '../astro/sky_transform.dart';
import '../astro/star_names.dart';
import '../astro/tle.dart';
import '../models/satellite.dart';
import '../services/device_gateway_client.dart';
import '../services/orientation_service.dart';
import '../services/pose_reporter.dart';
import '../services/sky_frame_solver.dart';
import '../widgets/camera_capture_sheet.dart';
import '../widgets/empty_state.dart';

/// 三档视场（度，按短边）：广角找星 / 常规 / 望远镜视场。
const List<double> kPointingFovs = <double>[60, 25, 8];

/// 航向波动窗口：最近 20 个姿态事件（约 1.4–2 s，取决于传感器事件率）。
const int kHeadingWindowSize = 20;

/// `pointingGuidanceText` 在方位与仰角都进入 ±5° 时返回的原样文案。
const String kPointingAlignedGuidance = '方位在 ±5° 内 · 仰角在 ±5° 内';

/// 航向观测波动（度），用圆周统计而不是线性极差。
///
/// 口径：把每个航向角转成单位向量后求平均矢量，合矢量长度
/// `R = |Σe^{iθ}| / n`，取圆周标准差近似 `spread = sqrt(-2·ln R)`
/// （小角时 ≈ 样本标准差），再折算成度。跨 0°/360° 的样本因此不会被
/// 当成大波动。
///
/// 这是**观测到的波动**，不是传感器标称精度，也不承诺指向误差上界；
/// 样本数 < 5 或含非有限值时返回 null（不拿一两个点编数字）。
double? headingSpreadDeg(List<double> recentHeadings) {
  if (recentHeadings.length < 5) return null;
  double sumSin = 0;
  double sumCos = 0;
  for (final double deg in recentHeadings) {
    if (!deg.isFinite) return null;
    final double rad = deg * math.pi / 180.0;
    sumSin += math.sin(rad);
    sumCos += math.cos(rad);
  }
  final int n = recentHeadings.length;
  final double resultant = math.sqrt(sumSin * sumSin + sumCos * sumCos) / n;
  if (resultant >= 1.0) return 0.0;
  // R→0 时对数发散；夹到极小值，并把结果限制在物理上可能的最大值 180°。
  final double safe = math.max(resultant, 1e-9);
  final double spreadRad = math.sqrt(-2.0 * math.log(safe));
  return (spreadRad * 180.0 / math.pi).clamp(0.0, 180.0).toDouble();
}

/// 目标方位/仰角与当前姿态的差，折算成一句人能执行的指令。
///
/// 纯函数，便于单测：正方位差 = 向右（顺时针）转，正仰角差 = 抬头。
String pointingGuidanceText({
  required double headingDeg,
  required double pitchDeg,
  required double targetAzDeg,
  required double targetElDeg,
  double toleranceDeg = 5,
}) {
  if (targetElDeg < 0) {
    return '目标在地平线下（仰角 ${targetElDeg.toStringAsFixed(0)}°），等它升起';
  }
  final double deltaAz =
      (targetAzDeg - headingDeg + 540.0) % 360.0 - 180.0; // [-180, 180)
  final double deltaEl = targetElDeg - pitchDeg;
  final List<String> parts = <String>[];
  if (deltaAz.abs() <= toleranceDeg) {
    parts.add('方位在 ±${toleranceDeg.toStringAsFixed(0)}° 内');
  } else if (deltaAz > 0) {
    parts.add('向右转 ${deltaAz.toStringAsFixed(0)}°');
  } else {
    parts.add('向左转 ${(-deltaAz).toStringAsFixed(0)}°');
  }
  if (deltaEl.abs() <= toleranceDeg) {
    parts.add('仰角在 ±${toleranceDeg.toStringAsFixed(0)}° 内');
  } else if (deltaEl > 0) {
    parts.add('抬头 ${deltaEl.toStringAsFixed(0)}°');
  } else {
    parts.add('低头 ${(-deltaEl).toStringAsFixed(0)}°');
  }
  return parts.join(' · ');
}

/// 指天视图页面。
///
/// [site] 为空 → 诚实空态（没有站址就无法把 J2000 星表换算到地平）；
/// [orientationStream] / [assetSource] / [clock] 供测试注入。
class PointingPage extends StatefulWidget {
  const PointingPage({
    super.key,
    this.site,
    this.stationController,
    this.orientationStream,
    this.assetSource,
    this.targetAzDeg,
    this.targetElDeg,
    this.targetTle,
    this.targetLabel,
    this.clock,
    this.minFrame = const Duration(milliseconds: 70),
    this.sensorTimeout = const Duration(milliseconds: 1500),
    this.poseReporter,
    this.skyFrameSolver,
    this.cameraCaptureService,
    this.autoReportPeriod = const Duration(seconds: 1),
  });

  final SkySite? site;

  /// 共享有效测站状态；非 null 时实时消费，忽略 [site] 的一次性快照。
  final StationController? stationController;
  final Stream<DeviceOrientation>? orientationStream;
  final SkyAssetSource? assetSource;
  final double? targetAzDeg;
  final double? targetElDeg;

  /// 真实目标星历；非 null 时每次站址/时刻变化都重新 SGP4 传播，
  /// [targetAzDeg]/[targetElDeg] 只作为无星历调用方的静态几何。
  final Tle? targetTle;
  final String? targetLabel;
  final DateTime Function()? clock;

  /// 整帧重算节流（测试传 Duration.zero 关掉）。
  final Duration minFrame;

  /// 多久没收到任何姿态事件就判定「传感器不可用」并显示真实原因。
  final Duration sensorTimeout;

  /// 已配对时的位姿上报器（lens/eyepiece）。null = 不显示上报控件。
  final PoseReporter? poseReporter;

  /// 唯一解算入口 `/sky/frame` 的客户端；null = 不显示取图解算控件。
  final SkyFrameSolver? skyFrameSolver;

  /// 相机取帧服务；测试可注入，默认走真实 `camera` 插件。
  final CameraCaptureService? cameraCaptureService;

  /// 自动连续上报的周期（默认 1 Hz；测试可缩短）。
  final Duration autoReportPeriod;

  @override
  State<PointingPage> createState() => _PointingPageState();
}

class _PointingPageState extends State<PointingPage> {
  SkyAssets? _assets;
  SkyOverlayEngine? _engine;
  String? _assetError;

  DeviceOrientation _orientation = DeviceOrientation.unavailable;
  StreamSubscription<DeviceOrientation>? _sub;
  OrientationService? _ownedService;

  /// 是否收到过任何姿态事件（区分「还没读到」与「确实没有传感器」）。
  bool _gotOrientation = false;
  bool _sensorTimedOut = false;
  Timer? _sensorTimer;
  Timer? _targetTicker;

  double _fov = kPointingFovs.first;
  DateTime _lastFrame = DateTime.fromMillisecondsSinceEpoch(0);

  /// 最近 [kHeadingWindowSize] 个航向样本（滚动窗口，仅用于算观测波动）。
  final List<double> _recentHeadings = <double>[];

  /// 手动对齐偏移（度，会话内有效，页面退出即清零，不落盘）。
  double _manualOffsetDeg = 0;

  @override
  void initState() {
    super.initState();
    widget.stationController?.addListener(_onStationChanged);
    _bindOrientation();
    _loadAssets();
    _syncTargetTicker();
    _sensorTimer = Timer(widget.sensorTimeout, () {
      if (!mounted || _gotOrientation) return;
      setState(() => _sensorTimedOut = true);
    });
  }

  void _syncTargetTicker() {
    _targetTicker?.cancel();
    _targetTicker = widget.targetTle == null
        ? null
        : Timer.periodic(const Duration(seconds: 1), (_) {
            if (mounted) setState(() {});
          });
  }

  void _bindOrientation() {
    final Stream<DeviceOrientation>? injected = widget.orientationStream;
    if (injected != null) {
      _sub = injected.listen(_onOrientation);
      return;
    }
    final OrientationService service = ImuOrientationService();
    _ownedService = service;
    _sub = service.stream.listen(_onOrientation);
  }

  void _onOrientation(DeviceOrientation value) {
    final DateTime now = DateTime.now();
    if (now.difference(_lastFrame) < widget.minFrame) return;
    _lastFrame = now;
    if (!mounted) return;
    setState(() {
      _orientation = value;
      _gotOrientation = true;
      final double? heading = value.heading;
      if (heading == null) {
        // 罗盘掉了：窗口清空，波动必须重新从样本不足开始，不沿用旧数据。
        _recentHeadings.clear();
      } else {
        _recentHeadings.add(heading);
        if (_recentHeadings.length > kHeadingWindowSize) {
          _recentHeadings.removeAt(0);
        }
      }
    });
  }

  /// 原始航向 + 手动偏移，归一到 [0, 360)。
  double _effectiveHeading(double rawHeadingDeg) =>
      (rawHeadingDeg + _manualOffsetDeg) % 360.0;

  /// 手动对齐只改本页会话内的偏移，**不写** settings/prefs。
  void _nudgeHeading(double deltaDeg) {
    setState(() {
      double next = (_manualOffsetDeg + deltaDeg) % 360.0;
      if (next > 180.0) next -= 360.0;
      if (next < -180.0) next += 360.0;
      _manualOffsetDeg = next;
    });
  }

  /// 上报中标志与最近一次结果（成功/失败都如实写在这一行，不弹假成功）。
  bool _poseBusy = false;
  String? _poseNote;

  /// 相机取帧服务（懒创建；只有用户打开相机面板才会碰平台通道）。
  late final CameraCaptureService _cameraService =
      widget.cameraCaptureService ?? CameraCaptureService();

  /// 最近拍到的一帧与上报结果；只在拍过之后显示顶部缩略条。
  CapturedFrame? _lastCapture;
  String? _captureNote;

  /// 取图解算：上传中标志、最近一次回执文案、相机视场先验输入。
  bool _frameBusy = false;
  String? _frameNote;
  final TextEditingController _frameFovController =
      TextEditingController(text: '60');

  /// 自动连续上报（M3.1 后续）：显式开关，默认关闭；只复用 [PoseReporter]，
  /// 不引入后台服务。传感器读不到时跳过该拍，不补 0°；条件失效则自动停。
  bool _autoReporting = false;
  bool _autoInFlight = false;
  int _autoSent = 0;
  Timer? _autoTimer;
  String? _autoNote;

  /// 最近一帧的准星识别结果缓存（供「上报位姿」附带给目镜角色用）。
  ///
  /// 在 `_buildSky` 里直接赋值、不 setState：它只服务用户点击上报，
  /// 不参与本帧渲染，下一帧重算也无妨。
  CenterStarIdentification? _lastCenterId;

  /// 准星优先命中 DSO 时缓存给位姿上报；不把旁边恒星冒充准星目标。
  DsoHit? _lastCenterDso;

  SkySite? get _effectiveSite {
    final StationController? controller = widget.stationController;
    if (controller == null) return widget.site;
    final station = controller.station;
    return station == null
        ? null
        : SkySite(latDeg: station.lat, lonDeg: station.lon);
  }

  void _onStationChanged() {
    if (!mounted) return;
    setState(() {
      // 换站后旧准星识别不再对应当前天空，也不能继续附带给位姿上报。
      _lastCenterDso = null;
      _lastCenterId = null;
    });
  }

  @override
  void didUpdateWidget(covariant PointingPage oldWidget) {
    super.didUpdateWidget(oldWidget);
    if (oldWidget.stationController != widget.stationController) {
      oldWidget.stationController?.removeListener(_onStationChanged);
      widget.stationController?.addListener(_onStationChanged);
      _onStationChanged();
    }
    if (oldWidget.targetTle != widget.targetTle) _syncTargetTicker();
  }

  Future<void> _reportPose() async {
    final PoseReporter? reporter = widget.poseReporter;
    if (reporter == null || _poseBusy) return;
    final double? heading = _orientation.heading;
    final double? pitch = _orientation.pitch;
    if (heading == null || pitch == null) {
      setState(
        () => _poseNote =
            '上报失败：缺少${heading == null ? '罗盘航向' : 'IMU 俯仰角'}，不用 0° 顶替',
      );
      return;
    }
    setState(() {
      _poseBusy = true;
      _poseNote = null;
    });
    try {
      // 用「原始航向 + 手动对齐」后的有效朝向，和屏幕上看到的一致。
      final double az = _effectiveHeading(heading);
      final double? spread = headingSpreadDeg(_recentHeadings);
      await reporter.report(
        headingDeg: az,
        pitchDeg: pitch,
        rollDeg: _orientation.roll,
        accuracyDeg: spread,
        identification: _currentIdentification(reporter),
      );
      if (!mounted) return;
      setState(
        () => _poseNote =
            '已上报位姿：方位 ${az.toStringAsFixed(1)}° 高度 ${pitch.toStringAsFixed(1)}°',
      );
    } on DeviceGatewayException catch (e) {
      if (!mounted) return;
      setState(() => _poseNote = '上报失败：${e.message}');
    } finally {
      if (mounted) setState(() => _poseBusy = false);
    }
  }

  /// 目镜角色才附带准星识别；镜头机不冒充认星结果。
  PoseIdentification? _currentIdentification(PoseReporter reporter) {
    if (reporter.settings.deviceGatewayRole != 'eyepiece') return null;
    final DsoHit? dso = _lastCenterDso;
    if (dso != null) {
      return PoseIdentification(
        name: dso.dso.displayName,
        separationDeg: dso.separationDeg,
      );
    }
    final CenterStarIdentification? id = _lastCenterId;
    if (id == null) return null;
    final StarNameEntry? entry = id.name;
    final String? name = entry == null
        ? null
        : (entry.zh.isNotEmpty
              ? entry.zh
              : (entry.en.isNotEmpty ? entry.en : null));
    return PoseIdentification(
      name: name,
      hip: id.hip > 0 ? id.hip : null,
      separationDeg: id.separationDeg,
    );
  }

  /// 打开相机采集弹层。相机只在用户显式打开后才启动（不后台常驻）。
  Future<void> _openCameraSheet() async {
    final PoseReporter? reporter = widget.poseReporter;
    await showModalBottomSheet<void>(
      context: context,
      isScrollControlled: true,
      backgroundColor: AppTokens.bgBar,
      builder: (BuildContext context) => FractionallySizedBox(
        heightFactor: 0.92,
        child: CameraCaptureSheet(
          service: _cameraService,
          initialScene: _lastCapture?.scene ?? CameraScene.wide,
          initialFrame: _lastCapture,
          onCaptured: _onCaptured,
          onCaptureAndReport: reporter == null ? null : _reportCapture,
          reportAvailable: reporter?.available ?? false,
          reportDisabledReason: reporter?.unavailableReason,
        ),
      ),
    );
  }

  void _onCaptured(CapturedFrame frame) {
    if (!mounted) return;
    setState(() {
      _lastCapture = frame;
      _captureNote = '已拍摄 · 未上报 · 未解算';
    });
  }

  /// 把最近一帧与当前姿态组织成 `sky-pose/1 + capture` 上报。
  ///
  /// 姿态取上报瞬间的最新传感器样本（不是曝光同步值）；`t_utc` 用帧的
  /// 拍摄时刻。缺航向/俯仰就拒绝上报，帧只留在本机。
  Future<void> _reportCapture(CapturedFrame frame) async {
    final PoseReporter? reporter = widget.poseReporter;
    if (reporter == null) {
      throw const DeviceGatewayException('没有位姿上报器，观测帧只保存在本机');
    }
    final double? heading = _orientation.heading;
    final double? pitch = _orientation.pitch;
    if (heading == null || pitch == null) {
      throw DeviceGatewayException(
        '缺少${heading == null ? '罗盘航向' : 'IMU 俯仰角'}，观测帧只保存在本机',
      );
    }
    final double az = _effectiveHeading(heading);
    try {
      final Map<String, dynamic> receipt = await reporter.report(
        headingDeg: az,
        pitchDeg: pitch,
        rollDeg: _orientation.roll,
        accuracyDeg: headingSpreadDeg(_recentHeadings),
        identification: _currentIdentification(reporter),
        capturedAtUtc: frame.capturedAtUtc,
        capture: frame.toCaptureJson(),
      );
      if (!mounted) return;
      // 回执里的 stored/solve 才是事实：上传成功不等于解算成功。
      setState(() => _captureNote = captureReportNote(receipt));
    } on DeviceGatewayException catch (e) {
      if (mounted) {
        setState(() => _captureNote = '上报失败：${e.message}（帧只在本机）');
      }
      rethrow;
    } catch (e) {
      if (mounted) {
        setState(() => _captureNote = '上报失败：$e（帧只在本机）');
      }
      rethrow;
    }
  }

  /// 取图 → 上传 `/sky/frame` → 等待桌面按 ASTAP→tetra3→内置 quad 解算。
  ///
  /// 「已上传，等待桌面解算…」只表示请求在途；最终文案由真实回执决定，
  /// 失败按统一词表显示原因，绝不预先假定成功。
  Future<void> _pickAndSolveFrame(ImageSource source) async {
    final SkyFrameSolver? solver = widget.skyFrameSolver;
    if (solver == null || _frameBusy) return;
    final String? why = solver.unavailableReason;
    if (why != null) {
      setState(() => _frameNote = '不能上传：$why');
      return;
    }
    final double? heading = _orientation.heading;
    final double? pitch = _orientation.pitch;
    final SkySite? site = _effectiveSite;
    final double? fov = double.tryParse(_frameFovController.text.trim());
    if (heading == null || pitch == null) {
      setState(
        () => _frameNote =
            '不能上传：缺少${heading == null ? '罗盘航向' : 'IMU 俯仰角'}，不用 0° 顶替',
      );
      return;
    }
    if (site == null) {
      setState(() => _frameNote = '不能上传：没有有效站址（先定位或手填本站）');
      return;
    }
    if (fov == null || !fov.isFinite || fov <= 0.0 || fov > 180.0) {
      setState(() => _frameNote = '不能上传：相机视场先验必须是 (0, 180] 度的数');
      return;
    }

    final XFile? picked = await ImagePicker().pickImage(source: source);
    if (picked == null) return;             // 用户取消：不改状态、不报错
    final List<int> bytes = await picked.readAsBytes();
    if (!mounted) return;
    if (bytes.isEmpty) {
      setState(() => _frameNote = '取图失败：图像为空');
      return;
    }
    final String name = picked.name.toLowerCase();
    final String format = name.endsWith('.png')
        ? 'png'
        : name.endsWith('.webp')
        ? 'webp'
        : 'jpeg';

    setState(() {
      _frameBusy = true;
      _frameNote = '已上传，等待桌面解算…';
    });
    try {
      final SkyFrameSolveResult result = await solver.solve(
        imageBytes: bytes,
        imageFormat: format,
        fovDeg: fov,
        azDeg: _effectiveHeading(heading),
        altDeg: pitch,
        rollDeg: _orientation.roll ?? 0.0,
        latDeg: site.latDeg,
        lonDeg: site.lonDeg,
        atUtc: (widget.clock ?? DateTime.now)(),
      );
      if (!mounted) return;
      setState(() => _frameNote = _describeSolveResult(result));
    } on DeviceGatewayException catch (e) {
      if (!mounted) return;
      setState(() => _frameNote = '上传/解算失败：${e.message}');
    } catch (e) {
      if (!mounted) return;
      setState(() => _frameNote = '上传/解算失败：$e');
    } finally {
      if (mounted) setState(() => _frameBusy = false);
    }
  }

  String _describeSolveResult(SkyFrameSolveResult result) {
    if (!result.solved) {
      const Map<String, String> labels = <String, String>{
        'too_few_stars': '星点不足',
        'no_match': '星点未匹配',
        'timeout': '解算超时',
        'binary_missing': 'ASTAP 未安装',
        'catalog_missing': '星表缺失',
        'frame_unreadable': '帧不可用',
        'frame_too_large': '帧过大',
        'solver_unavailable': '没有可用解算器',
        'solver_error': '解算失败',
        'bad_request': '请求非法',
        'missing_site': '缺站址/时刻',
        'missing_fov_hint': '缺相机视场',
      };
      final String label = labels[result.error] ?? result.error;
      final String detail = result.reason.isEmpty ? '桌面未给出原因' : result.reason;
      return '未解算：$label（$detail）';
    }
    final SkyFrameCenter? center = result.center;
    final String where = center?.raDeg != null && center?.decDeg != null
        ? 'RA ${center!.raDeg!.toStringAsFixed(2)}° '
            'Dec ${center.decDeg!.toStringAsFixed(2)}°'
        : '天区中心缺失';
    final String residual = result.residualArcsec == null
        ? '残差未知'
        : '残差 ${result.residualArcsec!.toStringAsFixed(1)}″';
    return '已解算（${result.solver ?? '未知解算器'}）：$where，$residual，'
        '匹配 ${result.matchedStars}/${result.detectedStars} 颗';
  }

  void _resetManualOffset() => setState(() => _manualOffsetDeg = 0);

  /// 开关自动上报：开启时立刻发一条，再按 [PointingPage.autoReportPeriod] 周期发。
  void _toggleAutoReport() {
    if (_autoReporting) {
      _stopAutoReport(note: '自动上报已停止（本次共发送 $_autoSent 条）');
      return;
    }
    final PoseReporter? reporter = widget.poseReporter;
    if (reporter == null) return;
    final String? why = reporter.unavailableReason;
    if (why != null) {
      setState(() => _autoNote = '不能自动上报：$why');
      return;
    }
    setState(() {
      _autoReporting = true;
      _autoSent = 0;
      _autoNote = '自动上报已开启（${widget.autoReportPeriod.inMilliseconds} ms 一条）';
    });
    _autoTimer?.cancel();
    _autoTimer = Timer.periodic(widget.autoReportPeriod, (_) => _autoTick());
    _autoTick();
  }

  /// 一拍自动上报：上一条还没回来就跳过这一拍，不堆请求。
  ///
  /// 传感器缺航向/俯仰时只记一行「跳过」，绝不补 0°；配对失效/缺主机
  /// 则停止自动上报并说明原因（继续发只会一直失败）。
  Future<void> _autoTick() async {
    if (!_autoReporting || _autoInFlight) return;
    final PoseReporter? reporter = widget.poseReporter;
    if (reporter == null) {
      _stopAutoReport(note: '自动上报已停止：没有上报器');
      return;
    }
    final String? why = reporter.unavailableReason;
    if (why != null) {
      _stopAutoReport(note: '自动上报已停止：$why');
      return;
    }
    final double? heading = _orientation.heading;
    final double? pitch = _orientation.pitch;
    if (heading == null || pitch == null) {
      if (!mounted) return;
      setState(
        () => _autoNote = '自动上报跳过：缺少${heading == null ? '罗盘航向' : 'IMU 俯仰角'}',
      );
      return;
    }
    _autoInFlight = true;
    final double az = _effectiveHeading(heading);
    try {
      await reporter.report(
        headingDeg: az,
        pitchDeg: pitch,
        rollDeg: _orientation.roll,
        accuracyDeg: headingSpreadDeg(_recentHeadings),
        identification: _currentIdentification(reporter),
      );
      if (!mounted || !_autoReporting) return;
      _autoSent++;
      setState(
        () => _autoNote =
            '自动上报中：已发送 $_autoSent 条'
            '（最近方位 ${az.toStringAsFixed(0)}° 高度 ${pitch.toStringAsFixed(0)}°）',
      );
    } on DeviceGatewayException catch (e) {
      if (!mounted || !_autoReporting) return;
      if (e.status == 401) {
        _stopAutoReport(note: '自动上报已停止：鉴权失效，请重新配对');
        return;
      }
      setState(() => _autoNote = '自动上报失败：${e.message}');
    } finally {
      _autoInFlight = false;
    }
  }

  /// 停止自动上报并取消定时器；[note] 为界面上的最终说明。
  void _stopAutoReport({String? note}) {
    _autoTimer?.cancel();
    _autoTimer = null;
    _autoReporting = false;
    _autoInFlight = false;
    if (!mounted) return;
    setState(() => _autoNote = note ?? '自动上报已停止');
  }

  Future<void> _loadAssets() async {
    try {
      final SkyAssets assets =
          await (widget.assetSource ?? const BundleSkyAssetSource()).load();
      if (!mounted) return;
      setState(() {
        _assets = assets;
        _engine = SkyOverlayEngine(
          stars: assets.stars,
          catalog: assets.catalog,
          dsos: assets.dsos,
        );
      });
    } on SkyAssetException catch (e) {
      if (!mounted) return;
      setState(() => _assetError = e.toString());
    } catch (e) {
      if (!mounted) return;
      setState(() => _assetError = '星表资产读取失败：$e');
    }
  }

  @override
  void dispose() {
    widget.stationController?.removeListener(_onStationChanged);
    _autoTimer?.cancel();
    _sensorTimer?.cancel();
    _targetTicker?.cancel();
    _sub?.cancel();
    _ownedService?.dispose();
    _frameFovController.dispose();
    super.dispose();
  }

  void _cycleFov() {
    final int index = kPointingFovs.indexOf(_fov);
    setState(() => _fov = kPointingFovs[(index + 1) % kPointingFovs.length]);
  }

  @override
  Widget build(BuildContext context) {
    return Scaffold(
      backgroundColor: AppTokens.bgMain,
      appBar: AppBar(
        backgroundColor: AppTokens.bgBar,
        title: const Text('指天视图', style: AppTokens.appTitle),
        actions: <Widget>[
          IconButton(
            key: const Key('pointing-camera-button'),
            tooltip: '相机采集',
            onPressed: _openCameraSheet,
            icon: const Icon(
              Icons.photo_camera_outlined,
              color: AppTokens.accent,
              size: AppTokens.iconSizeInlineLg,
            ),
          ),
          TextButton.icon(
            key: const Key('pointing-fov-button'),
            onPressed: _cycleFov,
            icon: const Icon(
              Icons.zoom_out_map,
              color: AppTokens.accent,
              size: 18,
            ),
            label: Text(
              '视场 ${_fov.toStringAsFixed(0)}°',
              style: AppTokens.auxiliary,
            ),
          ),
        ],
      ),
      body: _buildBody(),
    );
  }

  Widget _buildBody() {
    final SkySite? site = _effectiveSite;
    if (site == null) {
      return const EmptyState(
        icon: Icons.location_disabled_outlined,
        title: '未设置本站坐标',
        message:
            '星表要换算到“你头顶的天空”必须先有经纬度。'
            '请填写手填站址、开启系统定位或等待有效的 USB GNSS fix。',
      );
    }
    final String? assetError = _assetError;
    if (assetError != null) {
      return EmptyState(
        icon: Icons.error_outline,
        title: '星表资产不可用',
        message: assetError,
      );
    }
    final SkyAssets? assets = _assets;
    final SkyOverlayEngine? engine = _engine;
    if (assets == null || engine == null) {
      return const Center(child: CircularProgressIndicator());
    }
    if (_orientation.heading == null && !_gotOrientation && !_sensorTimedOut) {
      return const Center(
        child: Column(
          mainAxisSize: MainAxisSize.min,
          children: <Widget>[
            CircularProgressIndicator(),
            SizedBox(height: AppTokens.spacingL),
            Text('正在读取罗盘/姿态…', style: AppTokens.auxiliary),
          ],
        ),
      );
    }
    if (_orientation.heading == null) {
      return EmptyState(
        icon: Icons.explore_off_outlined,
        title: '罗盘不可用',
        message: _orientation.hasCompass
            ? '罗盘有事件但没有有效航向角，无法把星图转到你面向的方向。'
            : '本机没有可用的罗盘/磁力计。到户外、校准系统罗盘后重试；'
                  '本页不会用 0° 假装朝北。',
      );
    }
    return _buildSky(assets, engine, site);
  }

  Widget _buildSky(SkyAssets assets, SkyOverlayEngine engine, SkySite site) {
    final double rawHeading = _orientation.heading!;
    final double heading = _effectiveHeading(rawHeading);
    final double? pitch = _orientation.pitch;
    final double roll = _orientation.roll ?? 0.0;
    final double? spreadDeg = headingSpreadDeg(_recentHeadings);
    final DateTime now = (widget.clock ?? DateTime.now)().toUtc();
    final double jd = julianDateFromUtc(now);
    final Tle? targetTle = widget.targetTle;
    AzEl? liveTarget;
    if (targetTle != null) {
      try {
        liveTarget = azElAt(Sgp4(targetTle), now, Station(
          lat: site.latDeg,
          lon: site.lonDeg,
        ));
      } on Sgp4Exception {
        liveTarget = null;
      }
    }
    final double? targetAzDeg = targetTle == null
        ? widget.targetAzDeg
        : liveTarget?.az;
    final double? targetElDeg = targetTle == null
        ? widget.targetElDeg
        : liveTarget?.el;

    return LayoutBuilder(
      builder: (BuildContext context, BoxConstraints constraints) {
        final double width = constraints.maxWidth;
        final double height = constraints.maxHeight;
        final SkyView view = SkyView(
          centerAzDeg: heading,
          centerAltDeg: pitch ?? 0.0,
          fovDeg: _fov,
          width: width,
          height: height,
          rotationDeg: -roll,
        );
        final OverlayResult overlay = engine.compute(
          site: site,
          jdUt1: jd,
          view: view,
        );
        // 准星中心识别：只从「已经投影出来的星点」里挑最近的一颗，
        // 不另造一套坐标链；像素半径随视场缩放，避免广角下把很远的天区
        // 说成「就在准星上」。文案会带上真实角距，读者能自己判断准不准。
        final AzAlt centerAltAz = AzAlt(azDeg: heading, altDeg: pitch ?? 0.0);
        // DSO 是目录导航目标：在合理角半径内优先于恒星。角距来自球面
        // 计算而非像素距离，窄视场 0.8°、广视场最多 5°，不拿远处目标凑数。
        final DsoHit? centerDso = engine.pickDso(
          center: centerAltAz,
          projected: overlay.dsos,
          maxSeparationDeg: math.min(5.0, view.fovDeg * 0.1),
        );
        final SkyStar? centerStar = engine.pickStar(
          at: ScreenPoint(view.centerX, view.centerY),
          screenPoints: overlay.starScreenPoints,
          hips: overlay.starHips,
          maxPx: math.min(28.0, view.minDim * 0.05),
        );
        CenterStarIdentification? centerId;
        if (centerStar != null) {
          final AzAlt? starAltAz = engine.starAltAz(
            hip: centerStar.hip,
            site: site,
            jdUt1: jd,
          );
          if (starAltAz != null) {
            centerId = CenterStarIdentification(
              hip: centerStar.hip,
              vmag: centerStar.vmag,
              separationDeg: angularSeparationDeg(
                starAltAz,
                AzAlt(azDeg: heading, altDeg: pitch ?? 0.0),
              ),
              name: assets.names[centerStar.hip],
            );
          }
        }
        // 缓存给「上报位姿」用（不 setState；只服务用户动作）。
        _lastCenterDso = centerDso;
        _lastCenterId = centerId;
        final String centerText = centerDso == null
            ? centerStarText(
                namesAvailable: assets.hasStarNames,
                identification: centerId,
              )
            : 'DSO ${centerDso.dso.displayName}'
                  '（${centerDso.dso.nameEn.isNotEmpty ? centerDso.dso.nameEn : centerDso.dso.name}）'
                  ' · 距中心 ${centerDso.separationDeg.toStringAsFixed(1)}°';
        final Map<int, SkyStar> byHip = <int, SkyStar>{
          for (final SkyStar s in assets.stars)
            if (s.hip != 0) s.hip: s,
        };
        final String? guidance =
            (targetAzDeg == null || targetElDeg == null)
            ? null
            : _finalGuidance(
                pointingGuidanceText(
                  headingDeg: heading,
                  pitchDeg: pitch ?? 0.0,
                  targetAzDeg: targetAzDeg,
                  targetElDeg: targetElDeg,
                ),
                spreadDeg,
              );
        return Stack(
          fit: StackFit.expand,
          children: <Widget>[
            CustomPaint(
              painter: PointingPainter(
                overlay: overlay,
                view: view,
                byHip: byHip,
                targetAzDeg: targetAzDeg,
                targetElDeg: targetElDeg,
                targetLabel: widget.targetLabel,
              ),
            ),
            // 准星下方一行「这是什么星」：名字 + 距中心角距。
            // 只读展示，不拦截手势；星名不可用时明确写「不可用」。
            Positioned.fill(
              child: IgnorePointer(
                child: Center(
                  child: Transform.translate(
                    offset: const Offset(0, 44),
                    child: _CenterIdPill(
                      text: centerText,
                      warn:
                          centerDso == null &&
                          (!assets.hasStarNames || centerId == null),
                    ),
                  ),
                ),
              ),
            ),
            Positioned(
              left: AppTokens.spacingM,
              right: AppTokens.spacingM,
              top: AppTokens.spacingM,
              child: Column(
                mainAxisSize: MainAxisSize.min,
                crossAxisAlignment: CrossAxisAlignment.stretch,
                children: <Widget>[
                  _StatusRow(
                    heading: heading,
                    pitch: pitch,
                    fov: _fov,
                    starCount: overlay.starScreenPoints.length,
                    dsoCount: overlay.dsos.length,
                    dsoError: assets.dsoError,
                    segmentCount: overlay.segmentCount,
                    license: assets.license,
                    spreadDeg: spreadDeg,
                    manualOffsetDeg: _manualOffsetDeg,
                    namesAvailable: assets.hasStarNames,
                    namesError: assets.namesError,
                  ),
                  if (_lastCapture != null) ...<Widget>[
                    const SizedBox(height: AppTokens.spacingS),
                    _CaptureStrip(
                      frame: _lastCapture!,
                      note: _captureNote,
                    ),
                  ],
                  if (widget.skyFrameSolver != null) ...<Widget>[
                    const SizedBox(height: AppTokens.spacingS),
                    _FrameSolveBar(
                      available: widget.skyFrameSolver!.available,
                      reason: widget.skyFrameSolver!.unavailableReason,
                      busy: _frameBusy,
                      note: _frameNote,
                      fovController: _frameFovController,
                      onCamera: () => _pickAndSolveFrame(ImageSource.camera),
                      onGallery: () => _pickAndSolveFrame(ImageSource.gallery),
                    ),
                  ],
                ],
              ),
            ),
            Positioned(
              left: AppTokens.spacingM,
              right: AppTokens.spacingM,
              bottom: AppTokens.spacingL,
              child: Column(
                mainAxisSize: MainAxisSize.min,
                children: <Widget>[
                  if (guidance != null) _GuidanceBanner(text: guidance),
                  const SizedBox(height: AppTokens.spacingS),
                  _AlignControls(
                    onNudge: _nudgeHeading,
                    onReset: _resetManualOffset,
                  ),
                  if (widget.poseReporter != null) ...<Widget>[
                    const SizedBox(height: AppTokens.spacingS),
                    _PoseReportBar(
                      available: widget.poseReporter!.available,
                      reason: widget.poseReporter!.unavailableReason,
                      busy: _poseBusy,
                      note: _poseNote,
                      onReport: _reportPose,
                      autoRunning: _autoReporting,
                      autoNote: _autoNote,
                      onToggleAuto: _toggleAutoReport,
                    ),
                  ],
                ],
              ),
            ),
          ],
        );
      },
    );
  }

  /// 仅 ±5° 内时把纯函数的「区间」换成 P3 口径：只承诺天区，并交代观测波动。
  String _finalGuidance(String guidance, double? spreadDeg) {
    if (guidance != kPointingAlignedGuidance) return guidance;
    final String spreadText = spreadDeg == null
        ? '罗盘波动未知'
        : '罗盘波动 ±${spreadDeg.toStringAsFixed(0)}°';
    return '已进入目标天区（±5°），$spreadText';
  }
}

/// 顶部「刚拍到的这一帧」缩略条：镜头/倍率/时刻/尺寸 + 上报结果。
///
/// 只在真正拍过之后出现；没有帧时不占高度，不伪造占位图。
class _CaptureStrip extends StatelessWidget {
  const _CaptureStrip({required this.frame, required this.note});

  final CapturedFrame frame;
  final String? note;

  @override
  Widget build(BuildContext context) {
    return Container(
      key: const Key('pointing-capture-strip'),
      padding: const EdgeInsets.all(AppTokens.spacingS),
      decoration: BoxDecoration(
        color: AppTokens.card3,
        borderRadius: BorderRadius.circular(AppTokens.radiusCard),
        border: Border.all(color: AppTokens.cardEdge),
      ),
      child: Row(
        children: <Widget>[
          ClipRRect(
            borderRadius: BorderRadius.circular(AppTokens.radiusSmall),
            child: Image.memory(
              frame.uploadBytes,
              width: 36,
              height: 36,
              fit: BoxFit.cover,
              gaplessPlayback: true,
            ),
          ),
          const SizedBox(width: AppTokens.spacingM),
          Expanded(
            child: Column(
              mainAxisSize: MainAxisSize.min,
              crossAxisAlignment: CrossAxisAlignment.start,
              children: <Widget>[
                Text(
                  '${frame.scene.label} · '
                  '${frame.appliedZoom.toStringAsFixed(1)}x · '
                  '${frame.opticalConfirmed ? '光学确认' : '光学未确认'}',
                  maxLines: 1,
                  overflow: TextOverflow.ellipsis,
                  style: AppTokens.auxiliary.copyWith(
                    color: AppTokens.textPrimary,
                  ),
                ),
                Text(
                  '${frame.localTimeText} ±'
                  '${frame.timestampUncertaintyMs.toStringAsFixed(0)} ms · '
                  '${frame.widthPx}×${frame.heightPx}'
                  '${note == null ? '' : ' · $note'}',
                  maxLines: 2,
                  overflow: TextOverflow.ellipsis,
                  style: AppTokens.auxiliary.copyWith(
                    color: note != null && note!.startsWith('上报失败')
                        ? AppTokens.warning
                        : AppTokens.textSecondary,
                  ),
                ),
              ],
            ),
          ),
        ],
      ),
    );
  }
}

/// 准星下方一行「中心识别」：星名 + 距中心角距，或明确的不可用原因。
///
/// 只读、不拦截手势；名字命中用主文字色，未命中/不可用用警告色，
/// 让「没认出来」和「认出来了」在视觉上不可能混淆。
class _CenterIdPill extends StatelessWidget {
  const _CenterIdPill({required this.text, required this.warn});

  final String text;
  final bool warn;

  @override
  Widget build(BuildContext context) {
    return Container(
      key: const Key('pointing-center-id'),
      padding: const EdgeInsets.symmetric(
        horizontal: AppTokens.spacingM,
        vertical: AppTokens.spacingS,
      ),
      decoration: BoxDecoration(
        color: AppTokens.bgMain.withValues(alpha: 0.72),
        borderRadius: BorderRadius.circular(AppTokens.radiusPill),
        border: Border.all(color: warn ? AppTokens.warning : AppTokens.accent),
      ),
      child: Text(
        text,
        style: AppTokens.auxiliary.copyWith(
          color: warn ? AppTokens.warning : AppTokens.textPrimary,
        ),
      ),
    );
  }
}

/// 顶部状态：方位/仰角/视场/星数/线数/罗盘波动/手动对齐；许可缺失时明说。
class _StatusRow extends StatelessWidget {
  const _StatusRow({
    required this.heading,
    required this.pitch,
    required this.fov,
    required this.starCount,
    required this.dsoCount,
    required this.dsoError,
    required this.segmentCount,
    required this.license,
    required this.spreadDeg,
    required this.manualOffsetDeg,
    required this.namesAvailable,
    required this.namesError,
  });

  final double heading;
  final double? pitch;
  final double fov;
  final int starCount;
  final int dsoCount;
  final String dsoError;
  final int segmentCount;
  final String license;

  /// 航向观测波动（度）；样本不足为 null。
  final double? spreadDeg;

  /// 手动对齐偏移（度，会话内）。
  final double manualOffsetDeg;

  /// 星名目录是否可用（决定中心识别能否给出名字）。
  final bool namesAvailable;

  /// 星名目录不可用的真实原因（空串=无错误）。
  final String namesError;

  @override
  Widget build(BuildContext context) {
    final double? spread = spreadDeg;
    final String manualText = manualOffsetDeg == 0
        ? '未手动对齐'
        : '手动对齐 ${manualOffsetDeg > 0 ? '+' : ''}'
              '${manualOffsetDeg.toStringAsFixed(0)}°';
    final String namesWarn = namesError.length > 48
        ? '${namesError.substring(0, 48)}…'
        : namesError;
    final String dsoWarn = dsoError.length > 48
        ? '${dsoError.substring(0, 48)}…'
        : dsoError;
    final List<Widget> chips = <Widget>[
      // 本页的星点是星表按 IMU 姿态投影的合成图，不是相机画面，也没有解算。
      // 必须常驻，避免第一次用的人把它当成相机 AR / 已认星。
      _chip('星图：合成投影（无相机画面 · 未解算）'),
      // 方位/仰角来自传感器实时读数（观测），不是目标几何预测值。
      _chip('方位 ${heading.toStringAsFixed(0)}°（罗盘观测）'),
      _chip(
        pitch == null
            ? '仰角未知（按水平显示）'
            : '仰角 ${pitch!.toStringAsFixed(0)}°（姿态观测）',
      ),
      _chip('视场 ${fov.toStringAsFixed(0)}°'),
      _chip(
        spread == null
            ? '罗盘精度：样本不足'
            : '罗盘 ±${spread.toStringAsFixed(0)}°（近 2 s 波动）',
      ),
      _chip(manualText),
      _chip('星 $starCount · 线 $segmentCount'),
      _chip('DSO $dsoCount', warn: dsoError.isNotEmpty),
      if (dsoError.isNotEmpty)
        _chip(dsoWarn.isEmpty ? 'DSO 不可用' : 'DSO 不可用：$dsoWarn', warn: true),
      if (license.isEmpty) _chip('许可缺失', warn: true),
      if (!namesAvailable)
        _chip(
          namesWarn.isEmpty ? '星名不可用（无法识别中心星）' : '星名不可用：$namesWarn',
          warn: true,
        ),
    ];
    return Wrap(
      spacing: AppTokens.spacingM,
      runSpacing: AppTokens.spacingS,
      children: chips,
    );
  }

  Widget _chip(String text, {bool warn = false}) {
    return Container(
      padding: const EdgeInsets.symmetric(
        horizontal: AppTokens.spacingM,
        vertical: AppTokens.spacingS,
      ),
      decoration: BoxDecoration(
        color: AppTokens.card2,
        borderRadius: BorderRadius.circular(AppTokens.radiusPill),
        border: Border.all(
          color: warn ? AppTokens.warning : AppTokens.cardEdge,
        ),
      ),
      child: Text(
        text,
        style: AppTokens.auxiliary.copyWith(
          color: warn ? AppTokens.warning : AppTokens.textSecondary,
        ),
      ),
    );
  }
}

/// 底部一行可执行指令（向左/右转、抬头/低头）。
class _GuidanceBanner extends StatelessWidget {
  const _GuidanceBanner({required this.text});

  final String text;

  @override
  Widget build(BuildContext context) {
    return Container(
      padding: const EdgeInsets.symmetric(
        horizontal: AppTokens.spacingL,
        vertical: AppTokens.spacingM,
      ),
      decoration: BoxDecoration(
        color: AppTokens.card3,
        borderRadius: BorderRadius.circular(AppTokens.radiusCard),
        border: Border.all(color: AppTokens.cardEdge),
      ),
      child: Text(
        text,
        textAlign: TextAlign.center,
        style: AppTokens.body.copyWith(color: AppTokens.textPrimary),
      ),
    );
  }
}

/// 手动对齐按钮：只偏移本页会话内的航向，不退化成「校准档案」。
class _AlignControls extends StatelessWidget {
  const _AlignControls({required this.onNudge, required this.onReset});

  final ValueChanged<double> onNudge;
  final VoidCallback onReset;

  @override
  Widget build(BuildContext context) {
    return Container(
      padding: const EdgeInsets.symmetric(horizontal: AppTokens.spacingM),
      decoration: BoxDecoration(
        color: AppTokens.card3,
        borderRadius: BorderRadius.circular(AppTokens.radiusPill),
        border: Border.all(color: AppTokens.cardEdge),
      ),
      child: Row(
        mainAxisSize: MainAxisSize.min,
        children: <Widget>[
          TextButton(
            key: const Key('pointing-align-left'),
            onPressed: () => onNudge(-5),
            child: const Text('左 5°', style: AppTokens.auxiliary),
          ),
          TextButton(
            key: const Key('pointing-align-right'),
            onPressed: () => onNudge(5),
            child: const Text('右 5°', style: AppTokens.auxiliary),
          ),
          TextButton(
            key: const Key('pointing-align-reset'),
            onPressed: onReset,
            child: const Text('复位', style: AppTokens.auxiliary),
          ),
        ],
      ),
    );
  }
}

/// 位姿上报条：手动按钮 + 自动开关 + 不可用原因 + 最近一次结果。
///
/// 不可用时按钮禁用并显示具体原因（未配对/角色只读/缺设备 id/缺主机），
/// 不用一句笼统的「不可用」糊过去。自动上报默认关闭，必须用户显式打开。
class _PoseReportBar extends StatelessWidget {
  const _PoseReportBar({
    required this.available,
    required this.reason,
    required this.busy,
    required this.note,
    required this.onReport,
    required this.autoRunning,
    required this.autoNote,
    required this.onToggleAuto,
  });

  final bool available;
  final String? reason;
  final bool busy;
  final String? note;
  final VoidCallback onReport;
  final bool autoRunning;
  final String? autoNote;
  final VoidCallback onToggleAuto;

  @override
  Widget build(BuildContext context) {
    return Container(
      padding: const EdgeInsets.symmetric(
        horizontal: AppTokens.spacingM,
        vertical: AppTokens.spacingS,
      ),
      decoration: BoxDecoration(
        color: AppTokens.card3,
        borderRadius: BorderRadius.circular(AppTokens.radiusCard),
        border: Border.all(color: AppTokens.cardEdge),
      ),
      child: Column(
        mainAxisSize: MainAxisSize.min,
        children: <Widget>[
          SizedBox(
            width: double.infinity,
            child: OutlinedButton.icon(
              key: const Key('pointing-report-pose'),
              onPressed: (available && !busy) ? onReport : null,
              icon: busy
                  ? const SizedBox(
                      width: 16,
                      height: 16,
                      child: CircularProgressIndicator(strokeWidth: 2),
                    )
                  : const Icon(Icons.upload_outlined, size: 18),
              label: Text(busy ? '上报中…' : '上报位姿到电脑'),
            ),
          ),
          const SizedBox(height: AppTokens.spacingS),
          SizedBox(
            width: double.infinity,
            child: OutlinedButton.icon(
              key: const Key('pointing-auto-pose'),
              onPressed: (autoRunning || (available && !busy))
                  ? onToggleAuto
                  : null,
              icon: Icon(
                autoRunning ? Icons.stop_circle_outlined : Icons.timer_outlined,
                size: 18,
              ),
              label: Text(autoRunning ? '停止自动上报（1 Hz）' : '自动上报 1 Hz'),
            ),
          ),
          if (!available && reason != null)
            Padding(
              padding: const EdgeInsets.only(top: AppTokens.spacingS),
              child: Text(
                reason!,
                textAlign: TextAlign.center,
                style: AppTokens.auxiliary.copyWith(color: AppTokens.warning),
              ),
            ),
          if (note != null)
            Padding(
              padding: const EdgeInsets.only(top: AppTokens.spacingS),
              child: Text(
                note!,
                textAlign: TextAlign.center,
                style: AppTokens.auxiliary.copyWith(
                  color: note!.startsWith('上报失败')
                      ? AppTokens.warning
                      : AppTokens.textPrimary,
                ),
              ),
            ),
          if (autoNote != null)
            Padding(
              padding: const EdgeInsets.only(top: AppTokens.spacingS),
              child: Text(
                autoNote!,
                key: const Key('pointing-auto-note'),
                textAlign: TextAlign.center,
                style: AppTokens.auxiliary.copyWith(
                  color:
                      autoNote!.startsWith('自动上报失败') ||
                          autoNote!.startsWith('自动上报跳过') ||
                          autoNote!.startsWith('不能自动上报') ||
                          autoNote!.startsWith('自动上报已停止：')
                      ? AppTokens.warning
                      : AppTokens.textPrimary,
                ),
              ),
            ),
        ],
      ),
    );
  }
}

/// 取图解算条：拍照/相册 → 桌面唯一入口 `/sky/frame` → 如实显示回执。
///
/// 「已上传，等待桌面解算…」只表示请求在途；最终文案由 `solved` 与具体
/// 原因决定，绝不预先假定成功。
class _FrameSolveBar extends StatelessWidget {
  const _FrameSolveBar({
    required this.available,
    required this.reason,
    required this.busy,
    required this.note,
    required this.fovController,
    required this.onCamera,
    required this.onGallery,
  });

  final bool available;
  final String? reason;
  final bool busy;
  final String? note;
  final TextEditingController fovController;
  final VoidCallback onCamera;
  final VoidCallback onGallery;

  bool get _noteIsFailure {
    final String text = note ?? '';
    return text.startsWith('未解算') ||
        text.startsWith('不能上传') ||
        text.startsWith('取图失败') ||
        text.startsWith('上传/解算失败');
  }

  @override
  Widget build(BuildContext context) {
    return Container(
      padding: const EdgeInsets.symmetric(
        horizontal: AppTokens.spacingM,
        vertical: AppTokens.spacingS,
      ),
      decoration: BoxDecoration(
        color: AppTokens.card3,
        borderRadius: BorderRadius.circular(AppTokens.radiusCard),
        border: Border.all(color: AppTokens.cardEdge),
      ),
      child: Column(
        mainAxisSize: MainAxisSize.min,
        children: <Widget>[
          Row(
            children: <Widget>[
              const Text('相机视场', style: AppTokens.auxiliary),
              const SizedBox(width: AppTokens.spacingS),
              Expanded(
                child: TextField(
                  key: const Key('pointing-sky-frame-fov'),
                  controller: fovController,
                  enabled: !busy,
                  keyboardType: const TextInputType.numberWithOptions(
                    decimal: true,
                  ),
                  style: AppTokens.auxiliary,
                  decoration: const InputDecoration(
                    isDense: true,
                    hintText: '解算先验（度），需与相机实际视场一致',
                  ),
                ),
              ),
            ],
          ),
          const SizedBox(height: AppTokens.spacingS),
          Row(
            children: <Widget>[
              Expanded(
                child: OutlinedButton.icon(
                  key: const Key('pointing-sky-frame-camera'),
                  onPressed: (available && !busy) ? onCamera : null,
                  icon: busy
                      ? const SizedBox(
                          width: 16,
                          height: 16,
                          child: CircularProgressIndicator(strokeWidth: 2),
                        )
                      : const Icon(Icons.photo_camera_outlined, size: 18),
                  label: Text(busy ? '解算中…' : '拍照解算'),
                ),
              ),
              const SizedBox(width: AppTokens.spacingS),
              Expanded(
                child: OutlinedButton.icon(
                  key: const Key('pointing-sky-frame-gallery'),
                  onPressed: (available && !busy) ? onGallery : null,
                  icon: const Icon(Icons.photo_library_outlined, size: 18),
                  label: const Text('选择夜空帧'),
                ),
              ),
            ],
          ),
          if (!available && reason != null)
            Padding(
              padding: const EdgeInsets.only(top: AppTokens.spacingS),
              child: Text(
                reason!,
                textAlign: TextAlign.center,
                style: AppTokens.auxiliary.copyWith(color: AppTokens.warning),
              ),
            ),
          if (note != null)
            Padding(
              padding: const EdgeInsets.only(top: AppTokens.spacingS),
              child: Text(
                note!,
                key: const Key('pointing-sky-frame-note'),
                textAlign: TextAlign.center,
                style: AppTokens.auxiliary.copyWith(
                  color: _noteIsFailure
                      ? AppTokens.warning
                      : AppTokens.textPrimary,
                ),
              ),
            ),
        ],
      ),
    );
  }
}

/// 把一帧叠加结果画出来：背景 → 地平线 → 星官线 → 星点 → 方位标 → 准星 → 目标。
class PointingPainter extends CustomPainter {
  PointingPainter({
    required this.overlay,
    required this.view,
    required this.byHip,
    this.targetAzDeg,
    this.targetElDeg,
    this.targetLabel,
  });

  final OverlayResult overlay;
  final SkyView view;
  final Map<int, SkyStar> byHip;
  List<ProjectedDso> get dsos => overlay.dsos;
  final double? targetAzDeg;
  final double? targetElDeg;
  final String? targetLabel;

  @override
  void paint(Canvas canvas, Size size) {
    _paintBackground(canvas, size);
    _paintHorizon(canvas);
    _paintAsterisms(canvas);
    _paintDsos(canvas);
    _paintStars(canvas);
    _paintCardinals(canvas);
    _paintCrosshair(canvas, size);
    _paintTarget(canvas);
  }

  void _paintBackground(Canvas canvas, Size size) {
    final Rect rect = Offset.zero & size;
    final Paint paint = Paint()
      ..shader = const RadialGradient(
        center: Alignment(0, -0.25),
        radius: 0.9,
        colors: <Color>[Color(0xFF101828), AppTokens.bgMain],
      ).createShader(rect);
    canvas.drawRect(rect, paint);
  }

  /// 地平线：alt=0 的一圈，按 3° 采样连成折线。
  void _paintHorizon(Canvas canvas) {
    final Paint paint = Paint()
      ..color = AppTokens.accent.withValues(alpha: 0.45)
      ..strokeWidth = 1.2
      ..style = PaintingStyle.stroke;
    ScreenPoint? previous;
    for (double az = 0; az <= 360; az += 3) {
      final ScreenPoint? current = projectAzAlt(az % 360.0, 0, view);
      if (previous != null && current != null) {
        if (isOnCanvas(previous, view.width, view.height, margin: 40) ||
            isOnCanvas(current, view.width, view.height, margin: 40)) {
          canvas.drawLine(previous.toOffset(), current.toOffset(), paint);
        }
      }
      previous = current;
    }
  }

  void _paintAsterisms(Canvas canvas) {
    final Paint paint = Paint()
      ..color = AppTokens.accent.withValues(alpha: 0.55)
      ..strokeWidth = 1.0
      ..style = PaintingStyle.stroke;
    for (final AsterismPresence presence in overlay.asterisms) {
      for (final OverlaySegment seg in presence.segments) {
        canvas.drawLine(seg.a.toOffset(), seg.b.toOffset(), paint);
      }
    }
    // 只给最靠前的几官标名，避免整屏文字。
    final int labels = math.min(4, overlay.asterisms.length);
    for (int i = 0; i < labels; i++) {
      final AsterismPresence presence = overlay.asterisms[i];
      if (presence.segments.isEmpty) continue;
      double sx = 0, sy = 0;
      int n = 0;
      for (final OverlaySegment seg in presence.segments) {
        sx += seg.a.x + seg.b.x;
        sy += seg.a.y + seg.b.y;
        n += 2;
      }
      final Offset center = Offset(sx / n, sy / n);
      if (!_inside(center, margin: 0)) continue;
      _text(
        canvas,
        presence.name,
        center + const Offset(0, -14),
        color: AppTokens.textSecondary,
        size: 10,
      );
    }
  }

  /// 六类目录符号，与桌面 dso_type 对齐。统一颜色/线宽，不按星等伪造
  /// 表面亮度，也不画“像星云”的装饰。角径/轴比只来自目录；未知轴比用虚线圆。
  void _paintDsos(Canvas canvas) {
    final Paint stroke = Paint()
      ..color = AppTokens.accent.withValues(alpha: 0.85)
      ..style = PaintingStyle.stroke
      ..strokeWidth = 1.2;
    final Paint fill = Paint()
      ..color = AppTokens.accent
      ..style = PaintingStyle.fill;
    for (final ProjectedDso item in dsos) {
      final Offset center = item.point.toOffset();
      final double r = item.radiusPx;
      final Rect circle = Rect.fromCircle(center: center, radius: r);
      switch (item.dso.dsoType) {
        case 'galaxy':
          final ratio = item.dso.axisRatioSource == 'catalog'
              ? item.dso.axisRatio
              : null;
          if (ratio == null) {
            _dashedOval(canvas, circle, stroke);
          } else {
            canvas.save();
            canvas.translate(center.dx, center.dy);
            if (item.rotationDeg != null) {
              canvas.rotate(item.rotationDeg! * math.pi / 180.0);
            }
            canvas.drawOval(
              Rect.fromCenter(
                center: Offset.zero,
                width: r * 2,
                height: r * 2 * ratio,
              ),
              stroke,
            );
            canvas.restore();
          }
          break;
        case 'cluster':
          for (var i = 0; i < 8; i++) {
            final angle = math.pi * i / 4.0;
            canvas.drawCircle(
              center + Offset(math.cos(angle) * r, math.sin(angle) * r),
              1.1,
              fill,
            );
          }
          break;
        case 'nebula':
          _dashedPolygon(canvas, <Offset>[
            center + Offset(0, -r),
            center + Offset(r, 0),
            center + Offset(0, r),
            center + Offset(-r, 0),
          ], stroke);
          break;
        case 'cluster_nebula':
          _dashedOval(
            canvas,
            Rect.fromCenter(center: center, width: r * 2, height: r * 1.56),
            stroke,
          );
          for (var i = 0; i < 6; i++) {
            final angle = math.pi * i / 3.0;
            canvas.drawCircle(
              center +
                  Offset(
                    math.cos(angle) * r * 0.55,
                    math.sin(angle) * r * 0.55,
                  ),
              1.0,
              fill,
            );
          }
          break;
        case 'double_star':
          final separation = math.max(1.4, r * 0.55);
          canvas.drawCircle(center + Offset(-separation, 0), 1.15, fill);
          canvas.drawCircle(center + Offset(separation, 0), 1.15, fill);
          break;
        case 'supernova_remnant':
          canvas.drawCircle(center, r, stroke);
          if (r > 3.0) canvas.drawCircle(center, r * 0.5, stroke);
          break;
        default:
          // 解析器拒绝未知类型；直接注入的非法对象也不画第六种以外的符号。
          continue;
      }
      if (item.clamped && _inside(center, margin: 0)) {
        _text(
          canvas,
          '角径已限幅',
          center + Offset(r + 4, -r - 4),
          color: AppTokens.warning,
          size: 10,
        );
      }
    }
  }

  void _dashedOval(Canvas canvas, Rect rect, Paint paint) {
    final Path path = Path();
    const dash = 0.30;
    const gap = 0.16;
    for (double start = 0; start < math.pi * 2; start += dash + gap) {
      path.addArc(rect, start, dash);
    }
    canvas.drawPath(path, paint);
  }

  void _dashedPolygon(Canvas canvas, List<Offset> points, Paint paint) {
    for (var i = 0; i < points.length; i++) {
      _dashedLine(canvas, points[i], points[(i + 1) % points.length], paint);
    }
  }

  void _dashedLine(Canvas canvas, Offset a, Offset b, Paint paint) {
    final double length = (b - a).distance;
    if (length <= 0) return;
    final Offset direction = (b - a) / length;
    for (double distance = 0; distance < length; distance += 7.0) {
      final end = math.min(distance + 4.0, length);
      canvas.drawLine(a + direction * distance, a + direction * end, paint);
    }
  }

  void _paintStars(Canvas canvas) {
    final Paint paint = Paint()..style = PaintingStyle.fill;
    for (int i = 0; i < overlay.starScreenPoints.length; i++) {
      final ScreenPoint p = overlay.starScreenPoints[i];
      final int hip = overlay.starHips[i];
      final SkyStar? star = byHip[hip];
      final double mag = star?.vmag ?? 6.0;
      final double radius = (2.6 - 0.24 * mag).clamp(0.6, 2.6);
      paint.color = _starColor(star?.bv);
      canvas.drawCircle(p.toOffset(), radius, paint);
    }
  }

  void _paintCardinals(Canvas canvas) {
    const List<(double, String)> names = <(double, String)>[
      (0, 'N'),
      (90, 'E'),
      (180, 'S'),
      (270, 'W'),
    ];
    for (final (double az, String label) in names) {
      final ScreenPoint? p = projectAzAlt(az, 0, view);
      if (p == null) continue;
      if (!_inside(p.toOffset(), margin: 16)) continue;
      _text(
        canvas,
        label,
        p.toOffset() + const Offset(-4, -20),
        color: AppTokens.textPrimary,
        size: 12,
        bold: true,
      );
    }
  }

  void _paintCrosshair(Canvas canvas, Size size) {
    final Offset center = Offset(size.width / 2, size.height / 2);
    final Paint paint = Paint()
      ..color = AppTokens.textPrimary.withValues(alpha: 0.55)
      ..strokeWidth = 1.0;
    canvas.drawLine(
      center - const Offset(14, 0),
      center - const Offset(4, 0),
      paint,
    );
    canvas.drawLine(
      center + const Offset(4, 0),
      center + const Offset(14, 0),
      paint,
    );
    canvas.drawLine(
      center - const Offset(0, 14),
      center - const Offset(0, 4),
      paint,
    );
    canvas.drawLine(
      center + const Offset(0, 4),
      center + const Offset(0, 14),
      paint,
    );
    canvas.drawCircle(
      center,
      2.0,
      Paint()..color = AppTokens.traceColor.withValues(alpha: 0.9),
    );
  }

  void _paintTarget(Canvas canvas) {
    final double? az = targetAzDeg;
    final double? el = targetElDeg;
    if (az == null || el == null) return;
    final ScreenPoint? p = projectAzAlt(az, el, view);
    if (p == null) {
      // 目标在地平线下或背对相机：只在画面底部说明，不画假点。
      final String label = targetLabel ?? '目标';
      _text(
        canvas,
        '$label 不在视场内（仰角 ${el.toStringAsFixed(0)}°）',
        Offset(view.width / 2, view.height - 56),
        color: AppTokens.warning,
        size: 11,
        center: true,
      );
      return;
    }
    final Paint ring = Paint()
      ..color = AppTokens.success
      ..style = PaintingStyle.stroke
      ..strokeWidth = 1.6;
    canvas.drawCircle(p.toOffset(), 14, ring);
    canvas.drawLine(
      p.toOffset() - const Offset(20, 0),
      p.toOffset() - const Offset(16, 0),
      ring,
    );
    canvas.drawLine(
      p.toOffset() + const Offset(16, 0),
      p.toOffset() + const Offset(20, 0),
      ring,
    );
    canvas.drawLine(
      p.toOffset() - const Offset(0, 20),
      p.toOffset() - const Offset(0, 16),
      ring,
    );
    canvas.drawLine(
      p.toOffset() + const Offset(0, 16),
      p.toOffset() + const Offset(0, 20),
      ring,
    );
    if (targetLabel != null) {
      _text(
        canvas,
        targetLabel!,
        p.toOffset() + const Offset(0, 22),
        color: AppTokens.success,
        size: 11,
        center: true,
      );
    }
  }

  Color _starColor(double? bv) {
    if (bv == null || !bv.isFinite) return const Color(0xFFFFFFFF);
    if (bv < 0.3) return const Color(0xFFBFD8FF);
    if (bv < 0.8) return const Color(0xFFF4F6FF);
    if (bv < 1.2) return const Color(0xFFFFE8C8);
    return const Color(0xFFFFD0A0);
  }

  bool _inside(Offset p, {required double margin}) =>
      p.dx >= -margin &&
      p.dy >= -margin &&
      p.dx <= view.width + margin &&
      p.dy <= view.height + margin;

  void _text(
    Canvas canvas,
    String text,
    Offset at, {
    required Color color,
    double size = 11,
    bool bold = false,
    bool center = false,
  }) {
    final TextPainter painter = TextPainter(
      text: TextSpan(
        text: text,
        style: TextStyle(
          color: color,
          fontSize: size,
          fontWeight: bold ? FontWeight.w600 : FontWeight.w400,
          shadows: const <Shadow>[
            Shadow(color: Color(0xCC000000), blurRadius: 3),
          ],
        ),
      ),
      textDirection: ui.TextDirection.ltr,
    )..layout();
    final Offset origin = center ? at - Offset(painter.width / 2, 0) : at;
    painter.paint(canvas, origin);
  }

  @override
  bool shouldRepaint(covariant PointingPainter oldDelegate) => true;
}

/// `Offset` 便捷扩展：屏幕点转绘制坐标。
extension on ScreenPoint {
  Offset toOffset() => Offset(x, y);
}
