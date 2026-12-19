// 录音文件库：在应用文档目录下的 recordings/ 里真实读写 .wav + sidecar .json。
//
// 职责（对齐 B3 方案 A）：
//  - [recordingsDir]：应用文档目录/recordings/（不存在则递归创建）；测试可注入临时目录；
//  - [list]：读全部 *.json sidecar，RecordingMeta.fromJson 过滤坏项，按开始时间倒序；
//  - [delete]：按 sidecar 里的配对关系删 .wav 与 .json；任一不存在不报错。
//
// 安全红线：删除只发生在本库录音目录内——配对 .wav 的路径由 sidecar 文件名推导，
// 绝不引用目录外的路径。坏 sidecar（JSON 损坏/非法字段）被跳过，不抛、不崩。
library;

import 'dart:convert';
import 'dart:io';

import 'package:path_provider/path_provider.dart';

import '../models/recording.dart';

class RecordingStore {
  /// 测试可直接注入一个临时 [dir]；真机留空则用 path_provider 应用文档目录。
  RecordingStore({Directory? dir}) : _injectedDir = dir;

  final Directory? _injectedDir;

  Future<Directory> get _baseDir async =>
      _injectedDir ??
      Directory(
        '${(await getApplicationDocumentsDirectory()).path}/recordings',
      );

  /// 录音目录（recordings/），不存在则递归创建。
  Future<Directory> recordingsDir() async {
    final d = await _baseDir;
    if (!d.existsSync()) d.createSync(recursive: true);
    return d;
  }

  /// 列出全部真实录音（按开始时间倒序）。无 sidecar 时返回空列表——诚实空态，
  /// 不预置假条目。
  Future<List<RecordingMeta>> list() async {
    final dir = await recordingsDir();
    final out = <RecordingMeta>[];
    for (final entity in dir.listSync()) {
      if (entity is! File) continue;
      if (!entity.path.endsWith('.json')) continue;
      RecordingMeta? meta;
      try {
        meta = RecordingMeta.fromJson(jsonDecode(await entity.readAsString()));
      } catch (_) {
        meta = null; // 损坏 sidecar：跳过。
      }
      if (meta != null) out.add(meta);
    }
    out.sort((a, b) => b.startedAtEpochMs - a.startedAtEpochMs);
    return out;
  }

  /// 更新本库 sidecar JSON 中的备注（不改 WAV；身份校验同 delete）。
  Future<void> updateNote(RecordingMeta m, String note) async {
    final fileName = m.wavFileName;
    if (fileName == null ||
        fileName.isEmpty ||
        !RegExp(r'^[^/\\]+\.wav$').hasMatch(fileName)) {
      return; // 无本库配对文件（旧索引项）：只由 SettingsService 更新索引。
    }
    final dir = await recordingsDir();
    final sidecar = File(
      '${dir.path}/${fileName.substring(0, fileName.length - 4)}.json',
    );
    if (!await sidecar.exists()) return;
    final RecordingMeta? stored;
    try {
      stored = RecordingMeta.fromJson(
        jsonDecode(await sidecar.readAsString()),
      );
    } catch (error) {
      throw FormatException('录音 sidecar 损坏，未改备注：$error');
    }
    if (stored == null ||
        stored.startedAtEpochMs != m.startedAtEpochMs ||
        stored.frequencyHz != m.frequencyHz ||
        stored.wavFileName != fileName ||
        (m.sessionId != null &&
            stored.sessionId != null &&
            stored.sessionId != m.sessionId)) {
      throw StateError('录音 sidecar 与索引身份不一致，未改备注');
    }
    await sidecar.writeAsString(jsonEncode(stored.copyWithNote(note.trim())));
  }

  /// 删除索引条目对应的本库 WAV 与 sidecar JSON。
  ///
  /// 文件名必须是库内 basename，防止损坏索引把删除引到目录外。sidecar 存在时
  /// 校验身份后才删；sidecar 缺失时允许清理同名孤儿 WAV。任一删除失败都抛出，
  /// 调用方必须保留索引以便重试。
  Future<void> delete(RecordingMeta m) async {
    final fileName = m.wavFileName;
    if (fileName == null ||
        fileName.isEmpty ||
        !RegExp(r'^[^/\\]+\.wav$').hasMatch(fileName)) {
      throw ArgumentError('录音缺少安全的 WAV 文件名，无法配对删除');
    }
    final dir = await recordingsDir();
    final wav = File('${dir.path}/$fileName');
    final sidecar = File(
      '${dir.path}/${fileName.substring(0, fileName.length - 4)}.json',
    );

    if (await sidecar.exists()) {
      final RecordingMeta? stored;
      try {
        stored = RecordingMeta.fromJson(
          jsonDecode(await sidecar.readAsString()),
        );
      } catch (error) {
        throw FormatException('录音 sidecar 损坏，未删除：$error');
      }
      if (stored == null ||
          stored.startedAtEpochMs != m.startedAtEpochMs ||
          stored.frequencyHz != m.frequencyHz ||
          stored.wavFileName != fileName ||
          (m.sessionId != null &&
              stored.sessionId != null &&
              stored.sessionId != m.sessionId)) {
        throw StateError('录音 sidecar 与索引身份不一致，未删除');
      }
      await sidecar.delete();
    }
    if (await wav.exists()) await wav.delete();
  }
}
