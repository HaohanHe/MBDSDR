// FileRecordingSink 收尾所有权：delegate/metadata/sidecar 任一步失败后，
// 第二次 dispose 必须从保留的会话继续，最终发布一致的结果。
import 'dart:async';
import 'dart:convert';
import 'dart:io';
import 'dart:typed_data';

import 'package:flutter_test/flutter_test.dart';
import 'package:mbdsdr_mobile/audio/file_recording_sink.dart';
import 'package:mbdsdr_mobile/audio/pcm_sink.dart';
import 'package:mbdsdr_mobile/models/recording.dart';

const _baseMeta = RecordingMeta(
  startedAtEpochMs: 1234,
  frequencyHz: 145800000,
  mode: 'nfm',
  deviceSource: RecordingSource.connected,
);

class _FailOnceDelegate extends PcmSink {
  _FailOnceDelegate({this.failDispose = true});

  final bool failDispose;
  final failure = StateError('delegate dispose failed once');
  final disposeStarted = Completer<void>();
  Completer<void>? disposeGate;
  int disposeCalls = 0;
  int writes = 0;

  @override
  Future<void> start({int sampleRateHz = 48000, int channels = 1}) async {}

  @override
  void write(Float32List frame) => writes++;

  @override
  void setVolume(double v) {}

  @override
  void setMuted(bool m) {}

  @override
  Future<void> dispose() async {
    disposeCalls++;
    if (!disposeStarted.isCompleted) disposeStarted.complete();
    await disposeGate?.future;
    if (failDispose && disposeCalls == 1) throw failure;
  }
}

class _HeaderFailFile implements File {
  _HeaderFailFile(this._inner);

  final File _inner;

  @override
  String get path => _inner.path;

  @override
  Future<File> create({bool recursive = false, bool exclusive = false}) =>
      _inner.create(recursive: recursive, exclusive: exclusive);

  @override
  bool existsSync() => _inner.existsSync();

  @override
  void deleteSync({bool recursive = false}) =>
      _inner.deleteSync(recursive: recursive);

  @override
  RandomAccessFile openSync({FileMode mode = FileMode.read}) {
    final file = _inner.openSync(mode: mode);
    file.closeSync();
    return file;
  }

  @override
  dynamic noSuchMethod(Invocation invocation) => super.noSuchMethod(invocation);
}

int _u32(Uint8List bytes, int offset) =>
    ByteData.sublistView(bytes).getUint32(offset, Endian.little);

void main() {
  test('WAV 头写入失败：回收本轮文件与已启动 delegate', () async {
    final dir = await Directory.systemTemp.createTemp('recsinkheader');
    addTearDown(() => dir.delete(recursive: true));
    final delegate = _FailOnceDelegate(failDispose: false);
    final sink = FileRecordingSink(
      dir: dir,
      metaFactory: () => _baseMeta,
      delegate: delegate,
      sessionId: 'fixed',
    );
    final wav = File('${dir.path}/1234_145800000_nfm_fixed.wav');
    final sidecar = File('${dir.path}/1234_145800000_nfm_fixed.json');
    final files = <String, File>{
      wav.path: _HeaderFailFile(wav),
      sidecar.path: sidecar,
    };

    await expectLater(
      IOOverrides.runZoned(
        () => sink.start(),
        createFile: (path) => files[path]!,
      ),
      throwsA(isA<FileSystemException>()),
    );

    expect(await dir.list().toList(), isEmpty);
    expect(delegate.disposeCalls, 1);
    expect(sink.wavPath, isNull);
    expect(sink.result, isNull);
  });

  test('sidecar 同名冲突：保留既有文件并换后缀开启新会话', () async {
    final dir = await Directory.systemTemp.createTemp('recsinkcollision');
    addTearDown(() => dir.delete(recursive: true));
    final existing = File('${dir.path}/1234_145800000_nfm_fixed.json');
    await existing.writeAsString('existing recording');
    final sink = FileRecordingSink(
      dir: dir,
      metaFactory: () => _baseMeta,
      sessionId: 'fixed',
    );

    await sink.start();

    expect(await existing.readAsString(), 'existing recording');
    expect(sink.wavPath, endsWith('_fixed-1.wav'));
    await sink.dispose();
    expect(sink.result, isNotNull);
  });

  group('FileRecordingSink dispose retry ownership', () {
    test('delegate fail-once：停写、保留 abortedReason，第二次完成结果', () async {
      final dir = await Directory.systemTemp.createTemp('recsinkdelegate');
      addTearDown(() => dir.delete(recursive: true));
      final delegate = _FailOnceDelegate()..disposeGate = Completer<void>();
      final sink = FileRecordingSink(
        dir: dir,
        metaFactory: () => _baseMeta,
        delegate: delegate,
      );
      await sink.start();
      sink.write(Float32List.fromList([0.5, -0.5]));

      final firstDispose = sink.dispose(abortedReason: '传输中断');
      await delegate.disposeStarted.future;
      sink.write(Float32List.fromList([1.0]));
      expect(delegate.writes, 1);
      delegate.disposeGate!.complete();
      await expectLater(firstDispose, throwsA(same(delegate.failure)));

      expect(sink.result, isNull);
      expect(delegate.disposeCalls, 1);
      await expectLater(sink.start(), throwsStateError);
      expect(delegate.disposeCalls, 1);
      final wav = File(sink.wavPath!);
      final bytes = await wav.readAsBytes();
      expect(_u32(bytes, 40), 4);
      expect(
        await File(sink.wavPath!.replaceAll('.wav', '.json')).readAsString(),
        isEmpty,
      );

      await sink.dispose();
      expect(delegate.disposeCalls, 2);
      final result = sink.result!;
      expect(result.sampleCount, 2);
      expect(result.complete, isFalse);
      expect(result.abortedReason, '传输中断');
      final sidecar = File(sink.wavPath!.replaceAll('.wav', '.json'));
      final stored = RecordingMeta.fromJson(
        jsonDecode(await sidecar.readAsString()),
      );
      expect(stored!.abortedReason, '传输中断');
      expect(stored.sampleCount, 2);

      await sink.dispose();
      expect(delegate.disposeCalls, 2);
      expect(sink.result, same(result));
    });

    test('sidecar 写入失败：第二次 dispose 补写并发布同一 WAV 元数据', () async {
      final dir = await Directory.systemTemp.createTemp('recsinksidecar');
      addTearDown(() => dir.delete(recursive: true));
      final delegate = _FailOnceDelegate(failDispose: false);
      final sink = FileRecordingSink(
        dir: dir,
        metaFactory: () => _baseMeta,
        delegate: delegate,
      );
      await sink.start();
      sink.write(Float32List.fromList([0.25]));
      final sidecar = File(sink.wavPath!.replaceAll('.wav', '.json'));
      await sidecar.delete();
      await Directory(sidecar.path).create();

      await expectLater(
        sink.dispose(abortedReason: 'sidecar blocked'),
        throwsA(isA<FileSystemException>()),
      );
      expect(sink.result, isNull);
      expect(delegate.disposeCalls, 1);
      expect(_u32(await File(sink.wavPath!).readAsBytes(), 40), 2);

      await Directory(sidecar.path).delete();
      await sink.dispose();
      expect(delegate.disposeCalls, 1);
      expect(sink.result, isNotNull);
      expect(sink.result!.complete, isFalse);
      expect(sink.result!.abortedReason, 'sidecar blocked');
      final stored = RecordingMeta.fromJson(
        jsonDecode(await sidecar.readAsString()),
      );
      expect(stored!.wavFileName, sink.result!.wavFileName);
      expect(stored.sampleCount, 1);
    });

    test('metaFactory fail-once：已关闭 WAV 不被丢失，重试产出 no_samples', () async {
      final dir = await Directory.systemTemp.createTemp('recsinkmeta');
      addTearDown(() => dir.delete(recursive: true));
      final failure = StateError('metadata failed once');
      var factoryCalls = 0;
      final sink = FileRecordingSink(
        dir: dir,
        metaFactory: () {
          factoryCalls++;
          if (factoryCalls == 2) throw failure;
          return _baseMeta;
        },
      );
      await sink.start();

      await expectLater(sink.dispose(), throwsA(same(failure)));
      expect(sink.result, isNull);
      expect((await File(sink.wavPath!).readAsBytes()).length, 44);

      await sink.dispose();
      expect(factoryCalls, 3);
      expect(sink.result, isNotNull);
      expect(sink.result!.sampleCount, 0);
      expect(sink.result!.complete, isFalse);
      expect(sink.result!.abortedReason, contains('no_samples'));
    });
  });
}
