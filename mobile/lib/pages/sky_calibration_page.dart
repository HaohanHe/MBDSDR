import 'dart:async';
import 'dart:math' as math;

import 'package:flutter/material.dart';

import '../app/station_controller.dart';
import '../app/tokens.dart';
import '../astro/asterism_overlay.dart';
import '../astro/sgp4.dart';
import '../astro/sky_assets.dart';
import '../astro/sky_calibration.dart';
import '../astro/sky_transform.dart';
import '../astro/star_names.dart';
import '../l10n/gen/app_localizations.dart';
import '../models/satellite.dart';
import '../services/orientation_service.dart';
import '../services/settings_service.dart';
import '../widgets/compass_dial.dart';
import '../widgets/empty_state.dart';

/// 把异常压成一句人话：不把整段堆栈/类名原文甩给用户；认不出的保留首行。
String calibrationErrorText(Object error, {AppLocalizations? l10n}) {
  if (error is FormatException) {
    return l10n?.calibrationErrorFormat ?? '数据格式不对，无法解析';
  }
  if (error is StateError) {
    return l10n?.calibrationErrorIncomplete ?? '数据还不完整，请重试';
  }
  final String firstLine = error.toString().split('\n').first.trim();
  if (firstLine.isEmpty) return l10n?.calibrationErrorUnknown ?? '未知原因';
  return firstLine.length > 120 ? '${firstLine.substring(0, 120)}…' : firstLine;
}

class CalibrationTarget {
  const CalibrationTarget({
    required this.hip,
    required this.label,
    required this.azDeg,
    required this.altDeg,
  });

  final int hip;
  final String label;
  final double azDeg;
  final double altDeg;
}

class _CalibrationAimDial extends StatelessWidget {
  const _CalibrationAimDial({
    super.key,
    required this.targetAzDeg,
    required this.targetAltDeg,
    required this.semanticsLabel,
    required this.cardinalLabels,
    this.headingDeg,
    this.pitchDeg,
  });

  final double targetAzDeg;
  final double targetAltDeg;
  final String semanticsLabel;
  final List<String> cardinalLabels;
  final double? headingDeg;
  final double? pitchDeg;

  @override
  Widget build(BuildContext context) {
    final bool hasPose = headingDeg != null &&
        pitchDeg != null &&
        headingDeg!.isFinite &&
        pitchDeg!.isFinite;
    return Semantics(
      label: semanticsLabel,
      child: SizedBox.square(
        dimension: 220,
        child: CustomPaint(
          painter: _CalibrationAimPainter(
            targetAzDeg: targetAzDeg,
            targetAltDeg: targetAltDeg,
            cardinalLabels: cardinalLabels,
            headingDeg: hasPose ? headingDeg : null,
            pitchDeg: hasPose ? pitchDeg : null,
          ),
        ),
      ),
    );
  }
}

class _CalibrationAimPainter extends CustomPainter {
  const _CalibrationAimPainter({
    required this.targetAzDeg,
    required this.targetAltDeg,
    required this.cardinalLabels,
    this.headingDeg,
    this.pitchDeg,
  });

  final double targetAzDeg;
  final double targetAltDeg;
  final List<String> cardinalLabels;
  final double? headingDeg;
  final double? pitchDeg;

  @override
  void paint(Canvas canvas, Size size) {
    final Offset center = size.center(Offset.zero);
    final double radius = math.min(size.width, size.height) / 2 - 24;
    final Paint ring = Paint()
      ..style = PaintingStyle.stroke
      ..color = AppTokens.cardEdge
      ..strokeWidth = 1;
    canvas.drawCircle(center, radius, ring);
    for (final double altitude in <double>[30, 60]) {
      canvas.drawCircle(center, radius * (90 - altitude) / 90, ring);
    }
    canvas.drawLine(center - Offset(radius, 0), center + Offset(radius, 0), ring);
    canvas.drawLine(center - Offset(0, radius), center + Offset(0, radius), ring);
    _label(canvas, center + Offset(0, -radius + 10), cardinalLabels[0]);
    _label(canvas, center + Offset(radius - 10, 0), cardinalLabels[1]);
    _label(canvas, center + Offset(0, radius - 10), cardinalLabels[2]);
    _label(canvas, center + Offset(-radius + 10, 0), cardinalLabels[3]);

    final Offset target = polarPoint(center, radius, targetAzDeg, targetAltDeg);
    canvas.drawCircle(target, 7, Paint()..color = AppTokens.accent);
    canvas.drawCircle(target, 12,
        Paint()
          ..style = PaintingStyle.stroke
          ..color = AppTokens.accent
          ..strokeWidth = 2);
    if (headingDeg != null && pitchDeg != null && pitchDeg! >= 0) {
      final Offset current = polarPoint(center, radius, headingDeg!, pitchDeg!);
      canvas.drawCircle(current, 5, Paint()..color = AppTokens.textPrimary);
      canvas.drawLine(current, target,
          Paint()
            ..color = AppTokens.warning
            ..strokeWidth = 2);
    }
  }

  void _label(Canvas canvas, Offset center, String text) {
    final TextPainter painter = TextPainter(
      text: TextSpan(text: text, style: AppTokens.auxiliary),
      textDirection: TextDirection.ltr,
    )..layout();
    painter.paint(canvas, center - Offset(painter.width / 2, painter.height / 2));
  }

  @override
  bool shouldRepaint(covariant _CalibrationAimPainter oldDelegate) =>
      oldDelegate.targetAzDeg != targetAzDeg ||
      oldDelegate.targetAltDeg != targetAltDeg ||
      oldDelegate.cardinalLabels[0] != cardinalLabels[0] ||
      oldDelegate.cardinalLabels[1] != cardinalLabels[1] ||
      oldDelegate.cardinalLabels[2] != cardinalLabels[2] ||
      oldDelegate.cardinalLabels[3] != cardinalLabels[3] ||
      oldDelegate.headingDeg != headingDeg ||
      oldDelegate.pitchDeg != pitchDeg;
}

/// 可校准亮星：V≤3.0 且当前仰角 ≥20°，按星等升序（同星等按 HIP 稳定排序）。
List<({SkyStar star, AzAlt direction})> _visibleCalibrationStars(
  List<SkyStar> stars,
  Station station,
  DateTime at,
) {
  final double jd = Sgp4.julianDate(at.toUtc());
  final List<({SkyStar star, AzAlt direction})> visible =
      <({SkyStar star, AzAlt direction})>[];
  for (final SkyStar star in stars) {
    if (!star.vmag.isFinite || star.vmag > 3.0) continue;
    final AzAlt direction = altAzFromJ2000(
      raDeg: star.raDeg,
      decDeg: star.decDeg,
      latDeg: station.lat,
      lonDeg: station.lon,
      jdUt1: jd,
    );
    if (direction.altDeg >= 20) visible.add((star: star, direction: direction));
  }
  visible.sort((a, b) {
    final int byMagnitude = a.star.vmag.compareTo(b.star.vmag);
    return byMagnitude != 0 ? byMagnitude : a.star.hip.compareTo(b.star.hip);
  });
  return visible;
}

CalibrationTarget _calibrationTarget(
  ({SkyStar star, AzAlt direction}) value,
  Map<int, StarNameEntry> names,
) {
  final String name = names[value.star.hip]?.primary ?? '';
  return CalibrationTarget(
    hip: value.star.hip,
    label: name.isEmpty ? 'HIP ${value.star.hip}' : name,
    azDeg: value.direction.azDeg,
    altDeg: value.direction.altDeg,
  );
}

List<List<CalibrationTarget>> calibrationTargetPairs(
  List<SkyStar> stars,
  Map<int, StarNameEntry> names,
  Station station,
  DateTime at,
) {
  final List<({SkyStar star, AzAlt direction})> visible =
      _visibleCalibrationStars(stars, station, at);
  final List<List<CalibrationTarget>> pairs = <List<CalibrationTarget>>[];
  for (int i = 0; i < visible.length; i++) {
    for (int j = i + 1; j < visible.length; j++) {
      if (angularSeparationDeg(visible[i].direction, visible[j].direction) < 20) {
        continue;
      }
      pairs.add(<CalibrationTarget>[
        _calibrationTarget(visible[i], names),
        _calibrationTarget(visible[j], names),
      ]);
      if (pairs.length == 12) return pairs;
    }
  }
  return pairs;
}

/// 初始目标取**最亮的两颗可见星**，不按夹角过滤——夹角约束属于「换一对」
/// 的配对逻辑（[calibrationTargetPairs]），两件事不能混在一起。
List<CalibrationTarget> selectCalibrationTargets(
  List<SkyStar> stars,
  Map<int, StarNameEntry> names,
  Station station,
  DateTime at,
) {
  final List<({SkyStar star, AzAlt direction})> visible =
      _visibleCalibrationStars(stars, station, at);
  if (visible.length < 2) return const <CalibrationTarget>[];
  return visible
      .take(2)
      .map((({SkyStar star, AzAlt direction}) v) =>
          _calibrationTarget(v, names))
      .toList(growable: false);
}

class SkyCalibrationPage extends StatefulWidget {
  const SkyCalibrationPage({
    super.key,
    required this.settings,
    required this.stationController,
    this.orientationService,
    this.assetSource,
    this.clock,
  });

  final SettingsService settings;
  final StationController stationController;
  final OrientationService? orientationService;
  final SkyAssetSource? assetSource;
  final DateTime Function()? clock;

  @override
  State<SkyCalibrationPage> createState() => _SkyCalibrationPageState();
}

class _SkyCalibrationPageState extends State<SkyCalibrationPage> {
  final TextEditingController _deviceId = TextEditingController();
  bool _deviceIdTouched = false;
  final TextEditingController _fov = TextEditingController(text: '2.3');
  final List<CalibrationObservation> _observations =
      <CalibrationObservation>[];
  SkyAssets? _assets;
  List<List<CalibrationTarget>> _targetPairs = <List<CalibrationTarget>>[];
  int _pairIndex = 0;
  List<CalibrationTarget> get _targets => _targetPairs.isEmpty
      ? const <CalibrationTarget>[]
      : _targetPairs[_pairIndex];
  DeviceOrientation _orientation = DeviceOrientation.unavailable;
  OrientationService? _ownedOrientation;
  StreamSubscription<DeviceOrientation>? _orientationSub;
  Timer? _ticker;
  CalibrationResult? _preview;
  String _error = '';
  bool _saving = false;
  late DateTime _now;

  DateTime _clock() => (widget.clock ?? DateTime.now)();

  bool get _hasUsableOrientation =>
      _orientation.heading != null &&
      _orientation.pitch != null &&
      _orientation.roll != null &&
      _orientation.heading!.isFinite &&
      _orientation.pitch!.isFinite &&
      _orientation.roll!.isFinite;

  @override
  void initState() {
    super.initState();
    _now = _clock();
    widget.stationController.addListener(_onStationChanged);
    final OrientationService service =
        widget.orientationService ?? ImuOrientationService();
    if (widget.orientationService == null) _ownedOrientation = service;
    _orientationSub = service.stream.listen(
      (DeviceOrientation value) {
        if (mounted) setState(() => _orientation = value);
      },
      onError: (Object error) {
        if (!mounted) return;
        final AppLocalizations l10n = AppLocalizations.of(context)!;
        setState(() => _error = l10n.calibrationSensorError(calibrationErrorText(error, l10n: l10n)));
      },
    );
    _ticker = Timer.periodic(const Duration(seconds: 1), (_) {
      if (!mounted) return;
      setState(() {
        _now = _clock();
        if (_targets.isEmpty) _selectTargets();
      });
    });
    _load();
  }

  @override
  void didChangeDependencies() {
    super.didChangeDependencies();
    if (!_deviceIdTouched) {
      _deviceId.text = AppLocalizations.of(context)!.calibrationDeviceDefault;
    }
  }

  Future<void> _load() async {
    try {
      final SkyAssets assets =
          await (widget.assetSource ?? const BundleSkyAssetSource()).load();
      if (!mounted) return;
      setState(() {
        _assets = assets;
        _error = '';
        _selectTargets();
      });
    } catch (error) {
      if (!mounted) return;
      final AppLocalizations l10n = AppLocalizations.of(context)!;
      setState(() => _error = l10n.calibrationLoadFailed(calibrationErrorText(error, l10n: l10n)));
    }
  }

  void _onStationChanged() {
    if (!mounted) return;
    setState(() {
      _observations.clear();
      _preview = null;
      _selectTargets();
    });
  }

  void _selectTargets() {
    final Station? station = widget.stationController.station;
    final SkyAssets? assets = _assets;
    _targetPairs = station == null || assets == null
        ? <List<CalibrationTarget>>[]
        : calibrationTargetPairs(assets.stars, assets.names, station, _now);
    _pairIndex = 0;
  }

  void _cycleTargetPair() {
    if (_targetPairs.length < 2 || _observations.isNotEmpty || _preview != null) {
      return;
    }
    setState(() {
      _pairIndex = (_pairIndex + 1) % _targetPairs.length;
      _error = '';
    });
  }

  CalibrationTarget _directionFor(SkyStar star) {
    final Station station = widget.stationController.station!;
    final AzAlt direction = altAzFromJ2000(
      raDeg: star.raDeg,
      decDeg: star.decDeg,
      latDeg: station.lat,
      lonDeg: station.lon,
      jdUt1: Sgp4.julianDate(_now.toUtc()),
    );
    final String name = _assets?.names[star.hip]?.primary ?? '';
    return CalibrationTarget(
      hip: star.hip,
      label: name.isEmpty ? 'HIP ${star.hip}' : name,
      azDeg: direction.azDeg,
      altDeg: direction.altDeg,
    );
  }

  void _capture() {
    final AppLocalizations l10n = AppLocalizations.of(context)!;
    final Station? station = widget.stationController.station;
    final double? heading = _orientation.heading;
    final double? pitch = _orientation.pitch;
    final double? roll = _orientation.roll;
    if (station == null || _targets.length != 2 || _observations.length >= 2) {
      return;
    }
    if (heading == null || pitch == null || roll == null ||
        !heading.isFinite || !pitch.isFinite || !roll.isFinite) {
      setState(() => _error = l10n.calibrationSensorUnavailable);
      return;
    }
    final int index = _observations.length;
    final SkyStar star = _assets!.stars.firstWhere(
      (SkyStar value) => value.hip == _targets[index].hip,
    );
    final CalibrationTarget target = _directionFor(star);
    if (target.altDeg < 20) {
      setState(() => _error = l10n.calibrationTargetTooLow);
      return;
    }
    final double fovDeg = double.tryParse(_fov.text) ?? double.nan;
    final List<CalibrationObservation> next = <CalibrationObservation>[
      ..._observations,
      CalibrationObservation(
        knownAzDeg: target.azDeg,
        knownAltDeg: target.altDeg,
        readAzDeg: heading,
        readAltDeg: pitch,
      ),
    ];
    setState(() {
      _error = '';
      if (next.length == 2) {
        _observations
          ..clear()
          ..addAll(next);
        _preview = fovDeg < 0.5
            ? CalibrationResult(
                ok: false,
                error: 'fov_too_small',
                reason: l10n.calibrationFovTooSmall,
              )
            : calibrateSky(
                next,
                deviceId: _deviceId.text,
                fovDeg: fovDeg,
                nowUtc: _clock(),
              );
      } else {
        _observations.add(next.single);
      }
    });
  }

  Future<void> _save() async {
    final AppLocalizations l10n = AppLocalizations.of(context)!;
    final SkyCalibration? profile = _preview?.profile;
    if (profile == null || _saving) return;
    setState(() => _saving = true);
    try {
      await widget.settings.saveSkyCalibration(profile);
      if (!mounted) return;
      setState(() {
        _observations.clear();
        _preview = null;
        _error = '';
      });
      ScaffoldMessenger.of(context).showSnackBar(
        SnackBar(content: Text(l10n.calibrationSaved)),
      );
    } catch (error) {
      if (mounted) setState(() => _error = l10n.calibrationSaveFailed(calibrationErrorText(error, l10n: l10n)));
    } finally {
      if (mounted) setState(() => _saving = false);
    }
  }

  Future<void> _clear() async {
    final AppLocalizations l10n = AppLocalizations.of(context)!;
    try {
      await widget.settings.clearSkyCalibration();
      if (mounted) setState(() => _error = '');
    } catch (error) {
      if (mounted) setState(() => _error = l10n.calibrationDeleteFailed(calibrationErrorText(error, l10n: l10n)));
    }
  }

  void _restart() {
    setState(() {
      _observations.clear();
      _preview = null;
      _error = '';
      _selectTargets();
    });
  }

  @override
  void dispose() {
    widget.stationController.removeListener(_onStationChanged);
    _orientationSub?.cancel();
    _ownedOrientation?.dispose();
    _ticker?.cancel();
    _deviceId.dispose();
    _fov.dispose();
    super.dispose();
  }

  String _guidance(AppLocalizations l10n, CalibrationTarget target) {
    final double heading = _orientation.heading!;
    final double pitch = _orientation.pitch!;
    if (target.altDeg < 0) {
      return l10n.calibrationGuidanceBelowHorizon(
        target.altDeg.toStringAsFixed(0),
      );
    }
    final double deltaAz = (target.azDeg - heading + 540) % 360 - 180;
    final double deltaEl = target.altDeg - pitch;
    final List<String> parts = <String>[
      if (deltaAz.abs() <= 5)
        l10n.calibrationGuidanceAzAligned
      else if (deltaAz > 0)
        l10n.calibrationGuidanceTurnRight(deltaAz.toStringAsFixed(0))
      else
        l10n.calibrationGuidanceTurnLeft((-deltaAz).toStringAsFixed(0)),
      if (deltaEl.abs() <= 5)
        l10n.calibrationGuidanceElAligned
      else if (deltaEl > 0)
        l10n.calibrationGuidanceLookUp(deltaEl.toStringAsFixed(0))
      else
        l10n.calibrationGuidanceLookDown((-deltaEl).toStringAsFixed(0)),
    ];
    return parts.join(' · ');
  }

  @override
  Widget build(BuildContext context) {
    final AppLocalizations l10n = AppLocalizations.of(context)!;
    final CalibrationTarget? active =
        _preview == null &&
            widget.stationController.station != null &&
            _assets != null &&
            _targets.length == 2 &&
            _observations.length < 2
            ? _directionFor(_assets!.stars.firstWhere(
                (SkyStar star) => star.hip == _targets[_observations.length].hip,
              ))
            : null;
    return Scaffold(
      backgroundColor: AppTokens.bgMain,
      appBar: AppBar(
        backgroundColor: AppTokens.bgBar,
        title: Text(l10n.calibrationTitle, style: AppTokens.appTitle),
      ),
      body: ListView(
        padding: const EdgeInsets.all(AppTokens.spacingL),
        children: <Widget>[
          if (widget.stationController.station == null)
            EmptyState(
              icon: Icons.location_disabled_outlined,
              title: l10n.calibrationNoStationTitle,
              message: l10n.calibrationNoStationMessage,
            )
          else if (_assets == null && _error.isEmpty)
            const Center(child: CircularProgressIndicator())
          else if (_targets.isEmpty)
            EmptyState(
              icon: Icons.nights_stay_outlined,
              title: l10n.calibrationNoTargetsTitle,
              message: _error.isNotEmpty
                  ? _error
                  : l10n.calibrationNoTargetsMessage,
            )
          else ...<Widget>[
            if (active != null) ...[
              Text(l10n.calibrationTargetProgress(
                '${_observations.length + 1}',
                '2',
                active.label,
              ), style: AppTokens.sectionTitle),
              if (_targetPairs.length > 1 && _observations.isEmpty)
                TextButton(
                  key: const Key('calibration-next-pair'),
                  onPressed: _cycleTargetPair,
                  child: Text(l10n.calibrationNextPair(
                    '${_pairIndex + 1}',
                    '${_targetPairs.length}',
                  )),
                ),
              Text(
                l10n.calibrationTargetGeometry(
                  active.azDeg.toStringAsFixed(1),
                  active.altDeg.toStringAsFixed(1),
                ),
                style: AppTokens.auxiliary,
              ),
              const SizedBox(height: AppTokens.spacingM),
              Center(
                child: _CalibrationAimDial(
                  key: const Key('calibration-aim-dial'),
                  targetAzDeg: active.azDeg,
                  targetAltDeg: active.altDeg,
                  semanticsLabel: _hasUsableOrientation
                      ? l10n.calibrationSemanticsAvailable(
                          active.azDeg.toStringAsFixed(1),
                          active.altDeg.toStringAsFixed(1),
                          _orientation.heading!.toStringAsFixed(1),
                          _orientation.pitch!.toStringAsFixed(1),
                        )
                      : l10n.calibrationSemanticsUnavailable(
                          active.azDeg.toStringAsFixed(1),
                          active.altDeg.toStringAsFixed(1),
                        ),
                  cardinalLabels: <String>[
                    l10n.calibrationNorth,
                    l10n.calibrationEast,
                    l10n.calibrationSouth,
                    l10n.calibrationWest,
                  ],
                  headingDeg: _hasUsableOrientation ? _orientation.heading : null,
                  pitchDeg: _hasUsableOrientation ? _orientation.pitch : null,
                ),
              ),
              const SizedBox(height: AppTokens.spacingM),
              Text(
                !_hasUsableOrientation
                    ? l10n.calibrationWaitOrientation
                    : _guidance(l10n, active),
              ),
              const SizedBox(height: AppTokens.spacingM),
            ],
            TextField(
              key: const Key('calibration-device-id'),
              controller: _deviceId,
              enabled: _preview == null,
              onChanged: (String value) => _deviceIdTouched = true,
              decoration: InputDecoration(labelText: l10n.calibrationDeviceName),
            ),
            TextField(
              key: const Key('calibration-fov'),
              controller: _fov,
              enabled: _preview == null,
              keyboardType: const TextInputType.numberWithOptions(decimal: true),
              decoration: InputDecoration(labelText: l10n.calibrationFov),
            ),
            if (_preview == null) ...<Widget>[
              const SizedBox(height: AppTokens.spacingM),
              FilledButton(
                key: const Key('calibration-capture'),
                onPressed: !_hasUsableOrientation ? null : _capture,
                child: Text(_observations.isEmpty
                    ? l10n.calibrationCaptureFirst
                    : l10n.calibrationCaptureSecond),
              ),
            ] else ...<Widget>[
              const SizedBox(height: AppTokens.spacingM),
              Text(_preview!.ok
                  ? l10n.calibrationPreviewPassed
                  : l10n.calibrationPreviewRejected,
                  style: AppTokens.sectionTitle),
              Text(_preview!.ok
                  ? ''
                  : _preview!.error == 'fov_too_small'
                      ? _preview!.reason
                      : l10n.calibrationFailure(_preview!.error),
                  style: AppTokens.auxiliary),
              if (_preview!.ok) ...<Widget>[
                Text(l10n.calibrationOffsets(
                  _preview!.profile!.boresightAzDeg.toStringAsFixed(3),
                  _preview!.profile!.boresightAltDeg.toStringAsFixed(3),
                  _preview!.profile!.rollZeroDeg.toStringAsFixed(3),
                )),
                const SizedBox(height: AppTokens.spacingM),
                FilledButton(
                  key: const Key('calibration-save'),
                  onPressed: _saving ? null : _save,
                  child: Text(_saving
                      ? l10n.calibrationSaving
                      : l10n.calibrationSave),
                ),
              ],
              TextButton(
                key: const Key('calibration-restart'),
                onPressed: _restart,
                child: Text(l10n.calibrationRestart),
              ),
            ],
            if (_error.isNotEmpty) ...<Widget>[
              const SizedBox(height: AppTokens.spacingM),
              Text(_error, style: const TextStyle(color: AppTokens.danger)),
            ],
          ],
          const SizedBox(height: AppTokens.spacingL),
          if (widget.settings.skyCalibration case final SkyCalibration profile)
            Card(
              child: ListTile(
                title: Text(l10n.calibrationExisting),
                subtitle: Text(l10n.calibrationExistingSubtitle(
                  profile.deviceId,
                  profile.verifiedUtc,
                )),
                trailing: TextButton(
                  key: const Key('calibration-clear'),
                  onPressed: _clear,
                  child: Text(l10n.calibrationDelete),
                ),
              ),
            ),
          if (widget.settings.skyCalibrationError.isNotEmpty)
            Text(l10n.calibrationCorrupt(widget.settings.skyCalibrationError),
                style: const TextStyle(color: AppTokens.danger)),
          Text(
            l10n.calibrationDisclaimer,
            style: AppTokens.auxiliary,
          ),
        ],
      ),
    );
  }
}
