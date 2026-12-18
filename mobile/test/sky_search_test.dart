import 'package:flutter_test/flutter_test.dart';
import 'package:mbdsdr_mobile/astro/sky_search.dart';

void main() {
  test('中文名与英文名大小写不敏感匹配', () {
    expect(skySearchMatches(query: '天狼', nameZh: '天狼', nameEn: 'Sirius'), isTrue);
    expect(skySearchMatches(query: 'sir', nameZh: '天狼', nameEn: 'Sirius'), isTrue);
    expect(skySearchMatches(query: 'SIRIUS', nameZh: '天狼', nameEn: 'Sirius'), isTrue);
    expect(skySearchMatches(query: 'zzz', nameZh: '天狼', nameEn: 'Sirius'), isFalse);
    expect(skySearchMatches(query: '   ', nameZh: '天狼', nameEn: 'Sirius'), isFalse);
  });

  test('别名与拼音：河鼓二可搜牛郎/Altair，天狼可搜 tianlang', () {
    expect(
      skySearchMatches(query: '牛郎', nameZh: '河鼓二', nameEn: 'Altair'),
      isTrue,
    );
    expect(
      skySearchMatches(query: 'niulang', nameZh: '河鼓二', nameEn: 'Altair'),
      isTrue,
    );
    expect(
      skySearchMatches(query: 'tianl', nameZh: '天狼', nameEn: 'Sirius'),
      isTrue,
    );
    expect(
      skySearchMatches(query: '北极星', nameZh: '勾陈一', nameEn: 'Polaris'),
      isTrue,
    );
    expect(
      skySearchMatches(query: 'beijixing', nameZh: '勾陈一', nameEn: 'Polaris'),
      isTrue,
    );
  });

  test('更多传统亮星全拼与西文名：北落师门/南门二/尾宿八', () {
    expect(skySearchMatches(query: 'beiluoshimen', nameZh: '北落师门', nameEn: 'Fomalhaut'), isTrue);
    expect(skySearchMatches(query: 'fomalhaut', nameZh: '北落师门', nameEn: 'Fomalhaut'), isTrue);
    expect(skySearchMatches(query: 'nanmener', nameZh: '南门二', nameEn: 'Rigil Kentaurus'), isTrue);
    expect(skySearchMatches(query: 'alpha centauri', nameZh: '南门二', nameEn: 'Rigil Kentaurus'), isTrue);
    expect(skySearchMatches(query: 'weisuba', nameZh: '尾宿八', nameEn: 'Shaula'), isTrue);
    expect(skySearchMatches(query: 'shisuyi', nameZh: '室宿一', nameEn: 'Markab'), isTrue);
    expect(skySearchMatches(query: 'zzz', nameZh: '北落师门', nameEn: 'Fomalhaut'), isFalse);
  });

  test('传统星名别名：火星→荧惑、金星→启明星', () {
    expect(skySearchMatches(query: '荧惑', nameZh: '火星', nameEn: 'Mars'), isTrue);
    expect(skySearchMatches(query: '启明星', nameZh: '金星', nameEn: 'Venus'), isTrue);
    expect(skySearchMatches(query: '辰星', nameZh: '水星', nameEn: 'Mercury'), isTrue);
  });

  test('星座缩写与所在星官至少两字符才参与匹配', () {
    expect(
      skySearchMatches(query: 'cma', nameZh: '天狼', nameEn: 'Sirius', con: 'CMa'),
      isTrue,
    );
    expect(
      skySearchMatches(query: '参宿', nameZh: '参宿四', nameEn: 'Betelgeuse', asterism: '参宿'),
      isTrue,
    );
    // 单字符不靠 con 命中，避免把整片星座的星都搜出来
    expect(
      skySearchMatches(query: 'c', nameZh: '无别名星', nameEn: '', con: 'CMa'),
      isFalse,
    );
  });

  test('extra 别名：月亮/太阳的附加写法', () {
    expect(
      skySearchMatches(
        query: 'lunar',
        nameZh: '月亮',
        nameEn: 'Moon',
        extra: const <String>['lunar', '月球'],
      ),
      isTrue,
    );
    expect(
      skySearchMatches(
        query: '月球',
        nameZh: '月亮',
        nameEn: 'Moon',
        extra: const <String>['lunar', '月球'],
      ),
      isTrue,
    );
    expect(
      skySearchMatches(
        query: 'sol',
        nameZh: '太阳',
        nameEn: 'Sun',
        extra: const <String>['sol'],
      ),
      isTrue,
    );
  });
}
