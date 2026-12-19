import 'package:flutter/material.dart';
import 'package:provider/provider.dart';
import 'package:shared_preferences/shared_preferences.dart';

import 'app/home_shell.dart';
import 'app/station_controller.dart';
import 'app/theme.dart';
import 'audio/file_player.dart';
import 'audio/platform_pcm_sink.dart';
import 'gnss/usb_gnss_controller.dart';
import 'gnss/usb_serial_port.dart';
import 'l10n/gen/app_localizations.dart';
import 'models/satellite.dart';
import 'services/chat_session_store.dart';
import 'services/device_gateway_status_controller.dart';
import 'services/radio_controller.dart';
import 'services/recording_store.dart';
import 'services/usb_gnss_keepalive.dart';
import 'services/settings_service.dart';

// ============================================================================
// MBDSDR 移动端入口
//   * 启动：先初始化绑定 → SharedPreferences 取普通 KV → 读设置 → 建射频控制器；
//   * 提供者：SettingsService / RadioController / DeviceGatewayStatusController；
//   * 音频：PlatformPcmSink（MethodChannel mbdsdr/audio）注入 RadioController，
//     由控制器在 connect 成功后 start、断开/dispose 时释放；
//   * 会话恢复：启动时把上次频率/模式/音量/静音通过 applySession 灌给控制器；
//   * 唯一主题：深色「默认」；
//   * 语言：gen-l10n 官方机制（AppLocalizations），locale 由 SettingsService
//     持久化（默认 zh 源语言），设置页切换即重建 MaterialApp。
// ============================================================================

Future<void> main() async {
  WidgetsFlutterBinding.ensureInitialized();

  final SharedPreferences prefs = await SharedPreferences.getInstance();
  final SettingsService settings = SettingsService(
    kv: SharedPreferencesKvStore(prefs),
    secure: FlutterSecureStorageStore(),
  );
  await settings.load();

  // 桌面状态是应用级单一真值：HomeShell 与设置页只消费此 controller。
  final DeviceGatewayStatusController desktopStatusController =
      DeviceGatewayStatusController(settings: settings);

  // AI 多会话存储：与桌面同形的 JSON 文档，存进同一个 KvStore。
  final ChatSessionStore chatSessionStore = ChatSessionStore(
    kv: SharedPreferencesKvStore(prefs),
  );
  await chatSessionStore.load();

  // 真机出声 sink：MethodChannel → 原生 AudioTrack/AVAudioEngine（原生端待验）。
  final PlatformPcmSink pcmSink = PlatformPcmSink();
  // 录音文件库（应用文档目录/recordings/）与文件回放器（复用 mbdsdr/audio 通道）。
  final RecordingStore recordingStore = RecordingStore();
  final FilePlayer filePlayer = FilePlayer();
  final UsbGnssController usbGnssController = UsbGnssController(
    port: PlatformUsbSerialPort(),
  );
  // 天空、指天与 AI 共用同一有效测站状态；手填设置变化也会立即重新仲裁。
  final StationController stationController = StationController(
    usbGnss: usbGnssController,
    desktopGateway: desktopStatusController,
    manualStationNotifier: settings,
    manualStationProvider: () => settings.hasManualStation
        ? Station(
            lat: settings.stationLat!,
            lon: settings.stationLon!,
            alt: settings.stationAlt!,
          )
        : null,
  );
  usbGnssController.start();
  UsbGnssKeepAlive().attach(usbGnssController);
  final RadioController radioController = RadioController(
    sink: pcmSink,
    recordingsDirProvider: () => recordingStore.recordingsDir(),
  );

  // 录制结束：把真实落盘的 .wav 元数据加进录音列表索引（真实录制才触发）。
  radioController.onRecordingFinalized = (meta) => settings.addRecording(meta);

  // 真实信号活动：静噪门开门（真实解调音频 RMS 过门限/出声）即记一条活动日志。
  // 数据全部来自真实控制器回读（频率/模式/电平），无连接/无观察时不产生条目。
  // 真实信号活动：静噪门开门 / 范围扫描命中，把真实观察写进活动日志。
  // 数据全部来自真实控制器回读（频率/模式/电平/来源），无连接/无观察时不产生条目。
  radioController.onSignalActivity =
      ({
        required int frequencyHz,
        required String mode,
        required double levelDbfs,
        String source = 'squelch',
      }) {
        settings.addActivity(
          frequencyHz: frequencyHz,
          mode: mode,
          levelDbfs: levelDbfs,
          source: source,
        );
      };

  // connect 之前恢复上次的调谐与音频设置。
  await radioController.applySession(
    freqHz: settings.lastFreqHz,
    mode: settings.demodModeEnum,
    volume: settings.volume,
    muted: settings.muted,
  );

  runApp(
    MultiProvider(
      providers: [
        ChangeNotifierProvider<SettingsService>.value(value: settings),
        ChangeNotifierProvider<DeviceGatewayStatusController>.value(
          value: desktopStatusController,
        ),
        ChangeNotifierProvider<ChatSessionStore>.value(value: chatSessionStore),
        ChangeNotifierProvider<RadioController>.value(value: radioController),
        ChangeNotifierProvider<UsbGnssController>.value(
          value: usbGnssController,
        ),
        ChangeNotifierProvider<StationController>.value(
          value: stationController,
        ),
        Provider<RecordingStore>.value(value: recordingStore),
        Provider<FilePlayer>.value(value: filePlayer),
      ],
      child: const MbdsdrApp(),
    ),
  );
}

class MbdsdrApp extends StatefulWidget {
  const MbdsdrApp({super.key});

  @override
  State<MbdsdrApp> createState() => _MbdsdrAppState();
}

class _MbdsdrAppState extends State<MbdsdrApp> with WidgetsBindingObserver {
  @override
  void initState() {
    super.initState();
    WidgetsBinding.instance.addObserver(this);
  }

  @override
  void dispose() {
    WidgetsBinding.instance.removeObserver(this);
    super.dispose();
  }

  @override
  void didChangeAppLifecycleState(AppLifecycleState state) {
    if (state == AppLifecycleState.resumed) {
      // 退后台/被冻结后回到前台：让 USB GNSS 链路立即重试一次，不等退避计时器。
      try {
        context.read<UsbGnssController>().onAppResumed();
      } catch (_) {
        // 提供者未挂载时忽略；不影响 UI。
      }
    }
  }

  @override
  Widget build(BuildContext context) {
    // UI 语言：启动即按持久化设置加载（默认 zh 源语言，现行为不变）；
    // 设置页切语言只改这一处来源，MaterialApp 立即重建生效。
    final String localeCode = context.select<SettingsService, String>(
      (SettingsService s) => s.uiLocaleCode,
    );
    return MaterialApp(
      title: 'MBDSDR',
      debugShowCheckedModeBanner: false,
      localizationsDelegates: AppLocalizations.localizationsDelegates,
      supportedLocales: AppLocalizations.supportedLocales,
      locale: Locale(localeCode),
      theme: AppTheme.data,
      home: const HomeShell(),
    );
  }
}
