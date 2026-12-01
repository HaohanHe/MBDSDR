// ============================================================================
// CameraCaptureSheet —— 指天页的相机采集面板（底部弹层）。
// ----------------------------------------------------------------------------
// * 显示当前镜头（平台报告的 lensType + camera name）、倍率、场景；
// * 场景切换会重新挑选后置镜头（长焦/潜望优先平台声明 telephoto 的镜头），
//   并把变焦夹到设备范围；
// * 拍一帧后立刻显示缩略图、本地时刻与时间戳不确定度；
//   「拍摄并上报」只在已配对（lens/eyepiece）时出现。
//
// 诚实边界：Android CameraX 不报告实际物理镜头，界面统一写「光学未确认」，
// 不把数码变焦说成长焦；帧时间戳是应用时钟窗口估计，不是曝光时刻。
// ============================================================================

import 'dart:async';

import 'package:camera/camera.dart';
import 'package:flutter/material.dart';

import '../app/tokens.dart';
import '../camera/camera_capture_service.dart';
import '../camera/camera_scene.dart';
import '../camera/captured_frame.dart';
import '../services/device_gateway_client.dart';

class CameraCaptureSheet extends StatefulWidget {
  const CameraCaptureSheet({
    super.key,
    required this.service,
    required this.onCaptured,
    this.onCaptureAndReport,
    this.reportAvailable = false,
    this.reportDisabledReason,
    this.initialFrame,
    this.initialScene = CameraScene.wide,
  });

  final CameraCaptureService service;

  /// 每次拍到一帧都会回调（无论是否上报）。
  final ValueChanged<CapturedFrame> onCaptured;

  /// 拍到后立即上报「姿态 + 观测帧」；null = 不显示该按钮。
  final Future<void> Function(CapturedFrame frame)? onCaptureAndReport;

  final bool reportAvailable;
  final String? reportDisabledReason;
  final CapturedFrame? initialFrame;
  final CameraScene initialScene;

  @override
  State<CameraCaptureSheet> createState() => _CameraCaptureSheetState();
}

class _CameraCaptureSheetState extends State<CameraCaptureSheet>
    with WidgetsBindingObserver {
  List<CameraDescription> _cameras = const <CameraDescription>[];
  CameraDescription? _camera;
  CameraController? _controller;
  late CameraScene _scene;

  double _minZoom = 1.0;
  double _maxZoom = 1.0;

  /// 界面显示的倍率（滑杆拖动时先乐观更新）。
  double _zoom = 1.0;

  /// 最后一次成功写入控制器的倍率；插件不能回读，这是载荷里的 applied_zoom。
  double _lastAppliedZoom = 1.0;

  bool _starting = true;
  bool _capturing = false;
  bool _reporting = false;
  String? _error;
  String? _note;
  CapturedFrame? _lastFrame;

  /// 打开/切换镜头的代际；异步回来后代际不符就丢弃，避免旧控制器覆盖新状态。
  int _generation = 0;

  @override
  void initState() {
    super.initState();
    WidgetsBinding.instance.addObserver(this);
    _scene = widget.initialScene;
    _lastFrame = widget.initialFrame;
    unawaited(_start());
  }

  @override
  void dispose() {
    WidgetsBinding.instance.removeObserver(this);
    ++_generation;
    final CameraController? controller = _controller;
    _controller = null;
    if (controller != null) unawaited(widget.service.close(controller));
    super.dispose();
  }

  @override
  void didChangeAppLifecycleState(AppLifecycleState state) {
    if (state == AppLifecycleState.inactive ||
        state == AppLifecycleState.paused) {
      _stopCamera();
      return;
    }
    if (state == AppLifecycleState.resumed && _controller == null) {
      unawaited(_start());
    }
  }

  Future<void> _start() async {
    final int gen = ++_generation;
    setState(() {
      _starting = true;
      _error = null;
    });
    try {
      final List<CameraDescription> cameras = await widget.service
          .listBackCameras();
      if (!mounted || gen != _generation) return;
      _cameras = cameras;
      if (cameras.isEmpty) {
        setState(() {
          _starting = false;
          _error = '没有可用的后置摄像头（也可能是相机权限未开启）';
        });
        return;
      }
      final CameraDescription? description = pickBackCamera(cameras, _scene);
      if (description == null) {
        setState(() {
          _starting = false;
          _error = '没有可用的后置摄像头（也可能是相机权限未开启）';
        });
        return;
      }
      await _open(description, gen);
    } on CameraCaptureException catch (e) {
      if (!mounted || gen != _generation) return;
      setState(() {
        _starting = false;
        _error = e.message;
      });
    }
  }

  /// 打开/切换镜头。调用方负责递增 [_generation]。
  Future<void> _open(CameraDescription description, int gen) async {
    final CameraController? old = _controller;
    _controller = null;
    if (old != null) await widget.service.close(old);
    try {
      final CameraController controller = await widget.service.open(
        description,
      );
      if (!mounted || gen != _generation) {
        await widget.service.close(controller);
        return;
      }
      final ({double min, double max}) range =
          await widget.service.readZoomRange(controller);
      if (!mounted || gen != _generation) {
        await widget.service.close(controller);
        return;
      }
      final double target = zoomForScene(
        _scene,
        onTelephotoLens: description.lensType == CameraLensType.telephoto,
        minZoom: range.min,
        maxZoom: range.max,
      );
      // 插件不支持回读；打开后先按设备最小倍率记录，设置成功再改成指令值。
      double applied = range.min;
      try {
        await controller.setZoomLevel(target);
        applied = target.clamp(range.min, range.max).toDouble();
      } on CameraException {
        // 设变焦失败不致命：仍可拍，但界面/载荷保留最小倍率，不冒充成功。
      }
      if (!mounted || gen != _generation) {
        await widget.service.close(controller);
        return;
      }
      setState(() {
        _camera = description;
        _controller = controller;
        _minZoom = range.min;
        _maxZoom = range.max;
        _zoom = applied;
        _lastAppliedZoom = applied;
        _starting = false;
        _error = null;
      });
    } on CameraCaptureException catch (e) {
      if (!mounted || gen != _generation) return;
      setState(() {
        _starting = false;
        _error = e.message;
      });
    }
  }

  void _stopCamera() {
    ++_generation;
    final CameraController? controller = _controller;
    _controller = null;
    if (controller != null) {
      unawaited(widget.service.close(controller));
    }
    if (mounted) {
      setState(() {
        _starting = false;
        _camera = null;
      });
    }
  }

  Future<void> _retry() async {
    await _start();
  }

  Future<void> _selectScene(CameraScene scene) async {
    if (scene == _scene || _starting || _capturing) return;
    final CameraDescription? description = pickBackCamera(_cameras, scene);
    if (description == null) return;
    final bool sameCamera =
        _camera != null &&
        _camera!.name == description.name &&
        _camera!.lensType == description.lensType;
    setState(() => _scene = scene);
    if (!sameCamera) {
      final int gen = ++_generation;
      setState(() {
        _starting = true;
        _error = null;
      });
      await _open(description, gen);
      return;
    }
    final double target = zoomForScene(
      scene,
      onTelephotoLens: description.lensType == CameraLensType.telephoto,
      minZoom: _minZoom,
      maxZoom: _maxZoom,
    );
    await _applyZoom(target);
  }

  Future<void> _applyZoom(double value) async {
    final CameraController? controller = _controller;
    if (controller == null) return;
    final double clamped = value.clamp(_minZoom, _maxZoom).toDouble();
    try {
      await controller.setZoomLevel(clamped);
      if (!mounted) return;
      setState(() {
        _zoom = clamped;
        _lastAppliedZoom = clamped;
      });
    } on CameraException catch (e) {
      if (!mounted) return;
      setState(() {
        // 设置失败就退回最后一次成功的倍率，不让滑杆显示未生效的值。
        _zoom = _lastAppliedZoom;
        _note = '变焦失败：${cameraErrorMessage(e)}';
      });
    }
  }

  Future<void> _capture({required bool report}) async {
    final CameraController? controller = _controller;
    final CameraDescription? description = _camera;
    if (controller == null || description == null || _starting || _capturing) {
      return;
    }
    setState(() {
      _capturing = true;
      _note = null;
    });

    final CapturedFrame frame;
    try {
      frame = await widget.service.captureFrame(
        controller: controller,
        description: description,
        scene: _scene,
        requestedZoom: _zoom,
        appliedZoom: _lastAppliedZoom,
      );
    } on CameraCaptureException catch (e) {
      if (!mounted) return;
      setState(() {
        _capturing = false;
        _note = '失败：${e.message}';
      });
      return;
    } catch (e) {
      if (!mounted) return;
      setState(() {
        _capturing = false;
        _note = '失败：$e';
      });
      return;
    }
    if (!mounted) return;
    setState(() {
      _capturing = false;
      _lastFrame = frame;
      _note = '已拍到一帧 ${frame.widthPx}×${frame.heightPx}（未解算）';
    });
    widget.onCaptured(frame);

    if (!report) return;
    final Future<void> Function(CapturedFrame)? callback =
        widget.onCaptureAndReport;
    if (callback == null) return;
    setState(() => _reporting = true);
    try {
      await callback(frame);
      if (!mounted) return;
      setState(() => _note = '已上传姿态 + 观测帧（解算状态见指天页回执）');
    } catch (e) {
      if (!mounted) return;
      setState(() => _note = '上报失败：${_shortError(e)}');
    } finally {
      if (mounted) setState(() => _reporting = false);
    }
  }

  String _shortError(Object error) {
    if (error is CameraCaptureException) return error.message;
    if (error is DeviceGatewayException) return error.message;
    return '$error';
  }

  bool get _busy => _starting || _capturing || _reporting;

  @override
  Widget build(BuildContext context) {
    return SafeArea(
      key: const Key('camera-capture-sheet'),
      child: SingleChildScrollView(
        padding: const EdgeInsets.all(AppTokens.spacingL),
        child: Column(
          mainAxisSize: MainAxisSize.min,
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: <Widget>[
            Row(
              children: <Widget>[
                const Expanded(
                  child: Text('相机采集', style: AppTokens.appTitle),
                ),
                IconButton(
                  key: const Key('camera-close'),
                  tooltip: '关闭',
                  onPressed: () => Navigator.of(context).maybePop(),
                  icon: const Icon(Icons.close, size: AppTokens.iconSizeInlineLg),
                ),
              ],
            ),
            const SizedBox(height: AppTokens.spacingS),
            Text(
              _lensLine,
              key: const Key('camera-lens-text'),
              style: AppTokens.body.copyWith(color: AppTokens.textPrimary),
            ),
            const SizedBox(height: AppTokens.spacingS),
            Text(
              _zoomLine,
              key: const Key('camera-zoom-text'),
              style: AppTokens.auxiliary,
            ),
            const SizedBox(height: AppTokens.spacingS),
            Text(
              '只在本机取帧并上传；手机不做星点检测/解算，解算状态以上报回执为准。',
              key: const Key('camera-solve-boundary'),
              style: AppTokens.auxiliary.copyWith(color: AppTokens.textSecondary),
            ),
            const SizedBox(height: AppTokens.spacingM),
            _buildPreview(),
            if (_error != null) ...<Widget>[
              const SizedBox(height: AppTokens.spacingM),
              Text(
                _error!,
                key: const Key('camera-error'),
                textAlign: TextAlign.center,
                style: AppTokens.auxiliary.copyWith(color: AppTokens.warning),
              ),
              const SizedBox(height: AppTokens.spacingS),
              OutlinedButton.icon(
                key: const Key('camera-retry'),
                onPressed: _busy ? null : _retry,
                icon: const Icon(Icons.refresh, size: AppTokens.iconSizeInline),
                label: const Text('重试'),
              ),
            ],
            const SizedBox(height: AppTokens.spacingM),
            Wrap(
              spacing: AppTokens.spacingS,
              runSpacing: AppTokens.spacingS,
              children: <Widget>[
                for (final CameraScene scene in CameraScene.values)
                  ChoiceChip(
                    key: Key('camera-scene-${scene.wireName}'),
                    label: Text(scene.label),
                    selected: _scene == scene,
                    selectedColor: AppTokens.selectedFill,
                    backgroundColor: AppTokens.card1,
                    side: const BorderSide(color: AppTokens.cardEdge),
                    labelStyle: AppTokens.auxiliary.copyWith(
                      color: _scene == scene
                          ? AppTokens.selectedText
                          : AppTokens.textSecondary,
                    ),
                    onSelected: (_starting || _capturing)
                        ? null
                        : (_) => _selectScene(scene),
                  ),
              ],
            ),
            const SizedBox(height: AppTokens.spacingM),
            _buildZoomRow(),
            const SizedBox(height: AppTokens.spacingM),
            Row(
              children: <Widget>[
                Expanded(
                  child: OutlinedButton.icon(
                    key: const Key('camera-capture-button'),
                    onPressed: (_busy || _controller == null)
                        ? null
                        : () => _capture(report: false),
                    icon: _capturing
                        ? const SizedBox(
                            width: AppTokens.iconSizeInline,
                            height: AppTokens.iconSizeInline,
                            child: CircularProgressIndicator(strokeWidth: 2),
                          )
                        : const Icon(
                            Icons.photo_camera_outlined,
                            size: AppTokens.iconSizeInline,
                          ),
                    label: Text(_capturing ? '拍摄中…' : '拍一帧'),
                  ),
                ),
                if (widget.onCaptureAndReport != null) ...<Widget>[
                  const SizedBox(width: AppTokens.spacingM),
                  Expanded(
                    child: OutlinedButton.icon(
                      key: const Key('camera-capture-report-button'),
                      onPressed:
                          (_busy ||
                              _controller == null ||
                              !widget.reportAvailable)
                          ? null
                          : () => _capture(report: true),
                      icon: const Icon(
                        Icons.upload_outlined,
                        size: AppTokens.iconSizeInline,
                      ),
                      label: const Text('拍摄并上报'),
                    ),
                  ),
                ],
              ],
            ),
            if (widget.onCaptureAndReport != null &&
                !widget.reportAvailable &&
                widget.reportDisabledReason != null) ...<Widget>[
              const SizedBox(height: AppTokens.spacingS),
              Text(
                '不能上报：${widget.reportDisabledReason}',
                key: const Key('camera-report-reason'),
                textAlign: TextAlign.center,
                style: AppTokens.auxiliary.copyWith(color: AppTokens.warning),
              ),
            ],
            if (_note != null) ...<Widget>[
              const SizedBox(height: AppTokens.spacingS),
              Text(
                _note!,
                key: const Key('camera-note'),
                textAlign: TextAlign.center,
                style: AppTokens.auxiliary.copyWith(
                  color: _note!.startsWith('失败') ||
                          _note!.startsWith('上报失败')
                      ? AppTokens.warning
                      : AppTokens.textPrimary,
                ),
              ),
            ],
            if (_lastFrame != null) ...<Widget>[
              const SizedBox(height: AppTokens.spacingM),
              _buildLastFrame(_lastFrame!),
            ],
          ],
        ),
      ),
    );
  }

  String get _lensLine {
    final CameraDescription? camera = _camera;
    if (camera == null) return '当前镜头：—';
    return '当前镜头：${cameraLensTypeLabel(camera.lensType)}'
        '（${camera.name}）';
  }

  String get _zoomLine {
    final CameraDescription? camera = _camera;
    final bool optical =
        camera != null &&
        opticalZoomConfirmed(
          lensType: camera.lensType,
          scene: _scene,
          appliedZoom: _lastAppliedZoom,
          minZoom: _minZoom,
        );
    return '倍率 ${_zoom.toStringAsFixed(1)}x（指令值，设备 '
        '${_minZoom.toStringAsFixed(1)}–${_maxZoom.toStringAsFixed(1)}x）'
        ' · 场景 ${_scene.label} · ${optical ? '光学确认' : '光学未确认'}';
  }

  Widget _buildPreview() {
    final CameraController? controller = _controller;
    if (controller != null && controller.value.isInitialized) {
      return ClipRRect(
        key: const Key('camera-preview'),
        borderRadius: BorderRadius.circular(AppTokens.radiusCard),
        child: AspectRatio(
          aspectRatio: 4 / 3,
          child: CameraPreview(controller),
        ),
      );
    }
    return Container(
      key: const Key('camera-preview'),
      height: 180,
      decoration: BoxDecoration(
        color: AppTokens.card1,
        borderRadius: BorderRadius.circular(AppTokens.radiusCard),
        border: Border.all(color: AppTokens.cardEdge),
      ),
      child: Center(
        child: _starting
            ? const CircularProgressIndicator(strokeWidth: 2)
            : Text(
                _error ?? '相机未就绪',
                style: AppTokens.auxiliary.copyWith(
                  color: AppTokens.textSecondary,
                ),
              ),
      ),
    );
  }

  Widget _buildZoomRow() {
    final bool canZoom = _controller != null && _maxZoom > _minZoom + 0.001;
    final double value = _zoom.clamp(_minZoom, _maxZoom).toDouble();
    final double step = canZoom
        ? ((_maxZoom - _minZoom) / 20).clamp(0.1, 5.0).toDouble()
        : 0.1;
    return Row(
      children: <Widget>[
        IconButton(
          key: const Key('camera-zoom-out'),
          onPressed: canZoom && !_busy
              ? () => _applyZoom(value - step)
              : null,
          icon: const Icon(Icons.remove, size: AppTokens.iconSizeInlineLg),
        ),
        Expanded(
          child: canZoom
              ? Slider(
                  key: const Key('camera-zoom-slider'),
                  value: value,
                  min: _minZoom,
                  max: _maxZoom,
                  onChanged: _busy
                      ? null
                      : (double next) => setState(() => _zoom = next),
                  onChangeEnd: _busy ? null : _applyZoom,
                )
              : const SizedBox.shrink(),
        ),
        IconButton(
          key: const Key('camera-zoom-in'),
          onPressed: canZoom && !_busy
              ? () => _applyZoom(value + step)
              : null,
          icon: const Icon(Icons.add, size: AppTokens.iconSizeInlineLg),
        ),
        SizedBox(
          width: 56,
          child: Text(
            '${_zoom.toStringAsFixed(1)}x',
            textAlign: TextAlign.right,
            style: AppTokens.auxiliary.copyWith(
              color: AppTokens.textPrimary,
            ),
          ),
        ),
      ],
    );
  }

  Widget _buildLastFrame(CapturedFrame frame) {
    return Container(
      key: const Key('camera-last-frame'),
      padding: const EdgeInsets.all(AppTokens.spacingM),
      decoration: BoxDecoration(
        color: AppTokens.card3,
        borderRadius: BorderRadius.circular(AppTokens.radiusCard),
        border: Border.all(color: AppTokens.cardEdge),
      ),
      child: Row(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: <Widget>[
          ClipRRect(
            borderRadius: BorderRadius.circular(AppTokens.radiusSmall),
            child: Image.memory(
              frame.uploadBytes,
              width: 96,
              height: 72,
              fit: BoxFit.cover,
              gaplessPlayback: true,
            ),
          ),
          const SizedBox(width: AppTokens.spacingM),
          Expanded(
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: <Widget>[
                Text(
                  '${frame.scene.label} · '
                  '${frame.appliedZoom.toStringAsFixed(1)}x · '
                  '${frame.opticalConfirmed ? '光学确认' : '光学未确认'}',
                  style: AppTokens.auxiliary.copyWith(
                    color: AppTokens.textPrimary,
                  ),
                ),
                const SizedBox(height: AppTokens.spacingS),
                Text(
                  '${frame.localTimeText} ±'
                  '${frame.timestampUncertaintyMs.toStringAsFixed(0)} ms',
                  style: AppTokens.auxiliary,
                ),
                const SizedBox(height: AppTokens.spacingS),
                Text(
                  '${frame.widthPx}×${frame.heightPx}'
                  '${frame.downscaled ? '（原图 ${frame.sourceWidthPx}×${frame.sourceHeightPx}）' : ''}',
                  style: AppTokens.auxiliary,
                ),
                if (!frame.localPersisted) ...<Widget>[
                  const SizedBox(height: AppTokens.spacingS),
                  Text(
                    '原图落盘失败：仍使用相机临时路径',
                    style: AppTokens.auxiliary.copyWith(
                      color: AppTokens.warning,
                    ),
                  ),
                ],
              ],
            ),
          ),
        ],
      ),
    );
  }
}
