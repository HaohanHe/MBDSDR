/// 星图搜索的别名 / 拼音 / 星座与星官匹配（在中文名、英文名之外的补充）。
///
/// 只做纯字符串匹配，不依赖界面；不认识的别名不猜。
library;

/// 亮星/行星的常见别名（按中文名或英文小写名索引）。
///
/// 中文名取自 `assets/sky/star_names.json` 的传统星官名，英文名为 HYG proper name；
/// 额外收录现代通行的西文名、中文别名与全拼（如 天狼→sirius / tianlang，河鼓二→牛郎/altair）。
const Map<String, List<String>> kSkySearchAliases = <String, List<String>>{
  '天狼': <String>['sirius', 'dog star', 'tianlang'],
  'sirius': <String>['天狼', 'dog star', 'tianlang'],
  '织女一': <String>['vega', '织女', 'zhinv'],
  'vega': <String>['织女一', '织女', 'zhinv'],
  '织女': <String>['vega', '织女一', 'zhinv'],
  '河鼓二': <String>['altair', '牛郎', '牛郎星', 'niulang', 'heguer'],
  'altair': <String>['河鼓二', '牛郎', 'niulang'],
  '牛郎': <String>['altair', '河鼓二', '牛郎星'],
  '勾陈一': <String>['polaris', '北极星', 'pole star', 'beijixing'],
  'polaris': <String>['勾陈一', '北极星', 'beijixing'],
  '北极星': <String>['polaris', '勾陈一'],
  '大角': <String>['arcturus', 'dajiao'],
  'arcturus': <String>['大角', 'dajiao'],
  '五车二': <String>['capella', 'wucher'],
  'capella': <String>['五车二', 'wucher'],
  '南河三': <String>['procyon', 'nanhesan'],
  'procyon': <String>['南河三', 'nanhesan'],
  '参宿四': <String>['betelgeuse', 'shenxiusi'],
  'betelgeuse': <String>['参宿四', 'shenxiusi'],
  '参宿七': <String>['rigel', 'shenxiuqi'],
  'rigel': <String>['参宿七', 'shenxiuqi'],
  '心宿二': <String>['antares', 'xinsuer'],
  'antares': <String>['心宿二', 'xinsuer'],
  '北河三': <String>['pollux', 'beihesan'],
  'pollux': <String>['北河三', 'beihesan'],
  '北河二': <String>['castor', 'beiheer'],
  'castor': <String>['北河二', 'beiheer'],
  '轩辕十四': <String>['regulus', 'xuanyuanshisi'],
  'regulus': <String>['轩辕十四', 'xuanyuanshisi'],
  '角宿一': <String>['spica', 'jiaosuyi'],
  'spica': <String>['角宿一', 'jiaosuyi'],
  '天津四': <String>['deneb', 'tianjinsi'],
  'deneb': <String>['天津四', 'tianjinsi'],
  '老人': <String>['canopus', 'laoren'],
  'canopus': <String>['老人', 'laoren'],
  '毕宿五': <String>['aldebaran', 'bisuwu'],
  'aldebaran': <String>['毕宿五', 'bisuwu'],
  '水委一': <String>['achernar', 'shuiweiyi'],
  'achernar': <String>['水委一', 'shuiweiyi'],
  '马腹一': <String>['hadar', 'agena', 'mafuyi'],
  'hadar': <String>['马腹一', 'mafuyi'],
  '十字架二': <String>['acrux', 'shizijiaer'],
  'acrux': <String>['十字架二', 'shizijiaer'],
  '天枢': <String>['dubhe', 'tianshu'],
  'dubhe': <String>['天枢', 'tianshu'],
  '天璇': <String>['merak', 'tianxuan'],
  'merak': <String>['天璇', 'tianxuan'],
  '天玑': <String>['phecda', 'tianji'],
  'phecda': <String>['天玑', 'tianji'],
  '天权': <String>['megrez', 'tianquan'],
  'megrez': <String>['天权', 'tianquan'],
  '玉衡': <String>['alioth', 'yuheng'],
  'alioth': <String>['玉衡', 'yuheng'],
  '开阳': <String>['mizar', 'kaiyang'],
  'mizar': <String>['开阳', 'kaiyang'],
  '摇光': <String>['alkaid', 'yaoguang'],
  'alkaid': <String>['摇光', 'yaoguang'],
  // 更多传统亮星：西文名 + 全拼（与 star_names.json 的传统星官名对应）
  '北落师门': <String>['fomalhaut', 'beiluoshimen'],
  'fomalhaut': <String>['北落师门', 'beiluoshimen'],
  '南门二': <String>['rigil kentaurus', 'alpha centauri', 'toliman', 'nanmener'],
  'rigil kentaurus': <String>['南门二', 'alpha centauri', 'nanmener'],
  '箕宿三': <String>['kaus australis', 'jisusan'],
  'kaus australis': <String>['箕宿三', 'jisusan'],
  '尾宿八': <String>['shaula', 'weisuba'],
  'shaula': <String>['尾宿八', 'weisuba'],
  '五帝座一': <String>['denebola', 'wudizuoyi'],
  'denebola': <String>['五帝座一', 'wudizuoyi'],
  '奎宿九': <String>['mirach', 'kuisujiu'],
  'mirach': <String>['奎宿九', 'kuisujiu'],
  '壁宿二': <String>['alpheratz', 'bisuer'],
  'alpheratz': <String>['壁宿二', 'bisuer'],
  '娄宿三': <String>['hamal', 'loususan'],
  'hamal': <String>['娄宿三', 'loususan'],
  '室宿一': <String>['markab', 'shisuyi'],
  'markab': <String>['室宿一', 'shisuyi'],
  // 传统星名（文化层）
  '火星': <String>['荧惑'],
  '木星': <String>['岁星'],
  '土星': <String>['镇星'],
  '金星': <String>['启明星', '长庚星', '太白'],
  '水星': <String>['辰星'],
};

/// 是否匹配搜索词：中文名 / 英文名 / 星座缩写 / 所在星官 / 别名与拼音（不区分大小写）。
///
/// 星座缩写与单字星官只在整个查询至少 2 个字符时才参与匹配，避免单字母/单字把大半星表都命中。
bool skySearchMatches({
  required String query,
  required String nameZh,
  required String nameEn,
  String con = '',
  String asterism = '',
  List<String> extra = const <String>[],
}) {
  final String q = query.trim().toLowerCase();
  if (q.isEmpty) return false;
  if (nameZh.toLowerCase().contains(q) || nameEn.toLowerCase().contains(q)) {
    return true;
  }
  if (q.length >= 2) {
    if (con.isNotEmpty && con.toLowerCase().contains(q)) return true;
    if (asterism.isNotEmpty && asterism.toLowerCase().contains(q)) return true;
  }
  final List<String> candidates = <String>[
    ...extra,
    ...(kSkySearchAliases[nameZh] ?? const <String>[]),
    ...(kSkySearchAliases[nameEn.toLowerCase()] ?? const <String>[]),
  ];
  for (final String c in candidates) {
    if (c.toLowerCase().contains(q)) return true;
  }
  return false;
}
