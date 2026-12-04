import 'dart:convert';

import '../models/bookmark.dart';
import '../models/radio_state.dart';
import '../models/recording.dart';
import '../services/ai_client.dart';
import '../services/radio_controller.dart';
import '../services/sat_passes_provider.dart';
import '../services/tle_client.dart';
import 'station_controller.dart';
import 'tokens.dart';

// ============================================================================
// 把 RadioApi 包装成 AI 可调用的工具集（function calling 真正调谐）。
// ----------------------------------------------------------------------------
// 所有工具的 execute 都不抛异常：参数缺失/越界统一返回 {ok:false,error:...}
// 的 JSON 文本，由对话层展示给用户，而不是让 AI 会话崩掉。
// ============================================================================

String _err(String message) =>
    jsonEncode(<String, dynamic>{'ok': false, 'error': message});

/// P0 断开诚实性：动作工具 execute 前判连接。未连接返回错误 JSON；
/// 已连接返回 null（放行）。
///
/// 红线（A4 §4-P0）：断开时 RadioController 的写方法是空安全 no-op、不抛异常，
/// 若不在此拦截就会一路回 ok:true，让模型误以为真调谐了接收机。
String? _disconnectError(RadioApi radio, String tool) {
  if (radio.status != ConnectionStatus.connected) {
    return _err('接收机未连接，无法执行 $tool');
  }
  return null;
}

/// 手动模式下被 gate 掉的动作统一回给模型的结果：不真正调谐，
/// 仅声明「未执行」，让模型据此向用户解释当前是手动模式。
String _gated(String toolName) => jsonEncode(<String, dynamic>{
  'ok': false,
  'gated': true,
  'error': '手动模式：未执行 $toolName',
  'hint': '当前为手动模式，AI 只对话不动作；切回「AI 接管」后才会真正调谐。',
});

String _telescopeSetupGuide(
  Map<String, dynamic> args,
  StationSnapshot? Function()? stationSnapshotProvider,
) {
  const Set<String> stages = <String>{
    'prepare',
    'mount_phone',
    'find_target',
    'check_alignment',
  };
  final String stage = args['stage'] is String
      ? (args['stage'] as String).trim()
      : 'prepare';
  if (!stages.contains(stage)) {
    return _err('stage 必须是 ${stages.join(' / ')}');
  }
  final Object? rawTarget = args['target_name'];
  if (rawTarget != null && rawTarget is! String) {
    return _err('target_name 必须是字符串');
  }
  final String target = (rawTarget as String?)?.trim() ?? '';
  if (target.length > 80) return _err('target_name 不能超过 80 个字符');
  final Object? rawFov = args['true_field_deg'];
  double? fov;
  if (rawFov != null) {
    if (rawFov is! num) return _err('true_field_deg 必须是数值');
    fov = rawFov.toDouble();
    if (!fov.isFinite || fov <= 0.0 || fov > 180.0) {
      return _err('true_field_deg 必须在 (0, 180] 度内');
    }
  }
  if (stationSnapshotProvider == null) {
    return jsonEncode(<String, dynamic>{
      'ok': false,
      'error': 'station_source_not_injected',
      'reason': '有效站址数据源未注入，不能把未知位置当作观测站',
    });
  }
  final StationSnapshot? snapshot = stationSnapshotProvider();
  final List<String> missing = <String>[
    if (snapshot == null) 'station',
  ];
  final List<String> warnings = <String>[
    if (fov != null && fov < 2.3)
      '真实视场小于 2.3°，目镜后窄视场不可靠；不要承诺自动认星或精指向',
  ];
  late String action;
  late final String expected;
  late final String nextStage;
  switch (stage) {
    case 'prepare':
      action = '先确认观测地点，再把望远镜三脚架放到平整、无遮挡的位置';
      expected = '应用里能看到有效站址；望远镜不会自动转动';
      nextStage = 'mount_phone';
      break;
    case 'mount_phone':
      action = '用手机广角镜头，把镜头中心对准目镜出瞳并夹稳；先不要开数字变焦';
      expected = '手机画面里能看到目镜中的亮星，且手机不会滑落';
      nextStage = 'find_target';
      break;
    case 'find_target':
      action = target.isEmpty
          ? '先找一颗亮星，打开指天视图，用底部左右 5° 按钮粗对齐'
          : '打开指天视图，把 $target 用底部左右 5° 按钮粗对齐';
      expected = target.isEmpty
          ? '准星下方出现星名或角距；只表示进入大致天区'
          : '尽量让 $target 位于准星附近；只表示进入大致天区';
      nextStage = 'check_alignment';
      break;
    case 'check_alignment':
      action = '打开天空页右上「两星校准」，按页面依次记录两颗亮星；残差预览通过后点「确认保存」';
      expected = '保存后指天视图与位姿上报才应用校准；未保存或档案损坏时不会当作已校准';
      nextStage = 'check_alignment';
      break;
    default:
      return _err('stage 参数非法');
  }
  if (snapshot == null) {
    action = '先到设置页填写或获取有效观测地点；$action';
  }
  return jsonEncode(<String, dynamic>{
    'ok': true,
    'plan_only': true,
    'stage': stage,
    'ready_for_target': snapshot != null,
    'station': snapshot == null
        ? null
        : <String, dynamic>{
            'available': true,
            'source': snapshot.source.name,
            'observed_at': snapshot.observedAt.toUtc().toIso8601String(),
          },
    'target_name': target.isEmpty ? null : target,
    'true_field_deg': fov,
    'current_step': <String, String>{
      'action': action,
      'expected': expected,
    },
    'next_stage': nextStage,
    'missing': missing,
    'warnings': warnings,
    'limits': <String>[
      '只指导到大致天区，不连接或转动望远镜/云台',
      '罗盘/IMU 户外观测波动常见，不承诺精准指向',
      '没有相机解算证据，不宣称自动认星或已完成校准',
    ],
  });
}

/// 由射频接口构造 AI 工具集。
///
/// [manualMode] 为 true 时进入「手动模式」：所有**会改变接收机状态/会话**的动作
/// （set_frequency / set_mode / set_gain / set_sample_rate /
/// start_recording / stop_recording）不再真正下发，
/// 而是返回 [_gated] 结果并出现在对话流里；只读的 get_status 保持可用
/// （读取不构成动作）。AI 接管（false，默认）时行为与历史完全一致。
///
/// [passesService] / [stationSnapshotProvider] 为只读卫星过境工具的数据源与
/// 已仲裁有效站址。预测前后都重新读取同一快照；等待期间过期、撤销或换源即
/// 拒绝返回旧预测。结果携带站址来源与来源观测时间，绝不回退到未仲裁设置。
///
/// [bookmarksProvider] / [recordingsProvider] 为只读查询工具 list_bookmarks /
/// list_recordings / get_recording_state 的真实数据源（生产注入
/// SettingsService.bookmarks / SettingsService.recordings 的实时视图）。
/// 缺省注入时相关工具回「数据源未注入」诚实错误——绝不回空列表冒充"没有书签/
/// 没有录音"，因为那可能是未接线而不是事实。
List<AiTool> buildRadioTools(
  RadioApi radio, {
  bool manualMode = false,
  SatPassesService? passesService,
  StationSnapshot? Function()? stationSnapshotProvider,
  List<Bookmark> Function()? bookmarksProvider,
  List<RecordingMeta> Function()? recordingsProvider,
}) {
  final List<AiTool> tools = <AiTool>[
    AiTool(
      name: 'set_frequency',
      description:
          '把 RTL-SDR 接收机调到指定中心频率。'
          '必须且只能提供 frequency_hz（整数 Hz）或 frequency_mhz（数字 MHz）之一。'
          '前置条件: 接收机必须已连接，未连接时返回「接收机未连接」错误而非假装调谐。'
          '失败恢复: 超出 24–1700 MHz 时返回范围错误——换范围内频率重试，不要重发同一越界值。'
          '副作用: 改变实际调谐频率（硬件状态），后续收听、静噪门、录制内容都以新频率为准。'
          '能力边界: 仅覆盖 RTL-SDR 硬件范围 24–1700 MHz。',
      parameters: const <String, dynamic>{
        'type': 'object',
        'properties': <String, dynamic>{
          'frequency_hz': <String, dynamic>{
            'type': 'integer',
            'description': '目标频率，单位 Hz，例如 109000000。',
            'minimum': AppTokens.freqMinHz,
            'maximum': AppTokens.freqMaxHz,
          },
          'frequency_mhz': <String, dynamic>{
            'type': 'number',
            'description': '目标频率，单位 MHz，例如 109.0。与 frequency_hz 二选一。',
          },
        },
        'required': <String>[],
      },
      execute: (Map<String, dynamic> args) async {
        try {
          final dc = _disconnectError(radio, 'set_frequency');
          if (dc != null) return dc;
          final hzArg = args['frequency_hz'];
          final mhzArg = args['frequency_mhz'];
          double? hz;
          if (hzArg is num) {
            hz = hzArg.toDouble();
          } else if (mhzArg is num) {
            hz = mhzArg.toDouble() * 1e6;
          }
          if (hz == null) {
            return _err('必须提供 frequency_hz 或 frequency_mhz 之一');
          }
          if (hz < AppTokens.freqMinHz || hz > AppTokens.freqMaxHz) {
            return _err(
              '频率超出 RTL-SDR 范围 '
              '${AppTokens.freqMinHz ~/ 1e6}–${AppTokens.freqMaxHz ~/ 1e6} MHz',
            );
          }
          await radio.setFrequencyHz(hz.round());
          return jsonEncode(<String, dynamic>{
            'ok': true,
            'frequency_hz': hz.round(),
          });
        } catch (e) {
          return _err('调谐失败: $e');
        }
      },
    ),
    AiTool(
      name: 'set_mode',
      description:
          '设置解调模式：nfm = 窄带调频（语音），wfm = 宽带调频（广播）。'
          '前置条件: 接收机必须已连接。'
          '失败恢复: 模式名无效时返回合法值列表（nfm / wfm）——按列表重试; '
          '缺 mode 参数时返回明确错误。'
          '副作用: 改变解调模式会影响音频输出与 start_recording 的录制内容。'
          '能力边界: 移动端仅支持 nfm / wfm 两种; 桌面端的 AM/CW/SSB 等模式本端未实现，'
          '不要向用户承诺。',
      parameters: const <String, dynamic>{
        'type': 'object',
        'properties': <String, dynamic>{
          'mode': <String, dynamic>{
            'type': 'string',
            'enum': <String>['nfm', 'wfm'],
          },
        },
        'required': <String>['mode'],
      },
      execute: (Map<String, dynamic> args) async {
        try {
          final dc = _disconnectError(radio, 'set_mode');
          if (dc != null) return dc;
          final raw = args['mode'];
          if (raw is! String) return _err('缺少 mode 参数（nfm / wfm）');
          final DemodMode mode;
          try {
            mode = DemodMode.values.byName(raw);
          } catch (_) {
            return _err('未知解调模式: $raw（应为 nfm 或 wfm）');
          }
          radio.setMode(mode);
          return jsonEncode(<String, dynamic>{'ok': true, 'mode': mode.name});
        } catch (e) {
          return _err('设置模式失败: $e');
        }
      },
    ),
    AiTool(
      name: 'set_gain',
      description:
          '设置增益：传 {auto: true} 启用 AGC，或传 {gain_db: 数字} '
          '手动指定增益（范围 0–49.6 dB）。'
          '前置条件: 接收机必须已连接。'
          '输入契约: auto（布尔）或 gain_db（数字）必须提供其一。'
          '失败恢复: gain_db 超出 0–49.6 时返回范围错误——换范围内值重试。'
          '副作用: auto=true 立即开启 AGC; auto=false 切手动。'
          '关键行为: gain_db 仅在 AGC 关闭时才真正生效——AGC 开启时手动增益只被保存、'
          '不应用到射频链路; 要用手动增益必须先 set_gain {auto: false}。'
          '能力边界: 仅设置接收增益; 本端无发射能力，不存在发射增益。',
      parameters: const <String, dynamic>{
        'type': 'object',
        'properties': <String, dynamic>{
          'auto': <String, dynamic>{
            'type': 'boolean',
            'description': '是否启用自动增益控制。',
          },
          'gain_db': <String, dynamic>{
            'type': 'number',
            'description': '手动增益，单位 dB，范围 0–49.6。',
            'minimum': AppTokens.gainMinDb,
            'maximum': AppTokens.gainMaxDb,
          },
        },
      },
      execute: (Map<String, dynamic> args) async {
        try {
          final dc = _disconnectError(radio, 'set_gain');
          if (dc != null) return dc;
          final auto = args['auto'];
          final db = args['gain_db'];
          if (auto is bool) {
            await radio.setAutoGain(auto);
            return jsonEncode(<String, dynamic>{'ok': true, 'auto_gain': auto});
          }
          if (db is num) {
            final d = db.toDouble();
            if (d < AppTokens.gainMinDb || d > AppTokens.gainMaxDb) {
              return _err(
                '增益超出范围 '
                '${AppTokens.gainMinDb}–${AppTokens.gainMaxDb} dB',
              );
            }
            await radio.setGainDb(d);
            return jsonEncode(<String, dynamic>{'ok': true, 'gain_db': d});
          }
          return _err('需要 auto（布尔）或 gain_db（数字）之一');
        } catch (e) {
          return _err('设置增益失败: $e');
        }
      },
    ),
    AiTool(
      name: 'set_sample_rate',
      description:
          '设置采样率（Hz），档位由后端能力决定（sample_rate_options_hz）。'
          '前置条件: 接收机必须已连接，且后端已报告可用档位。'
          '失败恢复: 后端未报告档位时直接失败并提示「暂不可设置」，'
          '不得按本地硬编码列表重试。'
          '副作用: 改变采样率会重建数据流，并决定可见带宽上限（约为采样率八成）。'
          '能力边界: 可选档位只来自后端 sample_rate_options_hz，前端不硬编码、不猜测。',
      parameters: const <String, dynamic>{
        'type': 'object',
        'properties': <String, dynamic>{
          'sample_rate_hz': <String, dynamic>{
            'type': 'number',
            'description': '采样率，单位 Hz；取值须在后端报告的档位内。',
          },
        },
        'required': <String>['sample_rate_hz'],
      },
      execute: (Map<String, dynamic> args) async {
        try {
          final dc = _disconnectError(radio, 'set_sample_rate');
          if (dc != null) return dc;
          final raw = args['sample_rate_hz'];
          if (raw is! num) return _err('缺少 sample_rate_hz 参数');
          final rate = raw.toDouble();
          final options = radio.sampleRateOptionsHz;
          if (options == null || options.isEmpty) {
            return _err('后端未报告采样率档位，暂不可设置采样率');
          }
          final ok = options.any((r) => (r - rate).abs() < 1);
          if (!ok) {
            return _err(
              '采样率必须取以下档位之一: '
              '${options.map((r) => '${(r / 1e6).toStringAsFixed(3)} MS/s').join(' / ')}',
            );
          }
          await radio.setSampleRateHz(rate);
          return jsonEncode(<String, dynamic>{
            'ok': true,
            'sample_rate_hz': rate.round(),
          });
        } catch (e) {
          return _err('设置采样率失败: $e');
        }
      },
    ),
    AiTool(
      name: 'start_recording',
      description:
          '开始把当前解调后的音频录制成本地 16-bit 单声道 WAV'
          '（过静噪门后"录听到的"），落盘 .wav + sidecar JSON，结束后可在录音列表回放。'
          '需已连接接收机；重复调用安全（已在录则不另开文件）。'
          '与桌面端 start_recording 对齐——桌面录原始 IQ（SigMF），本端录解调音频'
          '（WAV），产物不同但 AI 入口一致。'
          '前置条件: 接收机必须已连接，未连接时返回明确错误而非假装开录。'
          '副作用: 按过门音频持续写盘（约 32KB/s），长录制前确认存储余量; '
          '录制内容受当前静噪门限影响。'
          '失败恢复: 底层抛 StateError（未连接/未配录音目录）时诚实回错——'
          '先 get_status 确认连接，再重试。'
          '能力边界: 只录解调音频，不录原始 IQ; 手动模式下被 gate（仅记录不执行）。',
      parameters: const <String, dynamic>{
        'type': 'object',
        'properties': <String, dynamic>{},
      },
      execute: (Map<String, dynamic> args) async {
        try {
          final dc = _disconnectError(radio, 'start_recording');
          if (dc != null) return dc;
          if (radio.recording) {
            return jsonEncode(<String, dynamic>{
              'ok': true,
              'recording': true,
              'already_recording': true,
              'message': '已在录制中，无需重复开始',
            });
          }
          await radio.startRecording();
          return jsonEncode(<String, dynamic>{
            'ok': true,
            'recording': true,
            'message': '开始录制解调音频（WAV）',
            'frequency_hz': radio.freqHz,
            'mode': radio.mode.name,
          });
        } on StateError catch (e) {
          // 未连接 / 未配录音目录：诚实回错，绝不假装录上了。
          return _err('录制未开始: $e');
        } catch (e) {
          return _err('开始录制失败: $e');
        }
      },
    ),
    AiTool(
      name: 'stop_recording',
      description:
          '停止当前录制，收尾落盘 .wav + sidecar 并写入录音列表。'
          '未在录制时诚实返回（不报错、不造文件）。断连时也允许调用以收尾落盘。'
          '前置条件: 无（任意时刻可调，断连时也允许收尾）。'
          '失败恢复: 未在录制时返回「当前未在录制」而非报错——不要反复重试。'
          '副作用: 落盘并关闭文件句柄; 之后 start_recording 生成新文件而非续写。'
          '能力边界: 仅收尾本端（WAV）录制; 手动模式下被 gate（仅记录不执行）。',
      parameters: const <String, dynamic>{
        'type': 'object',
        'properties': <String, dynamic>{},
      },
      execute: (Map<String, dynamic> args) async {
        try {
          // stop 不做连接 gate：断连时也应能收尾；是否在录由底层判断。
          final meta = await radio.stopRecording();
          if (meta == null) {
            return jsonEncode(<String, dynamic>{
              'ok': true,
              'recording': false,
              'message': '当前未在录制',
            });
          }
          return jsonEncode(<String, dynamic>{
            'ok': true,
            'recording': false,
            'message': '已停止录制并落盘',
            'wav_file': meta.wavFileName,
            'duration_ms': meta.durationMs,
            'frequency_hz': meta.frequencyHz,
            'mode': meta.mode,
          });
        } catch (e) {
          return _err('停止录制失败: $e');
        }
      },
    ),
    AiTool(
      name: 'set_squelch',
      description:
          '设置静噪门控。可分别提供 enabled（是否使能静噪）、'
          'threshold_db（手动门限，dBFS，范围 -100 到 -20，越接近 0 越严）、'
          'auto（true = 门限自动跟随噪声底）；至少提供其中一项。'
          '同时给 threshold_db 时按手动门限生效并退出自动跟随。'
          '前置条件: 接收机必须已连接（只读门配置用 get_squelch_status，无需连接）。'
          '失败恢复: 三项全缺时返回明确错误——补齐至少一项后重试。'
          '副作用: 静噪门同时决定音频播出与 start_recording 的录制内容'
          '（录的是过门后的音频）——门限设太严会录不到弱信号。',
      parameters: const <String, dynamic>{
        'type': 'object',
        'properties': <String, dynamic>{
          'enabled': <String, dynamic>{'type': 'boolean'},
          'threshold_db': <String, dynamic>{
            'type': 'number',
            'minimum': AppTokens.squelchThresholdMinDb,
            'maximum': AppTokens.squelchThresholdMaxDb,
          },
          'auto': <String, dynamic>{'type': 'boolean'},
        },
      },
      execute: (Map<String, dynamic> args) async {
        try {
          final dc = _disconnectError(radio, 'set_squelch');
          if (dc != null) return dc;
          final enabled = args['enabled'];
          final threshold = args['threshold_db'];
          final auto = args['auto'];
          if (enabled == null && threshold == null && auto == null) {
            return _err('需要 enabled / threshold_db / auto 至少一项');
          }
          if (enabled is bool) radio.setSquelchEnabled(enabled);
          // 顺序：先自动跟随，再手动门限——同给 threshold_db 时手动覆盖自动，
          // 与频谱页拖门限滑杆「退出自动跟随」语义一致。
          if (auto is bool) radio.setSquelchAuto(auto);
          if (threshold is num) {
            radio.setSquelchThresholdDb(threshold.toDouble());
          }
          return jsonEncode(<String, dynamic>{
            'ok': true,
            'squelch_enabled': radio.squelchEnabled,
            'squelch_auto': radio.squelchAuto,
            'threshold_db': radio.squelchThresholdDb,
            'open': radio.squelchOpen,
          });
        } catch (e) {
          return _err('设置静噪失败: $e');
        }
      },
    ),
    AiTool(
      name: 'get_squelch_status',
      description:
          '只读：读取静噪门控状态——是否使能、是否自动门限、'
          '当前手动门限（dBFS）、门当前是否开门（true=送声）、实测解调电平（dBFS）。'
          '前置条件: 无，不需要接收机连接也可读取当前门配置。'
          '能力边界: 只读，不改变任何状态; level_db 为实时解调电平，仅在连接时有意义，'
          '未连接时不要据此判断信号有无。',
      parameters: const <String, dynamic>{
        'type': 'object',
        'properties': <String, dynamic>{},
      },
      execute: (Map<String, dynamic> args) async {
        try {
          return jsonEncode(<String, dynamic>{
            'ok': true,
            'squelch_enabled': radio.squelchEnabled,
            'squelch_auto': radio.squelchAuto,
            'threshold_db': radio.squelchThresholdDb,
            'open': radio.squelchOpen,
            'level_db': radio.squelchLevelDb,
          });
        } catch (e) {
          return _err('读取静噪状态失败: $e');
        }
      },
    ),
    AiTool(
      name: 'get_status',
      description:
          '读取当前接收机状态。返回连接状态机 status'
          '（connected/connecting/reconnecting/disconnected/error）、是否就绪 '
          'connected、错误原因 error_message，以及频率、模式、增益、采样率；'
          '并细化返回 recording 是否正在录制、volume/muted 播放侧状态、'
          'squelch 静噪门（enabled/auto/threshold_db/open/level_db）与 '
          'scan 范围扫描（scanning/scan_hz/scan_progress/paused）的实时真值。'
          '前置条件: 无（未连接也可查询，返回 disconnected 状态）。'
          '能力边界: 只读，不改变任何状态; 桌面端的 VFO 信道/网络音频等字段移动端没有，'
          '不要向用户编造这些字段。'
          '判读要点: 不要只看 connected 布尔——reconnecting 表示掉线后自动重连中'
          '（不是用户停手），error 时应读 error_message 拿真实失败原因再决定下一步。',
      parameters: const <String, dynamic>{
        'type': 'object',
        'properties': <String, dynamic>{},
      },
      execute: (Map<String, dynamic> args) async {
        try {
          return jsonEncode(<String, dynamic>{
            'ok': true,
            // connected 仅在真·数据流就绪时为 true；status 保留完整状态机语义，
            // 让 AI 能区分「空闲未连接(disconnected)」与「掉线自动重连中
            // (reconnecting)」——与桌面端 sourceTelemetry(connected) +
            // sourceDropped/sourceError/reconnectRequested 的多信号披露对齐，
            // 而不是把五态压成一个布尔导致 AI 误判为用户已停手。
            'connected': radio.status == ConnectionStatus.connected,
            'status': radio.status.name,
            'error_message': radio.errorMessage,
            'frequency_hz': radio.freqHz,
            'mode': radio.mode.name,
            'gain_db': radio.gainDb,
            'auto_gain': radio.autoGain,
            'sample_rate_hz': radio.sampleRateHz,
            // 细化段：全部为 RadioApi 实时真值（录制/播放/静噪门/范围扫描），
            // 未发生的动作不摆拍。
            'recording': radio.recording,
            'volume': radio.volume,
            'muted': radio.muted,
            'squelch': <String, dynamic>{
              'enabled': radio.squelchEnabled,
              'auto': radio.squelchAuto,
              'threshold_db': radio.squelchThresholdDb,
              'open': radio.squelchOpen,
              'level_db': radio.squelchLevelDb,
            },
            'scan': <String, dynamic>{
              'scanning': radio.scanning,
              'scan_hz': radio.scanHz,
              'scan_progress': radio.scanProgress,
              'paused': radio.scanPaused,
            },
          });
        } catch (e) {
          return _err('读取状态失败: $e');
        }
      },
    ),
    AiTool(
      name: 'predict_passes',
      description:
          '只读：预测某卫星未来数小时相对本站的过境（升/降时刻、'
          '最大仰角、方位）。数据源为真实 Celestrak TLE + 本地 SGP4；'
          '无 TLE / 无同名卫星 / 窗口内无过境时诚实返回空态，绝不编造。'
          '本工具只读、不需要接收机连接。'
          '前置条件: 需要已配置 TLE 数据源与有效测站坐标'
          '（手填/系统定位/USB GNSS/桌面网关）。'
          '失败恢复: 缺 TLE 数据源时返回「未配置」提示——检查网络后刷新; '
          '缺有效测站坐标时返回明确错误，检查定位/USB GNSS 或填写手填站址，'
          '不要向用户编造坐标或过境。',
      parameters: const <String, dynamic>{
        'type': 'object',
        'properties': <String, dynamic>{
          'satellite_name': <String, dynamic>{
            'type': 'string',
            'description': '卫星名称（大小写不敏感，如 "NOAA 19"）。',
          },
          'hours': <String, dynamic>{
            'type': 'number',
            'description': '预测未来多少小时（默认 48，范围 1–168）。',
            'minimum': 1,
            'maximum': 168,
          },
        },
        'required': <String>['satellite_name'],
      },
      execute: (Map<String, dynamic> args) async {
        if (passesService == null) {
          return _err('卫星过境预测未配置（缺少 TLE 数据源）');
        }
        final StationSnapshot? currentSnapshot = stationSnapshotProvider?.call();
        if (currentSnapshot == null) {
          return _err('没有有效测站坐标（手填/系统定位/USB GNSS/桌面网关），无法预测过境');
        }
        final rawName = args['satellite_name'];
        if (rawName is! String || rawName.trim().isEmpty) {
          return _err('缺少 satellite_name 参数');
        }
        var hours = 48.0;
        final rawHours = args['hours'];
        if (rawHours is num) {
          hours = rawHours.toDouble();
          if (hours < 1 || hours > 168) {
            return _err('hours 须在 1–168 之间');
          }
        }
        try {
          final passes = await passesService.predict(
            satelliteName: rawName.trim(),
            station: currentSnapshot.station,
            hours: hours,
          );
          final StationSnapshot? afterSnapshot = stationSnapshotProvider?.call();
          if (afterSnapshot == null || afterSnapshot != currentSnapshot) {
            return _err('预测期间有效测站坐标已过期、撤销或变更，拒绝返回旧站址预测');
          }
          if (passes.isEmpty) {
            return _err(
              '未来 ${hours.round()} 小时内无 ${rawName.trim()} 过境'
              '（窗口内无过境数据，不编造）',
            );
          }
          return jsonEncode(<String, dynamic>{
            'ok': true,
            'satellite': rawName.trim(),
            'station': <String, dynamic>{
              'lat_deg': currentSnapshot.lat,
              'lon_deg': currentSnapshot.lon,
              'alt_m': currentSnapshot.alt * 1000,
              'source': currentSnapshot.source.name,
              'observedAt': currentSnapshot.observedAt.toUtc().toIso8601String(),
            },
            'passes': passes
                .map(
                  (PredictedPass p) => <String, dynamic>{
                    'startUtc': p.startUtc.toUtc().toIso8601String(),
                    'endUtc': p.endUtc.toUtc().toIso8601String(),
                    'maxTimeUtc': p.maxTimeUtc.toUtc().toIso8601String(),
                    'maxElevationDeg': double.parse(
                      p.maxElevationDeg.toStringAsFixed(2),
                    ),
                    'azimuthDeg': double.parse(p.azimuthDeg.toStringAsFixed(2)),
                    'riseAzDeg': double.parse(p.riseAzDeg.toStringAsFixed(2)),
                    'setAzDeg': double.parse(p.setAzDeg.toStringAsFixed(2)),
                    'durationSec': p.durationSec,
                  },
                )
                .toList(),
          });
        } on TleFetchException catch (e) {
          return _err('无新鲜 TLE：$e');
        } on SatPassesException catch (e) {
          return _err(e.message);
        } catch (e) {
          return _err('过境预测失败: $e');
        }
      },
    ),
    AiTool(
      name: 'list_bookmarks',
      description:
          '只读：列出本机已保存的频点书签（名称/频率 Hz/解调模式/信道带宽），'
          '数据源为用户真实添加的书签列表。无书签时 bookmarks=[] 诚实空态，'
          '绝不预置电台名/假条目。'
          '前置条件: 需要书签数据源已注入（外壳接本地设置服务）；未注入时返回'
          '「数据源未注入」错误而非空列表——空列表会被误读成"用户没有书签"。'
          '失败恢复: 数据源未注入时告知用户本端当前无法读取书签，不要编造书签内容。'
          '能力边界: 只读；仅本机移动端书签，不读桌面端配置；name 可为空串'
          '（未命名，展示用频率占位），bandwidth_hz=0 表示未指定。',
      parameters: const <String, dynamic>{
        'type': 'object',
        'properties': <String, dynamic>{},
      },
      execute: (Map<String, dynamic> args) async {
        try {
          final provider = bookmarksProvider;
          if (provider == null) {
            return _err('书签数据源未注入，无法读取书签列表（不编造）');
          }
          final List<Bookmark> bookmarks = provider();
          return jsonEncode(<String, dynamic>{
            'ok': true,
            'count': bookmarks.length,
            'bookmarks': bookmarks
                .map(
                  (Bookmark b) => <String, dynamic>{
                    'name': b.name,
                    'frequency_hz': b.frequencyHz,
                    'mode': b.mode,
                    'bandwidth_hz': b.bandwidthHz,
                  },
                )
                .toList(growable: false),
          });
        } catch (e) {
          return _err('读取书签失败: $e');
        }
      },
    ),
    AiTool(
      name: 'list_recordings',
      description:
          '只读：列出本机已落盘的录制（开始时刻/频率/模式/时长/WAV 文件名/来源），'
          '数据源为真实录制收尾后写入的本地索引。无录制时 recordings=[] 诚实空态，'
          '绝不预置假文件。'
          '前置条件: 需要录音索引数据源已注入（外壳接本地设置服务）；未注入时返回'
          '「数据源未注入」错误而非空列表。'
          '失败恢复: 数据源未注入时告知用户本端当前无法读取录音列表，不要编造文件名。'
          '能力边界: 只读；仅本机移动端解调音频 WAV 录音索引，不含桌面端 IQ/SigMF 录制；'
          '旧索引缺字段（时长/文件名/来源）时如实为 null，不补默认值。',
      parameters: const <String, dynamic>{
        'type': 'object',
        'properties': <String, dynamic>{},
      },
      execute: (Map<String, dynamic> args) async {
        try {
          final provider = recordingsProvider;
          if (provider == null) {
            return _err('录音索引数据源未注入，无法读取录音列表（不编造）');
          }
          final List<RecordingMeta> metas = provider();
          return jsonEncode(<String, dynamic>{
            'ok': true,
            'count': metas.length,
            'recordings': metas
                .map(
                  (RecordingMeta r) => <String, dynamic>{
                    'started_at_ms': r.startedAtEpochMs,
                    'frequency_hz': r.frequencyHz,
                    'mode': r.mode,
                    'duration_ms': r.durationMs,
                    'wav_file': r.wavFileName,
                    'source': r.deviceSource,
                  },
                )
                .toList(growable: false),
          });
        } catch (e) {
          return _err('读取录音列表失败: $e');
        }
      },
    ),
    AiTool(
      name: 'get_recording_state',
      description:
          '只读：返回当前录制状态——recording 是否正在录、connected 接收机是否就绪、'
          'recordings_indexed 已入索引的录制条数（录音索引数据源注入时才返回）。'
          '前置条件: 无，不需要接收机连接；未连接时 recording 必为 false、connected=false。'
          '失败恢复: 读取异常时返回诚实错误，不要据此向用户宣布"正在录制"。'
          '能力边界: 只读；移动端无「值守录制/录制目录」概念（桌面端同名工具的这些字段'
          '在本端不存在），录制中的文件名/路径在 stop_recording 收尾落盘时才产生，此处不预支。',
      parameters: const <String, dynamic>{
        'type': 'object',
        'properties': <String, dynamic>{},
      },
      execute: (Map<String, dynamic> args) async {
        try {
          final provider = recordingsProvider;
          return jsonEncode(<String, dynamic>{
            'ok': true,
            'recording': radio.recording,
            'connected': radio.status == ConnectionStatus.connected,
            if (provider != null)
              'recordings_indexed': provider().length
            else
              'note': '录音索引数据源未注入，未返回 recordings_indexed',
          });
        } catch (e) {
          return _err('读取录制状态失败: $e');
        }
      },
    ),
    AiTool(
      name: 'get_scan_status',
      description:
          '只读：返回移动端范围扫描的实时状态——scanning 是否在扫、'
          'scan_hz 当前调谐频点（未扫描为 null）、scan_progress 进度 0..1、'
          'paused 是否暂停（暂停冻结频点调谐与驻留计时）。'
          '前置条件: 无，不需要接收机连接；未连接时 scanning 必为 false、scan_hz 为 null。'
          '失败恢复: 读取异常时返回诚实错误，不要臆测扫描进度。'
          '能力边界: 只读；这是移动端范围扫描（逐点真实调谐+真实电平量测），'
          '与桌面端扫描活动链路 get_scan_link_status（扫描→命中→驻留→解码→录制）'
          '不是同一功能，不要互相代入。',
      parameters: const <String, dynamic>{
        'type': 'object',
        'properties': <String, dynamic>{},
      },
      execute: (Map<String, dynamic> args) async {
        try {
          return jsonEncode(<String, dynamic>{
            'ok': true,
            'scanning': radio.scanning,
            'scan_hz': radio.scanHz,
            'scan_progress': radio.scanProgress,
            'paused': radio.scanPaused,
          });
        } catch (e) {
          return _err('读取扫描状态失败: $e');
        }
      },
    ),
    AiTool(
      name: 'telescope_setup_guide',
      description:
          '只读架设指导：按用户当前阶段返回“手机架上望远镜”的单一可执行步骤、'
          '做完会看到什么、有效站址来源与缺测项。可带 target_name 与真实视场。'
          '前置条件: 不需要接收机连接；有效站址源未注入时明确失败。'
          '失败恢复: stage/视场非法时按 schema 重试；缺站址先设置站址。'
          '副作用: 无硬件动作、不写盘、不联网。'
          '能力边界: 不连接硬件、不转动望远镜；工具本身不保存校准，用户需在'
          '「两星校准」界面确认保存；没有相机解算证据时不宣称自动认星或精对准。',
      parameters: const <String, dynamic>{
        'type': 'object',
        'properties': <String, dynamic>{
          'stage': <String, dynamic>{
            'type': 'string',
            'enum': <String>[
              'prepare',
              'mount_phone',
              'find_target',
              'check_alignment',
            ],
            'description': '用户当前阶段；未知时用 prepare',
          },
          'target_name': <String, dynamic>{
            'type': 'string',
            'maxLength': 80,
            'description': '可选目标名；未知不要编造',
          },
          'true_field_deg': <String, dynamic>{
            'type': 'number',
            'exclusiveMinimum': 0,
            'maximum': 180,
            'description': '可选真实视场（度）；未知不要估算',
          },
        },
        'required': <String>[],
      },
      execute: (Map<String, dynamic> args) async =>
          _telescopeSetupGuide(args, stationSnapshotProvider),
    ),
  ];

  if (!manualMode) return tools;

  // 手动模式：只读工具（get_status / get_squelch_status / predict_passes /
  // telescope_setup_guide / list_bookmarks / list_recordings /
  // get_recording_state / get_scan_status）全部放行（读取不构成动作），写动作包一层
  // gate——不调用 radio，返回
  // 「手动模式：未执行」的 JSON（由对话层 chip 原样展示）。
  // 新增写工具必须登记进本集合（有门语义测试钉死，漏登记即红）。
  const Set<String> mutatingTools = <String>{
    'set_frequency',
    'set_mode',
    'set_gain',
    'set_sample_rate',
    'start_recording',
    'stop_recording',
    'set_squelch',
  };
  return tools.map((AiTool t) {
    if (!mutatingTools.contains(t.name)) return t;
    return AiTool(
      name: t.name,
      description: t.description,
      parameters: t.parameters,
      execute: (Map<String, dynamic> args) =>
          Future<String>.value(_gated(t.name)),
    );
  }).toList();
}
