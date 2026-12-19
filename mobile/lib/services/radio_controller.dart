// 收音机控制层：把 rtl_tcp 客户端、FFT 频谱、NFM/WFM 解调、PCM 输出串起来。
//
// RadioApi 是抽象接口，供外壳/测试 fake 接线；RadioController 是真实实现，
//  extends ChangeNotifier 以便 UI 监听状态。
//
// 音频流说明：解调后的 Float32List 既通过 [audioStream] 暴露给 UI，也会被本
// 控制器订阅并逐帧喂入注入的 [PcmSink]（默认 [NoOpSink]，真机接 PlatformPcmSink）。
//
// 连接健壮性：传输中断（IQ 流 error / 对端关闭）不直接挂死，而是进入
// [ConnectionStatus.reconnecting]，按指数退避（1s→2s→4s→8s→封顶 15s）自动重连；
// 用户主动 disconnect() 会停止退避定时器并回到 disconnected，不再自动重试。
library;

import 'dart:async';
import 'dart:io';
import 'dart:typed_data';

import 'package:flutter/foundation.dart';

import '../app/tokens.dart';
import '../audio/file_recording_sink.dart';
import '../audio/null_pcm_sink.dart';
import '../audio/pcm_sink.dart';
import '../audio/platform_pcm_sink.dart';
import '../dsp/demod.dart';
import '../dsp/fft_processor.dart';
import '../dsp/iq.dart';
import '../dsp/squelch.dart';
import '../models/radio_state.dart';
import '../models/recording.dart';
import 'rtl_tcp_client.dart';

/// 收音机对外接口（供外壳模块与测试 fake 实现）。
abstract interface class RadioApi {
  /// 当前连接状态。
  ConnectionStatus get status;

  /// 最近一次传输 / 会话错误描述；实时音频输出失败另见 [LiveAudioStatusSource]。
  String? get errorMessage;

  /// 当前调谐频率（Hz）。
  int get freqHz;

  /// 当前解调模式。
  DemodMode get mode;

  /// 当前手动增益（dB）。
  double get gainDb;

  /// 是否自动增益。
  bool get autoGain;

  /// 当前采样率（Hz）。
  double get sampleRateHz;

  /// 当前音量（0..1）。
  double get volume;

  /// 当前是否静音。
  bool get muted;

  /// 连接到 rtl_tcp 服务端。
  Future<void> connect(String host, int port);

  /// 断开连接（停止自动重连）。
  Future<void> disconnect();

  /// 设置频率（Hz）。
  Future<void> setFrequencyHz(int hz);

  /// 切换解调模式。
  void setMode(DemodMode mode);

  /// 设置手动增益（dB）。
  Future<void> setGainDb(double db);

  /// 开关自动增益。
  Future<void> setAutoGain(bool on);

  /// 设置采样率（Hz）。
  Future<void> setSampleRateHz(double hz);

  /// 设置音量（0..1）：存字段、转发给 sink、通知 UI。
  void setVolume(double v);

  /// 设置静音：存字段、转发给 sink、通知 UI。
  void setMuted(bool m);

  /// 当前是否正在把解调音频录制成本地 .wav（生产走 [FileRecordingSink]）。
  bool get recording;

  /// 开始录制：把当前解调音频量化成 16-bit 小端 WAV 落盘，并写 sidecar JSON。
  /// 仅在已连接（有真实解调音频）时可用；未连接 / 未配置录音目录时抛 [StateError]。
  Future<void> startRecording();

  /// 停止录制：关 WAV、写 sidecar、产出 [RecordingMeta]（经 onRecordingFinalized 入索引）。
  /// 未在录制时返回 null。
  Future<RecordingMeta?> stopRecording();

  /// 是否启用静噪门控（基于解调后音频真实 RMS 电平）。
  bool get squelchEnabled;

  /// 静噪门限（dBFS）。
  double get squelchThresholdDb;

  /// 当前静噪门是否开门（true=送声，false=被门控静音）。
  bool get squelchOpen;

  /// 当前平滑后的真实解调电平（dBFS），无信号时为下限。
  double get squelchLevelDb;

  /// 开关静噪门控。
  void setSquelchEnabled(bool on);

  /// 设置静噪门限（dBFS），内部 clamp 到 AppTokens 区间。手动设置即退出自动门限。
  void setSquelchThresholdDb(double db);

  /// 静噪是否自动门限（门限 = 实测同域音频噪声底 + 裕量，自动跟随）。
  bool get squelchAuto;

  /// 开关自动门限。开启后门限随噪声底自动跟随；手动拖门限滑杆即退出自动。
  void setSquelchAuto(bool on);

  /// 是否正在范围扫描。
  bool get scanning;

  /// 扫描当前正在调谐的频率（Hz）；未扫描为 null。
  int? get scanHz;

  /// 扫描进度 0..1。
  double get scanProgress;

  /// 扫描是否处于暂停（冻结当前频点调谐与驻留计时；对齐桌面 FrequencyScanner.pause）。
  bool get scanPaused;

  /// 开始范围扫描（真实调谐+真实电平量测，命中写活动日志）。未连接/已在扫描直接返回。
  ///
  /// [direction]：上行（start→end 递增）/ 下行（end→start 递减）。
  /// [hitHoldMs]：命中后在该频点额外驻留的毫秒数（0 = 命中即继续；对齐桌面
  /// HitHoldMode::FixedMs holdMs）。暂停/取消对该驻留同样生效。
  Future<void> startScan({
    required int startHz,
    required int endHz,
    required int stepHz,
    required double thresholdDbfs,
    int dwellMs,
    ScanDirection direction,
    int hitHoldMs,
  });

  /// 请求停止扫描。
  void stopScan();

  /// 暂停扫描：冻结当前频点调谐与驻留计时（对齐桌面 FrequencyScanner.pause）。
  void pauseScan();

  /// 恢复扫描：从暂停处继续（对齐桌面 FrequencyScanner.resume）。
  void resumeScan();

  /// 实时频谱帧流。
  Stream<SpectrumFrame> get spectrumStream;

  /// 解调后的单声道音频流（Float32，[-1,1] 附近）；本控制器会同时喂给 sink。
  Stream<Float32List> get audioStream;
}

/// 可选能力：实时音频输出失败原因，与 rtl_tcp 传输状态相互独立。
///
/// 不并入 [RadioApi]，既有 `implements RadioApi` 的测试 fake 保持兼容。
abstract interface class LiveAudioStatusSource {
  /// 当前实时流启动 / 播放失败的原因；成功启动后为 null。
  String? get liveAudioErrorMessage;
}

/// 可选能力：处于退避重连时立即跳过等待、马上重试一次（不改变 [RadioApi]
/// 契约，既有 fake 保持兼容）。
abstract interface class ReconnectRetrySource {
  Future<void> retryReconnectNow();
}

/// 重连/连接失败的结构化原因（供界面按当前语言渲染人话，错误日志仍保留原文）。
enum ReconnectCause { connectFailed, transportLost, iqTimeout, reconnectFailed }

/// 可选能力：暴露结构化重连状态（原因类别、第几次、退避秒数）。
abstract interface class ReconnectStatusSource {
  ReconnectCause? get reconnectCause;
  int get reconnectAttempt;
  int get reconnectDelaySeconds;
}

/// 可选能力：后端报告的可用采样率档位（Hz）。
///
/// 单独成接口而不是并入 [RadioApi]，是为了不打破现有 `implements RadioApi`
/// 的测试假实现；档位由后端能力决定，前端不许硬编码兜底。
abstract interface class SampleRateCapabilitySource {
  /// null = 后端未报告（未知）。
  List<double>? get sampleRateOptionsHz;
}

extension SampleRateOptionsLookup on RadioApi {
  /// 拿不到能力源 = 后端未报告 → null，由界面显示「未知」并禁用选择。
  List<double>? get sampleRateOptionsHz => this is SampleRateCapabilitySource
      ? (this as SampleRateCapabilitySource).sampleRateOptionsHz
      : null;
}

/// 一个已发布客户端会话内的控制串行链。
///
/// 增益模式、芯片 AGC 与采样率共享此链，保证多命令事务不会被其他控制插入。
/// 断连/重连只作废当前 token；新会话使用新链，不被旧客户端的在途写入拖住。
class _RadioControlSession {
  _RadioControlSession(this.client, {required bool Function() isCurrent})
    : _isCurrent = isCurrent;

  final RtlTcpClient client;
  final bool Function() _isCurrent;
  Future<void> _tail = Future<void>.value();
  final Completer<void> _invalidated = Completer<void>();
  bool _active = true;

  bool get isCurrent => _active && _isCurrent();

  void invalidate() {
    _active = false;
    if (!_invalidated.isCompleted) _invalidated.complete();
  }

  Future<void> enqueue(
    String label,
    Future<void> Function(_RadioControlTicket ticket) operation,
  ) {
    final ticket = _RadioControlTicket(this, label);
    final previous = _tail;
    final drained = Completer<void>();
    // 屏障只承载完成通知，不传播业务错误；前一个失败不得卡死后续控制。
    _tail = drained.future;
    final result = Completer<void>();

    Future<void> execute() async {
      try {
        // 已失效的排队控制立即失败，不必等待前一个旧硬件写入结束。
        await Future.any<void>([previous, _invalidated.future]);
        ticket.assertCurrent();
        await operation(ticket);
        ticket.assertCurrent();
        result.complete();
      } catch (error, stackTrace) {
        result.completeError(
          ticket.isCurrent ? error : ticket.cancellationError,
          ticket.isCurrent ? stackTrace : StackTrace.current,
        );
      } finally {
        drained.complete();
      }
    }

    unawaited(execute());
    return result.future;
  }
}

/// 串行链中的一次控制请求；每个 await 后都必须检查 ticket 才能继续或提交。
class _RadioControlTicket {
  _RadioControlTicket(this.session, this.label);

  final _RadioControlSession session;
  final String label;

  bool get isCurrent => session.isCurrent;

  StateError get cancellationError => StateError('$label 已取消：连接已断开或已更换');

  void assertCurrent() {
    if (!isCurrent) throw cancellationError;
  }
}

/// 真实收音机控制器。
class RadioController extends ChangeNotifier
    implements
        RadioApi,
        SampleRateCapabilitySource,
        LiveAudioStatusSource,
        ReconnectRetrySource,
        ReconnectStatusSource {
  RadioController({
    PcmSink? sink,
    RtlTcpClient Function()? clientFactory,
    Future<Directory> Function()? recordingsDirProvider,
    List<double>? sampleRateOptionsHz,
  }) : _sink = sink ?? NoOpSink(),
       _clientFactory = clientFactory ?? RtlTcpClient.new,
       _recordingsDirProvider = recordingsDirProvider,
       _sampleRateOptionsHz = sampleRateOptionsHz {
    _subscribeToLiveAudioErrors();
    // 订阅自己的解调音频流，逐帧过静噪门后喂入 PCM sink。
    _audioSub = audioStream.listen(_onAudioFrame);
  }

  // ---------------------------------------------------- 依赖注入
  final PcmSink _sink;
  StreamSubscription<Object>? _liveAudioErrorSub;
  final RtlTcpClient Function() _clientFactory;

  void _subscribeToLiveAudioErrors() {
    final sink = _sink;
    if (sink is! LiveAudioErrorSource) return;
    final errorSource = sink as LiveAudioErrorSource;
    unawaited(_liveAudioErrorSub?.cancel());
    _liveAudioErrorSub = errorSource.errors.listen((error) {
      if (_disposed ||
          _userDisconnected ||
          _status == ConnectionStatus.disconnected ||
          _status == ConnectionStatus.reconnecting) {
        return;
      }
      // 实时输出故障不是 IQ 传输或文件回放故障：保持连接状态，仅更新音频错误面。
      _setLiveAudioErrorMessage(_liveAudioFailure(error));
    });
    final latest = errorSource.latestError;
    if (latest != null) {
      _liveAudioErrorMessage = _liveAudioFailure(latest);
    }
  }

  String _liveAudioFailure(Object error) => '实时音频输出失败: $error';

  void _setLiveAudioErrorMessage(String? message) {
    if (_disposed || _liveAudioErrorMessage == message) return;
    _liveAudioErrorMessage = message;
    notifyListeners();
  }

  /// 共享 sink 的 start/dispose 串行链；只覆盖本地生命周期操作，不涵盖网络握手/调谐。
  Completer<void> _sinkLifecycleTail = Completer<void>()..complete();
  bool _sinkLifecycleIdle = true;

  Future<void> _runSinkLifecycle(Future<void> Function() operation) async {
    final previous = _sinkLifecycleTail;
    final completion = Completer<void>();
    final idle = _sinkLifecycleIdle;
    _sinkLifecycleTail = completion;
    _sinkLifecycleIdle = false;
    // 空闲时同步进入操作，保留 dispose() 对同步 sink 的既有即时释放语义。
    if (!idle) await previous.future;
    try {
      await operation();
    } finally {
      // 即使 start/dispose 抛错，后续生命周期操作也必须继续执行。
      if (identical(_sinkLifecycleTail, completion)) _sinkLifecycleIdle = true;
      completion.complete();
    }
  }

  /// 录音目录提供者（生产：RecordingStore.recordingsDir()）。未注入则不能开始录制。
  final Future<Directory> Function()? _recordingsDirProvider;

  /// 解调音频送给输出设备的名义采样率（Hz）。WFM 恰好 ~48k；NFM 约 51.2k，
  /// 重采样为已知限制。sink.start 统一用 48000 与原生 AudioTrack 对齐。
  static const int audioSampleRateHz = 48000;

  // ---------------------------------------------------- 连接状态
  RtlTcpClient? _client;
  _RadioControlSession? _controlSession;
  StreamSubscription<IqBlock>? _iqSub;
  late final StreamSubscription<Float32List> _audioSub;

  ConnectionStatus _status = ConnectionStatus.disconnected;
  String? _errorMessage;
  String? _liveAudioErrorMessage;
  bool _disconnecting = false;

  // 最近一次 connect 参数，供自动重连复用。
  String? _lastHost;
  int? _lastPort;

  /// 用户是否主动断开（true 时抑制一切自动重连）。
  bool _userDisconnected = false;

  /// 用户连接会话代次：仅 disconnect / 新 connect 递增；自动重连保持同代。
  int _sessionGeneration = 0;
  String? _establishError;

  /// 已连续失败的重连次数（用于指数退避）。
  int _reconnectAttempts = 0;
  ReconnectCause? _reconnectCause;
  int _reconnectDelaySeconds = 0;
  Timer? _reconnectTimer;

  /// 握手成功后首帧与后续静默共用的看门狗；真实 IQ 块会重新计时。
  static const Duration _iqSilenceTimeout = Duration(seconds: 10);
  Timer? _iqWatchdog;

  // ---------------------------------------------------- 调谐/音频参数
  int _freqHz = 144000000; // 144.0 MHz 业余段
  DemodMode _mode = DemodMode.nfm;
  double _gainDb = 20;
  bool _autoGain = true;
  double _sampleRateHz = 2.048e6;

  /// 后端下发的档位（未知为 null）。未提供时保持 null，不编造。
  final List<double>? _sampleRateOptionsHz;
  double _volume = 1.0;
  bool _muted = false;

  /// 静噪门控：电平来自真实解调音频 RMS（见 dsp/squelch.dart）。
  final SquelchGate _squelch = SquelchGate();

  /// 关门时复用的静音帧缓冲（按当前块长度惰性增长，避免逐块分配）。
  Float32List _silence = Float32List(0);

  /// 自动门限跟随去抖：上次已通知 UI 的门限取整值（dB）。门限按 ≥1dB 变化才
  /// 通知重建，避免每帧 rebuild；噪声底收敛后门限不再变化即停止通知。
  int _lastNotifiedSquelchTrunc = 999;

  /// 信号活动回调：真实观察到信号时触发一次（静噪门开门 / 扫描命中）。
  /// 由外壳（main.dart）注入，把真实观察写进信号活动日志；未连接/无观察时不触发。
  /// [source]：'squelch'=值守开门，'scan'=范围扫描命中。
  void Function({
    required int frequencyHz,
    required String mode,
    required double levelDbfs,
    String source,
  })?
  onSignalActivity;

  // ---------------------------------------------------- 范围扫描
  bool _scanning = false;
  bool _scanCancel = false;
  int? _scanHz;
  double _scanProgress = 0;

  /// 暂停闸：true 时冻结调谐与驻留计时；[_scanResume] 在恢复时 complete 以唤醒循环。
  bool _scanPaused = false;
  Completer<void>? _scanResume;

  /// 是否正在范围扫描。
  @override
  bool get scanning => _scanning;

  /// 扫描当前正在调谐的频率（Hz）；未扫描为 null。
  @override
  int? get scanHz => _scanHz;

  /// 扫描进度 0..1。
  @override
  double get scanProgress => _scanProgress;

  /// 扫描是否暂停（冻结调谐/计时）。
  @override
  bool get scanPaused => _scanPaused;

  // ---------------------------------------------------- 真实文件录制
  /// 当前录制会话（null = 未在录）。写盘走 [FileRecordingSink]（16-bit 小端 WAV）。
  FileRecordingSink? _recSink;
  Future<RecordingMeta?>? _recordingStopFuture;
  bool _recordingSuppressFinalized = false;
  Object? _recordingFinalizationError;
  StackTrace? _recordingFinalizationStackTrace;
  bool _recording = false;
  int _recordingStartGeneration = 0;
  bool _recordingStarting = false;
  bool _disposed = false;

  @override
  bool get recording => _recording;

  /// 最近一次录音收尾错误；重试成功后会清除。
  Object? get recordingFinalizationError => _recordingFinalizationError;

  /// 最近一次录音收尾错误栈，供诊断 fire-and-forget 的控制器 dispose 收尾。
  StackTrace? get recordingFinalizationStackTrace =>
      _recordingFinalizationStackTrace;

  /// 录制结束回调：由外壳（main.dart）注入，把结果 meta 加进 SettingsService 索引。
  /// 未注入时录制仍落盘、但不进列表（测试常用）。
  void Function(RecordingMeta meta)? onRecordingFinalized;

  late final FftProcessor _fft = FftProcessor(fftSize: 2048);
  FmDemod? _demod;

  // 有界最近 IQ 缓冲（满则丢旧），供 30fps 频谱取最新 N 点。
  final List<double> _recentI = <double>[];
  final List<double> _recentQ = <double>[];
  late final int _bufferCap = _fft.fftSize * 8;

  Timer? _spectrumTimer;
  final _spectrumCtrl = StreamController<SpectrumFrame>.broadcast();
  final _audioCtrl = StreamController<Float32List>.broadcast();

  // ---------------------------------------------------- getters
  @override
  ConnectionStatus get status => _status;
  @override
  String? get errorMessage => _errorMessage;
  @override
  ReconnectCause? get reconnectCause => _reconnectCause;
  @override
  int get reconnectAttempt => _reconnectAttempts;
  @override
  int get reconnectDelaySeconds => _reconnectDelaySeconds;
  @override
  String? get liveAudioErrorMessage => _liveAudioErrorMessage;
  @override
  int get freqHz => _freqHz;
  @override
  DemodMode get mode => _mode;
  @override
  double get gainDb => _gainDb;
  @override
  bool get autoGain => _autoGain;
  @override
  double get sampleRateHz => _sampleRateHz;
  @override
  List<double>? get sampleRateOptionsHz => _sampleRateOptionsHz;
  @override
  double get volume => _volume;
  @override
  bool get muted => _muted;
  @override
  bool get squelchEnabled => _squelch.enabled;
  @override
  double get squelchThresholdDb => _squelch.thresholdDb;
  @override
  bool get squelchOpen => _squelch.open;
  @override
  double get squelchLevelDb => _squelch.levelDb;
  @override
  bool get squelchAuto => _squelch.autoThreshold;
  @override
  Stream<SpectrumFrame> get spectrumStream => _spectrumCtrl.stream;
  @override
  Stream<Float32List> get audioStream => _audioCtrl.stream;

  void _setStatus(ConnectionStatus s, [String? err]) {
    _status = s;
    _errorMessage = err;
    notifyListeners();
  }

  // ---------------------------------------------------- 连接 / 重连
  @override
  Future<void> connect(String host, int port) async {
    if (!_disconnecting &&
        (_status == ConnectionStatus.connected ||
            _status == ConnectionStatus.connecting)) {
      return;
    }
    // 新用户会话立即使旧握手/调谐失效；自动重连则不递增此代次。
    _sessionGeneration++;
    _disconnecting = false;
    final generation = _sessionGeneration;
    _invalidateRecordingStart();
    // 若正处于自动重连，先停掉退避定时器，用新参数立即建立。
    _reconnectTimer?.cancel();
    _reconnectTimer = null;
    _teardownClient();
    _userDisconnected = false;
    _reconnectAttempts = 0;
    _reconnectCause = null;
    _reconnectDelaySeconds = 0;
    _lastHost = host;
    _lastPort = port;
    _establishError = null;
    _setStatus(ConnectionStatus.connecting);

    final client = await _establish(generation, host, port);
    if (client != null) {
      if (_isCurrentIntent(generation, host, port) &&
          identical(_client, client)) {
        _setStatus(ConnectionStatus.connected);
      }
      return;
    }
    if (!_isCurrentIntent(generation, host, port)) return;
    _beginReconnect('连接失败: ${_establishError ?? '未知错误'}',
        cause: ReconnectCause.connectFailed);
  }

  bool _isCurrentIntent(int generation, String host, int port) {
    return generation == _sessionGeneration &&
        !_userDisconnected &&
        !_disposed &&
        _lastHost == host &&
        _lastPort == port &&
        _status == ConnectionStatus.connecting;
  }

  bool _isCurrentEstablishment(
    int generation,
    RtlTcpClient client,
    String host,
    int port,
  ) {
    // 握手完成前 _client 尚未发布；发布后只允许该 token 继续提交。
    return _isCurrentIntent(generation, host, port) &&
        (_client == null || identical(_client, client));
  }

  /// 用注入工厂新建一条客户端并完成握手（采样率→增益→频率→解调→sink）。
  /// 仅当前会话成功后才发布客户端并返回 token；失败/过期返回 null。
  Future<RtlTcpClient?> _establish(
    int generation,
    String host,
    int port,
  ) async {
    final client = _clientFactory();
    var streamFailed = false;
    final iqSub = client.iqStream.listen(
      (block) {
        if (identical(_client, client)) _onIqBlock(client, block);
      },
      onError: (Object e, StackTrace st) {
        streamFailed = true;
        if (identical(_client, client)) _onIqError(client, e, st);
      },
    );
    bool current() => _isCurrentEstablishment(generation, client, host, port);
    bool ready() => current() && !streamFailed;

    try {
      await client.connect(host, port);
      if (!ready()) return null;
      if (client.status != ConnectionStatus.connected) {
        _establishError = client.lastError;
        return null;
      }

      // 连接成功后按约定顺序下发：采样率 → 增益模式 → 芯片AGC → 增益 → 频率。
      await client.setSampleRateHz(_sampleRateHz.round());
      if (!ready()) return null;
      await client.setGainMode(automatic: _autoGain);
      if (!ready()) return null;
      // RTL2832 芯片数字 AGC（0x08）：与调谐器增益模式联动，开 AGC 时一并打开。
      await client.setAgcMode(on: _autoGain);
      if (!ready()) return null;
      if (!_autoGain) {
        await client.setGainDb(_gainDb);
        if (!ready()) return null;
      }
      await client.setFrequencyHz(_freqHz);
      if (!ready()) return null;

      // 打开音频输出（重复调用安全：实现应先释放旧资源再重启）。
      try {
        await _runSinkLifecycle(
          () => _sink.start(sampleRateHz: audioSampleRateHz),
        );
        if (!ready()) return null;
        // 成功启动清除上一代错误；若启动期间已报告当前代失败，则保留新原因。
        final sink = _sink;
        final latest = sink is LiveAudioErrorSource
            ? (sink as LiveAudioErrorSource).latestError
            : null;
        _setLiveAudioErrorMessage(
          latest == null ? null : _liveAudioFailure(latest),
        );
      } catch (e) {
        // 输出失败不阻断 IQ 接收，也不能伪装成 rtl_tcp 传输断线。
        if (ready()) _setLiveAudioErrorMessage(_liveAudioFailure(e));
      }
      if (!ready()) return null;

      // 所有 await 均通过后代次/token 检查后才一次性发布，避免断连改写新状态。
      _client = client;
      _controlSession = _RadioControlSession(
        client,
        isCurrent: () =>
            generation == _sessionGeneration &&
            identical(_client, client) &&
            _status == ConnectionStatus.connected &&
            !_userDisconnected &&
            !_disposed,
      );
      _iqSub = iqSub;
      _demod = _buildDemod();
      _startSpectrumTimer();
      _resetIqWatchdog(client);
      return client;
    } catch (e) {
      if (current()) _establishError = e.toString();
      return null;
    } finally {
      if (!identical(_client, client)) {
        // 过期/失败的客户端只做资源收尾，不触碰新会话状态。
        unawaited(iqSub.cancel());
        unawaited(client.disconnect());
      }
    }
  }

  void _cancelIqWatchdog() {
    _iqWatchdog?.cancel();
    _iqWatchdog = null;
  }

  void _resetIqWatchdog(RtlTcpClient client) {
    if (_userDisconnected || !identical(_client, client)) return;
    final generation = _sessionGeneration;
    _cancelIqWatchdog();
    _iqWatchdog = Timer(_iqSilenceTimeout, () {
      // 旧客户端迟到的 IQ 不得续命新连接；非 connected 状态由重连流程接管。
      if (generation != _sessionGeneration ||
          _userDisconnected ||
          !identical(_client, client) ||
          _status != ConnectionStatus.connected) {
        return;
      }
      _beginReconnect('10 秒未收到 IQ 数据', cause: ReconnectCause.iqTimeout);
    });
  }

  /// IQ 流异常 / 对端断开：不直接报错挂死，进入自动重连。
  void _onIqError(RtlTcpClient client, Object e, StackTrace st) {
    if (_userDisconnected || !identical(_client, client)) return;
    // 已主动断开或已在重连中，忽略迟到的 error。
    if (_status == ConnectionStatus.disconnected ||
        _status == ConnectionStatus.reconnecting) {
      return;
    }
    _beginReconnect('传输中断: $e', cause: ReconnectCause.transportLost);
  }

  /// 进入重连：拆掉旧连接，按指数退避调度下一次尝试。
  void _beginReconnect(String reason, {ReconnectCause? cause}) {
    // 先同步停止接收帧，再异步收尾；文件 IO 不得阻塞重连，后续重连也不得
    // 继续写入同一 sink。收尾失败时保留 _recSink，供 stop/dispose 重试。
    _invalidateRecordingStart();
    if (_recording) unawaited(_abortRecording(reason));
    _teardownClient();
    _reconnectAttempts += 1;
    final delay = _backoffDelay(_reconnectAttempts);
    _reconnectCause = cause ?? ReconnectCause.transportLost;
    _reconnectDelaySeconds = delay.inSeconds;
    _reconnectTimer?.cancel();
    final generation = _sessionGeneration;
    _reconnectTimer = Timer(delay, () => _reconnectTick(generation));
    _setStatus(
      ConnectionStatus.reconnecting,
      '$reason；${delay.inSeconds}s 后第 $_reconnectAttempts 次自动重连',
    );
  }

  /// 退避策略：1s, 2s, 4s, 8s, … 封顶 15s。
  static Duration _backoffDelay(int attempt) {
    final ms = 1000 * (1 << (attempt - 1));
    return Duration(milliseconds: ms > 15000 ? 15000 : ms);
  }

  Future<void> _reconnectTick(int generation) async {
    if (_userDisconnected || generation != _sessionGeneration) return;
    final host = _lastHost;
    final port = _lastPort;
    if (host == null || port == null) return;
    if (_status != ConnectionStatus.reconnecting) return;
    _setStatus(ConnectionStatus.connecting, '正在自动重连…');
    final client = await _establish(generation, host, port);
    if (client != null) {
      if (_isCurrentIntent(generation, host, port) &&
          identical(_client, client)) {
        _reconnectAttempts = 0;
        _reconnectCause = null;
        _reconnectDelaySeconds = 0;
        _setStatus(ConnectionStatus.connected);
      }
      return;
    }
    if (!_isCurrentIntent(generation, host, port)) return;
    _beginReconnect('重连失败: ${_establishError ?? '无法连接'}',
        cause: ReconnectCause.reconnectFailed);
  }

  /// 退后台/被冻结后回到前台：若正处于退避重连，取消等待立即重试一次
  /// （用户主动断开时 _userDisconnected=true，不重试）。
  Future<void> retryReconnectNow() async {
    if (_disposed || _userDisconnected) return;
    if (_status != ConnectionStatus.reconnecting) return;
    _reconnectTimer?.cancel();
    _reconnectTimer = null;
    await _reconnectTick(_sessionGeneration);
  }

  void _invalidateRadioControls() {
    final controls = _controlSession;
    _controlSession = null;
    controls?.invalidate();
  }

  /// 拆掉当前客户端、订阅与频谱定时器（不改变连接状态由调用方决定）。
  void _teardownClient() {
    // 客户端会话已结束；迟到的音频错误不得留给下一次连接或断开状态。
    _liveAudioErrorMessage = null;
    _invalidateRadioControls();
    _cancelIqWatchdog();
    _spectrumTimer?.cancel();
    _spectrumTimer = null;
    unawaited(_iqSub?.cancel());
    _iqSub = null;
    final c = _client;
    _client = null;
    if (c != null) unawaited(c.disconnect());
    _recentI.clear();
    _recentQ.clear();
    _demod = null;
    _squelch.reset();
  }

  FmDemod _buildDemod() => switch (_mode) {
    DemodMode.nfm => NfmDemod(inputRateHz: _sampleRateHz),
    DemodMode.wfm => WfmDemod(inputRateHz: _sampleRateHz),
  };

  void _startSpectrumTimer() {
    _spectrumTimer?.cancel();
    _spectrumTimer = Timer.periodic(const Duration(milliseconds: 33), (_) {
      if (_recentI.length < _fft.fftSize) return;
      final n = _fft.fftSize;
      final start = _recentI.length - n;
      final i = Float64List.fromList(_recentI.sublist(start));
      final q = Float64List.fromList(_recentQ.sublist(start));
      final frame = _fft.compute(
        i,
        q,
        centerFreqHz: _freqHz.toDouble(),
        sampleRateHz: _sampleRateHz,
      );
      if (!_spectrumCtrl.isClosed) _spectrumCtrl.add(frame);
    });
  }

  void _onIqBlock(RtlTcpClient client, IqBlock block) {
    if (_userDisconnected || !identical(_client, client) || block.length == 0) {
      return;
    }
    _resetIqWatchdog(client);
    // 追加到有界缓冲，满则丢旧。
    _recentI.addAll(block.i);
    _recentQ.addAll(block.q);
    final overflow = _recentI.length - _bufferCap;
    if (overflow > 0) {
      _recentI.removeRange(0, overflow);
      _recentQ.removeRange(0, overflow);
    }

    // 连续送入当前模式解调器（产出的音频帧同时被 _audioSub 喂入 sink）。
    final demod = _demod;
    if (demod != null) {
      final c = Float64x2List(block.length);
      for (var n = 0; n < block.length; n++) {
        c[n] = Float64x2(block.i[n], block.q[n]);
      }
      final audio = demod.process(c);
      if (audio.isNotEmpty && !_audioCtrl.isClosed) {
        _audioCtrl.add(audio);
      }
    }
  }

  /// 解调音频逐帧处理：用真实 RMS 电平跑静噪门，开门送原帧、关门送等长静音。
  ///
  /// 这就是移动端静噪的真实静音落点——与手动静音/音量同走 Dart→原生 PCM 路径。
  /// 注意：原生播放侧（PlatformPcmSink 的 MethodChannel 实现）目前「真机待验」，
  /// 但门控本身在 Dart 侧是真实生效的：关门时送给 sink 的是全零帧而非原音频。
  void _onAudioFrame(Float32List frame) {
    final wasOpen = _squelch.open;
    final open = _squelch.process(
      frame,
      audioSampleRateHz: audioSampleRateHz.toDouble(),
    );
    // 过门后的帧（开门=原帧，关门=静音帧）：既送外放，也送录制——录"听到的"。
    // 音量/静音只影响外放（PlatformPcmSink 内部量化），落盘永远是干净解调音频。
    final Float32List out;
    if (open) {
      out = frame;
    } else {
      if (_silence.length != frame.length) {
        _silence = Float32List(frame.length);
      }
      out = _silence;
    }
    _sink.write(out);
    _recSink?.write(out);
    // 自动门限跟随：门限随噪声底变化时通知 UI（滑杆回读），按 1dB 取整去抖。
    final int truncT = _squelch.thresholdDb.truncate();
    final bool autoMoved =
        _squelch.autoThreshold && truncT != _lastNotifiedSquelchTrunc;
    if (autoMoved) _lastNotifiedSquelchTrunc = truncT;
    // 仅在开门/关门跳变 或 自动门限移动时通知 UI，避免每帧抖动 rebuild。
    if (open != wasOpen || autoMoved) {
      // 真实信号活动：静噪门由关→开（连接后首次出声 / 值守命中过门限）。
      // 电平取静噪门平滑后的真实解调 RMS，频率/模式取当前真实调谐。
      if (open) {
        onSignalActivity?.call(
          frequencyHz: _freqHz,
          mode: _mode.name,
          levelDbfs: _squelch.levelDb,
          source: 'squelch',
        );
      }
      notifyListeners();
    }
  }

  // ---------------------------------------------------- 会话恢复
  /// 启动时（connect 之前）一次性恢复上次的频率/模式/音量/静音。
  ///
  /// 频率/模式只写入字段（尚未连接，不下发命令）；音量/静音同时转发给 sink，
  /// 这样后续 sink.start 时就带着正确的增益。传 null 的参数保持不变。
  Future<void> applySession({
    int? freqHz,
    DemodMode? mode,
    double? volume,
    bool? muted,
  }) async {
    if (freqHz != null) _freqHz = freqHz;
    if (mode != null) _mode = mode;
    if (volume != null) {
      _volume = volume.clamp(0.0, 1.0).toDouble();
      _sink.setVolume(_volume);
    }
    if (muted != null) {
      _muted = muted;
      _sink.setMuted(_muted);
    }
    notifyListeners();
  }

  // ---------------------------------------------------- 录制（真实落盘 .wav）
  void _invalidateRecordingStart() {
    _recordingStartGeneration++;
    _recordingStarting = false;
  }

  bool _isCurrentRecordingStart(int generation) {
    return generation == _recordingStartGeneration &&
        !_disposed &&
        _status == ConnectionStatus.connected;
  }

  @override
  Future<void> startRecording() async {
    if (_recSink != null || _recording || _recordingStarting) return;
    if (_status != ConnectionStatus.connected) {
      throw StateError('未连接 rtl_tcp：无真实解调音频可录制');
    }
    final provider = _recordingsDirProvider;
    if (provider == null) {
      throw StateError('未配置录音目录（RecordingStore）');
    }
    final generation = ++_recordingStartGeneration;
    _recordingStarting = true;
    try {
      final dir = await provider();
      if (!_isCurrentRecordingStart(generation)) return;
      // 固定一份开始时刻/频率/模式：FileRecordingSink 的 start 与 dispose 取同一份，
      // 保证 sidecar 文件名与索引 startedAtEpochMs 一致（不两次取时钟造成错位）。
      final started = RecordingMeta(
        startedAtEpochMs: DateTime.now().millisecondsSinceEpoch,
        frequencyHz: _freqHz,
        mode: _mode.name,
        deviceSource: RecordingSource.connected,
      );
      final rec = FileRecordingSink(dir: dir, metaFactory: () => started);
      try {
        await rec.start(sampleRateHz: audioSampleRateHz, channels: 1);
      } catch (_) {
        // start 失败也可能已占用 delegate/文件；保留所有权供后续 stop/dispose。
        _recSink = rec;
        _recordingSuppressFinalized = true;
        rethrow;
      }
      if (!_isCurrentRecordingStart(generation)) {
        // 已开文件的旧启动只作不完整收尾，绝不发布或送入录制索引。
        try {
          await rec.dispose(abortedReason: '录制启动已取消：连接已断开或已失效');
        } catch (_) {
          _recSink = rec;
          _recordingSuppressFinalized = true;
          rethrow;
        }
        return;
      }
      _recSink = rec;
      _recording = true;
      _recordingSuppressFinalized = false;
      notifyListeners();
    } finally {
      if (generation == _recordingStartGeneration) _recordingStarting = false;
    }
  }

  /// 自动中断收尾：失败必须暴露给 UI，且不得伪造完整 metadata。
  Future<void> _abortRecording(String reason) async {
    try {
      await stopRecording(abortedReason: reason);
    } catch (e) {
      if (_disposed) return;
      _errorMessage = '$reason；录音收尾失败: $e';
      notifyListeners();
    }
  }

  @override
  Future<RecordingMeta?> stopRecording({String? abortedReason}) async {
    _invalidateRecordingStart();
    final rec = _recSink;
    if (rec == null) {
      _recording = false;
      _recordingSuppressFinalized = false;
      if (!_disposed) notifyListeners();
      return null;
    }
    // 先同步停止接收帧，但保留 _recSink 直到 WAV/sidecar/delegate/结果全部成功。
    _recording = false;
    if (!_disposed) notifyListeners();
    final pending = _recordingStopFuture;
    if (pending != null) return pending;
    final future = _finalizeRecording(rec, abortedReason);
    _recordingStopFuture = future;
    try {
      final meta = await future;
      if (!_disposed) notifyListeners();
      return meta;
    } finally {
      if (identical(_recordingStopFuture, future)) _recordingStopFuture = null;
    }
  }

  Future<RecordingMeta?> _finalizeRecording(
    FileRecordingSink rec,
    String? abortedReason,
  ) async {
    try {
      await rec.dispose(abortedReason: abortedReason);
      final meta = rec.result;
      if (meta != null && !_recordingSuppressFinalized) {
        onRecordingFinalized?.call(meta);
      }
      // 回调也属于结果发布：失败时保留所有权，第二次 stop/dispose 可重试。
      if (identical(_recSink, rec)) _recSink = null;
      _recordingSuppressFinalized = false;
      _recordingFinalizationError = null;
      _recordingFinalizationStackTrace = null;
      return meta;
    } catch (error, stackTrace) {
      _recordingFinalizationError = error;
      _recordingFinalizationStackTrace = stackTrace;
      rethrow;
    }
  }

  // ---------------------------------------------------- 断开 / 参数
  @override
  Future<void> disconnect() async {
    final generation = ++_sessionGeneration;
    // 状态仍可能是 connected/connecting，显式允许用户连接立即接管清理。
    _disconnecting = true;
    _invalidateRecordingStart();
    _userDisconnected = true;
    _setLiveAudioErrorMessage(null);
    _invalidateRadioControls();
    _cancelIqWatchdog();
    _reconnectTimer?.cancel();
    _reconnectTimer = null;
    _reconnectCause = null;
    _reconnectDelaySeconds = 0;
    try {
      // 断连前若在录制，先收尾落盘（避免断流留下半写的 .wav）。
      if (_recSink != null) {
        try {
          await stopRecording();
        } catch (_) {
          /* 收尾失败不阻断断连 */
        }
      }
      // 录音收尾期间可能已有新 connect：旧断连不得再处置新会话的共享 sink。
      if (generation != _sessionGeneration) return;
      await _runSinkLifecycle(_sink.dispose);
    } finally {
      // dispose 失败也要如实清理并回到 disconnected，同时保留原异常；旧续体
      // 不得拆新客户端或改新会话状态。
      if (generation == _sessionGeneration) {
        _teardownClient();
        _disconnecting = false;
        _setStatus(ConnectionStatus.disconnected);
      }
    }
  }

  @override
  Future<void> setFrequencyHz(int hz) async {
    if (_status != ConnectionStatus.connected || _client == null) {
      throw StateError('未连接 rtl_tcp，无法调谐到 $hz Hz');
    }
    return _enqueueRadioControl('设置频率', (ticket) async {
      await ticket.session.client.setFrequencyHz(hz);
      ticket.assertCurrent();
      // 显示频率是命令成功后的真值；发送失败或会话失效时保留旧值。
      _freqHz = hz;
      notifyListeners();
    });
  }

  // ---------------------------------------------------- 范围扫描（真实调谐+真实量测）
  /// 开始范围扫描：从 [startHz] 到 [endHz] 按 [stepHz] 步进，每点驻留 [dwellMs]。
  ///
  /// 全程走真实链路：每点 [setFrequencyHz] 真实下发 rtl_tcp，驻留期间 IQ 解调更新
  /// 静噪门平滑电平（真实 RMS dBFS）；电平 ≥ [thresholdDbfs] 即真实命中，经
  /// [onSignalActivity]（source:'scan'）写进活动日志。未连接/已在扫描时直接返回。
  /// 取消由 [stopScan] 置位原子标志，驻留后即退出循环。
  @override
  Future<void> startScan({
    required int startHz,
    required int endHz,
    required int stepHz,
    required double thresholdDbfs,
    int dwellMs = AppTokens.scanDwellMsDefault,
    ScanDirection direction = ScanDirection.up,
    int hitHoldMs = 0,
  }) async {
    if (_status != ConnectionStatus.connected || _scanning) return;
    if (stepHz <= 0 || endHz <= startHz) return;

    _scanning = true;
    _scanCancel = false;
    _scanPaused = false;
    _scanResume = null;
    final points = ((endHz - startHz) ~/ stepHz) + 1;
    try {
      for (var i = 0; i < points; i++) {
        // 方向：up 从首点递增；down 从末点递减（对齐桌面 ScanDirection::Up/Down）。
        final idx = direction == ScanDirection.up ? i : (points - 1 - i);
        if (_scanCancel) break;
        await _scanFreezeGate();
        if (_scanCancel) break;

        final hz = startHz + idx * stepHz;
        _scanHz = hz;
        _scanProgress = points <= 1 ? 1.0 : idx / (points - 1);
        notifyListeners();

        // 真实调谐到该频点。
        await setFrequencyHz(hz);
        // 驻留：让 IQ 流过解调器，静噪门平滑电平收敛为该频点真实 RMS。
        // 切成小片逐片检查取消/暂停，使暂停真正冻结驻留计时。
        await _dwellInterruptible(dwellMs);
        if (_scanCancel) break;
        await _scanFreezeGate();
        if (_scanCancel) break;

        final level = _squelch.levelDb; // 真实量测电平（dBFS）
        if (level >= thresholdDbfs) {
          onSignalActivity?.call(
            frequencyHz: hz,
            mode: _mode.name,
            levelDbfs: level,
            source: 'scan',
          );
          // 命中停留：在命中频点额外驻留 hitHoldMs（对齐桌面 HitHoldMode::FixedMs）。
          if (hitHoldMs > 0) {
            await _dwellInterruptible(hitHoldMs);
            if (_scanCancel) break;
          }
        }
      }
    } finally {
      _scanning = false;
      _scanPaused = false;
      final c = _scanResume; // 收尾前唤醒可能正阻塞在暂停闸上的循环
      _scanResume = null;
      c?.complete();
      _scanHz = null;
      _scanProgress = 0;
      notifyListeners();
    }
  }

  /// 请求停止扫描（原子标志，驻留后即退出；同时唤醒暂停闸避免循环悬挂）。
  @override
  void stopScan() {
    _scanCancel = true;
    final c = _scanResume;
    _scanResume = null;
    _scanPaused = false;
    c?.complete();
  }

  /// 暂停扫描：冻结当前频点调谐与驻留计时（对齐桌面 FrequencyScanner.pause:88）。
  @override
  void pauseScan() {
    if (!_scanning || _scanPaused) return;
    _scanPaused = true;
    _scanResume = Completer<void>();
    notifyListeners();
  }

  /// 恢复扫描：从暂停处继续（对齐桌面 FrequencyScanner.resume:95）。
  @override
  void resumeScan() {
    if (!_scanPaused) return;
    _scanPaused = false;
    final c = _scanResume;
    _scanResume = null;
    c?.complete();
    notifyListeners();
  }

  /// 暂停闸：处于暂停时一直 await 到恢复或取消；否则立即返回。
  Future<void> _scanFreezeGate() async {
    while (_scanPaused && !_scanCancel) {
      await _scanResume?.future;
    }
  }

  /// 可中断驻留：把驻留切成 [AppTokens.scanDwellSliceMs] 小片，逐片检查取消/暂停。
  Future<void> _dwellInterruptible(int ms) async {
    var remaining = ms;
    while (remaining > 0 && !_scanCancel) {
      if (_scanPaused) {
        await _scanFreezeGate();
        continue;
      }
      final slice = remaining < AppTokens.scanDwellSliceMs
          ? remaining
          : AppTokens.scanDwellSliceMs;
      await Future<void>.delayed(Duration(milliseconds: slice));
      remaining -= slice;
    }
  }

  @override
  void setMode(DemodMode mode) {
    _mode = mode;
    if (_status == ConnectionStatus.connected) {
      _demod = _buildDemod();
    }
    notifyListeners();
  }

  Future<void> _enqueueRadioControl(
    String label,
    Future<void> Function(_RadioControlTicket ticket) operation,
  ) {
    final session = _controlSession;
    if (session == null || !session.isCurrent) {
      throw StateError('$label 已取消：连接已断开或已更换');
    }
    return session.enqueue(label, operation);
  }

  @override
  Future<void> setGainDb(double db) async {
    if (_status != ConnectionStatus.connected) {
      if (_autoGain) {
        // 未连接时仍可保存偏好值；连接或切到手动时再由建立流程下发。
        _gainDb = db;
        notifyListeners();
        return;
      }
      throw StateError('未连接 rtl_tcp，无法设置手动增益');
    }
    return _enqueueRadioControl('设置手动增益', (ticket) async {
      // 必须在事务真正执行时判断模式，避免与排在前面的自动增益切换错配。
      if (_autoGain) {
        _gainDb = db;
        notifyListeners();
        return;
      }
      await ticket.session.client.setGainDb(db);
      ticket.assertCurrent();
      _gainDb = db;
      notifyListeners();
    });
  }

  @override
  Future<void> setAutoGain(bool on) async {
    final client = _client;
    if (_status != ConnectionStatus.connected || client == null) {
      throw StateError('未连接 rtl_tcp，无法切换自动增益');
    }
    return _enqueueRadioControl('切换自动增益', (ticket) async {
      final previous = _autoGain;
      await ticket.session.client.setGainMode(automatic: on);
      ticket.assertCurrent();
      try {
        // 同步 RTL2832 芯片数字 AGC（0x08）：开 AGC 时打开，切手动时关闭。
        await ticket.session.client.setAgcMode(on: on);
      } catch (agcError) {
        // 第二步失败且会话仍有效时，两级都尽力回滚；过期会话绝不碰硬件。
        ticket.assertCurrent();
        final rollbackFailures = <String>[];
        Future<void> rollback(
          String name,
          Future<void> Function() command,
        ) async {
          ticket.assertCurrent();
          try {
            await command();
            ticket.assertCurrent();
          } catch (rollbackError) {
            if (!ticket.isCurrent) throw ticket.cancellationError;
            rollbackFailures.add('$name（$rollbackError）');
          }
        }

        await rollback(
          '调谐器模式',
          () => ticket.session.client.setGainMode(automatic: previous),
        );
        await rollback(
          '芯片 AGC',
          () => ticket.session.client.setAgcMode(on: previous),
        );
        ticket.assertCurrent();
        final rollbackDetail = rollbackFailures.isEmpty
            ? '已回滚调谐器模式与芯片 AGC'
            : '回滚失败：${rollbackFailures.join('、')}';
        throw StateError('切换自动增益失败：芯片 AGC 设置失败（$agcError）；$rollbackDetail');
      }
      ticket.assertCurrent();
      _autoGain = on;
      notifyListeners();
    });
  }

  @override
  Future<void> setSampleRateHz(double hz) async {
    final options = _sampleRateOptionsHz;
    if (options == null || options.isEmpty) {
      throw StateError('后端未报告采样率档位，暂不可设置采样率');
    }
    if (!options.contains(hz)) {
      throw StateError('采样率 ${hz.round()} Hz 不在后端可接受档位内');
    }
    final client = _client;
    if (_status != ConnectionStatus.connected || client == null) {
      throw StateError('未连接 rtl_tcp，无法设置采样率');
    }
    return _enqueueRadioControl('设置采样率', (ticket) async {
      await ticket.session.client.setSampleRateHz(hz.round());
      ticket.assertCurrent();
      _sampleRateHz = hz;
      _demod = _buildDemod();
      notifyListeners();
    });
  }

  @override
  void setVolume(double v) {
    _volume = v.clamp(0.0, 1.0).toDouble();
    _sink.setVolume(_volume);
    notifyListeners();
  }

  @override
  void setMuted(bool m) {
    _muted = m;
    _sink.setMuted(m);
    notifyListeners();
  }

  @override
  void setSquelchEnabled(bool on) {
    _squelch.enabled = on;
    // 重新开关后让门按当前电平立即判定，不沿用旧 hangover。
    _squelch.reset();
    notifyListeners();
  }

  @override
  void setSquelchThresholdDb(double db) {
    // 用户手动拖滑杆 = 要手动控制：退出自动跟随，避免噪声底与拖杆打架
    //（对齐桌面 sliderPressed → 取消「自动门限」选中）。
    _squelch.autoThreshold = false;
    _squelch.thresholdDb = db.clamp(
      AppTokens.squelchThresholdMinDb,
      AppTokens.squelchThresholdMaxDb,
    );
    notifyListeners();
  }

  @override
  void setSquelchAuto(bool on) {
    _squelch.autoThreshold = on;
    if (on) {
      // 开启即按当前噪声底立即定一次门限（对齐桌面开启按钮时采样当前 floor）。
      _squelch.thresholdDb =
          (_squelch.noiseFloorDb + AppTokens.squelchAutoMarginDb).clamp(
            AppTokens.squelchThresholdMinDb,
            AppTokens.squelchThresholdMaxDb,
          );
    }
    notifyListeners();
  }

  @override
  void dispose() {
    _disposed = true;
    _sessionGeneration++;
    _invalidateRecordingStart();
    _userDisconnected = true;
    _invalidateRadioControls();
    unawaited(_liveAudioErrorSub?.cancel());
    _liveAudioErrorSub = null;
    _cancelIqWatchdog();
    _reconnectTimer?.cancel();
    _audioSub.cancel();
    _spectrumTimer?.cancel();
    if (_recSink != null) {
      // ChangeNotifier.dispose 必须保持 void；收尾失败通过可查询错误面暴露，
      // 同时接住异步异常，保留 _recSink 供后续 stop/dispose 重试。
      unawaited(
        stopRecording().then<void>(
          (_) {},
          onError: (Object error, StackTrace stackTrace) {
            _recordingFinalizationError = error;
            _recordingFinalizationStackTrace = stackTrace;
          },
        ),
      );
    }
    unawaited(_runSinkLifecycle(_sink.dispose));
    _teardownClient();
    unawaited(_spectrumCtrl.close());
    unawaited(_audioCtrl.close());
    super.dispose();
  }
}
