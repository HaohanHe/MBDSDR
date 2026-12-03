// SPDX-License-Identifier: MIT
//
// 独立桥接控制台入口（不并入主界面，避免与主 UI 改造互相踩文件）：
//   flutter run -t lib/bridge/bridge_main.dart
//
// 复用主应用的设置/姿态/网关上报服务；额外提供“拍照并上传”按钮。
// 这是真机联调窗口，文案保持中文诊断口径。

import 'dart:async';

import 'package:flutter/material.dart';
import 'package:shared_preferences/shared_preferences.dart';

import '../app/theme.dart';
import '../services/camera_capture.dart';
import '../services/device_gateway_client.dart';
import '../services/orientation_service.dart';
import '../services/sensor_gateway_service.dart';
import '../services/settings_service.dart';

Future<void> main() async {
  WidgetsFlutterBinding.ensureInitialized();
  final SharedPreferences prefs = await SharedPreferences.getInstance();
  final SettingsService settings = SettingsService(
    kv: SharedPreferencesKvStore(prefs),
    secure: FlutterSecureStorageStore(),
  );
  await settings.load();
  final OrientationService orientation = ImuOrientationService();
  final SensorGatewayService sensorGateway = SensorGatewayService(
    settings: settings,
    orientation: orientation,
  );
  runApp(
    BridgeConsoleApp(
      settings: settings,
      orientation: orientation,
      sensorGateway: sensorGateway,
    ),
  );
}

class BridgeConsoleApp extends StatelessWidget {
  const BridgeConsoleApp({
    super.key,
    required this.settings,
    required this.orientation,
    required this.sensorGateway,
  });

  final SettingsService settings;
  final OrientationService orientation;
  final SensorGatewayService sensorGateway;

  @override
  Widget build(BuildContext context) {
    return MaterialApp(
      title: 'MBDSDR 手机桥接',
      debugShowCheckedModeBanner: false,
      theme: AppTheme.data,
      home: BridgeConsolePage(
        settings: settings,
        orientation: orientation,
        sensorGateway: sensorGateway,
      ),
    );
  }
}

class BridgeConsolePage extends StatefulWidget {
  const BridgeConsolePage({
    super.key,
    required this.settings,
    required this.orientation,
    required this.sensorGateway,
  });

  final SettingsService settings;
  final OrientationService orientation;
  final SensorGatewayService sensorGateway;

  @override
  State<BridgeConsolePage> createState() => _BridgeConsolePageState();
}

class _BridgeConsolePageState extends State<BridgeConsolePage> {
  late final TextEditingController _urlController;
  late final TextEditingController _codeController;
  final CameraCaptureService _camera = const CameraCaptureService();
  bool _pairing = false;
  bool _capturing = false;
  String? _message;

  @override
  void initState() {
    super.initState();
    _urlController = TextEditingController(
      text: widget.settings.deviceGatewayBaseUrl,
    );
    _codeController = TextEditingController();
    widget.sensorGateway.start();
  }

  @override
  void dispose() {
    _urlController.dispose();
    _codeController.dispose();
    widget.sensorGateway.dispose();
    widget.orientation.dispose();
    super.dispose();
  }

  void _applyUrl(String value) {
    widget.settings.deviceGatewayBaseUrl = value;
  }

  Future<void> _pair() async {
    if (_pairing) return;
    setState(() {
      _pairing = true;
      _message = null;
    });
    _applyUrl(_urlController.text);
    await widget.sensorGateway.pair(_codeController.text);
    if (!mounted) return;
    setState(() {
      _pairing = false;
      _message = widget.sensorGateway.error ??
          (widget.sensorGateway.isPaired ? '配对成功' : '未配对');
    });
  }

  Future<void> _captureAndUpload() async {
    if (_capturing) return;
    final String token = widget.settings.deviceGatewayToken;
    final String base = widget.settings.deviceGatewayBaseUrl.trim();
    if (token.isEmpty || base.isEmpty) {
      setState(() => _message = '先填写电脑网关地址并完成配对');
      return;
    }
    setState(() {
      _capturing = true;
      _message = '正在打开系统相机…';
    });
    try {
      final Map<String, Object?> capture =
          await _camera.capture(maxDimension: 1600, jpegQuality: 85);
      if (!mounted) return;
      setState(() => _message = '正在上传图像…');
      final DeviceGatewayClient client = DeviceGatewayClient(baseUrl: base);
      final Map<String, Object?> result = await client.sendCapture(
        capture,
        token: token,
        timeout: const Duration(seconds: 30),
      );
      if (!mounted) return;
      setState(() {
        _message = '已上传 ${result['frame_id']}（'
            '${(capture['image'] as Map<String, Object?>)['byte_length']} B）';
      });
    } on CameraCaptureException catch (e) {
      if (!mounted) return;
      setState(() => _message = '拍照失败：${e.message}');
    } on DeviceGatewayException catch (e) {
      if (!mounted) return;
      setState(() => _message = '上传失败：${e.message}');
    } finally {
      if (mounted) setState(() => _capturing = false);
    }
  }

  @override
  Widget build(BuildContext context) {
    return Scaffold(
      appBar: AppBar(title: const Text('MBDSDR 手机桥接')),
      body: ListView(
        padding: const EdgeInsets.all(16),
        children: <Widget>[
          const Text('1. 电脑端启动 DeviceGateway 后填写地址'),
          TextField(
            controller: _urlController,
            decoration: const InputDecoration(
              labelText: '电脑网关地址',
              hintText: 'http://192.168.1.20:8771',
            ),
            onChanged: _applyUrl,
            keyboardType: TextInputType.url,
          ),
          const SizedBox(height: 8),
          DropdownButtonFormField<String>(
            initialValue: widget.settings.deviceGatewayRole,
            decoration: const InputDecoration(labelText: '设备角色'),
            items: kDeviceGatewayRoles
                .map((String role) => DropdownMenuItem<String>(
                      value: role,
                      child: Text(role),
                    ))
                .toList(),
            onChanged: (String? role) {
              if (role != null) widget.settings.deviceGatewayRole = role;
            },
          ),
          const SizedBox(height: 8),
          TextField(
            controller: _codeController,
            decoration: const InputDecoration(labelText: '配对码（电脑终端打印）'),
          ),
          const SizedBox(height: 8),
          Row(
            children: <Widget>[
              FilledButton(
                onPressed: _pairing ? null : _pair,
                child: Text(_pairing ? '正在配对…' : '配对'),
              ),
              const SizedBox(width: 12),
              OutlinedButton(
                onPressed: _capturing ? null : _captureAndUpload,
                child: Text(_capturing ? '采集中…' : '拍照并上传'),
              ),
            ],
          ),
          const SizedBox(height: 12),
          Text('配对状态：${widget.settings.deviceGatewayTokenMasked}'),
          if (_message != null) Text(_message!),
          const Divider(height: 32),
          const Text('2. 实时 IMU（真实传感器样本，5 Hz 节流）'),
          StreamBuilder<DeviceOrientation>(
            stream: widget.orientation.stream,
            builder: (
              BuildContext context,
              AsyncSnapshot<DeviceOrientation> snapshot,
            ) {
              final DeviceOrientation? sample = snapshot.data;
              if (sample == null) {
                return const Text('等待传感器样本…');
              }
              return Text(
                'heading=${_fmt(sample.heading)}° '
                'pitch=${_fmt(sample.pitch)}° roll=${_fmt(sample.roll)}°\n'
                'accel=${_vec(sample.accel)} gyro=${_vec(sample.gyro)} '
                'mag=${_vec(sample.mag)}\n'
                '校准: acc=${sample.accelerometerCalibrated} '
                'gyro=${sample.gyroscopeCalibrated} '
                'mag=${sample.magnetometerCalibrated}',
              );
            },
          ),
          const Divider(height: 32),
          const Text('3. 网关上报'),
          AnimatedBuilder(
            animation: widget.sensorGateway,
            builder: (BuildContext context, Widget? child) {
              return Text(
                'status=${widget.sensorGateway.status.name} '
                'error=${widget.sensorGateway.error ?? '-'}',
              );
            },
          ),
        ],
      ),
    );
  }
}

String _fmt(double? value) => value == null ? '—' : value.toStringAsFixed(1);

String _vec(SensorVec? value) => value == null
    ? '—'
    : '(${value.x.toStringAsFixed(2)}, '
        '${value.y.toStringAsFixed(2)}, '
        '${value.z.toStringAsFixed(2)})';
