// RecordingStore + FileRecordingSink 端到端：内存 PCM → 真 WAV → sidecar 索引 → 读回校验
// → 配对删除。全部用 Directory.systemTemp（云可写），不碰 path_provider 真机目录。
import 'dart:convert';
import 'dart:io';
import 'dart:typed_data';

import 'package:flutter_test/flutter_test.dart';
import 'package:mbdsdr_mobile/audio/file_recording_sink.dart';
import 'package:mbdsdr_mobile/audio/null_pcm_sink.dart';
import 'package:mbdsdr_mobile/models/recording.dart';
import 'package:mbdsdr_mobile/services/recording_store.dart';

void main() {
  group('RecordingStore 空态与端到端', () {
    test('空目录 list() 返回空（诚实空态，不预置假条目）', () async {
      final dir = await Directory.systemTemp.createTemp('recstore-empty');
      final store = RecordingStore(dir: dir);
      expect(await store.list(), isEmpty);
      await dir.delete(recursive: true);
    });

    test(
      '端到端：FileRecordingSink 写 WAV+sidecar → store.list 读回 → 配对删除',
      () async {
        final dir = await Directory.systemTemp.createTemp('recstore-e2e');
        final store = RecordingStore(dir: dir);

        // 模拟一段解调音频落盘。
        final sink = FileRecordingSink(
          dir: dir,
          metaFactory: () => RecordingMeta(
            startedAtEpochMs: DateTime.utc(
              2026,
              10,
              1,
              7,
              25,
              45,
            ).millisecondsSinceEpoch,
            frequencyHz: 145800000,
            mode: 'wfm',
            deviceSource: 'connected',
          ),
        );
        await sink.start(sampleRateHz: 48000, channels: 1);
        sink.write(Float32List.fromList([1.0, -1.0, 0.0, 0.5]));
        sink.write(Float32List.fromList([-0.5, 0.25]));
        await sink.dispose();

        final meta = sink.result!;
        expect(meta.sampleCount, 6);
        expect(meta.wavFileName, endsWith('.wav'));
        expect(meta.deviceSource, 'connected');
        expect(meta.complete, isTrue);
        expect(meta.abortedReason, isNull);
        expect(meta.durationMs, greaterThanOrEqualTo(0));

        // WAV 文件真实存在且头自洽（dataSize = 6 样本 * 2 = 12 字节）。
        final wavFile = File('${dir.path}/${meta.wavFileName}');
        expect(wavFile.existsSync(), isTrue);
        final wavBytes = await wavFile.readAsBytes();
        expect(ByteData.sublistView(wavBytes).getUint32(40, Endian.little), 12);
        expect(wavBytes.length, 44 + 12);

        // sidecar JSON 真实落盘且可 round-trip。
        final jsonName = meta.wavFileName!.replaceAll(
          RegExp(r'\.wav$'),
          '.json',
        );
        final sidecar = File('${dir.path}/$jsonName');
        expect(sidecar.existsSync(), isTrue);
        final decoded = jsonDecode(await sidecar.readAsString()) as Map;
        expect(decoded['sampleCount'], 6);
        expect(decoded['deviceSource'], 'connected');
        expect(decoded['frequencyHz'], 145800000);

        // store.list 读回一条。
        final list = await store.list();
        expect(list.length, 1);
        expect(list.single.frequencyHz, 145800000);
        expect(list.single.sampleCount, 6);

        // 配对删除：wav 与 json 都消失。
        await store.delete(list.single);
        expect(wavFile.existsSync(), isFalse);
        expect(sidecar.existsSync(), isFalse);
        expect(await store.list(), isEmpty);

        await dir.delete(recursive: true);
      },
    );

    test('中断收尾：部分 WAV 的 complete=false 与原因写入 sidecar 并读回', () async {
      final dir = await Directory.systemTemp.createTemp('recstore-abort');
      final sink = FileRecordingSink(
        dir: dir,
        metaFactory: () => const RecordingMeta(
          startedAtEpochMs: 1000,
          frequencyHz: 145800000,
          mode: 'wfm',
        ),
      );
      await sink.start();
      sink.write(Float32List.fromList([0.5, -0.5]));
      await sink.dispose(abortedReason: '传输中断：测试错误');

      expect(sink.result!.complete, isFalse);
      expect(sink.result!.abortedReason, '传输中断：测试错误');
      final jsonName = sink.result!.wavFileName!.replaceAll('.wav', '.json');
      final decoded =
          jsonDecode(await File('${dir.path}/$jsonName').readAsString())
              as Map<String, dynamic>;
      expect(decoded['complete'], isFalse);
      expect(decoded['abortedReason'], '传输中断：测试错误');
      final stored = await RecordingStore(dir: dir).list();
      expect(stored.single.complete, isFalse);
      expect(stored.single.abortedReason, '传输中断：测试错误');
      await dir.delete(recursive: true);
    });

    test('旧 sidecar 保持未知；畸形 complete/abortedReason 被忽略', () async {
      final dir = await Directory.systemTemp.createTemp('recstore-compat');
      const oldMeta = RecordingMeta(
        startedAtEpochMs: 1000,
        frequencyHz: 145000000,
        mode: 'nfm',
      );
      final oldJson = oldMeta.toJson();
      expect(oldJson.containsKey('complete'), isFalse);
      expect(oldJson.containsKey('abortedReason'), isFalse);
      await File('${dir.path}/old.json').writeAsString(jsonEncode(oldJson));
      await File('${dir.path}/malformed.json').writeAsString(
        jsonEncode({
          ...oldJson,
          'startedAtEpochMs': 2000,
          'frequencyHz': 146000000,
          'complete': 'false',
          'abortedReason': 42,
        }),
      );

      final stored = await RecordingStore(dir: dir).list();
      expect(stored, hasLength(2));
      expect(stored.every((m) => m.complete == null), isTrue);
      expect(stored.every((m) => m.abortedReason == null), isTrue);
      final valid = RecordingMeta.fromJson({
        ...oldJson,
        'complete': false,
        'abortedReason': '看门狗中断',
      })!;
      expect(valid.complete, isFalse);
      expect(valid.abortedReason, '看门狗中断');
      await dir.delete(recursive: true);
    });

    test('list 按开始时间倒序；坏 sidecar 跳过', () async {
      final dir = await Directory.systemTemp.createTemp('recstore-order');
      final store = RecordingStore(dir: dir);

      Future<void> writeOne(int stamp, int hz) async {
        final s = FileRecordingSink(
          dir: dir,
          metaFactory: () => RecordingMeta(
            startedAtEpochMs: stamp,
            frequencyHz: hz,
            mode: 'nfm',
          ),
        );
        await s.start();
        s.write(Float32List.fromList([0.0]));
        await s.dispose();
      }

      await writeOne(1000, 144000000);
      await writeOne(3000, 145000000);
      await writeOne(2000, 146000000);

      // 注入一个损坏 sidecar（非法频率），应被跳过。
      await File(
        '${dir.path}/9999_bad.json',
      ).writeAsString('{"startedAtEpochMs":9999,"frequencyHz":0}');
      // 注入一个 JSON 语法损坏文件。
      await File('${dir.path}/8888_broken.json').writeAsString('{not json');

      final list = await store.list();
      // 只保留 3 条合法的，坏的被跳过。
      expect(list.length, 3);
      expect(list.map((m) => m.startedAtEpochMs).toList(), [3000, 2000, 1000]);
      await dir.delete(recursive: true);
    });

    test('delete 未命中静默返回，不删目录内其他文件', () async {
      final dir = await Directory.systemTemp.createTemp('recstore-delmiss');
      final store = RecordingStore(dir: dir);
      final s = FileRecordingSink(
        dir: dir,
        metaFactory: () => const RecordingMeta(
          startedAtEpochMs: 1,
          frequencyHz: 1000,
          mode: 'nfm',
        ),
      );
      await s.start();
      s.write(Float32List.fromList([0.0]));
      await s.dispose();
      // 删一条不存在的（时刻/频率不匹配）。
      await store.delete(
        const RecordingMeta(
          startedAtEpochMs: 99999,
          frequencyHz: 1,
          mode: 'nfm',
          wavFileName: 'missing.wav',
        ),
      );
      expect(await store.list(), hasLength(1));
      await dir.delete(recursive: true);
    });
    test('delete 拒绝目录穿越且不触碰库外文件', () async {
      final dir = await Directory.systemTemp.createTemp('recstore-traversal');
      final outside = File('${dir.path}/outside.wav');
      await outside.writeAsBytes([9, 9, 9]);
      final store = RecordingStore(dir: dir);

      await expectLater(
        store.delete(
          const RecordingMeta(
            startedAtEpochMs: 1,
            frequencyHz: 1000,
            mode: 'nfm',
            wavFileName: '../outside.wav',
          ),
        ),
        throwsArgumentError,
      );
      expect(await outside.readAsBytes(), [9, 9, 9]);
      await dir.delete(recursive: true);
    });

    test('delete 遇到损坏 sidecar 拒绝删除并保留 WAV', () async {
      final dir = await Directory.systemTemp.createTemp('recstore-corrupt-del');
      final wav = File('${dir.path}/broken.wav');
      final sidecar = File('${dir.path}/broken.json');
      await wav.writeAsBytes([1, 2, 3, 4]);
      await sidecar.writeAsString('{not json');
      final store = RecordingStore(dir: dir);
      const meta = RecordingMeta(
        startedAtEpochMs: 1,
        frequencyHz: 1000,
        mode: 'nfm',
        wavFileName: 'broken.wav',
      );

      await expectLater(store.delete(meta), throwsFormatException);
      expect(wav.existsSync(), isTrue);
      expect(sidecar.existsSync(), isTrue);
      await dir.delete(recursive: true);
    });

    test('delete 允许清理缺失 sidecar 的同名孤儿 WAV', () async {
      final dir = await Directory.systemTemp.createTemp('recstore-orphan-del');
      final wav = File('${dir.path}/orphan.wav');
      await wav.writeAsBytes([1, 2, 3, 4]);
      final store = RecordingStore(dir: dir);

      await store.delete(
        const RecordingMeta(
          startedAtEpochMs: 1,
          frequencyHz: 1000,
          mode: 'nfm',
          wavFileName: 'orphan.wav',
        ),
      );
      expect(wav.existsSync(), isFalse);
      await dir.delete(recursive: true);
    });
  });

  group('FileRecordingSink 行为', () {
    test('相同 metaFactory 连续录音：会话与文件名唯一，A 内容不变', () async {
      final dir = await Directory.systemTemp.createTemp('recsink-collision');
      addTearDown(() => dir.delete(recursive: true));
      RecordingMeta meta() => const RecordingMeta(
        startedAtEpochMs: 1000,
        frequencyHz: 145800000,
        mode: 'wfm',
      );
      FileRecordingSink createSink() =>
          FileRecordingSink(dir: dir, metaFactory: meta);

      final a = createSink();
      await a.start();
      a.write(Float32List.fromList([1.0, -1.0]));
      await a.dispose();
      final aWav = File(a.wavPath!);
      final aSidecar = File(
        '${dir.path}/${a.result!.wavFileName!.replaceAll('.wav', '.json')}',
      );
      final aWavBytes = await aWav.readAsBytes();
      final aSidecarText = await aSidecar.readAsString();

      final b = createSink();
      await b.start();
      b.write(Float32List.fromList([0.25, -0.25]));
      await b.dispose();

      expect(a.wavPath, isNot(b.wavPath));
      expect(a.result!.wavFileName, isNot(b.result!.wavFileName));
      expect(
        a.result!.toJson()['sessionId'],
        isNot(b.result!.toJson()['sessionId']),
      );
      expect(await aWav.readAsBytes(), orderedEquals(aWavBytes));
      expect(await aSidecar.readAsString(), aSidecarText);
      expect(
        await File(b.wavPath!).readAsBytes(),
        isNot(orderedEquals(aWavBytes)),
      );
      expect(await RecordingStore(dir: dir).list(), hasLength(2));
    });

    test('显式重复 sessionId：排他创建重试且不覆盖 A', () async {
      final dir = await Directory.systemTemp.createTemp('recsink-exclusive');
      addTearDown(() => dir.delete(recursive: true));
      RecordingMeta meta() => const RecordingMeta(
        startedAtEpochMs: 2000,
        frequencyHz: 146000000,
        mode: 'nfm',
      );
      FileRecordingSink createSink() => FileRecordingSink(
        dir: dir,
        metaFactory: meta,
        sessionId: 'fixed-session',
      );

      final a = createSink();
      await a.start();
      a.write(Float32List.fromList([0.5]));
      await a.dispose();
      final aWavBytes = await File(a.wavPath!).readAsBytes();
      final aSidecar = File(
        '${dir.path}/${a.result!.wavFileName!.replaceAll('.wav', '.json')}',
      );
      final aSidecarText = await aSidecar.readAsString();

      final b = createSink();
      await b.start();
      b.write(Float32List.fromList([-0.5]));
      await b.dispose();

      expect(a.wavPath, isNot(b.wavPath));
      expect(a.result!.sessionId, isNot(b.result!.sessionId));
      expect(await File(a.wavPath!).readAsBytes(), orderedEquals(aWavBytes));
      expect(await aSidecar.readAsString(), aSidecarText);
      expect(await RecordingStore(dir: dir).list(), hasLength(2));
    });

    test('仅 sidecar 冲突也重试，既有内容保持不变', () async {
      final dir = await Directory.systemTemp.createTemp('recsink-sidecar');
      addTearDown(() => dir.delete(recursive: true));
      const stem = '3000_147000000_wfm_orphan';
      final existing = File('${dir.path}/$stem.json');
      const sentinel = '{"sentinel":"keep"}';
      await existing.writeAsString(sentinel);
      final sink = FileRecordingSink(
        dir: dir,
        metaFactory: () => const RecordingMeta(
          startedAtEpochMs: 3000,
          frequencyHz: 147000000,
          mode: 'wfm',
        ),
        sessionId: 'orphan',
      );

      await sink.start();
      sink.write(Float32List.fromList([0.5]));
      await sink.dispose();

      expect(sink.result!.wavFileName, isNot('$stem.wav'));
      expect(await existing.readAsString(), sentinel);
      expect((await File(sink.wavPath!).readAsBytes()).length, greaterThan(44));
    });

    test('录干净信号：不应用 volume/muted；delegate 正常转发', () async {
      final dir = await Directory.systemTemp.createTemp('recsink-behavior');
      final delegate = NoOpSink(); // 不报错即可
      final s = FileRecordingSink(
        dir: dir,
        metaFactory: () => const RecordingMeta(
          startedAtEpochMs: 1,
          frequencyHz: 1000,
          mode: 'nfm',
        ),
        delegate: delegate,
      );
      await s.start();
      s.setVolume(0.1);
      s.setMuted(true); // 外放静音，但落盘仍应是满幅干净信号
      s.write(Float32List.fromList([1.0, -1.0]));
      await s.dispose();

      final wav = File('${dir.path}/${s.result!.wavFileName}');
      final bytes = await wav.readAsBytes();
      // 落盘 = 1.0,-1.0 → FF 7F 01 80（未被 muted 清零）。
      expect(bytes.sublist(44, 48), [0xFF, 0x7F, 0x01, 0x80]);
      await dir.delete(recursive: true);
    });
  });
}
