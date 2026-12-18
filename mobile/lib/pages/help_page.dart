// 应用内帮助手册（只读页）——sdroxide F1 手册模式的移动端落地。
//
// 定位：模型/用户对功能的全部疑问先在本页自足回答，再去问 AI 或翻文档。
// 诚实性规则：
//   * 只写本端真实存在的功能与真实设置项（设置页字段名逐一对应）；
//   * 不承诺未接线能力（原生端待验的功能明确标注）；
//   * 不内置任何电台频率/地理位置示例值——示例一律用「如 98.5」式通用写法。
// 文案：zh 内置兜底（无 l10n 环境也能渲染），en/ja 经 gen-l10n 映射。
library;

import 'package:flutter/material.dart';

import '../app/tokens.dart';
import '../l10n/gen/app_localizations.dart';

/// 帮助页文案束：zh 为源语言真值；en/ja 走 AppLocalizations。
class HelpStrings {
  const HelpStrings({
    required this.title,
    required this.secQuickStart,
    required this.step1,
    required this.step2,
    required this.step3,
    required this.step4,
    required this.secPages,
    required this.termSpectrum,
    required this.descSpectrum,
    required this.termSky,
    required this.descSky,
    required this.termRemoteSky,
    required this.descRemoteSky,
    required this.termAi,
    required this.descAi,
    required this.termRecordings,
    required this.descRecordings,
    required this.termActivity,
    required this.descActivity,
    required this.termSettings,
    required this.descSettings,
    required this.termGateway,
    required this.descGatewayPage,
    required this.secDemod,
    required this.descNfm,
    required this.descWfm,
    required this.descAm,
    required this.descSsb,
    required this.secProactive,
    required this.termProactiveSees,
    required this.descProactiveSees,
    required this.termProactiveDoes,
    required this.descProactiveDoes,
    required this.termProactiveWho,
    required this.descProactiveWho,
    required this.termProactiveOff,
    required this.descProactiveOff,
    required this.termProactiveOffline,
    required this.descProactiveOffline,
    required this.faqQProactiveAuto,
    required this.faqAProactiveAuto,
    required this.faqQProactiveNotify,
    required this.faqAProactiveNotify,
    required this.secFaq,
    required this.faqQConnect,
    required this.faqAConnect,
    required this.faqQNoAudio,
    required this.faqANoAudio,
    required this.faqQAiUnavailable,
    required this.faqAAiUnavailable,
    required this.faqQSkyNoSats,
    required this.faqASkyNoSats,
    required this.faqQPassAlert,
    required this.faqAPassAlert,
    required this.faqQPhoto,
    required this.faqAPhoto,
    required this.secGlossary,
    required this.descIq,
    required this.termSampleRate,
    required this.descSampleRate,
    required this.termBandwidth,
    required this.descBandwidth,
    required this.termSquelch,
    required this.descSquelch,
    required this.descVfo,
    required this.termDeviceGateway,
    required this.termDoppler,
    required this.descDoppler,
    required this.descTle,
    required this.descGateway,
    required this.descFov,
    required this.searchHint,
    required this.searchNoMatch,
    required this.clearSearchTooltip,
    required this.clearFilters,
  });

  final String title;
  final String secQuickStart;
  final String step1;
  final String step2;
  final String step3;
  final String step4;
  final String secPages;
  final String termSpectrum;
  final String descSpectrum;
  final String termSky;
  final String descSky;
  final String termRemoteSky;
  final String descRemoteSky;
  final String termAi;
  final String descAi;
  final String termRecordings;
  final String descRecordings;
  final String termActivity;
  final String descActivity;
  final String termSettings;
  final String descSettings;
  final String termGateway;
  final String descGatewayPage;
  final String secDemod;
  final String descNfm;
  final String descWfm;
  final String descAm;
  final String descSsb;
  final String secProactive;
  final String termProactiveSees;
  final String descProactiveSees;
  final String termProactiveDoes;
  final String descProactiveDoes;
  final String termProactiveWho;
  final String descProactiveWho;
  final String termProactiveOff;
  final String descProactiveOff;
  final String termProactiveOffline;
  final String descProactiveOffline;
  final String faqQProactiveAuto;
  final String faqAProactiveAuto;
  final String faqQProactiveNotify;
  final String faqAProactiveNotify;
  final String secFaq;
  final String faqQConnect;
  final String faqAConnect;
  final String faqQNoAudio;
  final String faqANoAudio;
  final String faqQAiUnavailable;
  final String faqAAiUnavailable;
  final String faqQSkyNoSats;
  final String faqASkyNoSats;
  final String faqQPassAlert;
  final String faqAPassAlert;
  final String faqQPhoto;
  final String faqAPhoto;
  final String secGlossary;
  final String descIq;
  final String termSampleRate;
  final String descSampleRate;
  final String termBandwidth;
  final String descBandwidth;
  final String termSquelch;
  final String descSquelch;
  final String descVfo;
  final String termDeviceGateway;
  final String termDoppler;
  final String descDoppler;
  final String descTle;
  final String descGateway;
  final String descFov;
  final String searchHint;
  final String searchNoMatch;
  final String clearSearchTooltip;
  final String clearFilters;

  static const HelpStrings zh = HelpStrings(
    title: '帮助',
    secQuickStart: '快速开始',
    step1:
        '设置页 →「rtl_tcp 接收机」填入主机地址与端口。RTL-SDR 棒由电脑/树莓派上的 rtl_tcp 服务器共享，手机与它同一局域网。',
    step2: '回频谱页，点连接。状态行显示已连接后，瀑布图开始实时绘制。',
    step3: '点瀑布图选频率，或拖动读数。选对解调模式即有解调音频（见下方「解调模式怎么选」）。',
    step4:
        '想和桌面/头显联动：设置页 →「多设备网关」填桌面主机与端口、设备名与角色，再用桌面给出的配对码配对。地址可点「发现电脑（局域网）」自动填入（同一 Wi-Fi；发现包只带地址与端口），或把地址写入 NFC 标签后用「NFC 碰一碰读取」贴近读入（标签不含配对码，仍需手输 6 位配对码）。配对成功后，右上角云朵图标可打开「远程天空」，看桌面视角、观测条件与下一过境。',
    secPages: '每个页面做什么',
    termSpectrum: '频谱',
    descSpectrum: '实时瀑布 + 调谐 + 书签 + 频段扫描。主战场。',
    termSky: '天空',
    descSky:
        '全天星图：真实星表/星官连线/银河/亮星名/五大行星/日月月相/亮深空天体；点选星、行星、太阳、月亮或天体环看信息卡，可搜索亮星与行星、拖动缩放、时间预览（可锁定时刻看昼景/晨昏）。另有卫星过境预测与多普勒跟踪（需测站坐标；TLE 自动获取，过期会标注）。进入「指天」可用手机姿态 + 星表给出指向，校准时用两颗已知星；相机图像识别尚未接入。',
    termRemoteSky: '远程天空',
    descRemoteSky: '桌面视角的全景、观测条件与下一过境（需在设置页配对多设备网关）；过境提醒由系统通知发送，页面会显示是否已预约。',
    termAi: 'AI',
    descAi: '主动值守（无需 API key 的本地规则提示）+ 对话式操作电台（需在设置页填 API key；可切手动模式只看不练）。',
    termRecordings: '录音',
    descRecordings: '解调音频存为 wav，可回放。真实录制才生成文件。',
    termActivity: '活动',
    descActivity: '真实信号活动日志：静噪开门/扫描命中的时间与频点。',
    termSettings: '设置',
    descSettings: '电台地址、测站坐标、AI key、主动 Agent 开关、音频与外观选项。',
    termGateway: '多设备网关',
    descGatewayPage:
        '让手机/头显凭 6 位配对码接入桌面只读网关：可「发现电脑（局域网）」自动填地址端口，或用「NFC 碰一碰读取 / 写入 NFC 标签」（标签只带地址端口、不含配对码）；配对后用云朵入口看「远程天空」。',
    secDemod: '解调模式怎么选',
    descNfm: '窄带调频：对讲机/业余中继（带宽约 12.5kHz）。',
    descWfm: '宽带调频：调频广播（带宽约 150kHz）。',
    descAm: '调幅：航空通话/短波广播（带宽约 6kHz）。',
    descSsb: '等幅电报与单边带：弱信号远距通信。',
    secProactive: '主动值守（本地 Agent）',
    termProactiveSees: '它看什么',
    descProactiveSees:
        '只读本机真实状态：接收机是否连接、有没有本站位置、下一场过境（15 分钟内或进行中）、静噪/扫描新记下的信号活动。不需要 API key，也不联网。',
    termProactiveDoes: '它怎么做',
    descProactiveDoes:
        '在 AI 页「本地值守」面板给建议卡（重连接收机 / 去天空页 / 去频谱 / 去设置）；有待处理建议时顶栏出现铃铛；新建议还可发系统通知（仅应用存活期间，需系统允许通知）。',
    termProactiveWho: '谁说了算',
    descProactiveWho:
        '任何动作都要你点卡片上的按钮才执行；点「忽略」后同一条件不再重复提示，条件消失再出现才会重新提醒。它不会自己发射、不会自己改频率。',
    termProactiveOff: '在哪关',
    descProactiveOff:
        '设置页 →「主动 Agent」：本地值守总开关、接收机断连值守、信号活动提醒、过境提醒、系统通知，可分别关闭；关闭后只保留手动操作。',
    termProactiveOffline: '离线星历',
    descProactiveOffline:
        '联网失败用随包 TLE 快照时，过境列表、下一场过境卡与过境建议都会标「离线星历·可能偏差」，过境时刻可能不准。',
    faqQProactiveAuto: '主动值守会自己调频率或录音吗？',
    faqAProactiveAuto:
        '不会。它只提议，必须点按钮才执行。真正会自动改电台的是在设置页开启「AI 接管」后 AI 对话里的工具调用；「手动模式」下 AI 只看不练。',
    faqQProactiveNotify: '为什么没收到系统通知？',
    faqAProactiveNotify:
        '系统通知只在应用存活期间发出；还需在系统设置里允许本应用通知，并确认设置页「主动 Agent → 系统通知」是开着的。',
    secFaq: '常见问题',
    faqQConnect: '连不上电台？',
    faqAConnect:
        '依次检查：手机与 rtl_tcp 服务器是否同一局域网；主机地址/端口是否填错；服务器端 RTL-SDR 是否已被其他程序占用（同时只能一个）。',
    faqQNoAudio: '连接了但没声音？',
    faqANoAudio: '看静噪门限是否太高（信号低于门限被静音）；音量是否为 0；模式是否与信号匹配（宽带信号用 NFM 听会只剩噪声）。',
    faqQAiUnavailable: 'AI 页不可用？',
    faqAAiUnavailable:
        '设置页未填 API key。填好后 AI 对话与工具调用才可用；「手动模式」下 AI 只回答、不真正改电台设置。',
    faqQSkyNoSats: '天空页没有卫星？',
    faqASkyNoSats: '先在设置页填测站坐标（纬度/经度/海拔）；TLE 需要联网获取，过期条目会标注「过期」——刷新后恢复。',
    faqQPassAlert: '过境提醒没响？',
    faqAPassAlert:
        '看「下一过境」下面那行：显示「过境提醒已预约 21:40」表示系统闹钟已排好；显示「系统提醒不可用 · 仅应用内倒计时」通常是通知权限被拒，去系统设置里允许本应用通知。提醒用的是非精确闹钟，可能晚几分钟，只在进入过境前 30 分钟窗口时提醒一次。',
    faqQPhoto: '拍照上报失败？',
    faqAPhoto:
        '拍照由系统相机完成，需要存在可用的相机应用；单帧压缩后上限 1 MiB。照片会随当前位姿一起上报，失败时页面会写明原因，不会静默丢掉。',
    secGlossary: '术语速查',
    descIq: '同相/正交两路采样，SDR 的原始数据形态。',
    termSampleRate: '采样率',
    descSampleRate: '每秒采样数，决定可见带宽上限（约为采样率八成）。',
    termBandwidth: '带宽',
    descBandwidth: '解调低通滤波器宽度，按信号类型选。',
    termSquelch: '静噪',
    descSquelch: '低于门限静音。门限是解调后音频 RMS 的绝对电平（dBFS），数值越低越灵敏；要关闭静噪请用上方开关。',
    descVfo: '可独立调谐的一列频率切片；预存频率+模式请用「书签」。',
    termDeviceGateway: '设备网关',
    termDoppler: '多普勒',
    descDoppler: '卫星高速运动引起的频移，过境时需持续跟踪补偿。',
    descTle: '卫星轨道根数，过境预测的输入；随轨道摄动逐渐失准。',
    descGateway: '桌面上的多设备服务：手机用配对码绑定角色后，只读名册/全景/过境；本机不发调谐、录音或改站址。',
    descFov: '视场角，镜头/目镜一次能看到的天空范围。相机帧会上报按 EXIF 焦距换算的近似值，未做畸变标定，不能当精确测量用。',
    searchHint: '搜索帮助内容…',
    searchNoMatch: '没有匹配的帮助内容',
    clearSearchTooltip: '清除',
    clearFilters: '清除筛选',
  );

  static HelpStrings of(AppLocalizations? l10n) {
    if (l10n == null) return zh;
    return HelpStrings(
      title: l10n.helpTitle,
      secQuickStart: l10n.helpSecQuickStart,
      step1: l10n.helpStep1,
      step2: l10n.helpStep2,
      step3: l10n.helpStep3,
      step4: l10n.helpStep4,
      secPages: l10n.helpSecPages,
      termSpectrum: l10n.helpTermSpectrum,
      descSpectrum: l10n.helpDescSpectrum,
      termSky: l10n.helpTermSky,
      descSky: l10n.helpDescSky,
      termRemoteSky: l10n.helpTermRemoteSky,
      descRemoteSky: l10n.helpDescRemoteSky,
      termAi: l10n.helpTermAi,
      descAi: l10n.helpDescAi,
      termRecordings: l10n.helpTermRecordings,
      descRecordings: l10n.helpDescRecordings,
      termActivity: l10n.helpTermActivity,
      descActivity: l10n.helpDescActivity,
      termSettings: l10n.helpTermSettings,
      descSettings: l10n.helpDescSettings,
      termGateway: l10n.helpTermGateway,
      descGatewayPage: l10n.helpDescGatewayPage,
      secDemod: l10n.helpSecDemod,
      descNfm: l10n.helpDescNfm,
      descWfm: l10n.helpDescWfm,
      descAm: l10n.helpDescAm,
      descSsb: l10n.helpDescSsb,
      secProactive: l10n.helpSecProactive,
      termProactiveSees: l10n.helpTermProactiveSees,
      descProactiveSees: l10n.helpDescProactiveSees,
      termProactiveDoes: l10n.helpTermProactiveDoes,
      descProactiveDoes: l10n.helpDescProactiveDoes,
      termProactiveWho: l10n.helpTermProactiveWho,
      descProactiveWho: l10n.helpDescProactiveWho,
      termProactiveOff: l10n.helpTermProactiveOff,
      descProactiveOff: l10n.helpDescProactiveOff,
      termProactiveOffline: l10n.helpTermProactiveOffline,
      descProactiveOffline: l10n.helpDescProactiveOffline,
      faqQProactiveAuto: l10n.helpFaqQProactiveAuto,
      faqAProactiveAuto: l10n.helpFaqAProactiveAuto,
      faqQProactiveNotify: l10n.helpFaqQProactiveNotify,
      faqAProactiveNotify: l10n.helpFaqAProactiveNotify,
      secFaq: l10n.helpSecFaq,
      faqQConnect: l10n.helpFaqQConnect,
      faqAConnect: l10n.helpFaqAConnect,
      faqQNoAudio: l10n.helpFaqQNoAudio,
      faqANoAudio: l10n.helpFaqANoAudio,
      faqQAiUnavailable: l10n.helpFaqQAiUnavailable,
      faqAAiUnavailable: l10n.helpFaqAAiUnavailable,
      faqQSkyNoSats: l10n.helpFaqQSkyNoSats,
      faqASkyNoSats: l10n.helpFaqASkyNoSats,
      faqQPassAlert: l10n.helpFaqQPassAlert,
      faqAPassAlert: l10n.helpFaqAPassAlert,
      faqQPhoto: l10n.helpFaqQPhoto,
      faqAPhoto: l10n.helpFaqAPhoto,
      secGlossary: l10n.helpSecGlossary,
      descIq: l10n.helpDescIq,
      termSampleRate: l10n.helpTermSampleRate,
      descSampleRate: l10n.helpDescSampleRate,
      termBandwidth: l10n.helpTermBandwidth,
      descBandwidth: l10n.helpDescBandwidth,
      termSquelch: l10n.helpTermSquelch,
      descSquelch: l10n.helpDescSquelch,
      descVfo: l10n.helpDescVfo,
      termDeviceGateway: l10n.helpTermDeviceGateway,
      termDoppler: l10n.helpTermDoppler,
      descDoppler: l10n.helpDescDoppler,
      descTle: l10n.helpDescTle,
      descGateway: l10n.helpDescGateway,
      descFov: l10n.helpDescFov,
      searchHint: l10n.helpSearchHint,
      searchNoMatch: l10n.helpSearchNoMatch,
      clearSearchTooltip: l10n.spectrumClear,
      clearFilters: l10n.skyPassesClearFilters,
    );
  }
}

/// 帮助页分区的展开状态标识；默认仅「快速开始」展开，其余折叠成目录卡片。
enum _HelpSection { quickStart, pages, demod, proactive, faq, glossary }

class HelpPage extends StatefulWidget {
  const HelpPage({super.key});

  @override
  State<HelpPage> createState() => _HelpPageState();
}

/// 分区数据：标题 + 条目组件；搜索时按条目文本过滤，标题命中则整段保留。
class _HelpBlock {
  const _HelpBlock(this.section, this.title, this.children);

  final _HelpSection section;
  final String title;
  final List<Widget> children;
}

class _HelpPageState extends State<HelpPage> {
  /// 展开中的分区集合。状态放页级：ListView 懒销毁离屏卡片后，滚回来仍保持
  /// 用户的展开选择（卡片自身 State 会随离屏销毁而丢）。
  final Set<_HelpSection> _expanded = <_HelpSection>{_HelpSection.quickStart};
  final TextEditingController _searchCtrl = TextEditingController();
  String _searchQuery = '';

  @override
  void dispose() {
    _searchCtrl.dispose();
    super.dispose();
  }

  void _toggle(_HelpSection section) {
    setState(() {
      if (!_expanded.remove(section)) _expanded.add(section);
    });
  }

  void _onSearchChanged(String value) {
    setState(() => _searchQuery = value);
  }

  void _clearSearch() {
    _searchCtrl.clear();
    setState(() => _searchQuery = '');
  }

  /// 条目可搜索文本：取现有条目组件展示的文案（大小写不敏感匹配）。
  static String _entryText(Widget w) {
    if (w is _Step) return w.text;
    if (w is _Row) return '${w.term} ${w.desc}';
    if (w is _Faq) return '${w.q} ${w.a}';
    return '';
  }

  bool _entryMatches(Widget w, String query) =>
      _entryText(w).toLowerCase().contains(query);

  /// 搜索框：空查询不改变页面既有内容；非空时后缀出现清除按钮。
  Widget _searchField(HelpStrings t) {
    return Padding(
      padding: const EdgeInsets.only(bottom: AppTokens.spacingM),
      child: TextField(
        key: const ValueKey<String>('help-search-field'),
        controller: _searchCtrl,
        style: AppTokens.body,
        textInputAction: TextInputAction.search,
        decoration: InputDecoration(
          hintText: t.searchHint,
          prefixIcon: const Icon(Icons.search),
          suffixIcon: _searchQuery.isEmpty
              ? null
              : IconButton(
                  key: const ValueKey<String>('help-search-clear'),
                  tooltip: t.clearSearchTooltip,
                  icon: const Icon(Icons.close),
                  onPressed: _clearSearch,
                ),
        ),
        onChanged: _onSearchChanged,
      ),
    );
  }

  /// 查询非空且无任何条目命中时的空态：说明文案 + 一键清除筛选。
  Widget _searchNoMatch(HelpStrings t) {
    return Padding(
      padding: const EdgeInsets.symmetric(vertical: AppTokens.spacingL),
      child: Column(
        children: <Widget>[
          const Icon(
            Icons.search_off_outlined,
            size: AppTokens.iconSizeEmpty,
            color: AppTokens.textSecondary,
          ),
          const SizedBox(height: AppTokens.spacingM),
          Text(
            t.searchNoMatch,
            style: AppTokens.body,
            textAlign: TextAlign.center,
          ),
          const SizedBox(height: AppTokens.spacingS),
          TextButton(
            key: const ValueKey<String>('help-search-clear-filters'),
            onPressed: _clearSearch,
            child: Text(t.clearFilters),
          ),
        ],
      ),
    );
  }

  List<_HelpBlock> _blocks(HelpStrings t) => <_HelpBlock>[
    _HelpBlock(_HelpSection.quickStart, t.secQuickStart, <Widget>[
      _Step(index: '1', text: t.step1),
      _Step(index: '2', text: t.step2),
      _Step(index: '3', text: t.step3),
      _Step(index: '4', text: t.step4),
    ]),
    _HelpBlock(_HelpSection.pages, t.secPages, <Widget>[
      _Row(term: t.termSpectrum, desc: t.descSpectrum),
      _Row(term: t.termSky, desc: t.descSky),
      _Row(term: t.termRemoteSky, desc: t.descRemoteSky),
      _Row(term: t.termAi, desc: t.descAi),
      _Row(term: t.termRecordings, desc: t.descRecordings),
      _Row(term: t.termActivity, desc: t.descActivity),
      _Row(term: t.termSettings, desc: t.descSettings),
      _Row(term: t.termGateway, desc: t.descGatewayPage),
    ]),
    _HelpBlock(_HelpSection.demod, t.secDemod, <Widget>[
      _Row(term: 'NFM', desc: t.descNfm),
      _Row(term: 'WFM', desc: t.descWfm),
      _Row(term: 'AM', desc: t.descAm),
      _Row(term: 'CW / LSB / USB', desc: t.descSsb),
    ]),
    _HelpBlock(_HelpSection.proactive, t.secProactive, <Widget>[
      _Row(term: t.termProactiveSees, desc: t.descProactiveSees),
      _Row(term: t.termProactiveDoes, desc: t.descProactiveDoes),
      _Row(term: t.termProactiveWho, desc: t.descProactiveWho),
      _Row(term: t.termProactiveOff, desc: t.descProactiveOff),
      _Row(term: t.termProactiveOffline, desc: t.descProactiveOffline),
      _Faq(q: t.faqQProactiveAuto, a: t.faqAProactiveAuto),
      _Faq(q: t.faqQProactiveNotify, a: t.faqAProactiveNotify),
    ]),
    _HelpBlock(_HelpSection.faq, t.secFaq, <Widget>[
      _Faq(q: t.faqQConnect, a: t.faqAConnect),
      _Faq(q: t.faqQNoAudio, a: t.faqANoAudio),
      _Faq(q: t.faqQAiUnavailable, a: t.faqAAiUnavailable),
      _Faq(q: t.faqQSkyNoSats, a: t.faqASkyNoSats),
      _Faq(q: t.faqQPassAlert, a: t.faqAPassAlert),
      _Faq(q: t.faqQPhoto, a: t.faqAPhoto),
    ]),
    _HelpBlock(_HelpSection.glossary, t.secGlossary, <Widget>[
      _Row(term: 'IQ', desc: t.descIq),
      _Row(term: t.termSampleRate, desc: t.descSampleRate),
      _Row(term: t.termBandwidth, desc: t.descBandwidth),
      _Row(term: t.termSquelch, desc: t.descSquelch),
      _Row(term: 'VFO', desc: t.descVfo),
      _Row(term: t.termDoppler, desc: t.descDoppler),
      _Row(term: 'TLE', desc: t.descTle),
      _Row(term: t.termDeviceGateway, desc: t.descGateway),
      _Row(term: 'FOV', desc: t.descFov),
    ]),
  ];

  @override
  Widget build(BuildContext context) {
    final AppLocalizations? l10n = AppLocalizations.of(context);
    final HelpStrings t = HelpStrings.of(l10n);
    final bool searching = _searchQuery.trim().isNotEmpty;
    final String query = _searchQuery.trim().toLowerCase();
    final List<Widget> sections = <Widget>[];
    for (final _HelpBlock b in _blocks(t)) {
      final bool titleHit = searching && b.title.toLowerCase().contains(query);
      final List<Widget> entries = !searching || titleHit
          ? b.children
          : b.children.where((Widget w) => _entryMatches(w, query)).toList();
      if (searching && entries.isEmpty) continue;
      sections.add(
        _Section(
          title: b.title,
          // 搜索时命中的分区强制展开，但不改写用户的 _expanded 选择。
          expanded: searching || _expanded.contains(b.section),
          onToggle: searching ? () {} : () => _toggle(b.section),
          children: entries,
        ),
      );
    }
    return Scaffold(
      backgroundColor: AppTokens.bgMain,
      appBar: AppBar(
        backgroundColor: AppTokens.bgBar,
        title: Text(t.title, style: AppTokens.appTitle),
      ),
      body: ListView(
        padding: const EdgeInsets.all(AppTokens.spacingL),
        children: <Widget>[
          _searchField(t),
          if (searching && sections.isEmpty) _searchNoMatch(t),
          ...sections,
        ],
      ),
    );
  }
}

/// 可折叠帮助分区卡片：表头常驻（整行可点、最小 44dp），正文默认收起。
class _Section extends StatelessWidget {
  const _Section({
    required this.title,
    required this.expanded,
    required this.onToggle,
    required this.children,
  });

  final String title;
  final bool expanded;
  final VoidCallback onToggle;
  final List<Widget> children;

  @override
  Widget build(BuildContext context) {
    return Padding(
      padding: const EdgeInsets.only(bottom: AppTokens.spacingM),
      child: Material(
        color: AppTokens.card1,
        clipBehavior: Clip.antiAlias,
        shape: RoundedRectangleBorder(
          borderRadius: BorderRadius.circular(AppTokens.radiusSmall),
          side: const BorderSide(color: AppTokens.cardEdge),
        ),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: <Widget>[
            Semantics(
              container: true,
              button: true,
              expanded: expanded,
              child: InkWell(
                onTap: onToggle,
                borderRadius: BorderRadius.circular(AppTokens.radiusSmall),
                child: ConstrainedBox(
                  constraints: const BoxConstraints(minHeight: AppTokens.touchMin),
                  child: Padding(
                    padding: const EdgeInsets.symmetric(
                      horizontal: AppTokens.spacingM,
                    ),
                    child: Row(
                      children: <Widget>[
                        Expanded(
                          child: Text(title, style: AppTokens.sectionTitle),
                        ),
                        Icon(
                          expanded ? Icons.expand_less : Icons.expand_more,
                          size: AppTokens.iconSizeInlineLg,
                          color: AppTokens.textSecondary,
                        ),
                      ],
                    ),
                  ),
                ),
              ),
            ),
            AnimatedSize(
              duration: AppTokens.animMedium,
              curve: AppTokens.easingStandard,
              alignment: Alignment.topCenter,
              clipBehavior: Clip.hardEdge,
              child: expanded
                  ? Padding(
                      padding: const EdgeInsets.fromLTRB(
                        AppTokens.spacingM,
                        0,
                        AppTokens.spacingM,
                        AppTokens.spacingM,
                      ),
                      child: Column(
                        crossAxisAlignment: CrossAxisAlignment.stretch,
                        children: children,
                      ),
                    )
                  : const SizedBox(width: double.infinity),
            ),
          ],
        ),
      ),
    );
  }
}

class _Step extends StatelessWidget {
  const _Step({required this.index, required this.text});

  final String index;
  final String text;

  @override
  Widget build(BuildContext context) {
    return Padding(
      padding: const EdgeInsets.only(bottom: AppTokens.spacingM),
      child: Row(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: <Widget>[
          CircleAvatar(
            radius: AppTokens.spacingM + 2,
            backgroundColor: AppTokens.selectedFill,
            foregroundColor: AppTokens.selectedText,
            child: Text(index, style: AppTokens.auxiliary),
          ),
          const SizedBox(width: AppTokens.spacingM),
          Expanded(child: Text(text, style: AppTokens.body)),
        ],
      ),
    );
  }
}

class _Row extends StatelessWidget {
  const _Row({required this.term, required this.desc});

  final String term;
  final String desc;

  @override
  Widget build(BuildContext context) {
    return Padding(
      padding: const EdgeInsets.only(bottom: AppTokens.spacingS),
      child: Row(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: <Widget>[
          SizedBox(
            // 英文术语（Sample rate / Device gateway）比中文长，留 96 宽可换行。
            width: 96,
            child: Text(term, style: AppTokens.mono),
          ),
          Expanded(child: Text(desc, style: AppTokens.body)),
        ],
      ),
    );
  }
}

class _Faq extends StatelessWidget {
  const _Faq({required this.q, required this.a});

  final String q;
  final String a;

  @override
  Widget build(BuildContext context) {
    return Padding(
      padding: const EdgeInsets.only(bottom: AppTokens.spacingM),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: <Widget>[
          Text(
            q,
            style: AppTokens.body.copyWith(fontWeight: AppTokens.weightMedium),
          ),
          const SizedBox(height: AppTokens.spacingS),
          Text(a, style: AppTokens.auxiliary),
        ],
      ),
    );
  }
}
