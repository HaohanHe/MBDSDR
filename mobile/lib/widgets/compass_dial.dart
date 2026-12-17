import 'dart:math' as math;

import 'package:flutter/material.dart';

import 'package:mbdsdr_mobile/app/tokens.dart';
import 'package:mbdsdr_mobile/l10n/gen/app_localizations.dart';
import 'package:mbdsdr_mobile/astro/coordinates.dart';
import 'package:mbdsdr_mobile/astro/sgp4.dart';
import 'package:mbdsdr_mobile/astro/tle.dart';
import 'package:mbdsdr_mobile/models/satellite.dart';

// ============================================================================
// Stellarium 式方位/仰极坐标图（north-up）。
//   * 圆心 = 天顶（仰角 90°），外圆 = 地平线（仰角 0°）。
//   * 方位角自北顺时针 0..360°；正北固定在屏幕上方。
// 本文件唯一公开的几何契约是 [polarPoint]，单测直接对它做落点校验。
// ============================================================================

/// 极坐标 → 画布偏移（纯函数，可单测）。
///
/// [center] 圆心；[radius] 外圆半径 = 地平线(el 0°)。
/// [azDeg] 方位角（度，自北顺时针，0=北）；[elDeg] 仰角（度，0=地平，90=天顶）。
/// 仰角会被夹到 [0,90]；方位角按模 360 归一。
Offset polarPoint(Offset center, double radius, double azDeg, double elDeg) {
  var az = azDeg % 360.0;
  if (az < 0.0) az += 360.0;
  final theta = az * math.pi / 180.0;
  final el = elDeg.clamp(0.0, 90.0);
  final frac = (90.0 - el) / 90.0; // 地平=1（外圆），天顶=0（圆心）
  final r = radius * frac;
  return center + Offset(math.sin(theta), -math.cos(theta)) * r;
}

/// 画布偏移 → 方位/仰角（与 [polarPoint] 互逆；点选卫星用）。
({double az, double el}) polarPointInverse(
    Offset pos, Offset center, double radius) {
  final d = pos - center;
  var r = d.distance / radius;
  if (r > 1.2) r = 1.2;
  final el = (1.0 - r) * 90.0;
  var az = math.atan2(d.dx, -d.dy) * 180.0 / math.pi;
  az = az % 360.0;
  if (az < 0.0) az += 360.0;
  return (az: az, el: el);
}

/// 标签避让：以 [point] 为锚，先上方再顺时针试 8 个方向。
///
/// 返回可用的标签外框与文字左上锚点；8 个方向都越界或与 [occupied]
/// 重叠时返回 null（宁可少画一个标签，也不叠成不可读的一团）。
/// 纯函数，单测可直接构造重叠点验证。
@visibleForTesting
({Rect rect, Offset anchor})? placeLabelAvoiding({
  required Offset point,
  required double labelWidth,
  required double labelHeight,
  required Size canvasSize,
  required List<Rect> occupied,
  double pad = AppTokens.kSkyLabelPad,
  double anchorRadius = AppTokens.kSkyLabelAnchorRadius,
  double edgeInset = AppTokens.kSkyEdgeInset,
}) {
  for (var k = 0; k < 8; k++) {
    // 先上方（-90°），再顺时针每 45° 试一次。
    final ang = -math.pi / 2 + k * math.pi / 4.0;
    final anchor = point + Offset(math.cos(ang), math.sin(ang)) * anchorRadius;
    final rect = Rect.fromCenter(
      center: anchor,
      width: labelWidth + pad * 2,
      height: labelHeight + pad * 2,
    );
    if (rect.left < edgeInset ||
        rect.right > canvasSize.width - edgeInset ||
        rect.top < edgeInset ||
        rect.bottom > canvasSize.height - edgeInset) {
      continue;
    }
    if (occupied.any((r) => r.overlaps(rect))) continue;
    return (rect: rect, anchor: anchor);
  }
  return null;
}

/// 一条未来过境轨迹弧（采样点，az/el 度）。
class _PassArc {
  const _PassArc({required this.name, required this.samples});
  final String name;
  final List<({double az, double el})> samples;
}

/// 选中卫星轨迹：以当前几何时刻为中心，前后各采样的分钟数（真实传播）。
const double kTrajectoryHalfWindowMinutes = 10;

/// 选中轨迹采样步长（秒）。
const int kTrajectoryStepSeconds = 30;

/// 天空极坐标图。[station] 与 [now]（UTC）非空时，为每颗可见卫星绘制
/// 未来一小段过境弧；缺失则只画当前点，绝不编造轨迹。
class SkyRadar extends StatelessWidget {
  const SkyRadar({
    super.key,
    required this.visible,
    required this.selectedName,
    required this.onSelect,
    this.station,
    this.now,
    this.navVisible = const <SatVisibility>[],
  });

  final List<SatVisibility> visible;
  final String? selectedName;
  final ValueChanged<String> onSelect;

  /// 本站（用于推算未来过境弧）。null 时不画轨迹。
  final Station? station;

  /// 几何参考时刻（UTC）；与可见点同源。null 时不画轨迹。
  final DateTime? now;

  /// 在视导航卫星（GNSS，SGP4 预测非接收）：空心圈 + 「预:」标签，
  /// 与真实接收点区分。空列表则不画叠加层。
  final List<SatVisibility> navVisible;

  /// 为一颗可见卫星采样未来一段弧（直到落地或 20 分钟上限）。
  List<({double az, double el})> _sampleArc(Tle tle, DateTime nowUtc) {
    final st = station;
    if (st == null) return const [];
    final List<({double az, double el})> out = [];
    try {
      final sat = Sgp4(tle);
      var t = nowUtc;
      final end = t.add(const Duration(minutes: 20));
      while (t.isBefore(end)) {
        t = t.add(const Duration(seconds: 30));
        final a = azElAt(sat, t, st);
        out.add((az: a.az, el: a.el));
        if (a.el <= 0.0) break;
      }
    } on Sgp4Exception {
      return const [];
    }
    return out;
  }

  /// 选中卫星的过境前后真实传播轨迹：[nowUtc] 前后各
  /// [kTrajectoryHalfWindowMinutes] 分钟，按 [kTrajectoryStepSeconds] 采样。
  /// 只保留仰角为正的点（落地即断段），绝不画假轨迹。
  List<({double az, double el})> _sampleSelectedTrajectory(
      Tle tle, DateTime nowUtc) {
    final st = station;
    if (st == null) return const [];
    final List<({double az, double el})> out = [];
    try {
      final sat = Sgp4(tle);
      final start = nowUtc.subtract(
          Duration(minutes: kTrajectoryHalfWindowMinutes.round()));
      final end = nowUtc.add(
          Duration(minutes: kTrajectoryHalfWindowMinutes.round()));
      var t = start;
      while (!t.isAfter(end)) {
        final a = azElAt(sat, t, st);
        if (a.el > 0.0) out.add((az: a.az, el: a.el));
        t = t.add(const Duration(seconds: kTrajectoryStepSeconds));
      }
    } on Sgp4Exception {
      return const [];
    }
    return out;
  }

  @override
  Widget build(BuildContext context) {
    final AppLocalizations? l10n = AppLocalizations.of(context);
    final station = this.station;
    final nowUtc = now?.toUtc();
    final arcs = <_PassArc>[];
    List<({double az, double el})> selectedTrajectory = const [];
    if (station != null && nowUtc != null) {
      for (final v in visible) {
        if (v.el <= 0.0) continue;
        final s = _sampleArc(v.tle, nowUtc);
        if (s.length >= 2) arcs.add(_PassArc(name: v.name, samples: s));
      }
      // 选中卫星：过境前后 ±10 分钟真实传播轨迹（独立采样，绿色高亮）。
      if (selectedName != null) {
        for (final v in visible) {
          if (v.name == selectedName) {
            selectedTrajectory = _sampleSelectedTrajectory(v.tle, nowUtc);
            break;
          }
        }
      }
    }

    return LayoutBuilder(
      builder: (context, constraints) {
        final side = math.min(constraints.maxWidth, constraints.maxHeight);
        return GestureDetector(
          onTapUp: (d) => _handleTap(d.localPosition, side),
          child: CustomPaint(
            size: Size.square(side),
            painter: _PolarPainter(
              visible: visible,
              selectedName: selectedName,
              arcs: arcs,
              selectedTrajectory: selectedTrajectory,
              navVisible: navVisible,
              cardinals: <int, String>{
                0: l10n?.compassNorth ?? '北',
                90: l10n?.compassEast ?? '东',
                180: l10n?.compassSouth ?? '南',
                270: l10n?.compassWest ?? '西',
              },
              navLabel: (String name) =>
                  l10n?.skyNavPredictedPrefix(name) ?? '预: $name',
            ),
          ),
        );
      },
    );
  }

  void _handleTap(Offset pos, double side) {
    final center = Offset(side / 2, side / 2);
    final R = side / 2 - AppTokens.kSkyOuterMargin;
    final g = polarPointInverse(pos, center, R);
    SatVisibility? best;
    var bestD = 30.0;
    for (final v in visible) {
      if (v.el <= 0.0) continue;
      final dEl = (v.el - g.el).abs();
      var dAz = (v.az - g.az).abs() % 360.0;
      if (dAz > 180.0) dAz = 360.0 - dAz;
      final d = math.sqrt(dEl * dEl + (dAz * 0.3) * (dAz * 0.3));
      if (d < bestD) {
        bestD = d;
        best = v;
      }
    }
    if (best != null) onSelect(best.name);
  }
}

class _PolarPainter extends CustomPainter {
  _PolarPainter({
    required this.visible,
    required this.selectedName,
    required this.arcs,
    required this.selectedTrajectory,
    this.navVisible = const <SatVisibility>[],
    required this.cardinals,
    required this.navLabel,
  });

  final List<SatVisibility> visible;
  final String? selectedName;
  final List<_PassArc> arcs;

  /// 选中卫星过境前后 ±10 分钟的真实传播轨迹（az/el 采样）。
  final List<({double az, double el})> selectedTrajectory;

  /// 在视导航卫星（预测）叠加层数据源。
  final List<SatVisibility> navVisible;

  /// 四正方位显示文本（0/90/180/270），随界面语言切换。
  final Map<int, String> cardinals;

  /// 导航星标签格式（含「预:」前缀的本地化）。
  final String Function(String name) navLabel;

  static const List<double> _altitudeRings = [30.0, 60.0];

  @override
  void paint(Canvas canvas, Size size) {
    final side = math.min(size.width, size.height);
    final c = Offset(size.width / 2, size.height / 2);
    final R = side / 2 - AppTokens.kSkyOuterMargin;
    if (R <= AppTokens.kSkyMinRadius) return;

    // 方位/仰角度数与四正方位字母先占位：标签不得压住网格文字。
    final gridLabels = <Rect>[];
    _paintGrid(canvas, c, R, gridLabels);
    _paintArcs(canvas, c, R);
    _paintSelectedTrajectory(canvas, c, R);
    _paintNavRings(canvas, c, R);
    // 星点/空心圈不进 occupied（否则 30+ 个圈会把所有标签都挤没），
    // 而作为「软避让」标记：候选位置里优先选不压圈、且尽量靠近星点的那个。
    final markers = <Rect>[
      for (final v in <SatVisibility>[...visible, ...navVisible])
        if (v.el > 0.0)
          Rect.fromCircle(
            center: polarPoint(c, R, v.az, v.el),
            radius: AppTokens.kSkyNavRingRadius,
          ),
    ];
    // 真实卫星标签优先占位；导航星标签最后画，复用同一批已占矩形，
    // 避免「预: GPS…」几十个标签在中天叠成一团。
    final occupied = _paintSatellites(canvas, c, R, size, gridLabels, markers);
    _paintNavLabels(canvas, c, R, size, occupied, markers);
  }

  // ---- 网格：极淡，不喧宾夺主 --------------------------------------------
  void _paintGrid(Canvas canvas, Offset c, double R, List<Rect> occupied) {
    final faint = Paint()
      ..style = PaintingStyle.stroke
      ..strokeWidth = AppTokens.kSkyGridStrokeWidth;

    // 方位辐条：每 30°。
    for (var az = 0; az < 360; az += 30) {
      final cardinal = az % 90 == 0;
      final p = polarPoint(c, R, az.toDouble(), 0);
      faint.color = AppTokens.textAt(cardinal ? 0.12 : 0.06);
      faint.strokeWidth = cardinal
          ? AppTokens.kSkyGridCardinalStrokeWidth
          : AppTokens.kSkyGridStrokeWidth;
      canvas.drawLine(c, p, faint);
    }

    // 仰角圈：30 / 60（外圆 0 单独画）。
    for (final el in _altitudeRings) {
      final r = R * (90.0 - el) / 90.0;
      faint.color = AppTokens.textAt(0.08);
      faint.strokeWidth = AppTokens.kSkyGridStrokeWidth;
      canvas.drawCircle(c, r, faint);
    }

    // 外圆（地平线 el=0）稍清晰。
    faint.color = AppTokens.textAt(0.18);
    faint.strokeWidth = AppTokens.kSkyOuterCircleStrokeWidth;
    canvas.drawCircle(c, R, faint);

    // 外圆上每 30° 的小刻度。
    for (var az = 0; az < 360; az += 30) {
      final theta = az * math.pi / 180.0;
      final dir = Offset(math.sin(theta), -math.cos(theta));
      canvas.drawLine(c + dir * (R - AppTokens.kSkyTickLength),
          c + dir * (R + AppTokens.kSkyTickLength), faint);
    }

    _paintAzimuthLabels(canvas, c, R, occupied);
    _paintAltitudeLabels(canvas, c, R, occupied);
  }

  void _paintAzimuthLabels(Canvas canvas, Offset c, double R, List<Rect> occupied) {
    final Map<int, String> cardinal = cardinals;
    for (var az = 0; az < 360; az += 30) {
      final theta = az * math.pi / 180.0;
      final dir = Offset(math.sin(theta), -math.cos(theta));
      final isCardinal = cardinal.containsKey(az);
      // 主方位角（N/E/S/W）：与 auxiliary 同字号(12)，仅字重提半档到 semi。
      final style = isCardinal
          ? AppTokens.auxiliary.copyWith(fontWeight: AppTokens.weightSemi)
          : TextStyle(
              fontSize: AppTokens.kSkyAzMinorFontSize,
              color: AppTokens.textAt(0.45),
            );
      final tp = TextPainter(
        text: TextSpan(text: cardinal[az] ?? '$az°', style: style),
        textDirection: TextDirection.ltr,
      )..layout();
      final at = c +
          dir * (R + AppTokens.kSkyOuterMargin - AppTokens.kSkyAzLabelInset);
      final topLeft = at - Offset(tp.width / 2, tp.height / 2);
      tp.paint(canvas, topLeft);
      occupied.add((topLeft & tp.size).inflate(1));
    }
  }

  void _paintAltitudeLabels(Canvas canvas, Offset c, double R, List<Rect> occupied) {
    // 在西侧（270°）辐条上标注 30°/60° 仰角圈。
    for (final el in _altitudeRings) {
      final p = polarPoint(c, R, 270.0, el);
      final tp = TextPainter(
        text: TextSpan(
          text: '${el.round()}°',
          style: TextStyle(
              fontSize: AppTokens.kSkyAltitudeFontSize,
              color: AppTokens.textAt(0.4)),
        ),
        textDirection: TextDirection.ltr,
      )..layout();
      final topLeft = p +
          Offset(AppTokens.kSkyAltLabelDx, -tp.height + AppTokens.kSkyAltLabelDy);
      tp.paint(canvas, topLeft);
      occupied.add((topLeft & tp.size).inflate(1));
    }
  }

  // ---- 未来过境弧：淡色平滑曲线 ------------------------------------------
  void _paintArcs(Canvas canvas, Offset c, double R) {
    final paint = Paint()
      ..style = PaintingStyle.stroke
      ..strokeWidth = AppTokens.kSkyArcStrokeWidth
      ..color = AppTokens.accent.withValues(alpha: 0.28)
      ..strokeJoin = StrokeJoin.round
      ..strokeCap = StrokeCap.round;
    for (final arc in arcs) {
      if (arc.samples.length < 2) continue;
      final path = Path();
      double? prevAz;
      for (final s in arc.samples) {
        final p = polarPoint(c, R, s.az, s.el);
        if (prevAz == null) {
          path.moveTo(p.dx, p.dy);
        } else {
          // 方位跳变过大（跨过 0/360 或弧端落地）则断开，避免横穿整圆。
          var dAz = (s.az - prevAz).abs();
          if (dAz > 180.0) dAz = 360.0 - dAz;
          if (dAz > 90.0) {
            path.moveTo(p.dx, p.dy);
          } else {
            path.lineTo(p.dx, p.dy);
          }
        }
        prevAz = s.az;
      }
      canvas.drawPath(path, paint);
    }
  }

  // ---- 选中卫星轨迹：真实传播采样，绿色高亮 -------------------------------
  void _paintSelectedTrajectory(Canvas canvas, Offset c, double R) {
    final samples = selectedTrajectory;
    if (samples.length < 2) return;
    final paint = Paint()
      ..style = PaintingStyle.stroke
      ..strokeWidth = AppTokens.kSkyTrajectoryStrokeWidth
      ..color = AppTokens.success.withValues(alpha: 0.85)
      ..strokeJoin = StrokeJoin.round
      ..strokeCap = StrokeCap.round;
    final path = Path();
    double? prevAz;
    for (final s in samples) {
      final p = polarPoint(c, R, s.az, s.el);
      if (prevAz == null) {
        path.moveTo(p.dx, p.dy);
      } else {
        var dAz = (s.az - prevAz).abs();
        if (dAz > 180.0) dAz = 360.0 - dAz;
        // 方位跳变过大则断开，避免横穿整圆。
        if (dAz > 90.0) {
          path.moveTo(p.dx, p.dy);
        } else {
          path.lineTo(p.dx, p.dy);
        }
      }
      prevAz = s.az;
    }
    canvas.drawPath(path, paint);
  }

  // ---- 在视导航卫星预测叠加层：空心圈（先画，不压真实点）----------------
  // 与真实接收点（实心圆点）区分：warning 色空心圈，复用 polarPoint 投影，
  // 不重造几何。无数据直接返回，绝不画假星。
  void _paintNavRings(Canvas canvas, Offset c, double R) {
    final items = navVisible.where((v) => v.el > 0.0).toList();
    if (items.isEmpty) return;

    final ring = Paint()
      ..style = PaintingStyle.stroke
      ..strokeWidth = AppTokens.kSkyNavRingStrokeWidth
      ..color = AppTokens.warning;

    for (final v in items) {
      final p = polarPoint(c, R, v.az, v.el);
      // 空心圈（直径约 10px），与实心接收点明显区分。
      canvas.drawCircle(p, AppTokens.kSkyNavRingRadius, ring);
    }
  }

  // ---- 导航星「预:」标签：与真实卫星标签共用避让，宁缺不叠 --------------
  void _paintNavLabels(Canvas canvas, Offset c, double R, Size size,
      List<Rect> occupied, List<Rect> markers) {
    final items = navVisible.where((v) => v.el > 0.0).toList()
      ..sort((a, b) => b.el.compareTo(a.el));
    // 只给仰角最高的前 N 颗画标签；其余保留空心圈，避免真机上铺满整张雷达。
    // 标记圈本身也占位，所以近天顶拥挤时逐级外扩锚点（15 → 26 → 38），
    // 放远后补一根细引线指向星点；实在放不下宁可少画一个，也不叠字压圈。
    const radii = <double>[
      AppTokens.kSkyLabelAnchorRadius,
      AppTokens.kSkyLabelAnchorRadius * 1.75,
      AppTokens.kSkyLabelAnchorRadius * 2.55,
      AppTokens.kSkyLabelAnchorRadius * 3.4,
    ];
    const pad = AppTokens.kSkyLabelPad;
    for (final v in items.take(AppTokens.kSkyNavLabelMaxCount)) {
      final p = polarPoint(c, R, v.az, v.el);
      final tp = TextPainter(
        text: TextSpan(
          text: navLabel(v.name),
          style: const TextStyle(
            fontSize: AppTokens.annotationFontSize,
            color: AppTokens.warning,
          ),
        ),
        textDirection: TextDirection.ltr,
      )..layout(maxWidth: AppTokens.kSkyNavLabelMaxWidth);

      Rect? chosen;
      Offset? anchor;
      var bestHits = 1 << 30;
      for (final radius in radii) {
        for (var k = 0; k < 8; k++) {
          final ang = -math.pi / 2 + k * math.pi / 4.0;
          final lp = p + Offset(math.cos(ang), math.sin(ang)) * radius;
          final rect = Rect.fromCenter(
            center: lp,
            width: tp.width + pad * 2,
            height: tp.height + pad * 2,
          );
          if (rect.left < AppTokens.kSkyEdgeInset ||
              rect.right > size.width - AppTokens.kSkyEdgeInset ||
              rect.top < AppTokens.kSkyEdgeInset ||
              rect.bottom > size.height - AppTokens.kSkyEdgeInset) {
            continue;
          }
          if (occupied.any((r) => r.overlaps(rect))) continue;
          var hits = 0;
          for (final m in markers) {
            if (m.overlaps(rect)) hits++;
          }
          if (hits < bestHits) {
            bestHits = hits;
            chosen = rect;
            anchor = lp;
          }
          if (bestHits == 0) break;
        }
        if (bestHits == 0) break;
      }
      if (chosen == null || anchor == null) continue;
      occupied.add(chosen);
      if ((anchor - p).distance > AppTokens.kSkyLeaderMinGap) {
        canvas.drawLine(
          p,
          anchor -
              Offset(tp.width / 2, tp.height / 2) *
                  AppTokens.kSkyLeaderEndFraction,
          Paint()
            ..color = AppTokens.warning.withValues(alpha: 0.35)
            ..strokeWidth = AppTokens.kSkyLeaderStrokeWidth,
        );
      }
      _paintLabelBackground(canvas, chosen);
      tp.paint(canvas, anchor - Offset(tp.width / 2, tp.height / 2));
    }
  }

  /// 标签底衬：遮住穿过文字的空心圈/网格线，避免「标记圈压字」看起来像删除线。
  void _paintLabelBackground(Canvas canvas, Rect rect) {
    canvas.drawRRect(
      RRect.fromRectAndRadius(
        rect,
        const Radius.circular(AppTokens.radiusSmall),
      ),
      Paint()..color = AppTokens.bgMain.withValues(alpha: 0.78),
    );
  }

  // ---- 卫星点 + 避让标签 --------------------------------------------------
  /// 返回已占用的标签矩形，供导航星标签继续避让（真实卫星优先）。
  List<Rect> _paintSatellites(Canvas canvas, Offset c, double R, Size size,
      List<Rect> reserved, List<Rect> markers) {
    // 网格文字先占位；真实卫星标签与导航星标签都在此基础上继续避让。
    final occupied = <Rect>[...reserved];
    final items = visible.where((v) => v.el > 0.0).toList();
    if (items.isEmpty) return occupied;

    // 仰角最高（最接近过顶）者用 accent 高亮。
    SatVisibility? top;
    for (final v in items) {
      if (top == null || v.el > top.el) top = v;
    }

    // 先画点。
    for (final v in items) {
      final p = polarPoint(c, R, v.az, v.el);
      final isSelected = v.name == selectedName;
      final isTop = identical(v, top);
      final color = isSelected
          ? AppTokens.success
          : (isTop ? AppTokens.accent : AppTokens.textPrimary);
      final dot = Paint()..color = color;
      canvas.drawCircle(
          p,
          isSelected || isTop
              ? AppTokens.kSkyDotRadiusHighlight
              : AppTokens.kSkyDotRadius,
          dot);
      if (isTop && !isSelected) {
        canvas.drawCircle(
            p,
            AppTokens.kSkyTopHaloRadius,
            Paint()
              ..color = AppTokens.accent.withValues(alpha: 0.25)
              ..style = PaintingStyle.stroke
              ..strokeWidth = AppTokens.kSkyHaloStrokeWidth);
      }
    }

    // 标签避让：仰角高的优先；8 向试位，重叠/越界则放弃（宁可稀疏不叠字）。
    items.sort((a, b) => b.el.compareTo(a.el));
    const pad = AppTokens.kSkyLabelPad;
    // 只标仰角最高的前 N 颗（选中星必保）；其余保留星点，避免长英文名互叠。
    final labelItems = <SatVisibility>[];
    for (final v in items) {
      if (v.name == selectedName) labelItems.add(v);
    }
    for (final v in items) {
      if (labelItems.length >= AppTokens.kSkySatLabelMaxCount) break;
      if (v.name == selectedName) continue;
      labelItems.add(v);
    }
    for (final v in labelItems) {
      final p = polarPoint(c, R, v.az, v.el);
      final isSelected = v.name == selectedName;
      final tp = TextPainter(
        text: TextSpan(
          text: v.name,
          style: TextStyle(
            fontSize: AppTokens.kSkySatLabelFontSize,
            color: isSelected ? AppTokens.success : AppTokens.textSecondary,
          ),
        ),
        textDirection: TextDirection.ltr,
      )..layout(maxWidth: AppTokens.kSkySatLabelMaxWidth);

      Rect? chosen;
      Offset? anchor;
      var bestHits = 1 << 30;
      // 密集区先近后远（15 → 26 → 38）：压住星点就外扩一圈再试，配细引线。
      const radii = <double>[
        AppTokens.kSkyLabelAnchorRadius,
        AppTokens.kSkyLabelAnchorRadius * 1.75,
        AppTokens.kSkyLabelAnchorRadius * 2.55,
      ];
      for (final radius in radii) {
        for (var k = 0; k < 8; k++) {
          final ang = k * math.pi / 4.0;
          final lp = p + Offset(math.cos(ang), math.sin(ang)) * radius;
          final rect = Rect.fromCenter(
              center: lp, width: tp.width + pad * 2, height: tp.height + pad * 2);
          // 不越出画布。
          if (rect.left < AppTokens.kSkyEdgeInset ||
              rect.right > size.width - AppTokens.kSkyEdgeInset ||
              rect.top < AppTokens.kSkyEdgeInset ||
              rect.bottom > size.height - AppTokens.kSkyEdgeInset) {
            continue;
          }
          // 不与已放置标签重叠。
          if (occupied.any((r) => r.overlaps(rect))) continue;
          // 软避让：优先不压住任何星点/空心圈。
          var hits = 0;
          for (final m in markers) {
            if (m.overlaps(rect)) hits++;
          }
          if (hits < bestHits) {
            bestHits = hits;
            chosen = rect;
            anchor = lp;
          }
          if (bestHits == 0) break;
        }
        if (bestHits == 0) break;
      }
      if (chosen == null || anchor == null) continue;
      occupied.add(chosen);

      // 点与标签距离稍远时画一根细引线。
      if ((anchor - p).distance > AppTokens.kSkyLeaderMinGap) {
        canvas.drawLine(
            p,
            anchor -
                Offset(tp.width / 2, tp.height / 2) *
                    AppTokens.kSkyLeaderEndFraction,
            Paint()
              ..color = AppTokens.textAt(0.25)
              ..strokeWidth = AppTokens.kSkyLeaderStrokeWidth);
      }
      _paintLabelBackground(canvas, chosen);
      tp.paint(canvas, anchor - Offset(tp.width / 2, tp.height / 2));
    }
    return occupied;
  }

  @override
  bool shouldRepaint(covariant _PolarPainter old) =>
      old.selectedName != selectedName ||
      !identical(old.visible, visible) ||
      !identical(old.arcs, arcs) ||
      !identical(old.selectedTrajectory, selectedTrajectory) ||
      !identical(old.navVisible, navVisible) ||
      old.cardinals.toString() != cardinals.toString() ||
      old.navLabel != navLabel;
}
