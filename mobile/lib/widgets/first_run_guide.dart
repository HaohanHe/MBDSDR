// 首跑引导横幅（OnAir 首跑向导模式的轻量落地）。
//
// 设计取舍：
//   * 不做阻断式模态向导——第一次打开 App 的用户可能只想先看一眼频谱；
//   * 一张可消除的横幅卡只挂在频谱页（首页）顶部，不再挤压天空/过境等页；
//   * 三步要点 + 主按钮「去设置」、次按钮「去看天空」、文字按钮「知道了」；
//   * 「知道了」即写持久化标记，之后永不再出现；设置页仍可从头帮助页随时查看。
// 诚实性：只描述当前真实存在的功能，不承诺未接线能力。
library;

import 'package:flutter/material.dart';

import '../app/tokens.dart';
import '../l10n/gen/app_localizations.dart';

class FirstRunGuide extends StatelessWidget {
  const FirstRunGuide({
    super.key,
    required this.onOpenSettings,
    required this.onDismiss,
    required this.onOpenSky,
  });

  /// 跳转设置页（由外壳注入：切到设置页下标）。
  final VoidCallback onOpenSettings;

  /// 「知道了」：写持久化标记并移除横幅。
  final VoidCallback onDismiss;

  /// 「去看天空」：直接切到天空页（天空只需 1 次点击，≤3 步见真实星空）。
  final VoidCallback onOpenSky;

  @override
  Widget build(BuildContext context) {
    final AppLocalizations l10n = AppLocalizations.of(context)!;
    return Padding(
      padding: const EdgeInsets.fromLTRB(
        AppTokens.spacingL,
        AppTokens.spacingM,
        AppTokens.spacingL,
        AppTokens.spacingS,
      ),
      child: Container(
        decoration: AppTokens.cardDecoration(color: AppTokens.card2),
        padding: const EdgeInsets.all(AppTokens.spacingL),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: <Widget>[
            Row(
              children: <Widget>[
                const Icon(
                  Icons.explore_outlined,
                  size: AppTokens.iconSizeInlineLg,
                  color: AppTokens.accent,
                ),
                const SizedBox(width: AppTokens.spacingM),
                Flexible(
                  child: Text(l10n.guideTitle, style: AppTokens.sectionTitle),
                ),
              ],
            ),
            const SizedBox(height: AppTokens.spacingM),
            _Bullet(text: l10n.guideStep1),
            _Bullet(text: l10n.guideStep2),
            _Bullet(text: l10n.guideStep3),
            const SizedBox(height: AppTokens.spacingM),
            Wrap(
              alignment: WrapAlignment.end,
              crossAxisAlignment: WrapCrossAlignment.center,
              spacing: AppTokens.spacingS,
              children: <Widget>[
                FilledButton(
                  onPressed: onOpenSettings,
                  child: Text(l10n.guideOpenSettings),
                ),
                FilledButton.tonal(
                  onPressed: onOpenSky,
                  child: Text(l10n.guideGoSky),
                ),
                TextButton(
                  onPressed: onDismiss,
                  child: Text(l10n.guideDismiss),
                ),
              ],
            ),
          ],
        ),
      ),
    );
  }
}

class _Bullet extends StatelessWidget {
  const _Bullet({required this.text});

  final String text;

  @override
  Widget build(BuildContext context) {
    return Padding(
      padding: const EdgeInsets.only(bottom: AppTokens.spacingS),
      child: Row(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: <Widget>[
          Container(
            margin: const EdgeInsets.only(top: 6, right: AppTokens.spacingM),
            width: AppTokens.spacingS + 2,
            height: AppTokens.spacingS + 2,
            decoration: const BoxDecoration(
              color: AppTokens.accent,
              shape: BoxShape.circle,
            ),
          ),
          Expanded(child: Text(text, style: AppTokens.body)),
        ],
      ),
    );
  }
}
