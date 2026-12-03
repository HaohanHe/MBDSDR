// 文件回放器：复用 mbdsdr/audio 通道，从磁盘 .wav（或裸 16-bit 小端 PCM）回放。
//
// ---------------------------------------------------------------
// 契约（在 PlatformPcmSink 的实时流 start/write/... 之上追加）
// ---------------------------------------------------------------
// | method        | 参数 map                                          | 返回 |
// |---------------|---------------------------------------------------|------|
// | `startFile`   | `{"path":String,"sampleRate":int,"channels":int,"generation":int}` | {} |
// | `pauseFile`   | 无                                                | {}   |
// | `resumeFile`  | 无                                                | {}   |
// | `stopFile`    | 无                                                | {}   |
// | `filePosition`| 无                         | `{generation,revision,positionMs,durationMs,playing,terminalState?,reason?}` |
//
// 原生 → Dart 事件（原生经同一通道 invokeMethod 推给 Dart 注册的 handler）：
//  - `onPosition`：`{generation,revision,positionMs,durationMs,playing}` 进度更新；
//  - `onComplete`：`{generation,revision,positionMs,durationMs,terminalState:"completed"}` 自然播完；
//  - `onFailed`：`{generation,revision,positionMs,durationMs,playing:false,terminalState:"failed",reason}` 截断或 I/O 失败。
// 事件与查询回复必须携带当前代与同代单调 revision；旧代、低 revision 与终态后的快照由 Dart 忽略。
//
// [云未编译·真机待验]：Android（MainActivity.kt 用第二个 AudioTrack MODE_STREAM
// 读文件 PCM）与 iOS（AppDelegate.swift 用 AVAudioFile + AVAudioPlayerNode）原生实现
// 已按本契约写入，但云 VM 无原生工具链，未编译/未链接/未真机出声。Dart 侧契约与
// 单测（mock 通道）已就绪。
library;

import 'dart:async';

import 'package:flutter/services.dart';

enum PlaybackTerminalState { completed, stopped, failed }

/// 回放进度/状态快照。
class PlaybackState {
  const PlaybackState({
    required this.positionMs,
    required this.durationMs,
    required this.playing,
    this.generation = 0,
    this.revision = 0,
    this.completed = false,
    this.terminalState,
    this.reason,
    this.stopOutcomeUncertain = false,
  });

  /// 当前播放位置（毫秒）。
  final int positionMs;

  /// 文件总时长（毫秒）；未知为 0。
  final int durationMs;

  /// 是否正在播放（暂停中为 false）。
  final bool playing;

  /// 当前播放代。
  final int generation;

  /// 同一代内单调递增的快照版本。
  final int revision;

  /// 是否已自然播完。
  final bool completed;

  /// 原生快照中的终态；null 表示仍在播放或暂停。
  final PlaybackTerminalState? terminalState;

  /// 回放失败原因；null 表示没有失败。
  final String? reason;

  /// 停止调用与原生对账均失败；无法确认当前是否仍在播放。
  final bool stopOutcomeUncertain;

  bool get isTerminal => terminalState != null;

  double get progress =>
      durationMs <= 0 ? 0 : (positionMs / durationMs).clamp(0.0, 1.0);

  static const PlaybackState idle = PlaybackState(
    positionMs: 0,
    durationMs: 0,
    playing: false,
  );
}

/// 文件回放器：封装上述通道方法与原生进度事件。
class FilePlayer {
  FilePlayer({MethodChannel? channel})
    : _channel = channel ?? const MethodChannel('mbdsdr/audio') {
    // 接收原生主动推来的 onPosition / onComplete / onFailed。
    _channel.setMethodCallHandler(_onNativeCall);
  }

  final MethodChannel _channel;
  final _stateCtrl = StreamController<PlaybackState>.broadcast();
  PlaybackState _state = PlaybackState.idle;
  int _playbackGeneration = 0;
  bool _disposed = false;
  bool _disposeComplete = false;
  bool _handlerRemoved = false;
  Future<void>? _disposeFuture;

  /// 是否已开始释放播放器。此后不再接受新的播放命令或原生事件。
  bool get isDisposed => _disposed;

  /// 当前状态（最新一次进度/完成事件）。
  PlaybackState get state => _state;

  /// 状态流（进度更新 / 播完 / 失败）。
  Stream<PlaybackState> get onState => _stateCtrl.stream;

  Future<dynamic> _onNativeCall(MethodCall call) async {
    if (_disposed) return;
    final a = (call.arguments as Map?) ?? const {};
    if (!_isCurrentGeneration(a)) return;
    final revision = _revisionOf(a);
    final terminalState = _terminalStateOf(a['terminalState']);
    switch (call.method) {
      case 'onPosition':
        _pushSnapshot(
          PlaybackState(
            positionMs: (a['positionMs'] as num?)?.toInt() ?? 0,
            durationMs: (a['durationMs'] as num?)?.toInt() ?? 0,
            playing: a['playing'] == true && terminalState == null,
            generation: _playbackGeneration,
            revision: revision,
            completed: terminalState == PlaybackTerminalState.completed,
            terminalState: terminalState,
            reason: a['reason'] as String?,
          ),
        );
      case 'onComplete':
        final durationMs =
            (a['durationMs'] as num?)?.toInt() ?? _state.durationMs;
        final positionMs = (a['positionMs'] as num?)?.toInt() ?? durationMs;
        _pushSnapshot(
          PlaybackState(
            positionMs: positionMs,
            durationMs: durationMs,
            playing: false,
            generation: _playbackGeneration,
            revision: revision,
            completed: true,
            terminalState: PlaybackTerminalState.completed,
          ),
        );
      case 'onFailed':
        final durationMs =
            (a['durationMs'] as num?)?.toInt() ?? _state.durationMs;
        final reason = a['reason'] as String? ?? 'playback failed';
        // Android 在自然播完后才关闭 AudioTrack/文件；close 失败是一次
        // 清理失败，不是对已完成播放的否认。保留 completed=true，同时把
        // 失败暴露给上层，后续 stop/dispose 才能继续重试释放。
        final completed = _state.terminalState == PlaybackTerminalState.completed &&
            reason.startsWith('resource close failed:');
        _pushSnapshot(
          PlaybackState(
            positionMs: (a['positionMs'] as num?)?.toInt() ?? _state.positionMs,
            durationMs: durationMs,
            playing: false,
            generation: _playbackGeneration,
            revision: revision,
            completed: completed,
            terminalState: PlaybackTerminalState.failed,
            reason: reason,
          ),
        );
    }
  }

  bool _isCurrentGeneration(Map<Object?, Object?> arguments) =>
      !_disposed &&
      (arguments['generation'] as num?)?.toInt() == _playbackGeneration;

  bool _isCurrentGenerationId(int generation) =>
      !_disposed && generation == _playbackGeneration;

  int _revisionOf(Map<Object?, Object?> arguments) =>
      (arguments['revision'] as num?)?.toInt() ?? _state.revision;

  PlaybackTerminalState? _terminalStateOf(Object? value) => switch (value) {
    'completed' => PlaybackTerminalState.completed,
    'stopped' => PlaybackTerminalState.stopped,
    'failed' => PlaybackTerminalState.failed,
    _ => null,
  };

  bool _pushSnapshot(PlaybackState s) {
    final cleanupFailureAfterCompletion =
        s.terminalState == PlaybackTerminalState.failed &&
        s.completed &&
        (s.reason?.startsWith('resource close failed:') ?? false);
    if (_disposed ||
        s.generation != _playbackGeneration ||
        (_state.isTerminal && !cleanupFailureAfterCompletion) ||
        s.revision < _state.revision) {
      return false;
    }
    _push(s);
    return true;
  }

  void _push(PlaybackState s) {
    if (_disposed) return;
    _state = s;
    if (!_stateCtrl.isClosed) _stateCtrl.add(s);
  }

  void _ensureActive() {
    if (_disposed) throw StateError('FilePlayer 已 dispose，不能再执行播放命令');
  }

  /// 打开文件并开始播放。[path] 为本应用录音目录下的 .wav 绝对路径。
  Future<void> startFile({
    required String path,
    required int sampleRate,
    int channels = 1,
  }) async {
    _ensureActive();
    final generation = ++_playbackGeneration;
    _push(
      PlaybackState(
        positionMs: 0,
        durationMs: 0,
        playing: true,
        generation: generation,
      ),
    );
    try {
      await _channel.invokeMethod<void>('startFile', {
        'path': path,
        'sampleRate': sampleRate,
        'channels': channels,
        'generation': generation,
      });
    } catch (_) {
      if (_isCurrentGenerationId(generation)) _push(PlaybackState.idle);
      rethrow;
    }
  }

  Future<void> pauseFile() async {
    _ensureActive();
    await _channel.invokeMethod<void>('pauseFile');
  }

  Future<void> resumeFile() async {
    _ensureActive();
    await _channel.invokeMethod<void>('resumeFile');
  }

  Future<void> stopFile() async {
    _ensureActive();
    final previousGeneration = _playbackGeneration;
    final previousState = _state;
    // 先使旧代事件失效；只有原生确认停止后才对外报告 idle。
    final stopGeneration = ++_playbackGeneration;
    try {
      await _channel.invokeMethod<void>('stopFile');
    } catch (error) {
      if (!_isCurrentGenerationId(stopGeneration)) rethrow;
      // 停止回复丢失不代表操作未生效；查询原生终态，避免把已停止的
      // 录音错误地恢复为仍在播放。
      try {
        final reply = await _channel.invokeMethod<Map<Object?, Object?>>(
          'filePosition',
        );
        if (!_isCurrentGenerationId(stopGeneration)) rethrow;
        final arguments = reply ?? const {};
        final nativeGeneration = (arguments['generation'] as num?)?.toInt();
        if (nativeGeneration == null) {
          throw StateError('filePosition omitted generation');
        }
        if (nativeGeneration == 0 || nativeGeneration != previousGeneration) {
          _push(
            PlaybackState(
              positionMs: 0,
              durationMs: 0,
              playing: false,
              terminalState: PlaybackTerminalState.stopped,
              reason: nativeGeneration == 0
                  ? arguments['reason'] as String?
                  : 'replaced',
            ),
          );
        } else {
          final terminalState = _terminalStateOf(arguments['terminalState']);
          final revision = _revisionOf(arguments);
          if (revision < previousState.revision) {
            throw StateError('filePosition returned a stale revision');
          }
          _playbackGeneration = previousGeneration;
          final reconciled = PlaybackState(
            positionMs:
                (arguments['positionMs'] as num?)?.toInt() ??
                previousState.positionMs,
            durationMs:
                (arguments['durationMs'] as num?)?.toInt() ??
                previousState.durationMs,
            playing: arguments['playing'] == true && terminalState == null,
            generation: previousGeneration,
            revision: revision,
            completed: terminalState == PlaybackTerminalState.completed,
            terminalState: terminalState,
            reason: arguments['reason'] as String?,
          );
          if (!_pushSnapshot(reconciled) && !previousState.isTerminal) {
            throw StateError('filePosition snapshot was rejected');
          }
        }
      } catch (reconcileError) {
        if (_isCurrentGenerationId(stopGeneration)) {
          _playbackGeneration = previousGeneration;
          _push(
            PlaybackState(
              positionMs: previousState.positionMs,
              durationMs: previousState.durationMs,
              playing: false,
              generation: previousGeneration,
              revision: previousState.revision,
              reason:
                  'stop outcome uncertain: $error; '
                  'reconciliation failed: $reconcileError',
              stopOutcomeUncertain: true,
            ),
          );
        }
      }
      rethrow;
    }
    if (!_isCurrentGenerationId(stopGeneration)) return;
    _push(PlaybackState.idle);
  }

  /// 查询进度。返回原生上报的 positionMs/durationMs/playing。
  Future<PlaybackState> queryPosition() async {
    _ensureActive();
    final generation = _playbackGeneration;
    final r = await _channel.invokeMethod<Map<Object?, Object?>>(
      'filePosition',
    );
    final a = r ?? const {};
    if (!_isCurrentGenerationId(generation) ||
        (a['generation'] as num?)?.toInt() != generation) {
      return _state;
    }
    final terminalState = _terminalStateOf(a['terminalState']);
    final s = PlaybackState(
      positionMs: (a['positionMs'] as num?)?.toInt() ?? 0,
      durationMs: (a['durationMs'] as num?)?.toInt() ?? 0,
      playing: a['playing'] == true && terminalState == null,
      generation: generation,
      revision: _revisionOf(a),
      completed: terminalState == PlaybackTerminalState.completed,
      terminalState: terminalState,
      reason: a['reason'] as String?,
    );
    return _pushSnapshot(s) ? s : _state;
  }

  /// 停止原生播放并释放事件流。
  ///
  /// 调用时立即使旧代事件失效并移除 channel handler；native stop 失败仍会关闭
  /// Dart 事件流并把异常返回给调用方。失败后的再次调用会重试 native stop。
  Future<void> dispose() {
    if (_disposeComplete) return Future<void>.value();
    final pending = _disposeFuture;
    if (pending != null) return pending;
    _disposed = true;
    _playbackGeneration++;
    if (!_handlerRemoved) {
      _channel.setMethodCallHandler(null);
      _handlerRemoved = true;
    }
    late final Future<void> completion;
    completion = _disposeOwned().whenComplete(() {
      if (identical(_disposeFuture, completion)) _disposeFuture = null;
    });
    _disposeFuture = completion;
    return completion;
  }

  Future<void> _disposeOwned() async {
    try {
      await _channel.invokeMethod<void>('stopFile');
    } finally {
      await _stateCtrl.close();
    }
    _disposeComplete = true;
  }
}
