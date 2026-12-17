// 应用内帮助手册（只读页）——sdroxide F1 手册模式的移动端落地。
//
// 定位：模型/用户对功能的全部疑问先在本页自足回答，再去问 AI 或翻文档。
// 诚实性规则：
//   * 只写本端真实存在的功能与真实设置项（设置页字段名逐一对应）；
//   * 不承诺未接线能力（原生端待验的功能明确标注）；
//   * 不内置任何电台频率/地理位置示例值——示例一律用「如 98.5」式通用写法。
library;

import 'package:flutter/material.dart';

import '../app/tokens.dart';
import '../l10n/gen/app_localizations.dart';

class HelpPage extends StatelessWidget {
  const HelpPage({super.key});

  @override
  Widget build(BuildContext context) {
    return Scaffold(
      backgroundColor: AppTokens.bgMain,
      appBar: AppBar(
        backgroundColor: AppTokens.bgBar,
        title: const Text('帮助', style: AppTokens.appTitle),
      ),
      body: ListView(
        padding: const EdgeInsets.all(AppTokens.spacingL),
        children: <Widget>[
          Padding(
            padding: const EdgeInsets.only(bottom: AppTokens.spacingM),
            child: Text(
              AppLocalizations.of(context)?.helpChineseOnlyNotice ??
                  '应用手册目前只有中文版；其他语言界面下此页仍显示中文。',
              style: AppTokens.auxiliary,
            ),
          ),
          _Section(
            title: '快速开始',
            children: <Widget>[
              _Step(
                index: '1',
                text: '设置页 →「rtl_tcp 接收机」填入主机地址与端口。'
                    'RTL-SDR 棒由电脑/树莓派上的 rtl_tcp 服务器共享，手机与它同一局域网。',
              ),
              _Step(
                index: '2',
                text: '回频谱页，点连接。状态行显示已连接后，瀑布图开始实时绘制。',
              ),
              _Step(
                index: '3',
                text: '点瀑布图选频率，或拖动读数。选对解调模式即有解调音频 '
                    '（见下方「解调模式怎么选」）。',
              ),
              _Step(
                index: '4',
                text: '想和桌面/头显联动：设置页 →「多设备网关」填桌面主机与端口、'
                    '设备名与角色，再用桌面给出的配对码配对。地址可点「发现电脑（局域网）」'
                    '自动填入（同一 Wi-Fi；发现包只带地址与端口），或把地址写入 NFC 标签后'
                    '用「NFC 碰一碰读取」贴近读入（标签不含配对码，仍需手输 6 位配对码）。'
                    '配对成功后，右上角云朵图标可打开「远程天空」，看桌面视角、观测条件与下一过境。',
              ),
            ],
          ),
          _Section(
            title: '每个页面做什么',
            children: <Widget>[
              _Row(term: '频谱', desc: '实时瀑布 + 调谐 + 书签 + 频段扫描。主战场。'),
              _Row(
                  term: '天空',
                  desc: '全天星图：真实星表/星官连线/银河/亮星名/五大行星/日月月相/'
                      '亮深空天体；点选星、行星、太阳、月亮或天体环看信息卡，可搜索亮星与行星、'
                      '拖动缩放、时间预览（可锁定时刻看昼景/晨昏）。另有卫星过境预测与多普勒'
                      '跟踪（需测站坐标；TLE 自动获取，过期会标注）。进入「指天」可用手机姿态 + '
                      '星表给出指向，校准时用两颗已知星；相机图像识别尚未接入。'),
              _Row(
                  term: '远程天空',
                  desc: '桌面视角的全景、观测条件与下一过境（需在设置页配对多设备网关）；'
                      '过境提醒由系统通知发送，页面会显示是否已预约。'),
              _Row(term: 'AI', desc: '主动值守（无需 API key 的本地规则提示）+ 对话式操作电台（需在设置页填 API key；可切手动模式只看不练）。'),
              _Row(term: '录音', desc: '解调音频存为 wav，可回放。真实录制才生成文件。'),
              _Row(term: '活动', desc: '真实信号活动日志：静噪开门/扫描命中的时间与频点。'),
              _Row(term: '设置', desc: '电台地址、测站坐标、AI key、主动 Agent 开关、音频与外观选项。'),
              _Row(
                  term: '多设备网关',
                  desc: '让手机/头显凭 6 位配对码接入桌面只读网关：可「发现电脑（局域网）」自动填地址端口，'
                      '或用「NFC 碰一碰读取 / 写入 NFC 标签」（标签只带地址端口、不含配对码）；配对后用云朵入口看「远程天空」。'),
            ],
          ),
          _Section(
            title: '解调模式怎么选',
            children: <Widget>[
              _Row(term: 'NFM', desc: '窄带调频：对讲机/业余中继（带宽约 12.5kHz）。'),
              _Row(term: 'WFM', desc: '宽带调频：调频广播（带宽约 150kHz）。'),
              _Row(term: 'AM', desc: '调幅：航空通话/短波广播（带宽约 6kHz）。'),
              _Row(term: 'CW / LSB / USB', desc: '等幅电报与单边带：弱信号远距通信。'),
            ],
          ),
          _Section(
            title: '主动值守（本地 Agent）',
            children: <Widget>[
              _Row(
                term: '它看什么',
                desc: '只读本机真实状态：接收机是否连接、有没有本站位置、下一场过境'
                    '（15 分钟内或进行中）、静噪/扫描新记下的信号活动。不需要 API key，也不联网。',
              ),
              _Row(
                term: '它怎么做',
                desc: '在 AI 页「本地值守」面板给建议卡（重连接收机 / 去天空页 / 去频谱 / '
                    '去设置）；有待处理建议时顶栏出现铃铛；新建议还可发系统通知'
                    '（仅应用存活期间，需系统允许通知）。',
              ),
              _Row(
                term: '谁说了算',
                desc: '任何动作都要你点卡片上的按钮才执行；点「忽略」后同一条件不再重复提示，'
                    '条件消失再出现才会重新提醒。它不会自己发射、不会自己改频率。',
              ),
              _Row(
                term: '在哪关',
                desc: '设置页 →「主动 Agent」：本地值守总开关、接收机断连值守、信号活动提醒、'
                    '过境提醒、系统通知，可分别关闭；关闭后只保留手动操作。',
              ),
              _Row(
                term: '离线星历',
                desc: '联网失败用随包 TLE 快照时，过境列表、下一场过境卡与过境建议都会标'
                    '「离线星历·可能偏差」，过境时刻可能不准。',
              ),
              _Faq(
                q: '主动值守会自己调频率或录音吗？',
                a: '不会。它只提议，必须点按钮才执行。真正会自动改电台的是在设置页开启'
                    '「AI 接管」后 AI 对话里的工具调用；「手动模式」下 AI 只看不练。',
              ),
              _Faq(
                q: '为什么没收到系统通知？',
                a: '系统通知只在应用存活期间发出；还需在系统设置里允许本应用通知，'
                    '并确认设置页「主动 Agent → 系统通知」是开着的。',
              ),
            ],
          ),
          _Section(
            title: '常见问题',
            children: <Widget>[
              _Faq(
                q: '连不上电台？',
                a: '依次检查：手机与 rtl_tcp 服务器是否同一局域网；主机地址/端口是否填错；'
                    '服务器端 RTL-SDR 是否已被其他程序占用（同时只能一个）。',
              ),
              _Faq(
                q: '连接了但没声音？',
                a: '看静噪门限是否太高（信号低于门限被静音）；音量是否为 0；'
                    '模式是否与信号匹配（宽带信号用 NFM 听会只剩噪声）。',
              ),
              _Faq(
                q: 'AI 页不可用？',
                a: '设置页未填 API key。填好后 AI 对话与工具调用才可用；'
                    '「手动模式」下 AI 只回答、不真正改电台设置。',
              ),
              _Faq(
                q: '天空页没有卫星？',
                a: '先在设置页填测站坐标（纬度/经度/海拔）；TLE 需要联网获取，'
                    '过期条目会标注「过期」——刷新后恢复。',
              ),
              _Faq(
                q: '过境提醒没响？',
                a: '看「下一过境」下面那行：显示「过境提醒已预约 21:40」表示系统闹钟'
                    '已排好；显示「系统提醒不可用 · 仅应用内倒计时」通常是通知权限'
                    '被拒，去系统设置里允许本应用通知。提醒用的是非精确闹钟，可能'
                    '晚几分钟，只在进入过境前 30 分钟窗口时提醒一次。',
              ),
              _Faq(
                q: '拍照上报失败？',
                a: '拍照由系统相机完成，需要存在可用的相机应用；单帧压缩后上限 1 MiB。'
                    '照片会随当前位姿一起上报，失败时页面会写明原因，不会静默丢掉。',
              ),
            ],
          ),
          _Section(
            title: '术语速查',
            children: <Widget>[
              _Row(term: 'IQ', desc: '同相/正交两路采样，SDR 的原始数据形态。'),
              _Row(term: '采样率', desc: '每秒采样数，决定可见带宽上限（约为采样率八成）。'),
              _Row(term: '带宽', desc: '解调低通滤波器宽度，按信号类型选。'),
              _Row(term: '静噪', desc: '低于门限静音。门限是解调后音频 RMS 的绝对电平（dBFS），'
                  '数值越低越灵敏；要关闭静噪请用上方开关。'),
              _Row(term: 'VFO', desc: '可独立调谐的一列频率切片；预存频率+模式请用「书签」。'),
              _Row(term: '多普勒', desc: '卫星高速运动引起的频移，过境时需持续跟踪补偿。'),
              _Row(term: 'TLE', desc: '卫星轨道根数，过境预测的输入；随轨道摄动逐渐失准。'),
              _Row(term: '设备网关', desc: '桌面上的多设备服务：手机用配对码绑定角色后，'
                  '只读名册/全景/过境；本机不发调谐、录音或改站址。'),
              _Row(term: 'FOV', desc: '视场角，镜头/目镜一次能看到的天空范围。'
                  '相机帧会上报按 EXIF 焦距换算的近似值，未做畸变标定，'
                  '不能当精确测量用。'),
            ],
          ),
        ],
      ),
    );
  }
}

class _Section extends StatelessWidget {
  const _Section({required this.title, required this.children});

  final String title;
  final List<Widget> children;

  @override
  Widget build(BuildContext context) {
    return Padding(
      padding: const EdgeInsets.only(bottom: AppTokens.spacingXL),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: <Widget>[
          Text(title, style: AppTokens.sectionTitle),
          const SizedBox(height: AppTokens.spacingM),
          ...children,
        ],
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
            width: 72,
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
          Text(q, style: AppTokens.body.copyWith(fontWeight: AppTokens.weightMedium)),
          const SizedBox(height: AppTokens.spacingS),
          Text(a, style: AppTokens.auxiliary),
        ],
      ),
    );
  }
}
