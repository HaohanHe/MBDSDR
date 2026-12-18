// 录音列表搜索/排序：仅在 >=2 条录音时出现工具条；默认顺序与既有行为一致。
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:mbdsdr_mobile/l10n/gen/app_localizations.dart';
import 'package:mbdsdr_mobile/models/radio_state.dart';
import 'package:mbdsdr_mobile/models/recording.dart';
import 'package:mbdsdr_mobile/pages/recordings_page.dart';
import 'package:mbdsdr_mobile/services/radio_controller.dart';
import 'package:mbdsdr_mobile/services/settings_service.dart';

class _MemKv implements KvStore {
  final Map<String, Object?> d = <String, Object?>{};
  @override
  String? getString(String k) => d[k] as String?;
  @override
  Future<void> setString(String k, String v) async => d[k] = v;
  @override
  double? getDouble(String k) => d[k] as double?;
  @override
  Future<void> setDouble(String k, double v) async => d[k] = v;
  @override
  int? getInt(String k) => d[k] as int?;
  @override
  Future<void> setInt(String k, int v) async => d[k] = v;
  @override
  bool? getBool(String k) => d[k] as bool?;
  @override
  Future<void> setBool(String k, bool v) async => d[k] = v;
  @override
  Future<void> remove(String k) async => d.remove(k);
}

class _MemSecure implements SecureStore {
  @override
  Future<String?> get(String k) async => null;
  @override
  Future<void> set(String k, String v) async {}
  @override
  Future<void> delete(String k) async {}
}

class _StatusRadio implements RadioApi {
  @override
  ConnectionStatus get status => ConnectionStatus.disconnected;
  @override
  bool get squelchEnabled => false;
  @override
  bool get squelchOpen => false;
  @override
  int get freqHz => 137100000;
  @override
  DemodMode get mode => DemodMode.wfm;
  @override
  dynamic noSuchMethod(Invocation i) =>
      throw UnimplementedError(i.memberName.toString());
}

Widget _wrap(Widget child) => MaterialApp(
  localizationsDelegates: AppLocalizations.localizationsDelegates,
  supportedLocales: AppLocalizations.supportedLocales,
  locale: const Locale('zh'),
  home: child,
);

Future<SettingsService> _settingsWith(
  WidgetTester tester,
  List<RecordingMeta> recs,
) async {
  final SettingsService settings = SettingsService(
    kv: _MemKv(),
    secure: _MemSecure(),
  );
  await settings.load();
  for (final RecordingMeta r in recs) {
    settings.addRecording(r);
  }
  await tester.pumpWidget(
    _wrap(RecordingsPage(radio: _StatusRadio(), settings: settings)),
  );
  await tester.pumpAndSettle();
  return settings;
}

const RecordingMeta _a = RecordingMeta(
  startedAtEpochMs: 1717237800000, // 2024-06-01 10:30 UTC
  frequencyHz: 145800000,
  mode: 'wfm',
  note: 'NOAA 19',
  wavFileName: 'rec_a.wav',
);

const RecordingMeta _b = RecordingMeta(
  startedAtEpochMs: 1717324200000, // 2024-06-02 10:30 UTC
  frequencyHz: 137100000,
  mode: 'nfm',
  note: 'ISS',
  wavFileName: 'rec_b.wav',
);

const RecordingMeta _c = RecordingMeta(
  startedAtEpochMs: 1717410600000, // 2024-06-03 10:30 UTC
  frequencyHz: 437800000,
  mode: 'nfm',
  note: 'AO-91',
  wavFileName: 'rec_c.wav',
);

Finder get _searchField =>
    find.byKey(const ValueKey<String>('recordings-search-field'));

void _expectTopOrder(WidgetTester tester, List<String> freqTextInOrder) {
  final List<double> ys = <double>[
    for (final String f in freqTextInOrder)
      tester.getTopLeft(find.textContaining(f)).dy,
  ];
  for (int i = 1; i < ys.length; i++) {
    expect(
      ys[i],
      greaterThan(ys[i - 1]),
      reason: '${freqTextInOrder[i]} 应排在 ${freqTextInOrder[i - 1]} 之后',
    );
  }
}

void main() {
  testWidgets('单条录音：不显示搜索/排序条，直接渲染原列表', (tester) async {
    await _settingsWith(tester, const <RecordingMeta>[_a]);
    await tester.pump();
    expect(_searchField, findsNothing);
    expect(
      find.byKey(const ValueKey<String>('recordings-sort-menu')),
      findsNothing,
    );
    expect(find.textContaining('145.8000 MHz'), findsOneWidget);
    expect(find.textContaining('NOAA 19'), findsOneWidget);
  });

  testWidgets('>=2 条录音：默认最新优先，搜索按频率/备注不区分大小写', (tester) async {
    await _settingsWith(tester, const <RecordingMeta>[_a, _b, _c]);
    await tester.pump();
    expect(_searchField, findsOneWidget);
    expect(
      find.byKey(const ValueKey<String>('recordings-sort-menu')),
      findsOneWidget,
    );

    // 默认顺序 = settings.recordings 既有顺序（新录制在前：C → B → A）。
    _expectTopOrder(tester, const <String>[
      '437.8000 MHz',
      '137.1000 MHz',
      '145.8000 MHz',
    ]);

    // 按频率片段搜索：145 只命中 A。
    await tester.enterText(_searchField, '145');
    await tester.pump();
    expect(find.textContaining('145.8000 MHz'), findsOneWidget);
    expect(find.textContaining('137.1000 MHz'), findsNothing);
    expect(find.textContaining('437.8000 MHz'), findsNothing);

    // 按备注不区分大小写搜索：iss 命中 B（ISS）。
    await tester.enterText(_searchField, 'iss');
    await tester.pump();
    expect(find.textContaining('137.1000 MHz'), findsOneWidget);
    expect(find.textContaining('ISS'), findsOneWidget);
    expect(find.textContaining('145.8000 MHz'), findsNothing);

    // 清除按钮清空搜索并恢复全部条目。
    expect(
      find.byKey(const ValueKey<String>('recordings-search-clear')),
      findsOneWidget,
    );
    await tester.tap(
      find.byKey(const ValueKey<String>('recordings-search-clear')),
    );
    await tester.pump();
    expect(find.textContaining('145.8000 MHz'), findsOneWidget);
    expect(find.textContaining('137.1000 MHz'), findsOneWidget);
    expect(find.textContaining('437.8000 MHz'), findsOneWidget);
    expect(
      tester.widget<TextField>(_searchField).controller?.text ?? '',
      isEmpty,
    );
  });

  testWidgets('无命中：显示独立空态与「清除筛选」，点按恢复全部', (tester) async {
    await _settingsWith(tester, const <RecordingMeta>[_a, _b, _c]);
    await tester.pump();

    await tester.enterText(_searchField, 'zzz-no-such');
    await tester.pump();
    expect(find.text('没有符合条件的录音'), findsOneWidget);
    expect(find.text('清除筛选'), findsOneWidget);
    // 不冒充「录音列表为空」。
    expect(find.text('暂无录音'), findsNothing);
    expect(find.textContaining('145.8000 MHz'), findsNothing);

    await tester.tap(find.text('清除筛选'));
    await tester.pump();
    expect(find.text('没有符合条件的录音'), findsNothing);
    expect(find.textContaining('145.8000 MHz'), findsOneWidget);
    expect(
      tester.widget<TextField>(_searchField).controller?.text ?? '',
      isEmpty,
    );
  });

  testWidgets('排序：最早优先 / 按频率，能切回最新优先', (tester) async {
    await _settingsWith(tester, const <RecordingMeta>[_a, _b, _c]);
    await tester.pump();

    Future<void> choose(String key) async {
      await tester.tap(
        find.byKey(const ValueKey<String>('recordings-sort-menu')),
      );
      await tester.pumpAndSettle();
      await tester.tap(find.byKey(ValueKey<String>(key)));
      await tester.pumpAndSettle();
    }

    // 最早优先：A → B → C。
    await choose('recordings-sort-oldest');
    _expectTopOrder(tester, const <String>[
      '145.8000 MHz',
      '137.1000 MHz',
      '437.8000 MHz',
    ]);

    // 按频率升序：B(137.1) → A(145.8) → C(437.8)。
    await choose('recordings-sort-frequency');
    _expectTopOrder(tester, const <String>[
      '137.1000 MHz',
      '145.8000 MHz',
      '437.8000 MHz',
    ]);

    // 切回最新优先：C → B → A。
    await choose('recordings-sort-newest');
    _expectTopOrder(tester, const <String>[
      '437.8000 MHz',
      '137.1000 MHz',
      '145.8000 MHz',
    ]);
  });
}
