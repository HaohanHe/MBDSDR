// SPDX-License-Identifier: MIT
// TLE 拉取失败按错误类别本地化（en/ja 不再直接展示中文 message）。
import 'dart:ui' show Locale;

import 'package:flutter_test/flutter_test.dart';
import 'package:mbdsdr_mobile/l10n/gen/app_localizations.dart';
import 'package:mbdsdr_mobile/pages/sky_page.dart';
import 'package:mbdsdr_mobile/services/tle_client.dart';

void main() {
  final AppLocalizations zh = lookupAppLocalizations(const Locale('zh'));
  final AppLocalizations en = lookupAppLocalizations(const Locale('en'));
  final AppLocalizations ja = lookupAppLocalizations(const Locale('ja'));

  test('超时错误按语言本地化', () {
    final e = TleFetchException(
      '获取卫星轨道数据超时，请检查网络后重试',
      null,
      TleFetchErrorKind.timeout,
    );
    expect(tleFetchErrorMessage(zh, e), '获取卫星轨道数据超时，请检查网络后重试');
    expect(tleFetchErrorMessage(en, e), contains('timed out'));
    expect(tleFetchErrorMessage(en, e), isNot(contains('卫星')));
    expect(tleFetchErrorMessage(ja, e), contains('タイムアウト'));
  });

  test('HTTP 状态码错误保留状态码并本地化', () {
    final e = TleFetchException(
      '获取卫星轨道数据失败（服务器返回 503），请稍后重试',
      null,
      TleFetchErrorKind.httpStatus,
      503,
    );
    expect(tleFetchErrorMessage(en, e), contains('503'));
    expect(tleFetchErrorMessage(en, e), contains('server returned'));
    expect(tleFetchErrorMessage(ja, e), contains('503'));
    expect(tleFetchErrorMessage(ja, e), contains('サーバー応答'));
  });

  test('空响应/无法解析/网络错误分类独立', () {
    final empty = TleFetchException('x', null, TleFetchErrorKind.empty);
    final parse = TleFetchException('x', null, TleFetchErrorKind.parse);
    final net = TleFetchException('x', null, TleFetchErrorKind.network);
    expect(tleFetchErrorMessage(en, empty), contains('empty response'));
    expect(tleFetchErrorMessage(en, parse), contains('parse'));
    expect(tleFetchErrorMessage(en, net), contains('Check the network'));
    expect(tleFetchErrorMessage(ja, empty), isNot(equals(tleFetchErrorMessage(ja, parse))));
  });

  test('未指定 kind 默认 network（旧构造兼容）', () {
    final e = TleFetchException('获取卫星轨道数据失败，请检查网络后重试');
    expect(e.kind, TleFetchErrorKind.network);
    expect(tleFetchErrorMessage(en, e), contains('Check the network'));
  });
}
