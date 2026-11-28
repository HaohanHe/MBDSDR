import 'dart:async';
import 'dart:typed_data';

import 'package:flutter/services.dart';

import 'pcm_codec.dart';
import 'pcm_sink.dart';

/// 真实设备出声的 [PcmSink]。
///
/// ---------------------------------------------------------------
/// 选型说明（为什么用 MethodChannel 而不是 pub 的 flutter_pcm_player）
/// ---------------------------------------------------------------
/// 曾尝试 `flutter pub add flutter_pcm_player`：该包 0.0.1 可解析、确实能流式
/// `feed(Uint8List)`（Android 走 `AudioTrack.MODE_STREAM` 阻塞写，iOS 走
/// `AVAudioEngine` + `AVAudioPlayerNode` 环形缓冲）。但综合判断**不适合**直接采用：
///   1. 版本 0.0.1，Android 包命名空间仍是脚手架默认的 `com.example.flutter_pcm_player`，
///      README 也是「A new Flutter project」样板，属未成熟/无人维护状态；
///   2. 其 16-bit 格式标注为「native endianness」，未对小端做显式契约；
///   3. 没有 first-party `setMuted`，生命周期需要额外的 play/pause/resume 状态机；
/// 因此退回**自有的 MethodChannel 契约**（channel = `mbdsdr/audio`），Dart 侧统一用
/// [floatTo16BitPcm] 把 Float32 量化成有符号 16-bit **小端** PCM 后再喂给原生。
///
/// ---------------------------------------------------------------
/// Dart → 原生 MethodChannel 契约（channel = `mbdsdr/audio`）
/// ---------------------------------------------------------------
/// | method      | 参数 map                                  | 说明 |
/// |-------------|-------------------------------------------|------|
/// | `start`     | `{"sampleRate": int, "channels": int, "streamGeneration": int}` | 初始化并启动输出。约定 48000 / 单声道；代次用于隔离迟到失败。 |
/// | `write`     | `{"pcm": Uint8List}`                      | 一帧有符号 16-bit **小端** PCM（Dart 侧已量化并应用 volume/muted）。 |
/// | `setVolume` | `{"volume": double}`（0.0..1.0）          | 设置播放增益。 |
/// | `setMuted`  | `{"muted": bool}`                         | 静音（原生可映射为 gain=0）。 |
/// | `dispose`   | 无                                        | 停止并释放输出资源。 |
///
/// Dart 侧不消费原生返回值；两端实现都以 `result.success(null)` / `result(nil)` 应答。
///
/// ---------------------------------------------------------------
/// Android（Kotlin，实现在
/// `mobile/android/app/src/main/kotlin/mbdsdr/app/MainActivity.kt`）
/// ---------------------------------------------------------------
/// - channel 在 `configureFlutterEngine` 注册，`when (call.method)` 分支覆盖
///   `start` / `write` / `setVolume` / `setMuted` / `dispose`（另有文件回放分支）；
/// - 用 `android.media.AudioTrack`，模式 `MODE_STREAM` 流式写入；
/// - 配置：采样率随 `start` 传入（约定 48000）、声道 `CHANNEL_OUT_MONO`、
///   编码 `ENCODING_PCM_16BIT`；
/// - 音频流类型 `AudioManager.STREAM_MUSIC`；
/// - `write`：`audioTrack.write(bytes, 0, bytes.size)`（阻塞写）；
/// - `setVolume`：`audioTrack.setVolume(gain)`；`setMuted`：gain=0；
/// - `start` 时 `play()`，`dispose` 时 `stop()` + `release()`；
/// - 播放本身无需危险权限；如要兼容旧设备可声明 `MODIFY_AUDIO_SETTINGS`。
///
/// ---------------------------------------------------------------
/// iOS（Swift，实现在 `mobile/ios/Runner/AppDelegate.swift` 的 `AudioEngineSwift`）
/// ---------------------------------------------------------------
/// - 用 `AVAudioEngine` + `AVAudioPlayerNode`；
/// - 输出格式：`AVAudioFormat(commonFormat: .pcmFormatInt16, sampleRate: 48000,
///   channels: 1, interleaved: false)`；
/// - 启动前：`AVAudioSession.sharedInstance()` 设 `.playback` category 并 `setActive(true)`；
/// - `write`：把 `Uint8List` 包成 `AVAudioPCMBuffer` 后 `playerNode.scheduleBuffer(...)` 入队；
/// - `setVolume`：`playerNode.volume = Float(0..1)`；`setMuted`：volume=0；
/// - `dispose`：停止 node、断开 engine、deactivate session；
/// - 接线状态：同名 channel 与 `start` / `write` / `setVolume` / `setMuted` / `dispose`
///   分支已在文件内，但 `attach` 注册点目前仍以注释保留
///   （`didInitializeImplicitFlutterEngine` 里未启用），iOS 链路要在 Xcode 下接线才算接上。
///
/// > 验证状态：Dart 侧契约、量化（`floatTo16BitPcm`）与单测已就绪；Android 侧实现已进
/// > `configureFlutterEngine` 的 dispatch，iOS 侧为契约级实现、待接线。**真机出声与原生
/// > 构建均未验证**——本机没有 Android/iOS 设备，扬声器出声、音量/路由、48 kHz 采样率
/// > 匹配都没实测。因此文档与产品文案不得宣称「已能听」，也不得称真机已验收。
/// 可选能力：实时音频输出失败，不影响现有 [PcmSink] 实现。
///
/// 文件回放使用 `mbdsdr/audio` 通道上的独立终态事件，不属于此接口。
///
/// `mbdsdr/audio_stream` 的 `onStreamFailed` 参数为
/// `{"streamGeneration": int, "reason": Object}`；代次与 `start` 一致，
/// 原生重启、Dart 重试或 dispose 之前发出的迟到失败均不得污染当前流。
abstract interface class LiveAudioErrorSource {
  /// 实时流失败的广播流；多个消费者可同时监听。
  Stream<Object> get errors;

  /// 最近一次实时流失败原因；从未失败时为 null。
  Object? get latestError;
}

class PlatformPcmSink implements PcmSink, LiveAudioErrorSource {
  PlatformPcmSink({MethodChannel? channel, MethodChannel? streamErrorChannel})
    : _channel = channel ?? _defaultChannel,
      _streamErrorChannel = streamErrorChannel ?? _defaultStreamErrorChannel {
    _streamErrorChannel.setMethodCallHandler(_onStreamError);
  }

  static const MethodChannel _defaultChannel = MethodChannel('mbdsdr/audio');
  static const MethodChannel _defaultStreamErrorChannel = MethodChannel(
    'mbdsdr/audio_stream',
  );
  final MethodChannel _channel;
  final MethodChannel _streamErrorChannel;
  final StreamController<Object> _errorCtrl =
      StreamController<Object>.broadcast();
  Object? _latestError;

  /// 每次 start/dispose 都递增；旧原生流的失败事件不得覆盖新流。
  int _streamGeneration = 0;

  @override
  Stream<Object> get errors => _errorCtrl.stream;

  @override
  Object? get latestError => _latestError;

  Future<dynamic> _onStreamError(MethodCall call) async {
    if (call.method != 'onStreamFailed') return;
    final arguments = call.arguments;
    if (arguments is! Map) return;
    final generation = arguments['streamGeneration'];
    if (generation is! int || generation != _streamGeneration) return;
    final rawReason = arguments['reason'];
    final reason = rawReason?.toString().trim() ?? '';
    _failStream(generation, reason.isEmpty ? '实时音频输出失败' : reason);
  }

  void _failStream(int generation, Object error) {
    if (generation != _streamGeneration) return;
    _started = false;
    _streamFailed = true;
    _latestError = error;
    if (!_errorCtrl.isClosed) _errorCtrl.add(error);
  }

  int _sampleRateHz = 48000;
  int _channels = 1;
  double _volume = 1.0;
  bool _muted = false;
  bool _started = false;
  bool _streamFailed = false;

  /// start 已发到原生后，即使 Dart 侧失败，也必须继续尝试 dispose；
  /// 异步 write 报错并不证明原生 AudioTrack 已释放。
  bool _nativeStreamMayExist = false;

  /// 最近一次 [start] 的采样率。
  int get sampleRateHz => _sampleRateHz;

  /// 最近一次 [start] 的声道数（默认 1 = 单声道）。
  int get channels => _channels;

  /// 当前音量（0..1）。
  double get volume => _volume;

  /// 当前是否静音。
  bool get muted => _muted;

  /// 是否已 start（dispose 后为 false）。
  bool get isStarted => _started;

  @override
  Future<void> start({int sampleRateHz = 48000, int channels = 1}) async {
    final generation = ++_streamGeneration;
    _sampleRateHz = sampleRateHz;
    _channels = channels;
    _started = false;
    _streamFailed = false;
    _latestError = null;
    // disconnect 会摘下原生事件监听；同一 sink 重连时重新订阅。
    _streamErrorChannel.setMethodCallHandler(_onStreamError);
    _nativeStreamMayExist = true;
    await _channel.invokeMethod<void>('start', {
      'sampleRate': sampleRateHz,
      'channels': channels,
      'streamGeneration': generation,
    });
    // 旧 start 的迟到完成不得把已 dispose / 新启动的 sink 标成运行中。
    if (generation == _streamGeneration && !_streamFailed) _started = true;
  }

  @override
  void write(Float32List frame) {
    // 未启动则安全丢弃，不向原生发送。
    if (!_started) return;

    // Dart 侧统一量化：Float32 → 有符号 16-bit 小端，并在此应用 volume/muted。
    final pcm = floatTo16BitPcm(frame, volume: _volume, muted: _muted);

    // fire-and-forget：原生侧为阻塞写，不 await 以免拖慢解调回调线程。
    // 仍必须接住异步失败；失败只属于发起写入的这一代。
    final generation = _streamGeneration;
    try {
      unawaited(
        _channel.invokeMethod<void>('write', {'pcm': pcm}).catchError((
          Object error,
        ) {
          final detail = error is PlatformException
              ? error.message ?? error.code
              : error.toString();
          _failStream(generation, '实时音频输出失败: $detail');
        }),
      );
    } catch (error) {
      final detail = error is PlatformException
          ? error.message ?? error.code
          : error.toString();
      _failStream(generation, '实时音频输出失败: $detail');
    }
  }

  @override
  void setVolume(double v) {
    _volume = v.clamp(0.0, 1.0).toDouble();
    if (_started) {
      unawaited(_channel.invokeMethod<void>('setVolume', {'volume': _volume}));
    }
  }

  @override
  void setMuted(bool m) {
    _muted = m;
    if (_started) {
      unawaited(_channel.invokeMethod<void>('setMuted', {'muted': m}));
    }
  }

  @override
  Future<void> dispose() async {
    final shouldDispose = _nativeStreamMayExist;
    final disposeGeneration = ++_streamGeneration;
    _started = false;
    _streamErrorChannel.setMethodCallHandler(null);
    if (!shouldDispose) return;
    await _channel.invokeMethod<void>('dispose');
    // 释放期间若已发起新 start，旧 dispose 不得清掉新代仍可能存在的标记。
    if (_streamGeneration == disposeGeneration) _nativeStreamMayExist = false;
  }
}
