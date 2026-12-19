import 'dart:io';

import 'package:flutter/material.dart';

import '../app/tokens.dart';
import '../models/radio_state.dart';
import '../models/recording.dart';
import '../services/radio_controller.dart';
import '../services/recording_store.dart';
import '../services/settings_service.dart';
import '../l10n/gen/app_localizations.dart';
import '../widgets/app_toast.dart';
import '../widgets/empty_state.dart';
import '../widgets/fade_slide_in.dart';

// ============================================================================
// 录音页：录音列表 + 真实删除 +（可选）文件回放。
// ----------------------------------------------------------------------------
// 诚实性说明：
//   * 真实文件录制链路已就绪：FileRecordingSink 把解调音频量化为 16-bit 小端 PCM
//     写成本机 .wav，并产出 sidecar JSON；录制结束由上层 addRecording 进本列表。
//   * 无录制时列表恒为空态「暂无录音」，绝不预置假条目；
//   * 删除是真实的：从索引 + RecordingStore 配对删 .wav/.json；
//   * 回放：若注入了 [onPlay]/[onStop]/[playing]，每条可播放项显示播放/停止按钮；
//     未注入时不渲染假播放按钮（原生 AudioTrack/AVAudioEngine 未真机验证前诚实空）。
// ============================================================================

class RecordingsPage extends StatelessWidget {
  const RecordingsPage({
    super.key,
    required this.radio,
    required this.settings,
    this.store,
    this.onPlay,
    this.onStop,
    this.playing,
    this.playbackError,
    this.onDismissPlaybackError,
    this.onOpenConnect,
  });

  final RadioApi radio;

  /// 未连接态「去连接」入口回调（外壳注入：切到频谱页连接接收机）。
  final VoidCallback? onOpenConnect;
  final SettingsService settings;

  /// 真实文件库；删除/清空必须等待配对文件删除成功后才更新索引。
  final RecordingStore? store;

  /// 注入后：有 wavFileName 的条目可点播放；未注入则不渲染播放按钮。
  final void Function(RecordingMeta meta)? onPlay;
  final void Function()? onStop;

  /// 当前正在播放的那条（用于切换图标）；未注入回放时为 null。
  final RecordingMeta? playing;

  /// 最近一次回放失败原因；为空时不展示错误，不改变录音列表的空态。
  final String? playbackError;

  /// 关闭回放错误条（外壳清空 playbackError）；为空时不显示关闭按钮。
  final VoidCallback? onDismissPlaybackError;

  void _showMessage(
    BuildContext context,
    String message, {
    bool error = false,
  }) {
    AppToast.show(context, message, error: error);
  }

  /// 删除失败的用户可读原因：文件系统异常取底层消息，其他异常不暴露原始类名/堆栈。
  String _deleteErrorReason(Object error, AppLocalizations l10n) {
    if (error is FileSystemException) {
      final String detail = (error.osError?.message ?? error.message).trim();
      if (detail.isNotEmpty) return detail;
    }
    return l10n.recordingsDeleteFailedHint;
  }

  Future<void> _confirmDelete(BuildContext context, RecordingMeta meta) async {
    final AppLocalizations l10n = AppLocalizations.of(context)!;
    final String mhz = (meta.frequencyHz / 1e6).toStringAsFixed(4);
    final String notePart = meta.note.trim().isEmpty
        ? ''
        : ' · ${meta.note.trim()}';
    final String summary = '$mhz MHz$notePart';
    final ok = await showDialog<bool>(
      context: context,
      builder: (ctx) => AlertDialog(
        backgroundColor: AppTokens.bgBar,
        title: Text(l10n.recordingsDeleteTitle, style: AppTokens.sectionTitle),
        content: Text(l10n.recordingsDeleteBodyDetail(summary), style: AppTokens.body),
        actions: [
          TextButton(
            onPressed: () => Navigator.pop(ctx, false),
            child: Text(l10n.chatCancel),
          ),
          TextButton(
            onPressed: () => Navigator.pop(ctx, true),
            child: Text(
              l10n.recordingsDeleteAction,
              style: TextStyle(color: AppTokens.danger),
            ),
          ),
        ],
      ),
    );
    if (ok != true || !context.mounted) return;
    final recordingStore = store;
    if (recordingStore == null) {
      _showMessage(context, l10n.recordingsStoreUnavailable, error: true);
      return;
    }
    try {
      await recordingStore.delete(meta);
      if (!context.mounted) return;
      settings.removeRecording(meta);
      _showMessage(context, l10n.recordingsDeletedOne);
    } catch (error) {
      if (!context.mounted) return;
      _showMessage(
        context,
        l10n.recordingsDeleteFailed(_deleteErrorReason(error, l10n)),
        error: true,
      );
    }
  }

  Future<void> _editNote(BuildContext context, RecordingMeta meta) async {
    final AppLocalizations l10n = AppLocalizations.of(context)!;
    final String? result = await showDialog<String>(
      context: context,
      builder: (ctx) => _EditNoteDialog(initial: meta.note),
    );
    if (result == null || !context.mounted) return;
    final String note = result.trim();
    try {
      final recordingStore = store;
      if (recordingStore != null) {
        await recordingStore.updateNote(meta, note);
      }
      settings.updateRecordingNote(meta, note);
      if (!context.mounted) return;
      _showMessage(context, l10n.recordingsNoteSaved);
    } catch (error) {
      if (!context.mounted) return;
      _showMessage(context, l10n.recordingsNoteSaveFailed, error: true);
    }
  }

  Future<void> _confirmClear(
    BuildContext context,
    List<RecordingMeta> recordings,
  ) async {
    final AppLocalizations l10n = AppLocalizations.of(context)!;
    final ok = await showDialog<bool>(
      context: context,
      builder: (ctx) => AlertDialog(
        backgroundColor: AppTokens.bgBar,
        title: Text(l10n.recordingsClearTitle, style: AppTokens.sectionTitle),
        content: Text(
          l10n.recordingsClearBodyCount(recordings.length),
          style: AppTokens.body,
        ),
        actions: [
          TextButton(
            onPressed: () => Navigator.pop(ctx, false),
            child: Text(l10n.chatCancel),
          ),
          TextButton(
            onPressed: () => Navigator.pop(ctx, true),
            child: Text(
              l10n.recordingsClearAction,
              style: TextStyle(color: AppTokens.danger),
            ),
          ),
        ],
      ),
    );
    if (ok != true || !context.mounted) return;
    final recordingStore = store;
    if (recordingStore == null) {
      _showMessage(context, l10n.recordingsStoreUnavailable, error: true);
      return;
    }
    final entries = List<RecordingMeta>.of(settings.recordings);
    final deleted = <RecordingMeta>[];
    final failures = <String>[];
    for (final meta in entries) {
      try {
        await recordingStore.delete(meta);
        deleted.add(meta);
      } catch (error) {
        failures.add(
          '${meta.wavFileName ?? meta.frequencyHz.toString()}: '
          '${_deleteErrorReason(error, l10n)}',
        );
      }
    }
    if (!context.mounted) return;
    for (final meta in deleted) {
      settings.removeRecording(meta);
    }
    if (failures.isEmpty) {
      _showMessage(context, l10n.recordingsClearedAll);
    } else {
      _showMessage(
        context,
        l10n.recordingsPartialDeleteFailed(failures.join('；')),
        error: true,
      );
    }
  }

  @override
  Widget build(BuildContext context) {
    final AppLocalizations l10n = AppLocalizations.of(context)!;
    // 监听 settings：删除/清空索引后立即重建列表。
    return ListenableBuilder(
      listenable: settings,
      builder: (context, _) {
        final recordings = settings.recordings;
        return Scaffold(
          backgroundColor: AppTokens.bgMain,
          appBar: AppBar(
            backgroundColor: AppTokens.bgBar,
            title: Text(l10n.navRecordings, style: AppTokens.appTitle),
            actions: [
              IconButton(
                tooltip: l10n.recordingsClearAction,
                icon: const Icon(Icons.delete_sweep_outlined),
                onPressed: recordings.isEmpty
                    ? null
                    : () => _confirmClear(context, recordings),
              ),
            ],
          ),
          body: Column(
            children: [
              if (playbackError != null)
                Container(
                  width: double.infinity,
                  margin: const EdgeInsets.fromLTRB(
                    AppTokens.spacingM,
                    AppTokens.spacingM,
                    AppTokens.spacingM,
                    0,
                  ),
                  padding: const EdgeInsets.all(AppTokens.spacingL),
                  decoration: AppTokens.cardDecoration(),
                  child: Row(
                    crossAxisAlignment: CrossAxisAlignment.start,
                    children: [
                      const Icon(
                        Icons.error_outline,
                        color: AppTokens.danger,
                        size: AppTokens.iconSizeInlineLg,
                      ),
                      const SizedBox(width: AppTokens.spacingM),
                      Expanded(
                        child: Text(
                          l10n.recordingsPlaybackFailed(playbackError ?? ''),
                          style: AppTokens.body.copyWith(
                            color: AppTokens.danger,
                          ),
                        ),
                      ),
                      if (onDismissPlaybackError != null)
                        IconButton(
                          key: const ValueKey<String>(
                            'recordings-playback-error-dismiss',
                          ),
                          tooltip: l10n.spectrumClear,
                          icon: const Icon(
                            Icons.close,
                            size: AppTokens.iconSizeInline,
                          ),
                          onPressed: onDismissPlaybackError,
                        ),
                    ],
                  ),
                ),
              if (playing != null)
                _ReplayStatusBar(playing: playing!)
              else
                _AudioRoutingStatus(radio: radio, onOpenConnect: onOpenConnect),
              Expanded(
                child: recordings.isEmpty
                    ? EmptyState.noRecordings(context)
                    : _RecordingList(
                        recordings: recordings,
                        onDelete: (m) => _confirmDelete(context, m),
                        onEditNote: (m) => _editNote(context, m),
                        onPlay: onPlay,
                        onStop: onStop,
                        playing: playing,
                      ),
              ),
            ],
          ),
        );
      },
    );
  }
}

/// 回放（非实时）状态行：录音文件回放期间替掉实时收音状态，
/// 避免把文件回放误读成「正在收音」。
class _ReplayStatusBar extends StatelessWidget {
  const _ReplayStatusBar({required this.playing});

  final RecordingMeta playing;

  @override
  Widget build(BuildContext context) {
    final AppLocalizations l10n = AppLocalizations.of(context)!;
    final mhz = (playing.frequencyHz / 1e6).toStringAsFixed(4);
    return Container(
      margin: const EdgeInsets.all(AppTokens.spacingM),
      padding: const EdgeInsets.all(AppTokens.spacingM),
      decoration: AppTokens.cardDecoration(),
      child: Row(
        children: [
          const Icon(
            Icons.play_circle_outline,
            size: AppTokens.iconSizeInlineLg,
            color: AppTokens.warning,
          ),
          const SizedBox(width: AppTokens.spacingM),
          Expanded(
            child: Text(
              l10n.recordingsPlayingNonRealtime(
                mhz,
                playing.mode.toUpperCase(),
              ),
              style: AppTokens.auxiliary,
            ),
          ),
        ],
      ),
    );
  }
}

/// 安静的真实音频路由状态行：连接 / 静噪门 / 当前频率模式。
class _AudioRoutingStatus extends StatelessWidget {
  const _AudioRoutingStatus({required this.radio, this.onOpenConnect});

  final RadioApi radio;
  final VoidCallback? onOpenConnect;

  @override
  Widget build(BuildContext context) {
    final AppLocalizations l10n = AppLocalizations.of(context)!;
    final conn = switch (radio.status) {
      ConnectionStatus.connected => l10n.recordingsStatusRadioing,
      ConnectionStatus.connecting => l10n.recordingsStatusConnecting,
      ConnectionStatus.reconnecting => l10n.recordingsStatusReconnecting,
      ConnectionStatus.error => l10n.recordingsStatusError,
      ConnectionStatus.disconnected => l10n.connStatusDisconnected,
    };
    final gate = radio.squelchEnabled
        ? (radio.squelchOpen
              ? l10n.recordingsSquelchOpen
              : l10n.recordingsSquelchClosed)
        : l10n.recordingsSquelchBypass;
    final mhz = (radio.freqHz / 1e6).toStringAsFixed(4);
    final connected = radio.status == ConnectionStatus.connected;
    final disconnected = radio.status == ConnectionStatus.disconnected;
    return Container(
      margin: const EdgeInsets.all(AppTokens.spacingM),
      padding: const EdgeInsets.all(AppTokens.spacingM),
      decoration: AppTokens.cardDecoration(),
      child: Row(
        children: [
          Icon(
            connected ? Icons.radio_button_checked : Icons.radio_button_off,
            size: AppTokens.iconSizeInlineLg,
            color: connected
                ? AppTokens.success
                : AppTokens.textAt(AppTokens.textAlphaFaint),
          ),
          const SizedBox(width: AppTokens.spacingM),
          // 未连接时给任务化文案（录制前要先连接收机），不拿「静噪旁路」等术语说事。
          Expanded(
            child: Text(
              disconnected ? l10n.recordingsDisconnectedHint : '$conn · $gate',
              style: AppTokens.auxiliary,
            ),
          ),
          if (disconnected && onOpenConnect != null)
            TextButton(
              onPressed: onOpenConnect,
              child: Text(l10n.recordingsGoConnect),
            ),
          // 未连接时不显示 144.0000 MHz 默认读数，避免误以为正在收音。
          if (connected)
            Text('$mhz MHz · ${radio.mode.label}', style: AppTokens.mono),
        ],
      ),
    );
  }
}

class _EditNoteDialog extends StatefulWidget {
  const _EditNoteDialog({required this.initial});

  final String initial;

  @override
  State<_EditNoteDialog> createState() => _EditNoteDialogState();
}

class _EditNoteDialogState extends State<_EditNoteDialog> {
  late final TextEditingController _ctrl = TextEditingController(
    text: widget.initial,
  );

  @override
  void dispose() {
    _ctrl.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    final AppLocalizations l10n = AppLocalizations.of(context)!;
    return AlertDialog(
      backgroundColor: AppTokens.bgBar,
      title: Text(l10n.recordingsEditNoteTitle, style: AppTokens.sectionTitle),
      content: TextField(
        key: const ValueKey<String>('recordings-note-field'),
        controller: _ctrl,
        autofocus: true,
        maxLength: 80,
        style: AppTokens.body,
        decoration: InputDecoration(hintText: l10n.recordingsEditNoteHint),
      ),
      actions: <Widget>[
        TextButton(
          onPressed: () => Navigator.pop(context),
          child: Text(l10n.chatCancel),
        ),
        TextButton(
          key: const ValueKey<String>('recordings-note-save'),
          onPressed: () => Navigator.pop(context, _ctrl.text),
          child: Text(l10n.recordingsNoteSave),
        ),
      ],
    );
  }
}

/// 录音列表排序方式；默认 [newest] 保持 settings.recordings 既有顺序（新录制在前）。
enum _RecordingSort { newest, oldest, frequency }

class _RecordingList extends StatefulWidget {
  const _RecordingList({
    required this.recordings,
    required this.onDelete,
    this.onEditNote,
    this.onPlay,
    this.onStop,
    this.playing,
  });

  final List<RecordingMeta> recordings;
  final void Function(RecordingMeta meta) onDelete;
  final void Function(RecordingMeta meta)? onEditNote;
  final void Function(RecordingMeta meta)? onPlay;
  final void Function()? onStop;
  final RecordingMeta? playing;

  @override
  State<_RecordingList> createState() => _RecordingListState();
}

class _RecordingListState extends State<_RecordingList> {
  final TextEditingController _searchCtrl = TextEditingController();
  String _query = '';
  _RecordingSort _sort = _RecordingSort.newest;

  @override
  void dispose() {
    _searchCtrl.dispose();
    super.dispose();
  }

  String _fmtTime(DateTime t) {
    String two(int n) => n.toString().padLeft(2, '0');
    return '${t.year}-${two(t.month)}-${two(t.day)} '
        '${two(t.hour)}:${two(t.minute)}';
  }

  String _fmtMhz(RecordingMeta r) =>
      (r.frequencyHz / 1e6).toStringAsFixed(4);

  String _sortLabel(AppLocalizations l10n) => switch (_sort) {
    _RecordingSort.newest => l10n.recordingsSortNewest,
    _RecordingSort.oldest => l10n.recordingsSortOldest,
    _RecordingSort.frequency => l10n.recordingsSortFrequency,
  };

  List<RecordingMeta> _visible() {
    final String q = _query.trim().toLowerCase();
    final List<RecordingMeta> matched = widget.recordings
        .where((RecordingMeta r) {
          if (q.isEmpty) return true;
          return r.note.toLowerCase().contains(q) ||
              '${_fmtMhz(r)} MHz'.toLowerCase().contains(q);
        })
        .toList(growable: false);
    switch (_sort) {
      case _RecordingSort.newest:
        // 不动既有顺序：settings.recordings 本身按开始时间倒序。
        return matched;
      case _RecordingSort.oldest:
        final List<RecordingMeta> sorted = List<RecordingMeta>.of(matched);
        sorted.sort((a, b) {
          final int byTime = a.startedAtEpochMs.compareTo(b.startedAtEpochMs);
          if (byTime != 0) return byTime;
          return a.frequencyHz.compareTo(b.frequencyHz);
        });
        return sorted;
      case _RecordingSort.frequency:
        final List<RecordingMeta> sorted = List<RecordingMeta>.of(matched);
        sorted.sort((a, b) {
          final int byFreq = a.frequencyHz.compareTo(b.frequencyHz);
          if (byFreq != 0) return byFreq;
          return b.startedAtEpochMs.compareTo(a.startedAtEpochMs);
        });
        return sorted;
    }
  }

  void _clearFilters() {
    setState(() {
      _searchCtrl.clear();
      _query = '';
    });
  }

  Widget _controls(AppLocalizations l10n) {
    return Padding(
      padding: const EdgeInsets.fromLTRB(
        AppTokens.spacingM,
        AppTokens.spacingS,
        AppTokens.spacingM,
        AppTokens.spacingS,
      ),
      child: Row(
        children: <Widget>[
          Expanded(
            child: TextField(
              key: const ValueKey<String>('recordings-search-field'),
              controller: _searchCtrl,
              style: AppTokens.body,
              textInputAction: TextInputAction.search,
              decoration: InputDecoration(
                isDense: true,
                hintText: l10n.recordingsSearchHint,
                prefixIcon: const Icon(
                  Icons.search,
                  size: AppTokens.iconSizeInlineLg,
                  color: AppTokens.textSecondary,
                ),
                suffixIcon: _query.isEmpty
                    ? null
                    : IconButton(
                        key: const ValueKey<String>('recordings-search-clear'),
                        tooltip: l10n.spectrumClear,
                        icon: const Icon(
                          Icons.close,
                          size: AppTokens.iconSizeInlineLg,
                        ),
                        onPressed: _clearFilters,
                      ),
              ),
              onChanged: (String v) => setState(() => _query = v),
            ),
          ),
          const SizedBox(width: AppTokens.spacingS),
          PopupMenuButton<_RecordingSort>(
            key: const ValueKey<String>('recordings-sort-menu'),
            tooltip: l10n.recordingsSortTooltip,
            initialValue: _sort,
            onSelected: (_RecordingSort s) => setState(() => _sort = s),
            itemBuilder: (BuildContext context) =>
                <PopupMenuEntry<_RecordingSort>>[
                  PopupMenuItem<_RecordingSort>(
                    key: const ValueKey<String>('recordings-sort-newest'),
                    value: _RecordingSort.newest,
                    child: Text(l10n.recordingsSortNewest),
                  ),
                  PopupMenuItem<_RecordingSort>(
                    key: const ValueKey<String>('recordings-sort-oldest'),
                    value: _RecordingSort.oldest,
                    child: Text(l10n.recordingsSortOldest),
                  ),
                  PopupMenuItem<_RecordingSort>(
                    key: const ValueKey<String>('recordings-sort-frequency'),
                    value: _RecordingSort.frequency,
                    child: Text(l10n.recordingsSortFrequency),
                  ),
                ],
            child: Container(
              constraints: const BoxConstraints(minHeight: AppTokens.touchMin),
              padding: const EdgeInsets.symmetric(
                horizontal: AppTokens.spacingM,
              ),
              decoration: AppTokens.cardDecoration(radius: AppTokens.radiusPill),
              child: Row(
                mainAxisSize: MainAxisSize.min,
                children: <Widget>[
                  const Icon(
                    Icons.sort,
                    size: AppTokens.iconSizeInlineLg,
                    color: AppTokens.textSecondary,
                  ),
                  const SizedBox(width: AppTokens.spacingS),
                  Text(
                    _sortLabel(l10n),
                    style: AppTokens.auxiliary.copyWith(
                      color: AppTokens.textPrimary,
                    ),
                  ),
                  const Icon(
                    Icons.arrow_drop_down,
                    size: AppTokens.iconSizeInlineLg,
                    color: AppTokens.textSecondary,
                  ),
                ],
              ),
            ),
          ),
        ],
      ),
    );
  }

  Widget _noMatch(AppLocalizations l10n) {
    return Center(
      child: SingleChildScrollView(
        child: Padding(
          padding: const EdgeInsets.all(AppTokens.spacingL),
          child: Column(
            mainAxisSize: MainAxisSize.min,
            children: <Widget>[
              Icon(
                Icons.search_off_outlined,
                size: AppTokens.iconSizeEmpty,
                color: AppTokens.textAt(AppTokens.textAlphaFaint),
              ),
              const SizedBox(height: AppTokens.spacingM),
              Text(
                l10n.recordingsFilteredEmpty,
                style: AppTokens.sectionTitle,
                textAlign: TextAlign.center,
              ),
              const SizedBox(height: AppTokens.spacingS),
              TextButton(
                key: const ValueKey<String>('recordings-clear-filters'),
                onPressed: _clearFilters,
                child: Text(l10n.skyPassesClearFilters),
              ),
            ],
          ),
        ),
      ),
    );
  }

  Widget _list(BuildContext context, List<RecordingMeta> items) {
    return ListView.builder(
      itemCount: items.length,
      itemBuilder: (context, i) {
        final AppLocalizations l10n = AppLocalizations.of(context)!;
        final r = items[i];
        final mhz = _fmtMhz(r);
        final canPlay =
            widget.onPlay != null &&
            widget.onStop != null &&
            r.wavFileName != null &&
            r.wavFileName!.isNotEmpty;
        final isPlaying =
            widget.playing != null &&
            widget.playing!.startedAtEpochMs == r.startedAtEpochMs &&
            widget.playing!.frequencyHz == r.frequencyHz;
        final Widget tile = ListTile(
          dense: true,
          leading: Icon(
            canPlay
                ? (isPlaying ? Icons.stop_circle_outlined : Icons.play_arrow)
                : Icons.audiotrack,
            color: canPlay ? AppTokens.success : AppTokens.accent,
            size: AppTokens.iconSizeInlineLg,
          ),
          onTap: canPlay
              ? () => isPlaying ? widget.onStop!() : widget.onPlay!(r)
              : null,
          title: Row(
            children: [
              Expanded(
                child: Text(
                  '$mhz MHz · ${r.mode.toUpperCase()}',
                  style: AppTokens.body,
                ),
              ),
              if (isPlaying) ...[
                const SizedBox(width: AppTokens.spacingS),
                Flexible(
                  child: Text(
                    l10n.recordingsReplayBadge,
                    maxLines: 1,
                    overflow: TextOverflow.ellipsis,
                    style: AppTokens.auxiliary.copyWith(
                      color: AppTokens.warning,
                      fontWeight: FontWeight.bold,
                    ),
                  ),
                ),
              ],
              if (r.complete == false) ...[
                const SizedBox(width: AppTokens.spacingS),
                Flexible(
                  child: Text(
                    l10n.recordingsIncomplete,
                    maxLines: 1,
                    overflow: TextOverflow.ellipsis,
                    style: AppTokens.auxiliary.copyWith(
                      color: AppTokens.danger,
                      fontWeight: FontWeight.bold,
                    ),
                  ),
                ),
              ],
            ],
          ),
          subtitle: Text(
            '${_fmtTime(r.startedAt)}'
            '${r.note.isEmpty ? '' : ' · ${r.note}'}'
            '${r.durationMs != null ? ' · ${(r.durationMs! / 1000).round()}s' : ''}'
            '${r.complete == false && r.abortedReason != null ? ' · ${l10n.recordingsAbortedReason(r.abortedReason!)}' : ''}',
            style: AppTokens.auxiliary,
          ),
          trailing: Row(
            mainAxisSize: MainAxisSize.min,
            children: <Widget>[
              IconButton(
                key: ValueKey<String>(
                  'recordings-edit-note-${r.startedAtEpochMs}',
                ),
                tooltip: l10n.recordingsEditNoteTooltip,
                icon: const Icon(
                  Icons.edit_note_outlined,
                  size: AppTokens.iconSizeInlineLg,
                ),
                onPressed: widget.onEditNote == null
                    ? null
                    : () => widget.onEditNote!(r),
              ),
              IconButton(
                tooltip: l10n.recordingsDeleteAction,
                icon: const Icon(
                  Icons.delete_outline,
                  size: AppTokens.iconSizeInlineLg,
                ),
                onPressed: () => widget.onDelete(r),
              ),
            ],
          ),
        );
        return FadeSlideIn(
          key: ValueKey<String>(
            'rec-${r.startedAtEpochMs}-${r.frequencyHz}-$i',
          ),
          delay: Duration(milliseconds: 24 * (i < 8 ? i : 8)),
          child: tile,
        );
      },
    );
  }

  @override
  Widget build(BuildContext context) {
    final AppLocalizations l10n = AppLocalizations.of(context)!;
    // 单条录音：保持原样直接渲染，不显示搜索/排序条。
    if (widget.recordings.length <= 1) {
      return _list(context, widget.recordings);
    }
    final List<RecordingMeta> visible = _visible();
    return Column(
      children: <Widget>[
        _controls(l10n),
        Expanded(
          child: visible.isEmpty
              ? _noMatch(l10n)
              : _list(context, visible),
        ),
      ],
    );
  }
}
