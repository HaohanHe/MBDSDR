// 真实文件录音 sink：把解调后的 Float32 帧量化成 16-bit 小端 PCM 写成本地 .wav，
// 并在结束时产出 sidecar JSON 与一条 [RecordingMeta] 索引。
//
// 设计要点（对齐 B3 方案 A）：
//  - 与 [RecordingPcmSink] 一致，**录干净解调音频**：此处不应用 volume/muted，
//    音量/静音只影响外放（delegate），不影响落盘；
//  - 若注入 [delegate]（如 PlatformPcmSink），录制不打断实时收听——帧同时落盘与出声；
//  - [start] 即开新会话（开时间戳文件名的 .wav）；[dispose] 关 WAV、写 sidecar、
//    把结果存进 [result]（供上层 SettingsService.addRecording）。
//
// 纯 dart:io，云内可单测；目录由调用方注入（真机传 RecordingStore 的录音目录）。
library;

import 'dart:convert';
import 'dart:io';
import 'dart:typed_data';

import '../models/recording.dart';
import 'pcm_codec.dart';
import 'pcm_sink.dart';
import 'wav_writer.dart';

/// 一次文件录音会话 sink。
///
/// 典型用法（端到端）：
/// ```dart
/// final sink = FileRecordingSink(
///   dir: await store.recordingsDir(),
///   metaFactory: () => RecordingMeta(
///     startedAtEpochMs: DateTime.now().millisecondsSinceEpoch,
///     frequencyHz: 145800000, mode: 'wfm', deviceSource: 'connected'),
/// );
/// await sink.start();
/// sink.write(frame);            // 逐帧落盘（并转发 delegate）
/// await sink.dispose();
/// final meta = sink.result!;     // 含 sampleCount/durationMs/wavFileName
/// settings.addRecording(meta);
/// ```
class FileRecordingSink implements PcmSink {
  FileRecordingSink({
    required Directory dir,
    required RecordingMeta Function() metaFactory,
    PcmSink? delegate,
    String? sessionId,
  }) : _dir = dir,
       _metaFactory = metaFactory,
       _delegate = delegate,
       _sessionId = sessionId;

  /// 同一进程内连续会话使用单调序号；跨进程同名由排他创建与重试兜底。
  static final String _sessionNamespace = DateTime.now().microsecondsSinceEpoch
      .toRadixString(36);
  static int _sessionSequence = 0;

  final Directory _dir;
  final RecordingMeta Function() _metaFactory;
  final PcmSink? _delegate;
  final String? _sessionId;

  WavWriter? _writer;
  String? _wavPath;
  String? _stem;
  String? _activeSessionId;
  int _sampleRateHz = 48000;
  int _channels = 1;
  bool _disposeRequested = false;
  bool _delegateDisposed = false;
  String? _disposeAbortedReason;
  Future<void>? _disposeFuture;

  /// 本次会话结束后产出的元数据（含 sidecar 扩展字段）；未 [dispose] 完成前为 null。
  RecordingMeta? result;

  /// 已开始写盘的 WAV 绝对路径（调试/回放用）。
  String? get wavPath => _wavPath;

  @override
  Future<void> start({int sampleRateHz = 48000, int channels = 1}) async {
    if (_writer != null || _disposeFuture != null) {
      throw StateError('上一录音尚未完成收尾，请先重试 dispose');
    }
    _sampleRateHz = sampleRateHz;
    _channels = channels;
    _disposeRequested = false;
    _delegateDisposed = false;
    _disposeAbortedReason = null;
    result = null;
    await _delegate?.start(sampleRateHz: sampleRateHz, channels: channels);

    // 人类可读前缀 + 每次 start 唯一的会话 ID：
    // <epochms>_<freq>_<mode>_<session>.wav。
    final base = _metaFactory();
    final stamp = base.startedAtEpochMs;
    final safeMode = base.mode.replaceAll(RegExp(r'[^A-Za-z0-9_]'), '');
    final sequence = _sessionSequence++;
    final requestedSessionId =
        _sessionId ?? '$_sessionNamespace-${sequence.toRadixString(36)}';
    final sessionId = requestedSessionId.replaceAll(
      RegExp(r'[^A-Za-z0-9_-]'),
      '_',
    );
    final baseSessionId = sessionId.isEmpty ? 'session' : sessionId;
    final baseStem = '${stamp}_${base.frequencyHz}_${safeMode}_$baseSessionId';
    if (!_dir.existsSync()) await _dir.create(recursive: true);
    try {
      await _openExclusiveSession(
        baseStem: baseStem,
        baseSessionId: baseSessionId,
        sampleRateHz: sampleRateHz,
        channels: channels,
      );
    } catch (error) {
      try {
        await _disposeDelegate();
      } catch (cleanupError) {
        throw StateError(
          '录音启动失败：$error；实时监听器清理也失败：$cleanupError',
        );
      }
      rethrow;
    }
  }

  String? _rollbackFailedStart(
    File wav,
    File sidecar,
    RandomAccessFile? raf, {
    required bool sidecarCreated,
  }) {
    final errors = <String>[];
    if (raf != null) {
      try {
        raf.closeSync();
      } catch (error) {
        errors.add('关闭 WAV 失败：$error');
      }
    }
    if (sidecarCreated) {
      try {
        sidecar.deleteSync();
      } catch (error) {
        errors.add('删除本轮 sidecar 失败：$error');
      }
    }
    try {
      wav.deleteSync();
    } catch (error) {
      errors.add('删除本轮 WAV 失败：$error');
    }
    return errors.isEmpty ? null : errors.join('；');
  }

  /// WAV 与 sidecar 作为一对排他创建；任一冲突都换会话后缀重试，
  /// 绝不截断已有文件。sidecar 先占位，dispose 时只写回本会话的预留文件。
  Future<void> _openExclusiveSession({
    required String baseStem,
    required String baseSessionId,
    required int sampleRateHz,
    required int channels,
  }) async {
    for (var attempt = 0; ; attempt++) {
      final suffix = attempt == 0 ? '' : '-$attempt';
      final stem = '$baseStem$suffix';
      final wav = File('${_dir.path}/$stem.wav');
      final sidecar = File('${_dir.path}/$stem.json');
      try {
        await wav.create(exclusive: true);
      } on FileSystemException {
        if (wav.existsSync()) continue;
        rethrow;
      }
      RandomAccessFile? raf;
      var sidecarCreated = false;
      try {
        raf = wav.openSync(mode: FileMode.writeOnly);
        await sidecar.create(exclusive: true);
        sidecarCreated = true;
        final writer = WavWriter(
          raf,
          sampleRateHz: sampleRateHz,
          channels: channels,
          bitsPerSample: 16,
        );
        _stem = stem;
        _activeSessionId = '$baseSessionId$suffix';
        _wavPath = wav.path;
        _writer = writer;
        return;
      } on FileSystemException {
        if (!sidecarCreated && sidecar.existsSync()) {
          final cleanupError = _rollbackFailedStart(
            wav,
            sidecar,
            raf,
            sidecarCreated: false,
          );
          if (cleanupError != null) {
            throw FileSystemException(cleanupError, wav.path);
          }
          continue;
        }
        final cleanupError = _rollbackFailedStart(
          wav,
          sidecar,
          raf,
          sidecarCreated: sidecarCreated,
        );
        if (cleanupError != null) {
          throw FileSystemException(cleanupError, wav.path);
        }
        rethrow;
      } catch (_) {
        final cleanupError = _rollbackFailedStart(
          wav,
          sidecar,
          raf,
          sidecarCreated: sidecarCreated,
        );
        if (cleanupError != null) {
          throw FileSystemException(cleanupError, wav.path);
        }
        rethrow;
      }
    }
  }

  @override
  void write(Float32List frame) {
    if (_disposeRequested) return;
    // 转发 delegate（实时收听）；录制本身即便 delegate 未 start 也安全。
    _delegate?.write(frame);
    final w = _writer;
    if (w == null) return; // 未 start：安全丢弃。
    // 录干净信号：volume/muted 默认 1.0/false，不缩放、不静音。
    w.write16BitPcm(floatTo16BitPcm(frame));
  }

  @override
  void setVolume(double v) => _delegate?.setVolume(v);

  @override
  void setMuted(bool m) => _delegate?.setMuted(m);

  @override
  Future<void> dispose({String? abortedReason}) {
    // 同步停止接收帧，但在全部关键清理成功前保留 writer/result 的重试所有权。
    _disposeRequested = true;
    if (abortedReason != null) _disposeAbortedReason = abortedReason;
    final pending = _disposeFuture;
    if (pending != null) return pending;
    late final Future<void> completion;
    completion = _disposeOwned().whenComplete(() {
      if (identical(_disposeFuture, completion)) _disposeFuture = null;
    });
    _disposeFuture = completion;
    return completion;
  }

  Future<void> _disposeOwned() async {
    final w = _writer;
    if (w != null) {
      await w.close();
      await _disposeDelegate();

      // 用 metaFactory() 取基础字段，再补落盘统计，写 sidecar。
      final base = _metaFactory();
      final effectiveAbortedReason =
          _disposeAbortedReason ??
          (w.sampleCount == 0 ? 'no_samples: 未收到音频样本' : null);
      final meta = RecordingMeta(
        startedAtEpochMs: base.startedAtEpochMs,
        frequencyHz: base.frequencyHz,
        mode: base.mode,
        note: base.note,
        sessionId: _activeSessionId,
        sampleRateHz: _sampleRateHz,
        channels: _channels,
        bitsPerSample: 16,
        sampleCount: w.sampleCount,
        durationMs: w.durationMs,
        wavFileName: '$_stem.wav',
        deviceSource:
            RecordingSource.normalize(base.deviceSource) ??
            RecordingSource.connected,
        complete: effectiveAbortedReason == null,
        abortedReason: effectiveAbortedReason,
      );
      final sidecar = File('${_dir.path}/$_stem.json');
      await sidecar.writeAsString(
        jsonEncode(meta.toJson()),
        mode: FileMode.writeOnly,
      );
      // sidecar 成功后才发布结果并释放 writer；任一步失败都留给下次 dispose 重试。
      result = meta;
      _writer = null;
      return;
    }
    await _disposeDelegate();
  }

  Future<void> _disposeDelegate() async {
    if (_delegateDisposed) return;
    await _delegate?.dispose();
    _delegateDisposed = true;
  }
}
