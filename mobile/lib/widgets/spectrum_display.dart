// 统一频谱显示：频谱轨迹 + 共享频率刻度条 + 瀑布，左右边严格对齐。
//
// 设计目标：桌面级科研仪器质感（对齐 SDR++ / SDRConsole 的克制深色风）。
// 几何（竖屏 Column，全部用 token 间距派生，不写死像素）：
//   频谱 Expanded(flex:1) → 频率条(fixed) → 瀑布 Expanded(flex:1)（1:1，对齐桌面 traceShare_=0.5）
// 每一行 Row：[左 dB gutter 数字] [绘图区] [右 dB gutter 刻度线]，三行 gutter 对齐。
// 无数据时本 widget 不画任何东西（由外层页面给诚实空态）。
//
// 性能：瀑布用原始 RGBA 像素缓冲 + ui.Image 逐帧下移（底部最新帧），
// 颜色由 AppTokens.waterfallColorFor 连续插值（非离散色块）。
//
// token 化审计说明：本文件 CustomPainter 内的 strokeWidth（1 / 1.2 / 1.4）
// 与各处 alpha（0.08–0.85）是画布绘图原语/仪器表面透明度，对齐桌面端
// SDR 画布质感，属于几何绘制常量（与 compass_dial 同类）；文字一律引用
// AppTokens.annotationFontSize，不散落裸字号。
library;

import 'dart:math' as math;
import 'dart:ui' as ui;

import 'package:flutter/foundation.dart' show listEquals;
import 'package:flutter/material.dart';
import 'package:flutter/services.dart';

import '../app/tokens.dart';
import '../dsp/fft_processor.dart';

class SpectrumDisplay extends StatefulWidget {
  /// 最新一帧频谱；为 null 时本 widget 不绘制（外层空态负责提示）。
  final SpectrumFrame? frame;

  /// 当前解调信道带宽（Hz），在频谱中央画一条细竖带。
  final double channelBandwidthHz;

  /// 点按某个 bin 时回调其中心频率（Hz），用于真实改频率。
  final ValueChanged<double>? onTapFrequency;

  /// 余晖档位：把真实历史帧轨迹按 decay^k 渐隐叠加在当前轨迹之下。
  /// off（默认）不叠加，行为与历史一致。
  final SpectrumPersistence persistence;

  /// 余晖清除节拍：值变化即清空历史帧缓存（UI 点「清除余晖」时递增）。
  final int persistenceClearTick;

  /// 固定频率标记（Hz）：在频谱绘图区画细竖线，与 VFO/峰值区分。
  final List<double> fixedMarksHz;

  /// 标记被拖动/微调后回调 (旧Hz → 新Hz)；立即持久化（remove+add）。
  final void Function(double oldHz, double newHz)? onMarkChanged;

  /// 标记被删除（选中 + Del/外部）时回调其 Hz，立即持久化。
  final ValueChanged<double>? onDeleteMark;

  /// 只读测频差游标 A（Hz）。对齐桌面 spectrum_widget 的游标 A/B：
  /// 纯画布叠加测量线，**不调谐、不改 DSP、不持久化**；为空则不画。
  final double? cursorAHz;

  /// 只读测频差游标 B（Hz）。与 [cursorAHz] 同时存在时画 Δf 读数。
  final double? cursorBHz;

  /// 读屏语义：画布用途与操作方式（页面按当前语言注入）。
  final String? semanticLabel;
  final String? semanticHint;

  const SpectrumDisplay({
    super.key,
    required this.frame,
    this.channelBandwidthHz = 12500,
    this.onTapFrequency,
    this.persistence = SpectrumPersistence.off,
    this.persistenceClearTick = 0,
    this.fixedMarksHz = const <double>[],
    this.onMarkChanged,
    this.onDeleteMark,
    this.cursorAHz,
    this.cursorBHz,
    this.semanticLabel,
    this.semanticHint,
  });

  @override
  State<SpectrumDisplay> createState() => _SpectrumDisplayState();
}

class _SpectrumDisplayState extends State<SpectrumDisplay> {
  // 瀑布像素缓冲（RGBA8888）。
  Uint8List? _rgba;
  int _w = 0;
  int _h = 0;
  ui.Image? _image;
  SpectrumFrame? _lastFrame;

  // 余晖：真实历史帧环形缓存（最旧在前，最新历史在后）。
  // 每来一个新帧，把上一帧推入这里；只用于渐隐叠加，绝不造数据。
  final List<SpectrumFrame> _history = <SpectrumFrame>[];

  // 固定标记交互：当前选中标记（Hz）；拖动中的标记用它连续微调。
  double? _selectedMarkHz;
  bool _draggingMark = false;
  final FocusNode _plotFocus = FocusNode();

  /// 绘图区局部 dx → 频率（Hz）。
  double _dxToHz(double dx, Size size, SpectrumFrame frame) {
    final span = frame.sampleRateHz;
    final leftF = frame.centerFreqHz - span / 2;
    return leftF + (dx / size.width).clamp(0.0, 1.0) * span;
  }

  /// 当前缩放粒度（自适应步长），拖动 snap 与键盘微调共用。
  double _currentStep(Size size, SpectrumFrame frame) =>
      adaptiveFreqStepHz(frame.sampleRateHz, size.width);

  /// 在 [touchMin/2] 触达容差内找最近的标记；命中返回其 Hz，否则 null。
  double? _hitMarkHz(double dx, Size size, SpectrumFrame frame) {
    const tol = AppTokens.touchMin / 2.0;
    final span = frame.sampleRateHz;
    final leftF = frame.centerFreqHz - span / 2;
    double bestDx = tol;
    double? best;
    for (final f in widget.fixedMarksHz) {
      final x = (f - leftF) / span * size.width;
      final d = (x - dx).abs();
      if (d <= tol && d < bestDx) {
        bestDx = d;
        best = f;
      }
    }
    return best;
  }

  /// 把选中标记移到 snap 后的新频率；变化即回调持久化。
  void _nudgeSelectedMark(double newHz, Size size, SpectrumFrame frame) {
    final old = _selectedMarkHz;
    if (old == null || widget.onMarkChanged == null) return;
    final step = _currentStep(size, frame);
    final snapped = snapToFreqStep(newHz, step);
    if ((snapped - old).abs() < 1e-6) return;
    setState(() => _selectedMarkHz = snapped);
    widget.onMarkChanged!(old, snapped);
  }

  // gutter / 频率条高度（由 token 间距派生，不写死魔法像素）。
  double get _leftGutterW => AppTokens.spacingL * 3.0;
  double get _rightGutterW => AppTokens.spacingL * 1.5;
  double get _freqStripH => AppTokens.spacingL * 2.4;

  @override
  void didUpdateWidget(covariant SpectrumDisplay oldWidget) {
    super.didUpdateWidget(oldWidget);
    // 清除节拍变化 → 丢弃全部余晖历史。
    if (widget.persistenceClearTick != oldWidget.persistenceClearTick) {
      _history.clear();
    }
    // 余晖从「开」切到「关」→ 立即丢弃历史残影（对齐桌面 setPersistenceMode(0)
    // 清空 persist_ 的语义）；否则 off→on 会把旧残影突然画回来。
    if (oldWidget.persistence.isOn && !widget.persistence.isOn) {
      _history.clear();
    }
    // 选中标记已不在列表（被删除）→ 清空选中态。
    final sel = _selectedMarkHz;
    if (sel != null && !widget.fixedMarksHz
        .any((f) => (f - sel).abs() < 1.0)) {
      _selectedMarkHz = null;
    }
    final f = widget.frame;
    if (f != null && !identical(f, _lastFrame)) {
      final prev = _lastFrame;
      if (prev != null) {
        _history.add(prev);
        const max = AppTokens.persistenceMaxLayers;
        while (_history.length > max) {
          _history.removeAt(0);
        }
      }
      _lastFrame = f;
      _ingestFrame(f);
    }
  }

  @override
  void dispose() {
    _plotFocus.dispose();
    super.dispose();
  }

  void _ingestFrame(SpectrumFrame frame) {
    final rgba = _rgba;
    if (rgba == null || _w == 0 || _h == 0) return;
    // 把已有内容上移一行（丢最旧行），新帧写到底部（最新）。
    final rowBytes = _w * 4;
    rgba.setRange(0, rgba.length - rowBytes, rgba, rowBytes);
    final db = frame.db;
    final n = db.length;
    final rowBase = (_h - 1) * rowBytes;
    for (var x = 0; x < _w; x++) {
      // 列 → bin（居中映射）。
      final bin = (x / _w * n).floor().clamp(0, n - 1);
      final c = AppTokens.waterfallColorFor(db[bin]);
      final o = rowBase + x * 4;
      rgba[o] = (c.r * 255).round();
      rgba[o + 1] = (c.g * 255).round();
      rgba[o + 2] = (c.b * 255).round();
      rgba[o + 3] = 255;
    }
    ui.decodeImageFromPixels(
      Uint8List.fromList(rgba),
      _w,
      _h,
      ui.PixelFormat.rgba8888,
      (img) {
        if (!mounted) return;
        _image?.dispose();
        setState(() => _image = img);
      },
    );
  }

  void _onPlotTapUp(TapUpDetails d, Size size, SpectrumFrame frame) {
    final hit = _hitMarkHz(d.localPosition.dx, size, frame);
    if (hit != null) {
      // 命中标记 → 选中高亮（吃键盘微调），不调 VFO。
      _plotFocus.requestFocus();
      setState(() => _selectedMarkHz = hit);
      return;
    }
    // 未命中标记 → 既有行为：点哪根 bin 就把 VFO 调到哪。
    widget.onTapFrequency?.call(_dxToHz(d.localPosition.dx, size, frame));
  }

  void _onDragStart(DragStartDetails d, Size size, SpectrumFrame frame) {
    final hit = _hitMarkHz(d.localPosition.dx, size, frame);
    if (hit != null) {
      _draggingMark = true;
      _plotFocus.requestFocus();
      setState(() => _selectedMarkHz = hit);
    } else {
      _draggingMark = false;
    }
  }

  void _onDragUpdate(DragUpdateDetails d, Size size, SpectrumFrame frame) {
    if (!_draggingMark) return;
    _nudgeSelectedMark(_dxToHz(d.localPosition.dx, size, frame), size, frame);
  }

  void _stepSelectedMark(double dir, Size size, SpectrumFrame frame) {
    final old = _selectedMarkHz;
    if (old == null || widget.onMarkChanged == null) return;
    final next = old + dir * _currentStep(size, frame);
    setState(() => _selectedMarkHz = next);
    widget.onMarkChanged!(old, next);
  }

  KeyEventResult _handleKey(KeyEvent e, Size size, SpectrumFrame frame) {
    final old = _selectedMarkHz;
    if (old == null || e is! KeyDownEvent) {
      return KeyEventResult.ignored;
    }
    if (e.logicalKey == LogicalKeyboardKey.arrowLeft) {
      _stepSelectedMark(-1, size, frame);
      return KeyEventResult.handled;
    }
    if (e.logicalKey == LogicalKeyboardKey.arrowRight) {
      _stepSelectedMark(1, size, frame);
      return KeyEventResult.handled;
    }
    if (e.logicalKey == LogicalKeyboardKey.delete ||
        e.logicalKey == LogicalKeyboardKey.backspace) {
      widget.onDeleteMark?.call(old);
      setState(() => _selectedMarkHz = null);
      return KeyEventResult.handled;
    }
    return KeyEventResult.ignored;
  }

  @override
  Widget build(BuildContext context) {
    final frame = widget.frame;
    if (frame == null) return const SizedBox.shrink();

    return Column(
      children: [
        // ------------------------------------------------ 频谱轨迹
        Expanded(
          flex: 1,
          child: Row(
            crossAxisAlignment: CrossAxisAlignment.stretch,
            children: [
              SizedBox(
                width: _leftGutterW,
                child: const CustomPaint(painter: _LeftDbGutterPainter()),
              ),
              Expanded(
                child: LayoutBuilder(
                  builder: (context, constraints) {
                    final plotSize = constraints.biggest;
                    return KeyboardListener(
                      focusNode: _plotFocus,
                      onKeyEvent: (e) => _handleKey(e, plotSize, frame),
                      child: Semantics(
                        container: true,
                        label: widget.semanticLabel ?? '频谱图',
                        hint: widget.semanticHint ?? '点击或拖动放置游标与标记',
                        child: GestureDetector(
                          behavior: HitTestBehavior.opaque,
                          onTapUp: (d) => _onPlotTapUp(d, plotSize, frame),
                          onHorizontalDragStart: (d) =>
                              _onDragStart(d, plotSize, frame),
                          onHorizontalDragUpdate: (d) =>
                              _onDragUpdate(d, plotSize, frame),
                          onHorizontalDragEnd: (d) => _draggingMark = false,
                          child: CustomPaint(
                            size: plotSize,
                            painter: _SpectrumPainter(
                              frame: frame,
                              channelBandwidthHz: widget.channelBandwidthHz,
                              history: _history,
                              persistence: widget.persistence,
                              fixedMarksHz: widget.fixedMarksHz,
                              selectedMarkHz: _selectedMarkHz,
                              cursorAHz: widget.cursorAHz,
                              cursorBHz: widget.cursorBHz,
                            ),
                          ),
                        ),
                      ),
                    );
                  },
                ),
              ),
              SizedBox(
                width: _rightGutterW,
                child: const CustomPaint(painter: _RightDbGutterPainter()),
              ),
            ],
          ),
        ),
        // ------------------------------------------------ 频率刻度条
        SizedBox(
          height: _freqStripH,
          child: Row(
            crossAxisAlignment: CrossAxisAlignment.stretch,
            children: [
              SizedBox(width: _leftGutterW),
              Expanded(
                child: CustomPaint(
                  painter: _FreqStripPainter(frame: frame),
                ),
              ),
              SizedBox(width: _rightGutterW),
            ],
          ),
        ),
        // ------------------------------------------------ 瀑布
        Expanded(
          flex: 1,
          child: Row(
            crossAxisAlignment: CrossAxisAlignment.stretch,
            children: [
              SizedBox(width: _leftGutterW),
              Expanded(
                child: LayoutBuilder(
                  builder: (context, constraints) {
                    _ensureBuffer(constraints.biggest);
                    return CustomPaint(
                      size: constraints.biggest,
                      painter: _WaterfallPainter(
                        image: _image,
                        frame: frame,
                        channelBandwidthHz: widget.channelBandwidthHz,
                      ),
                    );
                  },
                ),
              ),
              SizedBox(width: _rightGutterW),
            ],
          ),
        ),
      ],
    );
  }

  void _ensureBuffer(Size size) {
    final dpr = View.of(context).devicePixelRatio;
    final w = (size.width * dpr).round().clamp(1, 4096);
    final h = (size.height * dpr).round().clamp(1, 256);
    if (w == _w && h == _h && _rgba != null) return;
    _w = w;
    _h = h;
    _image?.dispose();
    _image = null;
    _rgba = Uint8List(w * h * 4); // 默认黑底。
  }
}

/// dB → 绘图区纵向坐标（顶部=0 dB，底部=lower）。
double _dbToY(double db, double plotH) {
  const lower = AppTokens.dbLowerDefault;
  const upper = AppTokens.dbUpperDefault;
  final c = db.clamp(lower, upper);
  return (1 - (c - lower) / (upper - lower)) * plotH;
}

/// 余晖第 age 层（age=1 为最新历史帧，越大越旧）的叠加 alpha。
/// off 档或非法 age 返回 0。纯函数，便于注入帧序列断言渐隐行为。
double persistenceLayerAlpha(SpectrumPersistence mode, int age) {
  if (!mode.isOn || age < 1) return 0;
  return AppTokens.persistenceBaseAlpha *
      math.pow(mode.decay, age).toDouble();
}

/// 频率刻度自适应候选步长（Hz，从小到大）。频率刻度条与固定标记拖动/键盘
/// 微调共用同一「当前缩放粒度」，保证标记对齐网格、步长可复算。
const List<double> kFreqStepCandidatesHz = <double>[
  1e5,
  2.5e5,
  5e5,
  1e6,
  2e6,
  5e6,
  1e7,
];

/// 给定扫宽与绘图宽度，选出相邻刻度间距 >= [minTickGapPx] 的最细步长（Hz）。
/// 固定标记拖动 snap 与键盘 ←/→ 微调均取此值，实现「步进取当前缩放粒度」。
double adaptiveFreqStepHz(double spanHz, double plotWidthPx,
    {double minTickGapPx = 64.0}) {
  for (final s in kFreqStepCandidatesHz) {
    if (s / spanHz * plotWidthPx >= minTickGapPx) return s;
  }
  return kFreqStepCandidatesHz.last;
}

/// 把频率 snap 到最近的步长整数倍。
double snapToFreqStep(double hz, double stepHz) =>
    stepHz <= 0 ? hz : (hz / stepHz).round() * stepHz;

/// 只读测频差：把 |ΔHz| 格式化为克制的人读串（Hz/kHz/MHz 自动选档）。
/// 纯函数，便于 widget 测试断言；不参与任何调谐。
String formatCursorDiff(double deltaHz) {
  final d = deltaHz.abs();
  if (d >= 1e6) return '${(d / 1e6).toStringAsFixed(3)} MHz';
  if (d >= 1e3) return '${(d / 1e3).toStringAsFixed(2)} kHz';
  return '${d.toStringAsFixed(0)} Hz';
}

/// bin 中心频率 → 逻辑绘图 x（bin-center 映射）。
///
/// 与瀑布逐列写入（_ingestFrame 的 `bin=(x/_w*n).floor()`）共用同一映射：瀑布把
/// 设备列 x_dpr 染成 bin=floor(x_dpr*n/_w)，bin i 占据列区间中心 x_dpr=(i+0.5)*_w/n，
/// 折成逻辑坐标即 (i+0.5)/n*plotWidth。trace 逐 bin 取点到同一 x，dpr 高屏下不再
/// 横向错位（旧 500 点重采样 + 三点平滑会把峰尖横向模糊 ~3px）。暴露为纯函数以便
/// widget test 断言 trace 与瀑布 x 对齐。
double binCentreX(int bin, int n, double plotWidth) =>
    (bin + 0.5) / n * plotWidth;

/// 信道带宽阴影带的左右逻辑 x（trace 与瀑布共用同一公式，保证双画严格对齐）。
({double l, double r}) bandBandEdges({
  required double channelBandwidthHz,
  required double binWidthHz,
  required int n,
  required double plotWidth,
}) {
  final halfBins = ((channelBandwidthHz / 2) / binWidthHz).round();
  final centerBin = n ~/ 2;
  return (
    l: (centerBin - halfBins) / n * plotWidth,
    r: (centerBin + halfBins) / n * plotWidth,
  );
}

/// 由一帧 db 构建频谱轨迹描边 Path 与填充 Path。
/// 逐 bin 取点，x 用 binCentreX（与瀑布同一 bin-center 映射）；不再做 500 点重采样
/// 或三点平滑。当前帧与余晖历史帧共用同一函数，几何一致。
({Path trace, Path fill}) _buildTrace(SpectrumFrame frame, Size size) {
  final db = frame.db;
  final n = db.length;
  final trace = Path()..moveTo(0, _dbToY(db.first, size.height));
  final fill = Path()..moveTo(0, size.height);
  for (var i = 0; i < n; i++) {
    final x = binCentreX(i, n, size.width);
    final y = _dbToY(db[i], size.height);
    trace.lineTo(x, y);
    fill.lineTo(x, y);
  }
  fill
    ..lineTo(size.width, size.height)
    ..close();
  return (trace: trace, fill: fill);
}

/// 左侧 dB gutter：每 dbGridStep 一条网格标签（mono、右对齐、淡）。
class _LeftDbGutterPainter extends CustomPainter {
  const _LeftDbGutterPainter();

  @override
  void paint(Canvas canvas, Size size) {
    const lower = AppTokens.dbLowerDefault;
    const upper = AppTokens.dbUpperDefault;
    const step = AppTokens.dbGridStep;
    final tp = TextPainter(
      textDirection: TextDirection.ltr,
      textAlign: TextAlign.right,
    );
    for (var db = lower; db <= upper + 0.01; db += step) {
      final y = _dbToY(db, size.height);
      tp.text = TextSpan(
        text: '${db.toInt()}',
        style: AppTokens.mono.copyWith(
          fontSize: AppTokens.annotationFontSize,
          color: AppTokens.textSecondary,
        ),
      );
      tp.layout();
      final ly = y.clamp(tp.height / 2, size.height - tp.height / 2);
      tp.paint(canvas, Offset(size.width - tp.width - 3, ly - tp.height / 2));
    }
  }

  @override
  bool shouldRepaint(covariant _LeftDbGutterPainter oldDelegate) => false;
}

/// 右侧 dB gutter：只画短刻度线（与网格对齐），不重复数字，避免与曲线打架。
class _RightDbGutterPainter extends CustomPainter {
  const _RightDbGutterPainter();

  @override
  void paint(Canvas canvas, Size size) {
    const lower = AppTokens.dbLowerDefault;
    const upper = AppTokens.dbUpperDefault;
    const step = AppTokens.dbGridStep;
    final paint = Paint()
      ..color = AppTokens.textAt(AppTokens.textAlphaFaint)
      ..strokeWidth = 1;
    for (var db = lower; db <= upper + 0.01; db += step) {
      final y = _dbToY(db, size.height);
      canvas.drawLine(Offset(size.width - 5, y), Offset(size.width, y), paint);
    }
  }

  @override
  bool shouldRepaint(covariant _RightDbGutterPainter oldDelegate) => false;
}

/// 频谱轨迹：背景 + dB 网格 + 固定标记竖线 + 余晖历史轨迹 + 中央信道带宽竖带
/// + 平滑轨迹 + VFO 竖线 + BW 角标。
class _SpectrumPainter extends CustomPainter {
  final SpectrumFrame frame;
  final double channelBandwidthHz;

  /// 真实历史帧（最旧→最新），仅在 persistence.isOn 时渐隐叠加。
  final List<SpectrumFrame> history;

  /// 余晖档位（衰减系数取自 AppTokens 具名常量）。
  final SpectrumPersistence persistence;

  /// 固定频率标记（Hz），琥珀虚线竖线。
  final List<double> fixedMarksHz;

  /// 当前选中的标记（Hz）：实线高亮 + 顶部手柄，与普通虚线/ VFO/峰值区分。
  final double? selectedMarkHz;

  /// 只读测频差游标 A/B（Hz）。纯叠加，不调谐不改 DSP。
  final double? cursorAHz;
  final double? cursorBHz;

  _SpectrumPainter({
    required this.frame,
    required this.channelBandwidthHz,
    this.history = const <SpectrumFrame>[],
    this.persistence = SpectrumPersistence.off,
    this.fixedMarksHz = const <double>[],
    this.selectedMarkHz,
    this.cursorAHz,
    this.cursorBHz,
  });

  @override
  void paint(Canvas canvas, Size size) {
    // 背景。
    canvas.drawRect(
      Offset.zero & size,
      Paint()..color = AppTokens.spectrumBg,
    );

    const lower = AppTokens.dbLowerDefault;
    const upper = AppTokens.dbUpperDefault;
    const step = AppTokens.dbGridStep;

    // 横向 dB 网格线。
    final grid = Paint()
      ..color = AppTokens.textAt(0.08)
      ..strokeWidth = 1;
    for (var db = lower; db <= upper + 0.01; db += step) {
      final y = _dbToY(db, size.height);
      canvas.drawLine(Offset(0, y), Offset(size.width, y), grid);
    }
    // 中央纵向参考线（弱）。
    canvas.drawLine(
      Offset(size.width / 2, 0),
      Offset(size.width / 2, size.height),
      grid,
    );

    // ---- 固定频率标记（仅落在当前扫宽内才画）----
    // 三层视觉：普通=琥珀细虚线；选中=琥珀实线+顶部手柄（高亮）；
    // VFO=accentHover 中央实线+三角（中性参考色），峰值=traceColor 亮蓝三角，刻意用色/线型区分。
    {
      final span = frame.sampleRateHz;
      final leftF = frame.centerFreqHz - span / 2;
      for (final f in fixedMarksHz) {
        final x = (f - leftF) / span * size.width;
        if (x < 0 || x > size.width) continue;
        final selected =
            selectedMarkHz != null && (f - selectedMarkHz!).abs() < 1.0;
        if (selected) {
          // 选中：实线 + 顶部小手柄，触达/视觉都更重。
          canvas.drawLine(
            Offset(x, 0),
            Offset(x, size.height),
            Paint()
              ..color = AppTokens.warning
              ..strokeWidth = 1.6,
          );
          final handle = Path()
            ..moveTo(x - 4, 0)
            ..lineTo(x + 4, 0)
            ..lineTo(x, 7)
            ..close();
          canvas.drawPath(handle, Paint()..color = AppTokens.warning);
        } else {
          const dashW = 4.0;
          const gapW = 3.0;
          final mark = Paint()
            ..color = AppTokens.warning.withValues(alpha: 0.55)
            ..strokeWidth = 1;
          for (var dy = 0.0; dy < size.height; dy += dashW + gapW) {
            canvas.drawLine(
              Offset(x, dy),
              Offset(x, (dy + dashW).clamp(0.0, size.height)),
              mark,
            );
          }
        }
      }
    }

    // ---- 只读测频差游标 A/B（对齐桌面 spectrum_widget：纯叠加测量线，不调谐）----
    // A=绿(success)、B=品红(与琥珀固定标记/蓝色 VFO 刻意区分)；落在当前扫宽内才画。
    {
      final span = frame.sampleRateHz;
      final leftF = frame.centerFreqHz - span / 2;
      double? ax;
      double? bx;
      double xFor(double f) => (f - leftF) / span * size.width;
      final a = cursorAHz;
      final b = cursorBHz;
      if (a != null) {
        final x = xFor(a);
        if (x >= 0 && x <= size.width) {
          ax = x;
          canvas.drawLine(Offset(x, 0), Offset(x, size.height),
              Paint()..color = AppTokens.success..strokeWidth = 1.2);
        }
      }
      if (b != null) {
        final x = xFor(b);
        if (x >= 0 && x <= size.width) {
          bx = x;
          canvas.drawLine(Offset(x, 0), Offset(x, size.height),
              Paint()..color = AppTokens.caliperB..strokeWidth = 1.2);
        }
      }
      // 顶部 A / B 标签。
      final labelTp = TextPainter(textDirection: TextDirection.ltr);
      if (ax != null) {
        labelTp.text = TextSpan(
          text: 'A',
          style: AppTokens.mono.copyWith(
            fontSize: AppTokens.annotationFontSize,
            color: AppTokens.success,
            fontWeight: AppTokens.weightMedium,
          ),
        );
        labelTp.layout();
        labelTp.paint(
            canvas, Offset((ax - labelTp.width / 2).clamp(0.0, size.width - labelTp.width), 8));
      }
      if (bx != null) {
        labelTp.text = TextSpan(
          text: 'B',
          style: AppTokens.mono.copyWith(
            fontSize: AppTokens.annotationFontSize,
            color: AppTokens.caliperB,
            fontWeight: AppTokens.weightMedium,
          ),
        );
        labelTp.layout();
        labelTp.paint(
            canvas, Offset((bx - labelTp.width / 2).clamp(0.0, size.width - labelTp.width), 8));
      }
      // 两游标都落在视内 → 中央上方画 Δf 读数盒（只读测量，不改频率）。
      if (ax != null && bx != null && a != null && b != null) {
        final diffTp = TextPainter(textDirection: TextDirection.ltr)
          ..text = TextSpan(
            text: 'Δ ${formatCursorDiff(a - b)}',
            style: AppTokens.mono.copyWith(
              fontSize: AppTokens.annotationFontSize,
              color: AppTokens.textPrimary,
              fontWeight: AppTokens.weightMedium,
            ),
          )
          ..layout();
        const padX = AppTokens.spacingS;
        const padY = AppTokens.spacingS;
        final boxW = diffTp.width + padX * 2;
        final boxH = diffTp.height + padY * 2;
        final boxRect = RRect.fromRectAndRadius(
          Rect.fromLTWH(size.width / 2 - boxW / 2, 4, boxW, boxH),
          const Radius.circular(AppTokens.radiusSmall),
        );
        canvas.drawRRect(boxRect, Paint()..color = AppTokens.bgBar.withValues(alpha: 0.9));
        canvas.drawRRect(
          boxRect,
          Paint()
            ..color = AppTokens.cardEdge
            ..style = PaintingStyle.stroke
            ..strokeWidth = 1,
        );
        diffTp.paint(canvas, Offset(size.width / 2 - diffTp.width / 2, 4 + padY));
      }
    }

    // ---- 余晖：真实历史帧轨迹渐隐叠加（off 档跳过；几何不一致帧不叠加）----
    if (persistence.isOn) {
      final m = history.length;
      final curN = frame.db.length;
      for (var i = 0; i < m; i++) {
        final hf = history[i];
        if (hf.db.length != curN) continue;
        final age = m - i; // 最新历史 = 1，最旧 = m
        final alpha = persistenceLayerAlpha(persistence, age);
        if (alpha < 0.02) continue;
        final t = _buildTrace(hf, size);
        canvas.drawPath(
          t.trace,
          Paint()
            ..color = AppTokens.traceColor.withValues(alpha: alpha)
            ..style = PaintingStyle.stroke
            ..strokeWidth = 1.2
            ..isAntiAlias = true,
        );
      }
    }

    final db = frame.db;
    final n = db.length;
    double yFor(double v) => _dbToY(v, size.height);

    // ---- 真实测量（全部由本帧 db 直接计算；frame 为 null 时本 painter 不运行）----
    // 峰值 = 全局最大 bin；噪声底 = db 中位数（稳健估计，不随单根尖峰偏移）；
    // SNR = 峰值 dBFS − 噪声底。无独立测量数据源时，这些就是最诚实的呈现。
    var peakBin = 0;
    var peakDb = db[0];
    for (var i = 1; i < n; i++) {
      if (db[i] > peakDb) {
        peakDb = db[i];
        peakBin = i;
      }
    }
    final sorted = db.toList()..sort();
    final noiseFloor = sorted[n ~/ 2];
    final snr = peakDb - noiseFloor;
    final peakX = peakBin / (n - 1) * size.width;
    final peakY = yFor(peakDb);

    // 解调信道带宽竖带（居中 ±bw/2）。与瀑布共用 bandBandEdges 同一公式。
    final band = bandBandEdges(
      channelBandwidthHz: channelBandwidthHz,
      binWidthHz: frame.binWidthHz,
      n: n,
      plotWidth: size.width,
    );
    canvas.drawRect(
      Rect.fromLTRB(band.l, 0, band.r, size.height),
      Paint()..color = AppTokens.traceColor.withValues(alpha: 0.08),
    );

    // ---- 当前帧轨迹（与余晖历史帧共用 _buildTrace，几何一致）----
    final tracePaths = _buildTrace(frame, size);
    final trace = tracePaths.trace;
    final fill = tracePaths.fill;

    canvas.drawPath(
      fill,
      Paint()..color = AppTokens.traceColor.withValues(alpha: 0.10),
    );
    canvas.drawPath(
      trace,
      Paint()
        ..color = AppTokens.traceColor
        ..style = PaintingStyle.stroke
        ..strokeWidth = 1.4
        ..isAntiAlias = true,
    );

    // VFO 光标线（中央，清晰 accent）。
    final vfo = Paint()
      ..color = AppTokens.accentHover
      ..strokeWidth = 1;
    canvas.drawLine(
      Offset(size.width / 2, 0),
      Offset(size.width / 2, size.height),
      vfo,
    );
    // 顶部小三角 VFO 标记。
    final tri = Path()
      ..moveTo(size.width / 2 - 4, 0)
      ..lineTo(size.width / 2 + 4, 0)
      ..lineTo(size.width / 2, 6)
      ..close();
    canvas.drawPath(tri, Paint()..color = AppTokens.accentHover);

    // 右上角带宽角标（mono、淡）。
    final tp = TextPainter(textDirection: TextDirection.ltr);
    tp.text = TextSpan(
      text: 'BW ${(frame.sampleRateHz / 1e6).toStringAsFixed(3)}M',
      style: AppTokens.mono.copyWith(
        fontSize: AppTokens.annotationFontSize,
        color: AppTokens.textAt(0.65),
      ),
    );
    tp.layout();
    tp.paint(canvas, Offset(size.width - tp.width - 6, 4));

    // ------------------------------------------------ 噪声底线（暖琥珀虚线 + NF 标注）
    final nfY = yFor(noiseFloor);
    final nfPaint = Paint()
      ..color = AppTokens.warning.withValues(alpha: 0.32)
      ..strokeWidth = 1;
    const dashW = 5.0;
    const gapW = 4.0;
    for (var dx = 0.0; dx < size.width; dx += dashW + gapW) {
      canvas.drawLine(
        Offset(dx, nfY),
        Offset((dx + dashW).clamp(0.0, size.width), nfY),
        nfPaint,
      );
    }
    final nfTp = TextPainter(textDirection: TextDirection.ltr)
      ..text = TextSpan(
        text: 'NF ${noiseFloor.toStringAsFixed(0)}',
        style: AppTokens.mono.copyWith(
          fontSize: AppTokens.annotationFontSize,
          color: AppTokens.warning.withValues(alpha: 0.7),
        ),
      )
      ..layout();
    nfTp.paint(
      canvas,
      Offset(size.width - nfTp.width - 4, (nfY - nfTp.height - 2).clamp(4.0, size.height - nfTp.height - 2)),
    );

    // ------------------------------------------------ 峰值三角标注（accent，指到峰值顶点）
    const triHalf = 5.0;
    final peakTri = Path()
      ..moveTo(peakX - triHalf, peakY - triHalf * 2)
      ..lineTo(peakX + triHalf, peakY - triHalf * 2)
      ..lineTo(peakX, peakY - 2)
      ..close();
    canvas.drawPath(
      peakTri,
      Paint()..color = AppTokens.traceColor.withValues(alpha: 0.85),
    );

    // ------------------------------------------------ 测量读数盒（深底 + 细边，两行小字）
    final peakMHz = frame.binToHz(peakBin) / 1e6;
    final boxTp = TextPainter(
      textDirection: TextDirection.ltr,
      textAlign: TextAlign.left,
    )..text = TextSpan(
      children: [
        TextSpan(
          text: 'PK ${peakMHz.toStringAsFixed(3)} MHz',
          style: AppTokens.mono.copyWith(
            fontSize: AppTokens.annotationFontSize,
            color: AppTokens.textPrimary,
            fontWeight: AppTokens.weightMedium,
          ),
        ),
        const TextSpan(text: '\n'),
        TextSpan(
          text: '${peakDb.toStringAsFixed(0)} dBFS · SNR ${snr.toStringAsFixed(0)} dB',
          style: AppTokens.mono.copyWith(
            fontSize: AppTokens.annotationFontSize,
            color: AppTokens.textSecondary,
          ),
        ),
      ],
    )..layout();
    const boxPadX = AppTokens.spacingS;
    const boxPadY = AppTokens.spacingS;
    final boxRect = RRect.fromRectAndRadius(
      Rect.fromLTWH(
        4,
        4,
        boxTp.width + boxPadX * 2,
        boxTp.height + boxPadY * 2,
      ),
      const Radius.circular(AppTokens.radiusSmall),
    );
    canvas.drawRRect(
      boxRect,
      Paint()..color = AppTokens.bgBar.withValues(alpha: 0.85),
    );
    canvas.drawRRect(
      boxRect,
      Paint()
        ..color = AppTokens.cardEdge
        ..style = PaintingStyle.stroke
        ..strokeWidth = 1,
    );
    boxTp.paint(canvas, const Offset(4 + boxPadX, 4 + boxPadY));
  }

  @override
  bool shouldRepaint(covariant _SpectrumPainter oldDelegate) =>
      !identical(oldDelegate.frame, frame) ||
      oldDelegate.channelBandwidthHz != channelBandwidthHz ||
      oldDelegate.persistence != persistence ||
      oldDelegate.history.length != history.length ||
      oldDelegate.selectedMarkHz != selectedMarkHz ||
      oldDelegate.cursorAHz != cursorAHz ||
      oldDelegate.cursorBHz != cursorBHz ||
      !listEquals(oldDelegate.fixedMarksHz, fixedMarksHz);
}

/// 频率刻度条：按可用宽度自适应选步长（100k/250k/500k/1M/2M/5M/10M），
/// 标签不重叠、不裁切；中央 VFO 中心频率高亮。
class _FreqStripPainter extends CustomPainter {
  final SpectrumFrame frame;
  _FreqStripPainter({required this.frame});

  // (步长 Hz, MHz 小数位) —— 从小到大，选第一个能放下的步长。
  static const List<(double, int)> _steps = [
    (1e5, 2),
    (2.5e5, 2),
    (5e5, 2),
    (1e6, 1),
    (2e6, 1),
    (5e6, 0),
    (1e7, 0),
  ];

  @override
  void paint(Canvas canvas, Size size) {
    canvas.drawRect(
      Offset.zero & size,
      Paint()..color = AppTokens.spectrumBg,
    );
    final span = frame.sampleRateHz;
    final center = frame.centerFreqHz;
    final left = center - span / 2;
    final right = center + span / 2;
    double xFor(double f) => (f - left) / span * size.width;

    // 选步长：相邻刻度间距 >= minGap，标签才不重叠。
    const minGap = 64.0;
    var step = _steps.last.$1;
    var decimals = _steps.last.$2;
    for (final s in _steps) {
      if (s.$1 / span * size.width >= minGap) {
        step = s.$1;
        decimals = s.$2;
        break;
      }
    }

    final edge = Paint()
      ..color = AppTokens.divider
      ..strokeWidth = 1;
    // 顶部分隔线（克制 1px 半透明白，不靠描边分界）。
    canvas.drawLine(const Offset(0, 0), Offset(size.width, 0), edge);

    final tp = TextPainter(textDirection: TextDirection.ltr);

    // 普通网格刻度。刻度统一挂条底（与桌面 spectrum_display 一致，条下即瀑布）。
    var tickF = (left / step).ceil() * step;
    while (tickF <= right + 1) {
      final x = xFor(tickF);
      canvas.drawLine(Offset(x, size.height), Offset(x, size.height - 6), edge);
      tp.text = TextSpan(
        text: (tickF / 1e6).toStringAsFixed(decimals),
        style: AppTokens.mono.copyWith(
          fontSize: AppTokens.annotationFontSize,
          color: AppTokens.textAt(0.60),
        ),
      );
      tp.layout();
      var lx = x - tp.width / 2;
      lx = lx.clamp(0.0, size.width - tp.width); // 不裁切边缘标签
      tp.paint(canvas, Offset(lx, size.height * 0.30));
      tickF += step;
    }

    // VFO 中心频率高亮刻度（中央，长线挂底）。
    final cx = size.width / 2;
    canvas.drawLine(
      Offset(cx, size.height),
      Offset(cx, size.height - 10),
      Paint()
        ..color = AppTokens.accent
        ..strokeWidth = 1.2,
    );
    tp.text = TextSpan(
      text: (center / 1e6).toStringAsFixed(decimals),
      style: AppTokens.mono.copyWith(
        fontSize: AppTokens.annotationFontSize,
        color: AppTokens.accent,
        fontWeight: AppTokens.weightMedium,
      ),
    );
    tp.layout();
    var clx = cx - tp.width / 2;
    clx = clx.clamp(0.0, size.width - tp.width);
    tp.paint(canvas, Offset(clx, size.height * 0.30));
  }

  @override
  bool shouldRepaint(covariant _FreqStripPainter oldDelegate) =>
      !identical(oldDelegate.frame, frame);
}

/// 瀑布：把累积的 RGBA 像素缓冲画成一张逐帧下移的连续色带图。
/// 与上方轨迹同一 x 域，故按同一 bandBandEdges 公式把 BW 阴影带 + 中心 VFO 线
/// 双画在瀑布上（对齐桌面 VFO box 在 trace 与 falls 各 fillRect 一遍）。
class _WaterfallPainter extends CustomPainter {
  final ui.Image? image;
  final SpectrumFrame? frame;
  final double channelBandwidthHz;
  _WaterfallPainter({
    required this.image,
    this.frame,
    this.channelBandwidthHz = 12500,
  });

  @override
  void paint(Canvas canvas, Size size) {
    canvas.drawRect(
      Offset.zero & size,
      Paint()..color = AppTokens.spectrumBg,
    );
    final img = image;
    if (img != null) {
      canvas.drawImageRect(
        img,
        Rect.fromLTWH(0, 0, img.width.toDouble(), img.height.toDouble()),
        Offset.zero & size,
        Paint()..filterQuality = FilterQuality.low,
      );
    }
    // BW 阴影带 + 中心 VFO 线（与轨迹同一组公式，x 域一致）。
    final f = frame;
    if (f != null) {
      final band = bandBandEdges(
        channelBandwidthHz: channelBandwidthHz,
        binWidthHz: f.binWidthHz,
        n: f.db.length,
        plotWidth: size.width,
      );
      canvas.drawRect(
        Rect.fromLTRB(band.l, 0, band.r, size.height),
        Paint()..color = AppTokens.traceColor.withValues(alpha: 0.08),
      );
      canvas.drawLine(
        Offset(size.width / 2, 0),
        Offset(size.width / 2, size.height),
        Paint()..color = AppTokens.textAt(0.12),
      );
    }
  }

  @override
  bool shouldRepaint(covariant _WaterfallPainter oldDelegate) =>
      !identical(oldDelegate.image, image) ||
      !identical(oldDelegate.frame, frame) ||
      oldDelegate.channelBandwidthHz != channelBandwidthHz;
}
