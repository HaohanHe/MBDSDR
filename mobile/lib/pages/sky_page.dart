import 'dart:async';
import 'dart:convert';
import 'dart:math' as math;

import 'package:flutter/material.dart';
import 'package:flutter/services.dart' show rootBundle;

import 'package:mbdsdr_mobile/app/readout_source.dart';
import 'package:mbdsdr_mobile/app/station_controller.dart';
import 'package:mbdsdr_mobile/app/tokens.dart';
import 'package:mbdsdr_mobile/astro/coordinates.dart';
import 'package:mbdsdr_mobile/astro/nav_satellites.dart';
import 'package:mbdsdr_mobile/astro/passes.dart';
import 'package:mbdsdr_mobile/astro/sgp4.dart';
import 'package:mbdsdr_mobile/astro/tle.dart';
import 'package:mbdsdr_mobile/astro/tle_freshness.dart';
import 'package:mbdsdr_mobile/gnss/usb_gnss_controller.dart';
import 'package:mbdsdr_mobile/l10n/gen/app_localizations.dart';
import 'package:mbdsdr_mobile/models/radio_state.dart';
import 'package:mbdsdr_mobile/models/satellite.dart';
import 'package:mbdsdr_mobile/models/satellite_downlink.dart';
import 'package:mbdsdr_mobile/pages/pointing_page.dart';
import 'package:mbdsdr_mobile/pages/sky_calibration_page.dart';
import 'package:mbdsdr_mobile/services/settings_service.dart';
import 'package:mbdsdr_mobile/pages/spacetime_status.dart';
import 'package:mbdsdr_mobile/services/doppler_step_limiter.dart';
import 'package:mbdsdr_mobile/services/location_service.dart';
import 'package:mbdsdr_mobile/services/orientation_service.dart';
import 'package:mbdsdr_mobile/services/pose_reporter.dart';
import 'package:mbdsdr_mobile/services/radio_controller.dart';
import 'package:mbdsdr_mobile/services/satellite_capture.dart';
import 'package:mbdsdr_mobile/services/tle_client.dart';
import 'package:mbdsdr_mobile/widgets/app_toast.dart';
import 'package:mbdsdr_mobile/widgets/compass_dial.dart';
import 'package:mbdsdr_mobile/widgets/sky_dome.dart';
import 'package:mbdsdr_mobile/widgets/usb_gnss_status_line.dart';

/// 读取随包离线 TLE 快照（assets/tle/provenance.json + 四组 .tle）。
/// 只写在联网拉取失败后的兜底路径；抓取时间取自 provenance，UI 必须标注离线。
Future<TleOfflineSnapshot?> _loadBundledTleSnapshot() async {
  try {
    final Map<String, dynamic> prov =
        jsonDecode(await rootBundle.loadString('assets/tle/provenance.json'))
            as Map<String, dynamic>;
    final DateTime? asOf = DateTime.tryParse(
      '${prov['fetched_at_utc']}',
    )?.toUtc();
    if (asOf == null) return null;
    final Map<TleGroup, String> texts = <TleGroup, String>{};
    for (final TleGroup g in TleGroup.values) {
      try {
        texts[g] = await rootBundle.loadString('assets/tle/${g.query}.tle');
      } catch (_) {
        // 单组缺失不阻断其他组兜底。
      }
    }
    if (texts.isEmpty) return null;
    return TleOfflineSnapshot(asOfUtc: asOf, texts: texts);
  } catch (_) {
    return null;
  }
}

/// 把 TLE 拉取失败分类映射到当前语言文案（中文兜底在异常自身 message）。
String tleFetchErrorMessage(AppLocalizations l10n, TleFetchException e) {
  switch (e.kind) {
    case TleFetchErrorKind.timeout:
      return l10n.skyTleErrTimeout;
    case TleFetchErrorKind.httpStatus:
      return l10n.skyTleErrHttp(e.statusCode ?? 0);
    case TleFetchErrorKind.empty:
      return l10n.skyTleErrEmpty;
    case TleFetchErrorKind.parse:
      return l10n.skyTleErrParse;
    case TleFetchErrorKind.network:
      return l10n.skyTleErrNetwork;
  }
}

/// 天空页文案束：纯模型默认中文（与历史钉扎字面量逐字一致），
/// widget 侧从 AppLocalizations 注入其他语言；无 l10n 祖先时回落中文。
class SkyStrings {
  const SkyStrings({
    required this.title,
    required this.calibrationTooltip,
    required this.setupGuideTooltip,
    required this.pointingTooltip,
    required this.locating,
    required this.dopplerAutoTitle,
    required this.dopplerAutoSubActive,
    required this.dopplerAutoSubDisabled,
    required this.stationUnlocated,
    required this.retry,
    required this.retryLocate,
    required this.locationDisabled,
    required this.locationDenied,
    required this.locationDeniedForever,
    required this.locationUnavailable,
    required this.enableLocation,
    required this.openSettings,
    required this.aligned,
    required this.passesEmpty,
    required this.nextPassTitle,
    required this.capture,
    required this.noDownlink,
    required this.navTitle,
    required this.navNoEphemeris,
    required this.navEmpty,
    required this.captureNoRadio,
    required this.reasonNoStation,
    required this.reasonNoTle,
    required this.reasonSgp4,
    required this.scrubberNeedsStationAndTle,
    required this.previewRealtime,
    AppLocalizations? l10n,
  }) : _l10n = l10n;

  final String title;
  final String calibrationTooltip;
  final String setupGuideTooltip;
  final String pointingTooltip;
  final String locating;
  final String dopplerAutoTitle;
  final String dopplerAutoSubActive;
  final String dopplerAutoSubDisabled;
  final String stationUnlocated;
  final String retry;
  final String retryLocate;
  final String locationDisabled;
  final String locationDenied;
  final String locationDeniedForever;
  final String locationUnavailable;
  final String enableLocation;
  final String openSettings;
  final String aligned;
  final String passesEmpty;
  final String nextPassTitle;
  final String capture;
  final String noDownlink;
  final String navTitle;
  final String navNoEphemeris;
  final String navEmpty;
  final String captureNoRadio;
  final String reasonNoStation;
  final String reasonNoTle;
  final String reasonSgp4;
  final String scrubberNeedsStationAndTle;
  final String previewRealtime;

  /// 非 null 时，带插值的方法直接委托给生成的 l10n 方法。
  final AppLocalizations? _l10n;

  static const SkyStrings zh = SkyStrings(
    title: '天空过境',
    calibrationTooltip: '两星校准',
    setupGuideTooltip: '架设指导',
    pointingTooltip: '指天视图',
    locating: '正在获取位置…',
    dopplerAutoTitle: '实时多普勒补偿',
    dopplerAutoSubActive: '1 Hz 限幅闭环改频（对齐桌面）',
    dopplerAutoSubDisabled: '需已连接接收机并选中目录内目标',
    stationUnlocated: '未定位',
    retry: '重试',
    retryLocate: '重试定位',
    locationDisabled: '定位没开：打开系统定位，才能算出你这里能看到的过境。',
    locationDenied: '定位权限被拒绝，看不到可见过境。到系统设置里打开定位权限后再试。',
    locationDeniedForever:
        '定位权限被永久拒绝：到系统设置 → 应用 → MBDSDR → 权限 → 位置中允许，回到本页就能继续。',
    locationUnavailable: '定位服务已开启，但这一次拿不到位置（可能室内或卫星信号不足）。',
    enableLocation: '开启定位',
    openSettings: '去系统设置',
    aligned: '已对准 ✓',
    passesEmpty: '未来 24 小时无可见过境',
    nextPassTitle: '下一场过境',
    capture: '捕获',
    noDownlink: '无下行频率数据',
    navTitle: '在视导航卫星（预测·SGP4 传播，非实时接收）',
    navNoEphemeris: '导航星历未加载，联网刷新后获取',
    navEmpty: '当前无在地平线上的导航卫星',
    captureNoRadio: '接收机未连接，无法捕获',
    reasonNoStation: '缺少本站坐标，无法计算当前方位/仰角',
    reasonNoTle: '缺少该卫星 TLE，无法计算当前方位/仰角',
    reasonSgp4: 'SGP4 传播失败，无法计算当前方位/仰角',
    scrubberNeedsStationAndTle: '设好本站位置并加载轨道数据后，才能拖动预览时间',
    previewRealtime: '实时',
  );

  factory SkyStrings.of(AppLocalizations l10n) => SkyStrings(
    title: l10n.skyTitle,
    calibrationTooltip: l10n.calibrationTitle,
    setupGuideTooltip: l10n.skySetupGuideTooltip,
    pointingTooltip: l10n.skyPointingTooltip,
    locating: l10n.skyLocating,
    dopplerAutoTitle: l10n.skyDopplerAutoTitle,
    dopplerAutoSubActive: l10n.skyDopplerAutoSubActive,
    dopplerAutoSubDisabled: l10n.skyDopplerAutoSubDisabled,
    stationUnlocated: l10n.skyStationUnlocated,
    retry: l10n.emptyRetry,
    retryLocate: l10n.emptyRetryLocate,
    locationDisabled: l10n.skyLocationDisabled,
    locationDenied: l10n.skyLocationDenied,
    locationDeniedForever: l10n.skyLocationDeniedForever,
    locationUnavailable: l10n.skyLocationUnavailable,
    enableLocation: l10n.skyEnableLocation,
    openSettings: l10n.skyOpenSettings,
    aligned: l10n.skyAligned,
    passesEmpty: l10n.skyPassesEmpty,
    nextPassTitle: l10n.skyNextPassTitle,
    capture: l10n.skyCapture,
    noDownlink: l10n.skyNoDownlink,
    navTitle: l10n.skyNavTitle,
    navNoEphemeris: l10n.skyNavNoEphemeris,
    navEmpty: l10n.skyNavEmpty,
    captureNoRadio: l10n.skyCaptureNoRadio,
    reasonNoStation: l10n.skyReasonNoStation,
    reasonNoTle: l10n.skyReasonNoTle,
    reasonSgp4: l10n.skyReasonSgp4,
    scrubberNeedsStationAndTle: l10n.skyScrubberNeedsStationAndTle,
    previewRealtime: l10n.skyPreviewRealtime,
    l10n: l10n,
  );

  String stationCoords(String lat, String lon) =>
      _l10n?.skyStationCoords(lat, lon) ?? '本站 $lat, $lon';

  String updatedAt(String time) => _l10n?.skyUpdatedAt(time) ?? '更新于 $time';

  String previewPlusMinutes(String minutes) =>
      _l10n?.skyPreviewPlusMinutes(minutes) ?? '预览 +$minutes 分';

  String previewMinutes(String minutes) =>
      _l10n?.skyPreviewMinutes(minutes) ?? '预览 $minutes 分';

  String previewPlusSpan(String span) =>
      _l10n?.skyPreviewPlusSpan(span) ?? '预览 +$span';

  String previewMinusSpan(String span) =>
      _l10n?.skyPreviewMinusSpan(span) ?? '预览 −$span';

  String previewHourMinute(String h, String m) =>
      _l10n?.skyPreviewHourMinute(h, m) ?? '$h 小时 $m 分';

  String previewHourOnly(String h) => _l10n?.skyPreviewHourOnly(h) ?? '$h 小时';

  String previewMinuteOnly(String m) =>
      _l10n?.skyPreviewMinuteOnly(m) ?? '$m 分';

  /// 把预览偏移分钟数格式化成「N 小时 M 分」。
  String previewSpan(int absMinutes) {
    final int h = absMinutes ~/ 60;
    final int m = absMinutes % 60;
    if (h == 0) return previewMinuteOnly('$m');
    if (m == 0) return previewHourOnly('$h');
    return previewHourMinute('$h', '$m');
  }

  String azCompassUnavailable(String az) =>
      _l10n?.skyAzCompassUnavailable(az) ?? '方位 $az°（罗盘不可用）';

  String turnRight(String deg) => _l10n?.skyTurnRight(deg) ?? '右转 $deg°';

  String turnLeft(String deg) => _l10n?.skyTurnLeft(deg) ?? '左转 $deg°';

  String elAttitudeUnavailable(String el) =>
      _l10n?.skyElAttitudeUnavailable(el) ?? '仰角 $el°（姿态不可用）';

  String raisePhone(String deg) => _l10n?.skyRaisePhone(deg) ?? '抬高手机 $deg°';

  String lowerPhone(String deg) => _l10n?.skyLowerPhone(deg) ?? '降低手机 $deg°';

  String targetAzEl(String az, String el) =>
      _l10n?.skyTargetAzEl(az, el) ?? '目标 az $az° / el $el°';

  String passSubtitle(
    String time,
    String maxEl,
    String minutes,
    String riseAz,
  ) =>
      _l10n?.skyPassSubtitle(time, maxEl, minutes, riseAz) ??
      '$time 升起 · 最高仰角 $maxEl° · 持续 $minutes 分 · 升起方位 $riseAz°';

  String navPredictedPrefix(String name) =>
      _l10n?.skyNavPredictedPrefix(name) ?? '预: $name';

  String navSubtitle(String az, String el, String range) =>
      _l10n?.skyNavSubtitle(az, el, range) ??
      '方位 $az° · 仰角 $el° · 距离 $range km';

  String refreshFailed(String error) =>
      _l10n?.skyRefreshFailed(error) ?? '刷新失败：$error';

  String get refreshFailedHint =>
      _l10n?.skyRefreshFailedHint ?? '请检查网络后重试';

  String groupLabel(TleGroup g) => switch (g) {
    TleGroup.stations => _l10n?.skyGroupStations ?? '空间站',
    TleGroup.amateur => _l10n?.skyGroupAmateur ?? '业余卫星',
    TleGroup.weather => _l10n?.skyGroupWeather ?? '气象卫星',
    TleGroup.gnss => _l10n?.skyGroupGnss ?? '导航星座',
  };

  String captureNotOpened(String msg, String reason) =>
      _l10n?.skyCaptureNotOpened(msg, reason) ?? '$msg；未打开指天视图：$reason';

  String passesEmptyHint() =>
      _l10n?.skyPassesEmptyHint ?? '可能还没加载轨道数据、没设本站位置，或这段时间确实没有过境；可先刷新轨道数据。';

  String passesEmpty48h() =>
      _l10n?.skyPassesEmpty48h ?? '未来 48 小时无可见过境';

  String offlineTleNotice(String date) =>
      _l10n?.skyOfflineTleNotice(date) ??
      '联网拉取失败，正在使用随包离线星历（$date 抓取，非实时，过境时刻可能有偏差）';

  String tleFreshText(int days) =>
      _l10n?.skyTleFresh(days) ?? '轨道数据 $days 天前更新';

  String tleStaleText(int days) =>
      _l10n?.skyTleStale(days) ?? '轨道数据已 $days 天未更新，过境时刻可能有偏差；建议刷新';
}

/// 捕获后跳指天视图所需的目标几何；[target] 为 null 时 [reason] 说明缺什么。
typedef CapturePointingTarget = ({AzEl? target, Tle? tle, String? reason});

/// 天空页逻辑收口：注入 TleClient / LocationService / OrientationService，
/// 便于 widget 测试灌 fake。绝不伪造坐标/姿态。
class SkyController extends ChangeNotifier {
  SkyController({
    required TleClient tleClient,
    required LocationService locationService,
    required OrientationService orientationService,
    this.manualStation,
    this.radio,
    this.usbGnss,
    StationController? stationController,
    DateTime Function()? clock,
    this.onPassesChanged,
  }) : _tle = tleClient,
       _loc = locationService,
       _ori = orientationService,
       _clock = clock ?? DateTime.now {
    _stationState =
        stationController ??
        StationController(
          usbGnss: usbGnss,
          manualStationProvider: () => manualStation,
        );
    _ownedStationState = stationController == null ? _stationState : null;
  }

  final TleClient _tle;
  final LocationService _loc;
  final OrientationService _ori;
  final DateTime Function() _clock;

  /// 文案束：widget 侧由 SkyPage 注入本地化；无注入时默认中文。
  SkyStrings strings = SkyStrings.zh;

  /// 外壳手填本站位置（非 null 时跳过定位）。
  final Station? manualStation;

  /// 可选射频接口：非 null 时过境行可「捕获」真实调谐。
  /// 测试注入 fake；缺省（null）时捕获入口退化为诚实提示。
  final RadioApi? radio;

  /// 下一场可用过境推给本地主动 Agent（外壳注入；测试可不传）。
  final void Function(Pass? pass, bool offline)? onPassesChanged;

  /// 外接 USB GNSS 的真实内存态；坐标不落盘，手填站址优先级更高。
  final UsbGnssController? usbGnss;

  late final StationController _stationState;
  StationController? _ownedStationState;

  StreamSubscription<Station>? _locSub;
  StreamSubscription<void>? _locUnavailableSub;
  StreamSubscription<DeviceOrientation>? _oriSub;

  TleGroup _group = TleGroup.stations;
  LocationStatus _locStatus = LocationStatus.locating;
  List<Tle> _tles = const [];
  List<SatVisibility> _visible = const [];
  List<Pass> _passes = const [];
  // GNSS 导航星历（尽力单独拉取）；空表示未拉取到，UI 走诚实空态。
  List<Tle> _navTles = const [];
  DeviceOrientation _orientation = DeviceOrientation.unavailable;
  String? _selectedName;
  bool _refreshing = false;
  String? _error;
  DateTime? _lastUpdated;
  bool _usingOfflineTle = false;
  DateTime? _offlineTleAsOf;
  DateTime? _geometryTime;

  // ---- 时间预览滑条（具名常量）----
  /// 允许在「实时」上向前/向后预览的分钟数窗口（±）。
  static const double previewRangeMinutes = 720;

  /// 拖拽期间几何重算的节流间隔：连续 onChanged 在此间隔内合并，
  /// 只取最新偏移做一次真实 SGP4 重算（trailing 限频）。
  static const Duration previewThrottle = Duration(milliseconds: 80);

  /// 预览偏移（相对实时 now）；Duration.zero = 实时。
  Duration _previewOffset = Duration.zero;
  Duration _pendingOffset = Duration.zero;
  Timer? _previewTimer;

  // ---- 实时多普勒自动补偿（开关默认 off；镜像桌面 DopplerStepLimiter 闭环）----
  // 诚实边界：这是 opt-in 的连续闭环。仅当用户显式开启、接收机已连接、选中
  // 目标在下行目录内、且非时间预览态时，才以 1 Hz 拍 setFrequencyHz；步进由
  // [DopplerStepLimiter] 限幅（≤ AppTokens.dopplerAutoMaxStepHz/拍），绝不抖动。
  bool _dopplerAuto = false;
  Timer? _dopplerTimer;
  final DopplerStepLimiter _dopplerLimiter = DopplerStepLimiter();

  /// 当前闭环实际施加的 VFO 偏移（= 末拍 VFO − 标称下行，Hz）；未在补偿为 null。
  double? _dopplerAppliedHz;

  // ---- 只读状态 ----
  TleGroup get group => _group;
  Station? get station => _stationState.station;
  StationController get stationController => _stationState;
  bool get stationFromUsb => _stationState.source == StationSource.usbGnss;
  UsbGnssStatus? get usbGnssStatus => usbGnss?.status;
  String? get usbGnssError => usbGnss?.error;
  String? get usbGnssLimitation => usbGnss?.session?.limitation;
  LocationStatus get locStatus => _locStatus;
  List<SatVisibility> get visible => List.unmodifiable(_visible);
  List<Pass> get passes => List.unmodifiable(_passes);

  // ---- 过境预测窗口（24h / 48h）----
  /// 过境预测窗口可选值（小时）；只接受这两个值。
  static const List<int> passWindowOptions = <int>[24, 48];

  int _passWindowHours = 24;

  /// 当前过境预测窗口（小时），默认 24。
  int get passWindowHours => _passWindowHours;

  /// 切换过境预测窗口（仅接受 24 / 48，其他值忽略）；变化后按当前窗口
  /// 重算过境并通知。刷新 / 清除几何不会重置该选择。
  void setPassWindowHours(int hours) {
    if (hours != 24 && hours != 48) return;
    if (hours == _passWindowHours) return;
    _passWindowHours = hours;
    _recomputeGeometry();
    notifyListeners();
  }

  /// 在视导航卫星（SGP4 预测，非实时接收）；无导航星历时为空。
  List<SatVisibility> get visibleNav {
    final st = station;
    final t = _geometryTime;
    if (st == null || t == null || _navTles.isEmpty) {
      return const <SatVisibility>[];
    }
    return visibleNavSats(t, _navTles, st);
  }

  /// 是否已载入导航星历（决定是否显示空态提示）。
  bool get hasNavTle => _navTles.isNotEmpty;
  DeviceOrientation get orientation => _orientation;

  /// 姿态事件流：指天视图与过境页共用同一个传感器源（广播流），
  /// 不另建第二套 IMU 订阅。
  Stream<DeviceOrientation> get orientationStream => _ori.stream;
  String? get selectedName => _selectedName;
  bool get refreshing => _refreshing;
  String? get error => _error;
  DateTime? get lastUpdated => _lastUpdated;

  /// 当前轨道数据是否来自随包离线快照兜底（联网拉取失败）。
  bool get usingOfflineTle => _usingOfflineTle;

  /// 离线快照抓取时间（UTC）；仅 [usingOfflineTle] 为 true 时有值。
  DateTime? get offlineTleAsOf => _offlineTleAsOf;

  /// TLE 新鲜度标注（基于真实 epoch）；无 TLE 为 null（诚实空态）。
  String? get freshnessLabel => tleFreshnessLabel(
    _tles,
    DateTime.now().toUtc(),
    freshText: strings.tleFreshText,
    staleText: strings.tleStaleText,
  );

  /// 是否存在过期 TLE（用于状态着色）。
  bool get tleStale {
    final double? a = oldestTleAgeDaysUtc(_tles, DateTime.now().toUtc());
    return a != null && isTleStaleAgeDays(a);
  }

  /// 几何计算所依据的时刻（UTC）；与极坐标图上的点/弧同源。
  DateTime? get geometryTime => _geometryTime;

  /// 是否处于拖拽预览态（非实时）。
  bool get isPreview => _previewOffset != Duration.zero;

  /// 当前预览偏移（负=过去，正=未来；实时为 zero）。
  Duration get previewOffset => _previewOffset;

  /// 是否已载入可用 TLE（决定时间滑条是否可用）。
  bool get hasTle => _tles.isNotEmpty;

  /// 当前选中的卫星几何。
  SatVisibility? get selectedVisibility {
    if (_selectedName == null) return null;
    for (final v in _visible) {
      if (v.name == _selectedName) return v;
    }
    return null;
  }

  /// 当前选中目标的**瞬时多普勒频移读数**（Hz）。
  ///
  /// 诚实边界（务必保留）：
  ///   * 这是「当前几何时刻」单点 SGP4 传播得到的估算读数，**仅用于显示**。
  ///   * **绝不据此自动改频**——移动端没有随时间连续传播并微调调谐的轨道 loop，
  ///     自动改频有把人带偏的风险；这一步保守只显值。要真正补偿请用过境
  ///     「捕获」的一次性预测偏置，或手动在频谱上微调（与桌面勾选实时补偿不同）。
  ///   * 无选中目标 / 无本站 / 无标称下行频率（目录外卫星）/ SGP4 失效时为 null，
  ///     走卡片诚实空态，绝不编一个多普勒数字。
  double? get dopplerHz {
    final SatVisibility? v = selectedVisibility;
    final Station? st = station;
    final DateTime? gt = _geometryTime;
    if (v == null || st == null || gt == null) return null;
    final SatDownlink? dl = satelliteDownlink(v.tle.catalogNumber);
    if (dl == null) return null; // 无标称下行频率 → 无参考载频，诚实 null
    try {
      final double vr = rangeRateAt(Sgp4(v.tle), gt.toUtc(), st);
      return dopplerShiftFromRangeRateHz(
        downlinkHz: dl.downlinkHz,
        rangeRateKmS: vr,
      );
    } on Sgp4Exception {
      return null;
    }
  }

  // ---- 实时多普勒自动补偿状态（opt-in，默认 off）----
  /// 开关是否开启（默认 off）。仅开启后才可能闭环改频。
  bool get dopplerAuto => _dopplerAuto;

  /// 是否正在真实闭环补偿（已成功下发过至少一拍）。用于状态卡文案「补偿中」。
  bool get dopplerCompensating => _dopplerAppliedHz != null;

  /// 闭环当前施加的 VFO 偏移（Hz）；未在补偿为 null。
  double? get dopplerAppliedHz => _dopplerAppliedHz;

  /// 开关自动多普勒补偿。开启即从当前 VFO 平滑起步拍一拍；关闭即停表、解绑，
  /// 不把频率拉回（离开时保留当前 VFO，诚实）。未连接/无目标/无下行目录时
  /// 开关仍记录意图但 tick 空转（见 [_dopplerTick] 门控），绝不猜频率。
  void setDopplerAuto(bool on) {
    _dopplerAuto = on;
    if (on) {
      final r = radio;
      if (r != null && r.status == ConnectionStatus.connected) {
        _dopplerLimiter.reset(r.freqHz.toDouble());
      }
      _dopplerTimer?.cancel();
      _dopplerTimer = Timer.periodic(
        AppTokens.dopplerAutoTickPeriod,
        (_) => _dopplerTick(),
      );
      _dopplerTick(); // 开启立即拍一拍，不空等一个节拍
    } else {
      _dopplerTimer?.cancel();
      _dopplerTimer = null;
      _dopplerLimiter.disarm();
      _dopplerAppliedHz = null;
    }
    notifyListeners();
  }

  /// 闭环一拍：用「当前几何时刻」单点 SGP4 得径向速度 → 目标 VFO = 标称下行 +
  /// 实时多普勒 → 限幅器向目标步进 → 真实 setFrequencyHz。
  ///
  /// 任一前置缺失（未开/未连接/无目标/无站/无下行目录/SGP4 失效/时间预览中）
  /// 都诚实空转，不改频、不编数。每拍先清 [_dopplerAppliedHz]，成功下发才回填。
  void _dopplerTick() {
    _dopplerAppliedHz = null;
    if (!_dopplerAuto) return;
    final r = radio;
    if (r == null || r.status != ConnectionStatus.connected) return;
    final v = selectedVisibility;
    final st = station;
    if (v == null || st == null) return;
    if (isPreview) return; // 时间预览中不改频
    final SatDownlink? dl = satelliteDownlink(v.tle.catalogNumber);
    if (dl == null) return; // 目录外卫星无参考载频，诚实空转
    final double doppler;
    try {
      doppler = dopplerShiftFromRangeRateHz(
        downlinkHz: dl.downlinkHz,
        rangeRateKmS: rangeRateAt(Sgp4(v.tle), _clock().toUtc(), st),
      );
    } on Sgp4Exception {
      return;
    }
    final targetHz = dl.downlinkHz + doppler;
    final steppedHz = _dopplerLimiter.advance(targetHz);
    unawaited(r.setFrequencyHz(steppedHz.round()));
    _dopplerAppliedHz = steppedHz - dl.downlinkHz;
    notifyListeners();
  }

  /// 启动监听（系统定位 + 姿态 + 共享有效测站状态）。
  void start() {
    _stationState.addListener(_onStationChanged);
    _locSub = _loc.stationStream.listen(_stationState.updateSystemStation);
    _locUnavailableSub = _loc.stationUnavailableStream.listen(
      (_) => _stationState.clearSystemStation(),
    );
    _oriSub = _ori.stream.listen((o) {
      _orientation = o;
      notifyListeners();
    });
    _syncLocationStatus();
  }

  void _onStationChanged() {
    _syncLocationStatus();
    _recomputeGeometry();
    notifyListeners();
    // 站址晚到（先无定位、后手填/GNSS/网关）：首次 refresh 因无站址已直接返回，
    // 这里补拉一次 TLE（拉取中由 _refreshing 防重入）；后续站点变化只重算几何，
    // 不重复拉星历。
    if (station != null && _tles.isEmpty && !_refreshing) {
      unawaited(refresh());
    }
  }

  void _syncLocationStatus() {
    if (station != null) {
      _locStatus = LocationStatus.available;
    } else if (_loc.status == LocationStatus.available) {
      // 服务曾返回位置，但共享仲裁器已拒绝缺失/过期观测时间。
      _locStatus = LocationStatus.unavailable;
    } else {
      _locStatus = _loc.status;
    }
  }

  void select(String name) {
    _selectedName = name;
    notifyListeners();
  }

  /// 该过境是否有真实下行频率（用于决定「捕获」按钮是否可用）。
  bool hasDownlink(Pass p) => satelliteDownlink(p.catalogNumber) != null;

  /// 捕获某过境：按真实下行频率 + 一次性预测多普勒调谐。
  ///
  /// 无射频接口 / 无下行频率时诚实返回不可用结果，绝不猜频率。
  Future<CaptureOutcome> capture(Pass p) async {
    final r = radio;
    if (r == null) {
      return CaptureUnavailable(reason: strings.captureNoRadio);
    }
    Tle? tle;
    for (final t in _tles) {
      if (t.catalogNumber == p.catalogNumber) {
        tle = t;
        break;
      }
    }
    return capturePass(
      radio: r,
      pass: p,
      tle: tle,
      station: station,
      now: _clock(),
    );
  }

  /// 捕获成功后指天视图需要的「当前时刻」目标几何。
  ///
  /// [target] 为 null 表示无法从真实数据算出当前 az/el，[reason] 说明缺什么；
  /// 调用方必须放弃跳转并如实提示，绝不拿过境预测值或 (0, 0) 顶替。
  CapturePointingTarget currentPointingTarget(Pass p) {
    final st = station;
    if (st == null) {
      return (target: null, tle: null, reason: strings.reasonNoStation);
    }
    Tle? tle;
    for (final t in _tles) {
      if (t.catalogNumber == p.catalogNumber) {
        tle = t;
        break;
      }
    }
    if (tle == null) {
      return (target: null, tle: null, reason: strings.reasonNoTle);
    }
    try {
      return (
        target: azElAt(Sgp4(tle), _clock().toUtc(), st),
        tle: tle,
        reason: null,
      );
    } on Sgp4Exception {
      return (target: null, tle: null, reason: strings.reasonSgp4);
    }
  }

  void setGroup(TleGroup g) {
    if (g == _group) return;
    _group = g;
    // 切组先摘掉上一组的星点/过境/选中：拉取失败时也不能把旧组数据
    // 继续挂在新组名下（2026-11-23 模拟器实测：noaa 组报错后仍列出
    // weather 组的 DMSP，像是「noaa 有数据」）。
    _tles = const [];
    _visible = const [];
    _passes = const [];
    _geometryTime = null;
    _selectedName = null;
    refresh();
  }

  /// 先定站（或用手填站），再拉 TLE，再算可见/过境。
  Future<void> refresh() async {
    _refreshing = true;
    _error = null;
    notifyListeners();
    try {
      _stationState.refresh();
      if (station == null) {
        // 已有有效站址时不再每次解析定位：切换 TLE 分组只需要换星历。
        // 位置更新由 _loc.stationStream 持续接入共享状态（start() 已订阅）。
        _locStatus = await _loc.resolve();
        _stationState.updateSystemStation(_loc.station);
        if (station == null) {
          _refreshing = false;
          notifyListeners();
          return;
        }
      }
      _syncLocationStatus();
      if (_tles.isEmpty) {
        // 星图（恒星/行星/DSO）只依赖站址与时刻：TLE 尚未拉到时先给出几何
        // 时刻与通知，避免站址已就绪却整张星图空白；卫星列表仍为空态。
        _recomputeGeometry();
        notifyListeners();
      }

      final fetched = await _tle.fetch(_group);
      _tles = fetched;
      _lastUpdated = _tle.lastUpdated(_group);
      _usingOfflineTle = _tle.usedOffline(_group);
      _offlineTleAsOf = _usingOfflineTle ? _lastUpdated : null;
      _recomputeGeometry();
      // 主分组已就绪：先通知 UI（卫星/过境/离线星历徽标立即出现），GNSS 导航
      // 星历仍单独拉取，不让它再拖一个 4s/15s 超时周期。
      notifyListeners();
      // 尽力单独拉取 GNSS 导航星历：失败不影响主列表（保持空态）。
      try {
        _navTles = await _tle.fetch(TleGroup.gnss);
        if (_tle.usedOffline(TleGroup.gnss) && !_usingOfflineTle) {
          _usingOfflineTle = true;
          _offlineTleAsOf = _tle.lastUpdated(TleGroup.gnss);
        }
      } catch (_) {
        // 导航星历拉取失败：保持 _navTles 为空，UI 显示诚实空态。
        _navTles = const [];
      }
    } on TleFetchException catch (e) {
      // 不把异常类名糊到用户脸上：有 l10n 时按错误类别本地化，否则用中文兜底。
      final AppLocalizations? l10n = strings._l10n;
      _error = l10n == null ? e.message : tleFetchErrorMessage(l10n, e);
    } catch (e) {
      // 未识别异常只给可操作的通用原因，原始文本仅进调试日志。
      debugPrint('SkyController: refresh failed: $e');
      _error = strings.refreshFailed(strings.refreshFailedHint);
    }
    _refreshing = false;
    notifyListeners();
  }

  void _recomputeGeometry() {
    final st = station;
    if (st == null) {
      _clearGeometry();
      return;
    }
    final now = _clock().toUtc();
    // 预览（尤其「锁定时刻」）期间若因定位/TLE 刷新重算几何，保持预览时刻，
    // 不能把几何时间拉回实时（否则星图瞬间变回当前，滑块还停在预览位）。
    final DateTime geomNow = _previewOffset == Duration.zero
        ? now
        : now.add(_previewOffset);
    // 几何时刻先于 TLE 就绪：星图只依赖站址与时刻，TLE 缺失/加载中也要有
    // 可用时刻；卫星层（可见/过境/选中）在无 TLE 时保持诚实空态。
    _geometryTime = geomNow;
    if (_tles.isEmpty) {
      _visible = const [];
      _passes = const [];
      _selectedName = null;
      _dopplerAppliedHz = null;
      onPassesChanged?.call(null, false);
      return;
    }
    _visible = visibleAt(geomNow, _tles, st);
    _passes = predictPasses(
      _tles,
      st,
      hours: _passWindowHours,
      stepSeconds: 60,
      startTime: now,
    );
    // 把最早一场尚未结束的过境推给主动 Agent；无则推 null。
    Pass? nextPass;
    for (final Pass p in _passes) {
      if (p.setTime.toUtc().isAfter(now)) {
        if (nextPass == null || p.riseTime.isBefore(nextPass.riseTime)) {
          nextPass = p;
        }
      }
    }
    onPassesChanged?.call(nextPass, _usingOfflineTle);
    // 选中失效则清空。
    if (_selectedName != null &&
        !_visible.any((v) => v.name == _selectedName)) {
      _selectedName = null;
    }
  }

  void _clearGeometry() {
    _visible = const [];
    _passes = const [];
    _geometryTime = null;
    _selectedName = null;
    _dopplerAppliedHz = null;
    onPassesChanged?.call(null, false);
  }

  /// 拖拽时间滑条：进入/更新预览时刻。
  ///
  /// 用移动端真实 SGP4 在「now + offset」重算全部可见卫星位置；
  /// 连续拖拽按 [previewThrottle] 合并/限频（trailing），窗口内只取最新
  /// 偏移做一次传播，避免每帧传播。仅重算可见星位，不重算过境表。
  void seekPreview(Duration offset) {
    final clamped = _clampPreview(offset);
    _pendingOffset = clamped;
    _previewTimer ??= Timer(previewThrottle, () {
      _previewTimer = null;
      _applyPreview(_pendingOffset);
    });
  }

  Duration _clampPreview(Duration o) {
    final max = Duration(minutes: previewRangeMinutes.round());
    if (o > max) return max;
    if (o < -max) return -max;
    return o;
  }

  void _applyPreview(Duration offset) {
    _previewOffset = offset;
    final st = station;
    if (st == null || _tles.isEmpty) {
      _clearGeometry();
      notifyListeners();
      return;
    }
    final t = _clock().toUtc().add(offset);
    _geometryTime = t;
    _visible = visibleAt(t, _tles, st);
    // 预览时刻选中星已落到地平线下则清空，不画假点。
    if (_selectedName != null &&
        !_visible.any((v) => v.name == _selectedName)) {
      _selectedName = null;
    }
    notifyListeners();
  }

  /// 松手：退出预览，回到实时（完整重算可见星 + 当前窗口过境）。
  void endPreview() {
    _previewTimer?.cancel();
    _previewTimer = null;
    _pendingOffset = Duration.zero;
    if (_previewOffset == Duration.zero) return;
    _previewOffset = Duration.zero;
    _recomputeGeometry();
    notifyListeners();
  }

  /// 请求系统定位（无权限空态按钮用）。
  Future<void> openLocationSettings() => _loc.openSettings();

  @override
  void dispose() {
    _stationState.removeListener(_onStationChanged);
    _ownedStationState?.dispose();
    _locSub?.cancel();
    _locUnavailableSub?.cancel();
    _oriSub?.cancel();
    _previewTimer?.cancel();
    _dopplerTimer?.cancel();
    super.dispose();
  }
}

/// 天空页。[manualStation] 非空时使用手填本站、跳过定位。
///
/// 可选的服务注入仅供测试使用（widget 测试灌 fake）；生产构造只传 manualStation。
class SkyPage extends StatefulWidget {
  const SkyPage({
    super.key,
    this.manualStation,
    @visibleForTesting TleClient? tleClient,
    @visibleForTesting LocationService? locationService,
    @visibleForTesting OrientationService? orientationService,
    @visibleForTesting SkyController? controller,
    this.radio,
    this.usbGnss,
    this.stationController,
    @visibleForTesting DateTime Function()? clock,
    this.poseReporter,
    this.settings,
    this.onOpenSetupGuide,
    this.onOpenStationSettings,
    this.onPassesChanged,
  }) : _tleClient = tleClient,
       _locationService = locationService,
       _orientationService = orientationService,
       _controller = controller,
       _clock = clock;

  final Station? manualStation;
  final TleClient? _tleClient;
  final LocationService? _locationService;
  final OrientationService? _orientationService;

  /// 测试注入的控制器；null 时按注入服务自建（生产路径）。
  final SkyController? _controller;

  /// 真实/测试注入的射频接口：用于过境「捕获」。生产由外壳传入。
  final RadioApi? radio;

  /// 外接 USB GNSS；生产由应用级 Provider 注入，坐标仅保留在内存。
  final UsbGnssController? usbGnss;

  /// 把下一场可用过境推给本地主动 Agent（外壳注入；测试可不传）。
  final void Function(Pass? pass, bool offline)? onPassesChanged;

  /// 与指天、AI 共用的应用级有效测站状态；缺省时本页自建隔离实例。
  final StationController? stationController;
  final DateTime Function()? _clock;

  /// 已配对手机的位姿上报器；透传给指天视图。null = 不显示上报控件。
  final PoseReporter? poseReporter;
  final SettingsService? settings;

  /// 打开 AI 架设指导并带入可编辑草稿；null 时不显示入口。
  final VoidCallback? onOpenSetupGuide;

  /// 取不到定位时跳设置页「本站位置」手填经纬度；null 时不显示入口。
  final VoidCallback? onOpenStationSettings;

  @override
  State<SkyPage> createState() => _SkyPageState();
}

class _SkyPageState extends State<SkyPage> {
  late final SkyController _c;

  /// 时间预览锁定：松手不回实时（便于在预览时刻点选太阳/月亮/行星看信息卡）。
  bool _previewLocked = false;

  void _togglePreviewLock() {
    setState(() {
      _previewLocked = !_previewLocked;
      if (!_previewLocked) _c.endPreview();
    });
  }

  /// 天空主视图模式：0=星图（默认，Stellarium 风格），1=极坐标雷达。
  int _skyMode = 0;
  Timer? _clockTicker;
  DateTime _wallClock = DateTime.now();

  @override
  void initState() {
    super.initState();
    _c =
        widget._controller ??
        SkyController(
          tleClient:
              widget._tleClient ??
              TleClient(offlineLoader: _loadBundledTleSnapshot),
          locationService:
              widget._locationService ?? GeolocatorLocationService(),
          orientationService:
              widget._orientationService ?? ImuOrientationService(),
          manualStation: widget.manualStation,
          radio: widget.radio,
          usbGnss: widget.usbGnss,
          stationController: widget.stationController,
          clock: widget._clock,
          onPassesChanged: widget.onPassesChanged,
        );
    _c.start();
    _c.addListener(_onChange);
    // 诚实时钟：始终显示设备真实本地时间，秒级刷新。
    _clockTicker = Timer.periodic(const Duration(seconds: 1), (_) {
      if (mounted) setState(() => _wallClock = DateTime.now());
    });
    WidgetsBinding.instance.addPostFrameCallback((_) => _c.refresh());
  }

  void _onChange() {
    if (mounted) setState(() {});
  }

  /// 自动补偿开关是否可用：已连接接收机 + 选中目标 + 该目标在下行目录内
  /// （有标称载频可参考）+ 非时间预览态。任一不满足则禁用并诚实说明。
  bool _dopplerSwitchEnabled() {
    final r = widget.radio;
    if (r == null || r.status != ConnectionStatus.connected) return false;
    final v = _c.selectedVisibility;
    if (v == null) return false;
    if (satelliteDownlink(v.tle.catalogNumber) == null) return false;
    return !_c.isPreview;
  }

  @override
  void dispose() {
    _clockTicker?.cancel();
    _c.removeListener(_onChange);
    _c.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    final AppLocalizations? l10n = AppLocalizations.of(context);
    final SkyStrings t = l10n == null ? SkyStrings.zh : SkyStrings.of(l10n);
    _c.strings = t;
    return Scaffold(
      backgroundColor: AppTokens.bgMain,
      appBar: AppBar(
        backgroundColor: AppTokens.bgBar,
        title: Text(t.title, style: AppTokens.appTitle),
        actions: [
          if (widget.settings != null)
            IconButton(
              key: const Key('sky-open-calibration'),
              icon: const Icon(
                Icons.center_focus_strong,
                color: AppTokens.accent,
              ),
              tooltip: t.calibrationTooltip,
              onPressed: _openCalibration,
            ),
          if (widget.onOpenSetupGuide != null)
            IconButton(
              icon: const Icon(
                Icons.camera_alt_outlined,
                color: AppTokens.accent,
              ),
              tooltip: t.setupGuideTooltip,
              onPressed: widget.onOpenSetupGuide,
            ),
          IconButton(
            icon: const Icon(Icons.explore_outlined, color: AppTokens.accent),
            tooltip: t.pointingTooltip,
            onPressed: _openPointing,
          ),
          IconButton(
            icon: const Icon(Icons.refresh, color: AppTokens.accent),
            tooltip: l10n?.emptyRefresh ?? '刷新',
            onPressed: _c.refreshing ? null : _c.refresh,
          ),
        ],
        bottom: widget.usbGnss == null
            ? null
            : PreferredSize(
                preferredSize: const Size.fromHeight(28),
                child: Padding(
                  padding: const EdgeInsets.symmetric(
                    horizontal: AppTokens.spacingM,
                    vertical: AppTokens.spacingS,
                  ),
                  child: Align(
                    alignment: Alignment.centerLeft,
                    child: UsbGnssStatusLine(controller: widget.usbGnss),
                  ),
                ),
              ),
      ),
      body: _buildBody(t),
    );
  }

  /// 打开指天视图：站址与目标都取当前控制器的真实值，无站址时页面自会
  /// 显示诚实空态（不悄悄用 (0,0) 顶替）。
  void _openCalibration() {
    final SettingsService? settings = widget.settings;
    if (settings == null) return;
    Navigator.of(context).push<void>(
      MaterialPageRoute<void>(
        builder: (_) => SkyCalibrationPage(
          settings: settings,
          stationController: _c.stationController,
        ),
      ),
    );
  }

  void _openPointing() {
    final SatVisibility? v = _c.selectedVisibility;
    Navigator.of(context).push(
      MaterialPageRoute<void>(
        builder: (_) => PointingPage(
          stationController: _c.stationController,
          settings: widget.settings,
          orientationStream: _c.orientationStream,
          targetAzDeg: v?.az,
          targetElDeg: v?.el,
          targetTle: v?.tle,
          targetLabel: v?.name,
          clock: widget._clock,
          poseReporter: widget.poseReporter,
        ),
      ),
    );
  }

  Widget _buildBody(SkyStrings t) {
    if (_c.station == null) {
      if (_c.locStatus == LocationStatus.locating) {
        return Center(
          child: Column(
            mainAxisSize: MainAxisSize.min,
            children: [
              const CircularProgressIndicator(),
              const SizedBox(height: AppTokens.spacingL),
              Text(t.locating, style: AppTokens.auxiliary),
            ],
          ),
        );
      }
      if (_c.locStatus != LocationStatus.available) {
        return _LocationEmpty(
          status: _c.locStatus,
          onEnable: _c.openLocationSettings,
          onRetry: _c.refresh,
          onManual: widget.onOpenStationSettings,
        );
      }
    }
    return _buildMain();
  }

  /// 本站坐标来源：设置里手填的坐标标「手填」，系统定位标「系统定位」，
  /// 没有可核实来源时标「未知」，不猜。
  String _stationSource() {
    final AppLocalizations? l10n = AppLocalizations.of(context);
    return switch (_c.stationController.source) {
      StationSource.manual => readoutManualStation(l10n),
      StationSource.usbGnss => readoutUsbGnss(l10n),
      StationSource.systemLocation => readoutSystemLocation(l10n),
      StationSource.desktopGateway => readoutDesktopGateway(l10n),
      null => readoutUnknown(l10n),
    };
  }

  Widget _buildMain() {
    final AppLocalizations? l10n = AppLocalizations.of(context);
    final SkyStrings t = l10n == null ? SkyStrings.zh : SkyStrings.of(l10n);
    final isLandscape =
        MediaQuery.orientationOf(context) == Orientation.landscape;
    final Widget hero = Stack(
      children: <Widget>[
        Positioned.fill(
          child: AnimatedSwitcher(
            duration: const Duration(milliseconds: 360),
            switchInCurve: Curves.easeOutCubic,
            switchOutCurve: Curves.easeInCubic,
            transitionBuilder: (Widget child, Animation<double> anim) {
              return FadeTransition(
                opacity: anim,
                child: ScaleTransition(
                  scale: Tween<double>(begin: 0.965, end: 1.0).animate(anim),
                  child: child,
                ),
              );
            },
            child: _skyMode == 0
                ? SkyDome(
                    key: const ValueKey<String>('sky-dome'),
                    visible: _c.visible,
                    navVisible: _c.visibleNav,
                    selectedName: _c.selectedName,
                    onSelect: _c.select,
                    station: _c.station,
                    now: _c.geometryTime,
                  )
                : SkyRadar(
                    key: const ValueKey<String>('sky-radar'),
                    visible: _c.visible,
                    selectedName: _c.selectedName,
                    onSelect: _c.select,
                    station: _c.station,
                    now: _c.geometryTime,
                    navVisible: _c.visibleNav,
                  ),
          ),
        ),
        // 浮层切换条：不占主视图高度（小屏雷达最小高约束保持不变）。
        Positioned(
          top: AppTokens.spacingS,
          right: AppTokens.spacingS,
          child: _SkyModeToggle(
            mode: _skyMode,
            chartLabel: l10n?.skyViewChart ?? '星图',
            radarLabel: l10n?.skyViewRadar ?? '雷达',
            onChanged: (int m) => setState(() => _skyMode = m),
          ),
        ),
      ],
    );
    // 竖屏（尤其 360×640 dp 小机）里固定卡片 + 两个列表的最小高度会超过
    // 4/7 分栏，Flutter 会报 BOTTOM OVERFLOWED。这里让竖屏整页可滚：
    // 雷达给固定高，列表给固定高内部滚动，固定卡片按自然高度排。
    // 横屏仍有足够宽度，保持原有分栏。
    Widget buildSide({required bool scrollable}) {
      Widget slot(Widget child, {int flex = 1, required double height}) =>
          scrollable
          ? SizedBox(height: height, child: child)
          : Expanded(flex: flex, child: child);
      // 竖屏：过境列表整体展开交给外层整页滚动。若列表自带滚动，手势会被
      // 内层吃掉、用户回不到上面的雷达，行尾「捕获」按钮也常被底部导航压住
      //（2026-11-23 模拟器实测：mw_80/81 只能滚到半条）。
      Widget passSlot(Widget child, {int flex = 2}) =>
          scrollable ? child : Expanded(flex: flex, child: child);
      return Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          _GroupChips(
            group: _c.group,
            onChanged: _c.setGroup,
            lastUpdated: _c.lastUpdated,
            freshnessLabel: _c.freshnessLabel,
            stale: _c.tleStale,
          ),
          if (_c.usingOfflineTle)
            Padding(
              padding: const EdgeInsets.fromLTRB(
                AppTokens.spacingM,
                0,
                AppTokens.spacingM,
                AppTokens.spacingS,
              ),
              child: Row(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: <Widget>[
                  const Icon(
                    Icons.cloud_off_outlined,
                    size: AppTokens.iconSizeInline,
                    color: AppTokens.warning,
                  ),
                  const SizedBox(width: AppTokens.spacingS),
                  Expanded(
                    child: Text(
                      t.offlineTleNotice(
                        _c.offlineTleAsOf!
                            .toLocal()
                            .toIso8601String()
                            .substring(0, 10),
                      ),
                      style: AppTokens.auxiliary.copyWith(
                        color: AppTokens.warning,
                      ),
                    ),
                  ),
                  // audit-22：离线提示条就地给「重试」，不必再去找右上角刷新。
                  TextButton(
                    onPressed: _c.refreshing ? null : _c.refresh,
                    child: Text(l10n?.emptyRetry ?? '重试'),
                  ),
                ],
              ),
            ),
          if (_c.error != null)
            _ErrorBanner(error: _c.error!, onRetry: _c.refresh),
          // 顶部刷新指示：2px 发丝进度条，不抢视觉。
          if (_c.refreshing)
            const LinearProgressIndicator(
              minHeight: 2,
              color: AppTokens.accent,
            ),
          // 时空状态四格：复用真实 radio 连接/频率与选中目标；GNSS fix 流本端未接线
          // -> 走诚实空态（无 fix），绝不编造。
          // G6：已接通选中目标的瞬时多普勒读数（仅显值）；无目标/无下行频率时为 null。
          // P49：在用户显式开启「实时多普勒补偿」后，该格升级为「补偿中·累计 xxx Hz」
          // （1 Hz 闭环真实改频，步进限幅）；未开启时保持仅显值，绝不自动改频。
          SpacetimeStatusCard(
            radioConnected: widget.radio?.status == ConnectionStatus.connected,
            freqHz: widget.radio?.freqHz,
            targetName: _c.selectedName,
            dopplerHz: _c.dopplerHz,
            dopplerActive: _c.dopplerCompensating,
            dopplerAppliedHz: _c.dopplerAppliedHz,
          ),
          _DopplerAutoControl(
            enabled: _dopplerSwitchEnabled(),
            value: _c.dopplerAuto,
            onChanged: _c.setDopplerAuto,
          ),
          if (_c.selectedVisibility != null)
            slot(_GuidanceCard(controller: _c), height: 104),
          if (_c.passes.isNotEmpty)
            Padding(
              padding: const EdgeInsets.fromLTRB(
                AppTokens.spacingM,
                0,
                AppTokens.spacingM,
                AppTokens.spacingS,
              ),
              child: _NextPassCard(
                pass: _c.passes.first,
                strings: t,
                offline: _c.usingOfflineTle,
                onTap: () => _c.select(_c.passes.first.name),
              ),
            ),
          passSlot(
            _PassList(
              passes: _c.passes,
              controller: _c,
              offline: _c.usingOfflineTle,
              clock: widget._clock,
              settings: widget.settings,
              poseReporter: widget.poseReporter,
              embedded: scrollable,
            ),
          ),
          slot(_NavSatList(controller: _c), flex: 2, height: 168),
        ],
      );
    }

    final body = isLandscape
        ? Row(
            crossAxisAlignment: CrossAxisAlignment.stretch,
            children: [
              Expanded(
                flex: 3,
                child: Padding(
                  padding: const EdgeInsets.symmetric(
                    horizontal: AppTokens.spacingS,
                  ),
                  child: hero,
                ),
              ),
              Expanded(flex: 2, child: buildSide(scrollable: false)),
            ],
          )
        : LayoutBuilder(
            builder: (BuildContext context, BoxConstraints constraints) {
              // 雷达高度取屏宽九成、但不超过可视高的 55%，保证下方内容露头。
              // 下限 220 dp：首跑引导横幅占掉约 180–200 dp 时，可用高只剩
              // ~80 dp，0.55×80≈44 dp 的雷达会缩成一个点——2026-11-23 模拟器
              // 实测整块星图看不见（mw_56），而关掉横幅（mw_58）即恢复。
              // 整页本来就可滚，宁可让用户滚一屏，也不要把天空压没。
              final double radarH = math.min(
                constraints.maxWidth * 0.92,
                math.max(constraints.maxHeight * 0.55, 220.0),
              );
              return SingleChildScrollView(
                key: const Key('sky-portrait-scroll'),
                // 底部留白：竖屏最后一项别贴着底部导航，滚动到底也看得全。
                padding: const EdgeInsets.only(bottom: AppTokens.spacingXL),
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.stretch,
                  children: [
                    SizedBox(height: radarH, child: hero),
                    buildSide(scrollable: true),
                  ],
                ),
              );
            },
          );
    return Column(
      children: [
        _StatusBar(
          clock: _wallClock,
          station: _c.station,
          stationSource: _stationSource(),
        ),
        _TimeScrubber(
          enabled: _c.station != null && _c.hasTle,
          geometryTime: _c.geometryTime,
          isPreview: _c.isPreview,
          locked: _previewLocked,
          previewOffset: _c.previewOffset,
          onSeek: _c.seekPreview,
          onEnd: _c.endPreview,
          onToggleLock: _togglePreviewLock,
        ),
        Expanded(child: body),
      ],
    );
  }
}

/// 实时多普勒补偿开关：opt-in 闭环改频入口（默认 off）。
///
/// 诚实边界：未连接/无目标/目录外卫星/时间预览态时禁用；开启后由
/// SkyController 以 1 Hz 限幅闭环改频，关闭即停。整行最小触控高 ≥44
/// （AppTokens.touchMin），不做更小触控区。
/// 星图 / 雷达 浮层切换（选中有 220ms 颜色过渡；键盘/读屏可达）。
class _SkyModeToggle extends StatelessWidget {
  const _SkyModeToggle({
    required this.mode,
    required this.chartLabel,
    required this.radarLabel,
    required this.onChanged,
  });

  final int mode;
  final String chartLabel;
  final String radarLabel;
  final ValueChanged<int> onChanged;

  @override
  Widget build(BuildContext context) {
    Widget item({
      required Key key,
      required int value,
      required IconData icon,
      required String label,
    }) {
      final bool selected = mode == value;
      return Semantics(
        button: true,
        selected: selected,
        label: label,
        child: SizedBox(
          height: AppTokens.touchMin,
          child: Material(
            color: Colors.transparent,
            child: InkWell(
              key: key,
              borderRadius: BorderRadius.circular(AppTokens.radiusPill),
              onTap: () => onChanged(value),
              child: AnimatedContainer(
                duration: const Duration(milliseconds: 220),
                curve: Curves.easeOutCubic,
                alignment: Alignment.center,
                padding: const EdgeInsets.symmetric(
                  horizontal: AppTokens.spacingM,
                  vertical: 5,
                ),
                decoration: BoxDecoration(
                  color: selected ? AppTokens.selectedFill : Colors.transparent,
                  borderRadius: BorderRadius.circular(AppTokens.radiusPill),
                ),
                child: Row(
                  mainAxisSize: MainAxisSize.min,
                  children: <Widget>[
                    Icon(
                      icon,
                      size: 13,
                      color: selected
                          ? AppTokens.selectedText
                          : AppTokens.textSecondary,
                    ),
                    const SizedBox(width: AppTokens.spacingS),
                    Text(
                      label,
                      style: AppTokens.auxiliary.copyWith(
                        fontSize: AppTokens.annotationFontSize,
                        color: selected
                            ? AppTokens.selectedText
                            : AppTokens.textSecondary,
                      ),
                    ),
                  ],
                ),
              ),
            ),
          ),
        ),
      );
    }

    return Container(
      padding: const EdgeInsets.all(2),
      decoration: BoxDecoration(
        color: const Color(0xAA08121F),
        borderRadius: BorderRadius.circular(AppTokens.radiusPill),
        border: Border.all(color: const Color(0x337FB4E8)),
      ),
      child: Row(
        mainAxisSize: MainAxisSize.min,
        children: <Widget>[
          item(
            key: const Key('sky-mode-chart'),
            value: 0,
            icon: Icons.auto_awesome,
            label: chartLabel,
          ),
          item(
            key: const Key('sky-mode-radar'),
            value: 1,
            icon: Icons.radar,
            label: radarLabel,
          ),
        ],
      ),
    );
  }
}

class _DopplerAutoControl extends StatelessWidget {
  const _DopplerAutoControl({
    required this.enabled,
    required this.value,
    required this.onChanged,
  });

  final bool enabled;
  final bool value;
  final ValueChanged<bool> onChanged;

  @override
  Widget build(BuildContext context) {
    final AppLocalizations? l10n = AppLocalizations.of(context);
    final SkyStrings t = l10n == null ? SkyStrings.zh : SkyStrings.of(l10n);
    final String sub = enabled
        ? t.dopplerAutoSubActive
        : t.dopplerAutoSubDisabled;
    return Container(
      constraints: const BoxConstraints(minHeight: AppTokens.touchMin),
      margin: const EdgeInsets.fromLTRB(
        AppTokens.spacingM,
        0,
        AppTokens.spacingM,
        AppTokens.spacingS,
      ),
      padding: const EdgeInsets.symmetric(
        horizontal: AppTokens.spacingM,
        vertical: AppTokens.spacingS,
      ),
      decoration: AppTokens.cardDecoration(),
      child: Row(
        children: [
          Icon(
            value ? Icons.sync : Icons.tune,
            size: AppTokens.iconSizeInlineLg,
            color: value ? AppTokens.success : AppTokens.textSecondary,
          ),
          const SizedBox(width: AppTokens.spacingS),
          Expanded(
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              mainAxisSize: MainAxisSize.min,
              children: [
                Text(t.dopplerAutoTitle, style: AppTokens.body),
                Text(
                  sub,
                  style: AppTokens.auxiliary.copyWith(
                    fontSize: AppTokens.annotationFontSize,
                    color: AppTokens.textAt(AppTokens.textAlphaTertiary),
                  ),
                ),
              ],
            ),
          ),
          // 已开启时即使条件暂不满足也允许关闭，避免 1 Hz 闭环卡在打开态无法停。
          Switch(
            value: value,
            onChanged: (enabled || value) ? onChanged : null,
          ),
        ],
      ),
    );
  }
}

/// 诚实时态条：左侧设备真实本地时钟（秒级刷新），右侧本站位置。
/// 无定位/无手填坐标时如实显示「未定位」，绝不编造经纬度。
String _fmtCoord(double v) {
  if (v == 0) return '0.0';
  String s = v.toStringAsFixed(5);
  s = s.replaceFirst(RegExp(r'0+$'), '');
  if (s.endsWith('.')) s = '${s}0';
  return s;
}

class _StatusBar extends StatelessWidget {
  const _StatusBar({
    required this.clock,
    required this.station,
    required this.stationSource,
  });

  final DateTime clock;
  final Station? station;

  /// 本站坐标来源（手填 / 系统定位 / 未知），由页面按真实分支传入。
  final String stationSource;

  String _two(int n) => n.toString().padLeft(2, '0');

  @override
  Widget build(BuildContext context) {
    final AppLocalizations? l10n = AppLocalizations.of(context);
    final SkyStrings t = l10n == null ? SkyStrings.zh : SkyStrings.of(l10n);
    final now = clock.toLocal();
    final timeText = withSource(
      '${_two(now.hour)}:${_two(now.minute)}:${_two(now.second)}',
      readoutDeviceClock(l10n),
    );
    final stationText = station == null
        ? t.stationUnlocated
        : withSource(
            t.stationCoords(_fmtCoord(station!.lat), _fmtCoord(station!.lon)),
            stationSource,
          );
    return Container(
      padding: const EdgeInsets.symmetric(
        horizontal: AppTokens.spacingM,
        vertical: AppTokens.spacingS,
      ),
      decoration: const BoxDecoration(
        color: AppTokens.card1,
        border: Border(bottom: BorderSide(color: AppTokens.cardEdge)),
      ),
      // 窄屏（360 dp 级手机）横排会把「本站 纬度, 经度」挤成「本站 39…」，
      // 读数被裁掉等于没显示。窄屏改成两行：时间一行、站址一行，站址允许
      // 换行但不省略；宽屏仍保持一行。
      child: LayoutBuilder(
        builder: (BuildContext context, BoxConstraints constraints) {
          final Widget timeRow = Row(
            mainAxisSize: MainAxisSize.min,
            children: [
              const Icon(
                Icons.schedule,
                size: AppTokens.iconSizeInline,
                color: AppTokens.textSecondary,
              ),
              const SizedBox(width: AppTokens.spacingS),
              Text(timeText, style: AppTokens.mono),
            ],
          );
          final Widget stationRow = Row(
            mainAxisSize: MainAxisSize.min,
            children: [
              const Icon(
                Icons.place,
                size: AppTokens.iconSizeInline,
                color: AppTokens.textSecondary,
              ),
              const SizedBox(width: AppTokens.spacingS),
              Flexible(child: Text(stationText, style: AppTokens.auxiliary)),
            ],
          );
          if (constraints.maxWidth >= 420) {
            return Row(
              children: [
                timeRow,
                const Spacer(),
                Flexible(child: stationRow),
              ],
            );
          }
          return Column(
            crossAxisAlignment: CrossAxisAlignment.start,
            mainAxisSize: MainAxisSize.min,
            children: [
              timeRow,
              const SizedBox(height: AppTokens.spacingS),
              stationRow,
            ],
          );
        },
      ),
    );
  }
}

/// 时间预览滑条：默认实时；拖拽进入「预览」（真实 SGP4 重算星位）；松手回实时。
/// 无本站/无 TLE 时禁用并诚实空态，绝不画假时间。
class _TimeScrubber extends StatefulWidget {
  const _TimeScrubber({
    required this.enabled,
    required this.geometryTime,
    required this.isPreview,
    required this.onSeek,
    required this.onEnd,
    this.locked = false,
    this.previewOffset = Duration.zero,
    this.onToggleLock,
  });

  final bool enabled;
  final DateTime? geometryTime;
  final bool isPreview;
  final ValueChanged<Duration> onSeek;
  final VoidCallback onEnd;
  final bool locked;
  final Duration previewOffset;
  final VoidCallback? onToggleLock;

  @override
  State<_TimeScrubber> createState() => _TimeScrubberState();
}

class _TimeScrubberState extends State<_TimeScrubber> {
  /// 本地拖拽值：手指拖动时立即跟随，避免受控 value 滞后把 thumb 拽回中心。
  double _dragMin = 0;
  bool _scrubbing = false;

  String _two(int n) => n.toString().padLeft(2, '0');

  @override
  Widget build(BuildContext context) {
    final AppLocalizations? l10n = AppLocalizations.of(context);
    final SkyStrings t = l10n == null ? SkyStrings.zh : SkyStrings.of(l10n);
    if (!widget.enabled) {
      return Container(
        padding: const EdgeInsets.symmetric(
          horizontal: AppTokens.spacingM,
          vertical: AppTokens.spacingS,
        ),
        decoration: const BoxDecoration(
          color: AppTokens.card1,
          border: Border(bottom: BorderSide(color: AppTokens.cardEdge)),
        ),
        child: Row(
          children: [
            const Icon(
              Icons.history,
              size: AppTokens.iconSizeInline,
              color: AppTokens.textSecondary,
            ),
            const SizedBox(width: AppTokens.spacingS),
            Expanded(
              child: Text(
                t.scrubberNeedsStationAndTle,
                style: AppTokens.auxiliary,
              ),
            ),
          ],
        ),
      );
    }

    final value = _scrubbing
        ? _dragMin
        : (widget.locked ? widget.previewOffset.inMinutes.toDouble() : 0.0);
    final gt = widget.geometryTime?.toLocal();
    final timeText = gt == null
        ? '--:--:--'
        : '${_two(gt.hour)}:${_two(gt.minute)}:${_two(gt.second)}';
    final offsetMin = _scrubbing
        ? _dragMin.round()
        : (widget.locked ? widget.previewOffset.inMinutes : 0);
    final (String badge, Color badgeColor) = switch (offsetMin) {
      0 => (t.previewRealtime, AppTokens.textSecondary),
      final m when m > 0 => (
        t.previewPlusSpan(t.previewSpan(m)),
        AppTokens.warning,
      ),
      final m => (
        t.previewMinusSpan(t.previewSpan(m.abs())),
        AppTokens.warning,
      ),
    };

    const Widget historyIcon = Icon(
      Icons.history,
      size: AppTokens.iconSizeInline,
      color: AppTokens.textSecondary,
    );
    final Widget slider = MergeSemantics(
      child: Semantics(
        label: l10n?.skyPreviewScrubberLabel ?? '时间预览',
        value: badge,
        excludeSemantics: false,
        child: SliderTheme(
          data: SliderTheme.of(context).copyWith(
            trackHeight: 2,
            thumbShape: const RoundSliderThumbShape(enabledThumbRadius: 8),
            overlayShape: const RoundSliderOverlayShape(overlayRadius: 16),
            activeTrackColor: AppTokens.accent,
            inactiveTrackColor: AppTokens.textAt(0.15),
            thumbColor: _scrubbing ? AppTokens.warning : AppTokens.accent,
            overlayColor: AppTokens.accent.withValues(alpha: 0.2),
          ),
          child: Slider(
            min: -SkyController.previewRangeMinutes,
            max: SkyController.previewRangeMinutes,
            // 24 小时窗口按 30 分钟一档（48 格）：拖到正午/黄昏以看昼景与晨昏。
            divisions: 48,
            value: value.clamp(
              -SkyController.previewRangeMinutes,
              SkyController.previewRangeMinutes,
            ),
            semanticFormatterCallback: (double _) => badge,
            onChanged: (v) {
              setState(() {
                _dragMin = v;
                _scrubbing = true;
              });
              widget.onSeek(Duration(minutes: v.round()));
            },
            onChangeEnd: (_) {
              setState(() {
                _dragMin = 0;
                _scrubbing = false;
              });
              if (!widget.locked) widget.onEnd();
            },
          ),
        ),
      ),
    );
    final Widget timeLabel = Text(timeText, style: AppTokens.mono);
    // 44×44 触控目标的锁按钮；矮屏溢出由 _NavSatList 紧凑自适应消化（见 L152）。
    final Widget lockButton = IconButton(
      key: const Key('sky-preview-lock'),
      tooltip: widget.locked
          ? (l10n?.skyPreviewUnlock ?? '回实时')
          : (l10n?.skyPreviewLock ?? '锁定时刻'),
      padding: EdgeInsets.zero,
      constraints: const BoxConstraints(minWidth: 44, minHeight: 44),
      iconSize: 18,
      icon: Icon(
        widget.locked ? Icons.lock : Icons.lock_open_outlined,
        color: widget.locked ? AppTokens.warning : AppTokens.textSecondary,
      ),
      onPressed: widget.onToggleLock,
    );
    final Widget badgeChip = Container(
      padding: const EdgeInsets.symmetric(
        horizontal: AppTokens.spacingS,
        vertical: 2,
      ),
      decoration: BoxDecoration(
        color: badgeColor.withValues(alpha: 0.12),
        borderRadius: BorderRadius.circular(AppTokens.radiusSmall),
      ),
      child: Text(
        badge,
        style: AppTokens.auxiliary.copyWith(color: badgeColor),
      ),
    );

    return Container(
      // 行内加了锁定按钮后收紧上下留白，避免在矮屏挤掉下方列表高度（曾溢出 8px）。
      padding: const EdgeInsets.fromLTRB(
        AppTokens.spacingM,
        2,
        AppTokens.spacingM,
        2,
      ),
      decoration: const BoxDecoration(
        color: AppTokens.card1,
        border: Border(bottom: BorderSide(color: AppTokens.cardEdge)),
      ),
      child: LayoutBuilder(
        builder: (BuildContext context, BoxConstraints constraints) {
          // 窄屏（360 dp 级手机）单行里图标/时间/锁定/徽标把滑条挤到
          // ~100 dp，24 小时预览几乎拖不动。窄屏改两行：图标 + 时间 +
          // 锁定 + 徽标占第一行，滑条独占第二行整宽；宽屏保持单行。
          if (constraints.maxWidth < 460) {
            return Column(
              mainAxisSize: MainAxisSize.min,
              crossAxisAlignment: CrossAxisAlignment.stretch,
              children: [
                Row(
                  children: [
                    historyIcon,
                    const SizedBox(width: AppTokens.spacingS),
                    timeLabel,
                    const Spacer(),
                    lockButton,
                    const SizedBox(width: AppTokens.spacingS),
                    badgeChip,
                  ],
                ),
                slider,
              ],
            );
          }
          return Row(
            children: [
              historyIcon,
              const SizedBox(width: AppTokens.spacingS),
              Expanded(child: slider),
              const SizedBox(width: AppTokens.spacingS),
              timeLabel,
              const SizedBox(width: AppTokens.spacingS),
              lockButton,
              const SizedBox(width: AppTokens.spacingS),
              badgeChip,
            ],
          );
        },
      ),
    );
  }
}

class _GroupChips extends StatelessWidget {
  const _GroupChips({
    required this.group,
    required this.onChanged,
    required this.lastUpdated,
    this.freshnessLabel,
    this.stale = false,
  });
  final TleGroup group;
  final ValueChanged<TleGroup> onChanged;
  final DateTime? lastUpdated;

  /// TLE 新鲜度标注（基于真实 epoch）；无 TLE 为 null。
  final String? freshnessLabel;

  /// 是否过期（warning 着色）。
  final bool stale;

  @override
  Widget build(BuildContext context) {
    final AppLocalizations? l10n = AppLocalizations.of(context);
    final SkyStrings t = l10n == null ? SkyStrings.zh : SkyStrings.of(l10n);
    return Padding(
      padding: const EdgeInsets.all(AppTokens.spacingM),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Wrap(
            spacing: AppTokens.spacingS,
            runSpacing: AppTokens.spacingS,
            children: TleGroup.values
                .map(
                  (g) => ChoiceChip(
                    label: Text(t.groupLabel(g)),
                    selected: g == group,
                    onSelected: (_) => onChanged(g),
                  ),
                )
                .toList(),
          ),
          if (lastUpdated != null || freshnessLabel != null)
            Padding(
              padding: const EdgeInsets.only(top: AppTokens.spacingS),
              child: Wrap(
                spacing: AppTokens.spacingM,
                runSpacing: AppTokens.spacingS,
                children: [
                  if (lastUpdated != null)
                    Text(
                      t.updatedAt(
                        lastUpdated!.toLocal().toString().substring(11, 19),
                      ),
                      style: AppTokens.auxiliary.copyWith(
                        fontSize: AppTokens.annotationFontSize,
                        color: AppTokens.textAt(AppTokens.textAlphaTertiary),
                      ),
                    ),
                  if (freshnessLabel != null)
                    Text(
                      freshnessLabel!,
                      style: AppTokens.auxiliary.copyWith(
                        fontSize: AppTokens.annotationFontSize,
                        color: stale
                            ? AppTokens.warning
                            : AppTokens.textAt(AppTokens.textAlphaTertiary),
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

class _ErrorBanner extends StatelessWidget {
  const _ErrorBanner({required this.error, required this.onRetry});
  final String error;
  final VoidCallback onRetry;

  @override
  Widget build(BuildContext context) {
    final AppLocalizations? l10n = AppLocalizations.of(context);
    final SkyStrings t = l10n == null ? SkyStrings.zh : SkyStrings.of(l10n);
    return Container(
      margin: const EdgeInsets.all(AppTokens.spacingM),
      padding: const EdgeInsets.all(AppTokens.spacingM),
      decoration: AppTokens.cardDecoration(
        color: AppTokens.danger.withValues(alpha: 0.12),
      ),
      child: Row(
        children: [
          const Icon(
            Icons.cloud_off,
            color: AppTokens.danger,
            size: AppTokens.iconSizeInlineLg,
          ),
          const SizedBox(width: AppTokens.spacingM),
          Expanded(child: Text(error, style: AppTokens.body)),
          TextButton(onPressed: onRetry, child: Text(t.retry)),
        ],
      ),
    );
  }
}

class _LocationEmpty extends StatelessWidget {
  const _LocationEmpty({
    required this.status,
    required this.onEnable,
    required this.onRetry,
    this.onManual,
  });
  final LocationStatus status;
  final VoidCallback onEnable;
  final VoidCallback onRetry;
  final VoidCallback? onManual;

  @override
  Widget build(BuildContext context) {
    final AppLocalizations? l10n = AppLocalizations.of(context);
    final SkyStrings t = l10n == null ? SkyStrings.zh : SkyStrings.of(l10n);
    final msg = switch (status) {
      LocationStatus.locating => t.locating,
      LocationStatus.disabled => t.locationDisabled,
      LocationStatus.denied => t.locationDenied,
      LocationStatus.deniedForever => t.locationDeniedForever,
      LocationStatus.unavailable => t.locationUnavailable,
      LocationStatus.available => '',
    };
    // 「拿不到位置」不是权限问题，给「重试」而不是把用户丢进系统设置。
    final bool retryable = status == LocationStatus.unavailable;
    // 永久拒绝后系统授权弹窗不再出现，按钮必须如实说「去系统设置」。
    final String actionLabel = retryable
        ? t.retryLocate
        : (status == LocationStatus.deniedForever
              ? t.openSettings
              : t.enableLocation);
    return Center(
      child: Padding(
        padding: const EdgeInsets.all(AppTokens.spacingL),
        child: Column(
          mainAxisSize: MainAxisSize.min,
          children: [
            // 定位空态插画图标（40px 略小于通用空态 48px，保持单栏内克制）。
            const Icon(Icons.location_off, color: AppTokens.warning, size: 40),
            const SizedBox(height: AppTokens.spacingL),
            Text(msg, style: AppTokens.body, textAlign: TextAlign.center),
            const SizedBox(height: AppTokens.spacingL),
            FilledButton.icon(
              onPressed: retryable ? onRetry : onEnable,
              icon: Icon(retryable ? Icons.refresh : Icons.settings),
              label: Text(actionLabel),
            ),
            if (onManual != null) ...<Widget>[
              const SizedBox(height: AppTokens.spacingS),
              TextButton.icon(
                key: const Key('sky-manual-station'),
                onPressed: onManual,
                icon: const Icon(Icons.edit_location_alt_outlined),
                label: Text(l10n?.skyManualStation ?? '手动填写坐标'),
              ),
            ],
          ],
        ),
      ),
    );
  }
}

/// 指向引导卡：目标 az/el 对比设备 heading/pitch。
class _GuidanceCard extends StatelessWidget {
  const _GuidanceCard({required this.controller});
  final SkyController controller;

  @override
  Widget build(BuildContext context) {
    final AppLocalizations? l10n = AppLocalizations.of(context);
    final SkyStrings t = l10n == null ? SkyStrings.zh : SkyStrings.of(l10n);
    final v = controller.selectedVisibility!;
    final o = controller.orientation;
    const tol = 6.0;

    String azText;
    String elText;
    var aligned = false;
    if (o.heading == null) {
      azText = t.azCompassUnavailable(v.az.toStringAsFixed(0));
    } else {
      var d = (v.az - o.heading!) % 360.0;
      if (d > 180) d -= 360;
      aligned = d.abs() < tol;
      azText = d >= 0
          ? t.turnRight(d.abs().toStringAsFixed(0))
          : t.turnLeft(d.abs().toStringAsFixed(0));
    }
    if (o.pitch == null) {
      // 仰角不可用就无法判定「已对准」，不能让方位命中单独点亮 ✓。
      aligned = false;
      elText = t.elAttitudeUnavailable(v.el.toStringAsFixed(0));
    } else {
      final d = v.el - o.pitch!;
      aligned = aligned && d.abs() < tol;
      elText = d >= 0
          ? t.raisePhone(d.toStringAsFixed(0))
          : t.lowerPhone((-d).toStringAsFixed(0));
    }

    return Container(
      margin: const EdgeInsets.symmetric(horizontal: AppTokens.spacingM),
      padding: const EdgeInsets.all(AppTokens.spacingM),
      decoration: AppTokens.cardDecoration(),
      child: Column(
        mainAxisSize: MainAxisSize.min,
        children: [
          Row(
            children: [
              Expanded(
                child: Text(
                  v.name,
                  style: AppTokens.sectionTitle,
                  maxLines: 1,
                  overflow: TextOverflow.ellipsis,
                ),
              ),
              if (aligned) ...[
                const SizedBox(width: AppTokens.spacingS),
                Text(
                  t.aligned,
                  style: const TextStyle(
                    color: AppTokens.success,
                    fontWeight: AppTokens.weightSemi,
                  ),
                ),
              ],
            ],
          ),
          const SizedBox(height: AppTokens.spacingS),
          Text(azText, style: AppTokens.body),
          Text(elText, style: AppTokens.body),
          Text(
            withSource(
              t.targetAzEl(v.az.toStringAsFixed(0), v.el.toStringAsFixed(0)),
              readoutPrediction(l10n),
            ),
            style: AppTokens.mono,
          ),
        ],
      ),
    );
  }
}

/// 下一场过境卡：把观测者最关心的「下一件事」前置为单个主焦点（Stellarium 式导览思路）。
class _NextPassCard extends StatelessWidget {
  const _NextPassCard({
    required this.pass,
    required this.strings,
    required this.onTap,
    this.offline = false,
  });

  final Pass pass;
  final SkyStrings strings;
  final VoidCallback onTap;

  /// 本次过境预测是否来自随包离线星历（联网失败兜底）——是则逐条降级标注。
  final bool offline;

  @override
  Widget build(BuildContext context) {
    final lt = pass.riseTime.toLocal();
    final hh = lt.hour.toString().padLeft(2, '0');
    final mm = lt.minute.toString().padLeft(2, '0');
    final SatDownlink? dl = satelliteDownlink(pass.catalogNumber);
    return Material(
      color: AppTokens.card1,
      borderRadius: BorderRadius.circular(AppTokens.radiusCard),
      child: InkWell(
        borderRadius: BorderRadius.circular(AppTokens.radiusCard),
        onTap: onTap,
        child: Container(
          padding: const EdgeInsets.all(AppTokens.spacingM),
          decoration: BoxDecoration(
            borderRadius: BorderRadius.circular(AppTokens.radiusCard),
            border: Border.all(color: AppTokens.accent.withValues(alpha: 0.45)),
          ),
          child: Row(
            children: <Widget>[
              const Icon(
                Icons.flight_takeoff,
                color: AppTokens.accent,
                size: AppTokens.iconSizeInlineLg,
              ),
              const SizedBox(width: AppTokens.spacingM),
              Expanded(
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  mainAxisSize: MainAxisSize.min,
                  children: <Widget>[
                    Row(
                      children: <Widget>[
                        Text(
                          strings.nextPassTitle,
                          style: AppTokens.auxiliary.copyWith(
                            fontSize: AppTokens.annotationFontSize,
                            color: AppTokens.textAt(
                              AppTokens.textAlphaTertiary,
                            ),
                          ),
                        ),
                        if (dl != null)
                          Expanded(
                            child: Text(
                              '${AppLocalizations.of(context)?.remoteSkyPassDownlink((dl.downlinkHz / 1e6).toStringAsFixed(3)) ?? '下行 ${(dl.downlinkHz / 1e6).toStringAsFixed(3)} MHz'} · ${dl.mode.label}',
                              maxLines: 1,
                              overflow: TextOverflow.ellipsis,
                              textAlign: TextAlign.right,
                              style: AppTokens.auxiliary.copyWith(
                                fontSize: AppTokens.annotationFontSize,
                              ),
                            ),
                          ),
                      ],
                    ),
                    const SizedBox(height: AppTokens.spacingS),
                    Text(
                      pass.name,
                      maxLines: 1,
                      overflow: TextOverflow.ellipsis,
                      style: AppTokens.body,
                    ),
                    const SizedBox(height: AppTokens.spacingS),
                    Text(
                      strings.passSubtitle(
                        '$hh:$mm',
                        pass.maxEl.toStringAsFixed(0),
                        '${pass.duration.inMinutes}',
                        pass.riseAz.toStringAsFixed(0),
                      ),
                      style: AppTokens.auxiliary,
                    ),
                    if (offline)
                      Padding(
                        padding: const EdgeInsets.only(top: 2),
                        child: Row(
                          mainAxisSize: MainAxisSize.min,
                          children: <Widget>[
                            const Icon(
                              Icons.cloud_off_outlined,
                              size: 12,
                              color: AppTokens.warning,
                            ),
                            const SizedBox(width: AppTokens.spacingS),
                            Text(
                              AppLocalizations.of(
                                    context,
                                  )?.skyPassOfflineBadge ??
                                  '离线星历·可能偏差',
                              style: AppTokens.auxiliary.copyWith(
                                fontSize: AppTokens.annotationFontSize,
                                color: AppTokens.warning,
                              ),
                            ),
                          ],
                        ),
                      ),
                  ],
                ),
              ),
            ],
          ),
        ),
      ),
    );
  }
}

class _PassList extends StatefulWidget {
  const _PassList({
    required this.passes,
    required this.controller,
    this.offline = false,
    this.clock,
    this.settings,
    this.poseReporter,
    this.embedded = false,
  });
  final List<Pass> passes;
  final SkyController controller;

  /// 本次过境预测是否来自随包离线星历（联网失败兜底）。
  final bool offline;

  /// 指天视图的时间源；与天空页共用，测试可注入。
  final DateTime Function()? clock;
  final SettingsService? settings;

  /// 位姿上报器；捕获后打开的指天视图同样能上报。
  final PoseReporter? poseReporter;

  /// 嵌在外层整页滚动里时为 true：列表不自带滚动，整块展开。
  /// 否则内层 ListView 会吃掉竖屏下滑手势（用户回不到上面的雷达）。
  final bool embedded;

  @override
  State<_PassList> createState() => _PassListState();
}

class _PassListState extends State<_PassList> {
  /// 最低最高仰角门槛（度）；0 表示全部。
  int _minEl = 0;

  /// 只看有真实下行频率、可捕获的过境。
  bool _onlyDownlink = false;

  static const List<int> _elOptions = <int>[0, 10, 20, 30];

  bool get _filterActive => _minEl > 0 || _onlyDownlink;

  List<Pass> get _filtered => widget.passes
      .where(
        (Pass p) =>
            p.maxEl >= _minEl &&
            (!_onlyDownlink || widget.controller.hasDownlink(p)),
      )
      .toList(growable: false);

  void _clearFilters() {
    setState(() {
      _minEl = 0;
      _onlyDownlink = false;
    });
  }

  /// 过境预测窗口切换（24h / 48h）：与筛选行为无关，空态里也保留入口，
  /// 24h 内无过境时仍可切到 48h 查看。
  List<Widget> _windowChips(AppLocalizations? l10n) {
    final int window = widget.controller.passWindowHours;
    return <Widget>[
      Text(
        l10n?.skyPassesWindowLabel ?? '预测窗口',
        style: AppTokens.auxiliary.copyWith(
          fontSize: AppTokens.annotationFontSize,
          color: AppTokens.textAt(AppTokens.textAlphaTertiary),
        ),
      ),
      for (final int h in SkyController.passWindowOptions)
        ChoiceChip(
          key: ValueKey<String>('pass-window-$h'),
          label: Text(
            h == 48
                ? (l10n?.skyPassesWindow48 ?? '48 小时')
                : (l10n?.skyPassesWindow24 ?? '24 小时'),
          ),
          selected: window == h,
          visualDensity: VisualDensity.compact,
          onSelected: (_) => widget.controller.setPassWindowHours(h),
        ),
    ];
  }

  Widget _header(
    BuildContext context,
    AppLocalizations? l10n,
    int shown,
    int total,
  ) {
    final String allLabel = l10n?.skyPassesFilterAll ?? '全部';
    final String downlinkLabel = l10n?.skyPassesFilterDownlink ?? '只看可捕获';
    final String countText =
        l10n?.skyPassesFilterCount(shown, total) ?? '显示 $shown / $total 场';
    return Padding(
      padding: const EdgeInsets.fromLTRB(
        AppTokens.spacingM,
        0,
        AppTokens.spacingM,
        AppTokens.spacingS,
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        mainAxisSize: MainAxisSize.min,
        children: <Widget>[
          Wrap(
            spacing: AppTokens.spacingS,
            runSpacing: AppTokens.spacingS,
            crossAxisAlignment: WrapCrossAlignment.center,
            children: <Widget>[
              for (final int el in _elOptions)
                ChoiceChip(
                  key: ValueKey<String>('pass-min-el-$el'),
                  label: Text(
                    el == 0
                        ? allLabel
                        : (l10n?.skyPassesMinElevation(el) ?? '≥$el°'),
                  ),
                  selected: _minEl == el,
                  visualDensity: VisualDensity.compact,
                  onSelected: (_) => setState(() => _minEl = el),
                ),
              FilterChip(
                key: const ValueKey<String>('pass-only-downlink'),
                label: Text(downlinkLabel),
                selected: _onlyDownlink,
                visualDensity: VisualDensity.compact,
                onSelected: (bool v) => setState(() => _onlyDownlink = v),
              ),
              ..._windowChips(l10n),
            ],
          ),
          if (_filterActive)
            Padding(
              padding: const EdgeInsets.only(top: AppTokens.spacingS),
              child: Text(
                countText,
                key: const ValueKey<String>('pass-filter-count'),
                style: AppTokens.auxiliary.copyWith(
                  fontSize: AppTokens.annotationFontSize,
                  color: AppTokens.textAt(AppTokens.textAlphaTertiary),
                ),
              ),
            ),
        ],
      ),
    );
  }

  Widget _filteredEmpty(BuildContext context, AppLocalizations? l10n) {
    return Column(
      mainAxisSize: MainAxisSize.min,
      children: <Widget>[
        Text(
          l10n?.skyPassesFilteredEmpty ?? '没有符合筛选条件的过境',
          style: AppTokens.auxiliary,
          textAlign: TextAlign.center,
        ),
        const SizedBox(height: AppTokens.spacingS),
        TextButton(
          key: const ValueKey<String>('pass-clear-filters'),
          onPressed: _clearFilters,
          child: Text(l10n?.skyPassesClearFilters ?? '清除筛选'),
        ),
      ],
    );
  }

  @override
  Widget build(BuildContext context) {
    final AppLocalizations? l10n = AppLocalizations.of(context);
    final SkyStrings t = l10n == null ? SkyStrings.zh : SkyStrings.of(l10n);
    if (widget.passes.isEmpty) {
      final Widget empty = Column(
        mainAxisSize: MainAxisSize.min,
        children: [
          Wrap(
            alignment: WrapAlignment.center,
            crossAxisAlignment: WrapCrossAlignment.center,
            spacing: AppTokens.spacingS,
            runSpacing: AppTokens.spacingS,
            children: _windowChips(l10n),
          ),
          const SizedBox(height: AppTokens.spacingS),
          // 空态文案如实反映当前预测窗口（24h 沿用原 key，48h 用 48h 文案）。
          Text(
            widget.controller.passWindowHours >= 48
                ? t.passesEmpty48h()
                : t.passesEmpty,
            style: AppTokens.auxiliary,
          ),
          const SizedBox(height: AppTokens.spacingS),
          Text(
            t.passesEmptyHint(),
            style: AppTokens.auxiliary,
            textAlign: TextAlign.center,
          ),
          const SizedBox(height: AppTokens.spacingS),
          TextButton(
            key: const ValueKey<String>('pass-empty-refresh'),
            onPressed: widget.controller.refreshing
                ? null
                : widget.controller.refresh,
            child: Text(l10n?.emptyRefresh ?? '刷新'),
          ),
        ],
      );
      return widget.embedded
          ? Padding(
              padding: const EdgeInsets.all(AppTokens.spacingS),
              child: Center(child: empty),
            )
          : Center(child: SingleChildScrollView(child: empty));
    }
    final List<Pass> filtered = _filtered;
    final Widget header = _header(
      context,
      l10n,
      filtered.length,
      widget.passes.length,
    );
    final bool embedded = widget.embedded;
    final Widget filteredEmpty = _filteredEmpty(context, l10n);
    if (embedded) {
      // 嵌在整页滚动里：不自带滚动，交给外层统一滚（竖向手势不被吃掉）。
      return Column(
        mainAxisSize: MainAxisSize.min,
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: <Widget>[
          header,
          if (filtered.isEmpty)
            Padding(
              padding: const EdgeInsets.all(AppTokens.spacingS),
              child: Center(child: filteredEmpty),
            )
          else
            ListView.builder(
              shrinkWrap: true,
              physics: const NeverScrollableScrollPhysics(),
              itemCount: filtered.length,
              itemBuilder: (context, i) =>
                  _buildTile(context, filtered[i], t, l10n),
            ),
        ],
      );
    }
    // 独立滚动时头部与列表同处一个滚动视口：横屏/矮区高度很小时头部随列表
    // 一起滚走，不会把固定头部 + Expanded 挤到溢出。
    return CustomScrollView(
      slivers: <Widget>[
        SliverToBoxAdapter(child: header),
        if (filtered.isEmpty)
          SliverFillRemaining(
            hasScrollBody: false,
            child: Center(child: filteredEmpty),
          )
        else
          SliverList.builder(
            itemCount: filtered.length,
            itemBuilder: (context, i) =>
                _buildTile(context, filtered[i], t, l10n),
          ),
      ],
    );
  }

  Widget _buildTile(
    BuildContext context,
    Pass p,
    SkyStrings t,
    AppLocalizations? l10n,
  ) {
    final lt = p.riseTime.toLocal();
    final hh = lt.hour.toString().padLeft(2, '0');
    final mm = lt.minute.toString().padLeft(2, '0');
    final hasDl = widget.controller.hasDownlink(p);
    return ListTile(
      dense: true,
      leading: const Icon(
        Icons.flight,
        color: AppTokens.accent,
        size: AppTokens.iconSizeInlineLg,
      ),
      title: Text(p.name, style: AppTokens.body),
      subtitle: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        mainAxisSize: MainAxisSize.min,
        children: <Widget>[
          Text(
            withSource(
              t.passSubtitle(
                '$hh:$mm',
                p.maxEl.toStringAsFixed(0),
                '${p.duration.inMinutes}',
                p.riseAz.toStringAsFixed(0),
              ),
              readoutSgp4Prediction(l10n),
            ),
            style: AppTokens.auxiliary,
          ),
          if (widget.offline)
            Text(
              l10n?.skyPassOfflineBadge ?? '离线星历·可能偏差',
              style: AppTokens.auxiliary.copyWith(
                fontSize: AppTokens.annotationFontSize,
                color: AppTokens.warning,
              ),
            ),
        ],
      ),
      // 有真实下行频率才可捕获；无频率者禁用并诚实提示。
      trailing: hasDl
          ? TextButton(
              onPressed: () => _onCapture(context, p),
              child: Text(t.capture),
            )
          : Tooltip(
              message: t.noDownlink,
              child: Text(t.noDownlink, style: AppTokens.auxiliary),
            ),
      onTap: () => widget.controller.select(p.name),
    );
  }

  Future<void> _onCapture(BuildContext context, Pass p) async {
    final AppLocalizations? l10n = AppLocalizations.of(context);
    final SkyStrings t = l10n == null ? SkyStrings.zh : SkyStrings.of(l10n);
    final messenger = ScaffoldMessenger.of(context);
    final navigator = Navigator.of(context);
    final CaptureOutcome outcome = await widget.controller.capture(p);
    final String msg = switch (outcome) {
      CaptureApplied() => outcome.describe(),
      CaptureUnavailable() => outcome.reason,
    };
    if (outcome is! CaptureApplied) {
      messenger.clearSnackBars();
      AppToast.showOn(messenger, msg, error: true);
      return;
    }
    // 捕获成功：按「当前时刻」真实几何打开指天视图。算不出就不跳，并如实
    // 说明原因——绝不拿过境预测值或 (0, 0) 顶替。
    final CapturePointingTarget pointing = widget.controller
        .currentPointingTarget(p);
    final AzEl? target = pointing.target;
    final Station? st = widget.controller.station;
    if (target == null || st == null) {
      final String reason = pointing.reason ?? t.reasonNoStation;
      messenger.clearSnackBars();
      AppToast.showOn(messenger, t.captureNotOpened(msg, reason), error: true);
      return;
    }
    messenger.clearSnackBars();
    AppToast.showOn(messenger, msg);
    await navigator.push(
      MaterialPageRoute<void>(
        builder: (_) => PointingPage(
          stationController: widget.controller.stationController,
          settings: widget.settings,
          orientationStream: widget.controller.orientationStream,
          targetAzDeg: target.az,
          targetElDeg: target.el,
          targetTle: pointing.tle,
          targetLabel: p.name,
          clock: widget.clock,
          poseReporter: widget.poseReporter,
        ),
      ),
    );
  }
}

/// 在视导航卫星（GNSS）列表：SGP4 预测，非本机正在接收。
///
/// 诚实边界：所有条目以「预:」前缀与真实接收/过境标记区分；无导航星历
/// 时显示空态，绝不编造卫星。
class _NavSatList extends StatelessWidget {
  const _NavSatList({required this.controller});
  final SkyController controller;

  @override
  Widget build(BuildContext context) {
    final AppLocalizations? l10n = AppLocalizations.of(context);
    final SkyStrings t = l10n == null ? SkyStrings.zh : SkyStrings.of(l10n);
    final nav = controller.visibleNav;
    return Container(
      margin: const EdgeInsets.all(AppTokens.spacingS),
      padding: const EdgeInsets.all(AppTokens.spacingS),
      decoration: BoxDecoration(
        color: AppTokens.card1,
        borderRadius: BorderRadius.circular(AppTokens.radiusSmall),
        border: Border.all(color: AppTokens.cardEdge),
      ),
      child: LayoutBuilder(
        builder: (BuildContext context, BoxConstraints c) {
          // 矮屏（如 800×600 横屏）时只渲染内容本体，标题让位；正文可滚动，
          // 不再因外层高度不足触发 RenderFlex 溢出（L149/L152）。
          final bool tight = c.maxHeight < 72;
          final Widget body = !controller.hasNavTle
              ? Center(
                  child: SingleChildScrollView(
                    child: Text(
                      t.navNoEphemeris,
                      style: AppTokens.auxiliary,
                      textAlign: TextAlign.center,
                    ),
                  ),
                )
              : nav.isEmpty
              ? Center(
                  child: SingleChildScrollView(
                    child: Text(t.navEmpty, style: AppTokens.auxiliary),
                  ),
                )
              : ListView.builder(
                  itemCount: nav.length,
                  itemBuilder: (context, i) {
                    final v = nav[i];
                    return ListTile(
                      dense: true,
                      visualDensity: VisualDensity.compact,
                      leading: const Icon(
                        Icons.satellite_alt,
                        color: AppTokens.warning,
                        size: AppTokens.iconSizeInlineLg,
                      ),
                      title: Text(
                        t.navPredictedPrefix(v.name),
                        style: AppTokens.body,
                      ),
                      subtitle: Text(
                        t.navSubtitle(
                          v.az.toStringAsFixed(0),
                          v.el.toStringAsFixed(0),
                          v.range.toStringAsFixed(0),
                        ),
                        style: AppTokens.auxiliary,
                      ),
                    );
                  },
                );
          if (tight) return body;
          return Column(
            crossAxisAlignment: CrossAxisAlignment.start,
            children: <Widget>[
              Text(
                t.navTitle,
                style: AppTokens.auxiliary.copyWith(
                  fontSize: AppTokens.annotationFontSize,
                  color: AppTokens.textAt(AppTokens.textAlphaTertiary),
                ),
              ),
              const SizedBox(height: AppTokens.spacingS),
              Expanded(child: body),
            ],
          );
        },
      ),
    );
  }
}
