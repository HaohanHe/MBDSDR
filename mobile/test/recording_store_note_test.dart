// RecordingStore.updateNote：改备注只重写 sidecar JSON，校验身份并拒绝损坏/不一致文件。
import 'dart:convert';
import 'dart:io';

import 'package:flutter_test/flutter_test.dart';
import 'package:mbdsdr_mobile/models/recording.dart';
import 'package:mbdsdr_mobile/services/recording_store.dart';

void main() {
  late Directory dir;
  setUp(() {
    dir = Directory.systemTemp.createTempSync('mbdsdr_recmemo_');
  });
  tearDown(() {
    if (dir.existsSync()) dir.deleteSync(recursive: true);
  });

  RecordingMeta meta() => RecordingMeta(
    startedAtEpochMs: 1700000000000,
    frequencyHz: 145800000,
    mode: 'wfm',
    note: '旧备注',
    sessionId: 'sess-1',
    wavFileName: 'clip.wav',
  );

  test('updateNote 只改 sidecar JSON 的备注，WAV 不动，list 读回新备注', () async {
    final store = RecordingStore(dir: dir);
    final m = meta();
    File('${dir.path}/clip.wav').writeAsBytesSync(<int>[1, 2, 3, 4]);
    File('${dir.path}/clip.json').writeAsStringSync(jsonEncode(m.toJson()));

    await store.updateNote(m, '  NOAA-19  ');

    final raw = jsonDecode(File('${dir.path}/clip.json').readAsStringSync())
        as Map<String, dynamic>;
    expect(raw['note'], 'NOAA-19');
    expect(raw['frequencyHz'], 145800000);
    expect(File('${dir.path}/clip.wav').readAsBytesSync(), <int>[1, 2, 3, 4]);
    final listed = await store.list();
    expect(listed.single.note, 'NOAA-19');
  });

  test('sidecar 身份不一致拒绝改写；损坏 JSON 抛 FormatException', () async {
    final store = RecordingStore(dir: dir);
    final m = meta();
    final other = RecordingMeta(
      startedAtEpochMs: 1700000009999,
      frequencyHz: 145800000,
      mode: 'wfm',
      wavFileName: 'clip.wav',
    );
    File('${dir.path}/clip.json').writeAsStringSync(jsonEncode(other.toJson()));
    await expectLater(store.updateNote(m, 'x'), throwsStateError);

    File('${dir.path}/clip.json').writeAsStringSync('{bad json');
    await expectLater(store.updateNote(m, 'x'), throwsFormatException);
  });

  test('无 wavFileName 或 sidecar 不存在时静默返回（旧索引兼容）', () async {
    final store = RecordingStore(dir: dir);
    final noWav = RecordingMeta(
      startedAtEpochMs: 1700000000000,
      frequencyHz: 145800000,
      mode: 'wfm',
    );
    await store.updateNote(noWav, 'x'); // 不抛
    final m = meta();
    await store.updateNote(m, 'x'); // sidecar 不存在 → 不抛
  });
}
