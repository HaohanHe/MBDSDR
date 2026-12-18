import 'package:flutter/material.dart';

import 'tokens.dart';

// ============================================================================
// 应用主题（唯一主题：深色「默认」）
// ----------------------------------------------------------------------------
// 基底：ThemeData.dark + useMaterial3；全部颜色只取 AppTokens，
// AppBar 透明无阴影，卡片/控件圆角 radiusCard，涟漪克制。
// ============================================================================

abstract final class AppTheme {
  /// 对外主题名（设置页外观分组只有这一项）。
  static const String name = '默认';

  static ThemeData get data {
    final base = ThemeData.dark(useMaterial3: true);
    const scheme = ColorScheme.dark(
      primary: AppTokens.accent,
      onPrimary: AppTokens.bgMain,
      secondary: AppTokens.accentHover,
      surface: AppTokens.bgMain,
      onSurface: AppTokens.textPrimary,
      onSecondary: AppTokens.bgMain,
      error: AppTokens.danger,
      onError: AppTokens.bgMain,
    );

    return base.copyWith(
      scaffoldBackgroundColor: AppTokens.bgMain,
      colorScheme: scheme,
      appBarTheme: const AppBarTheme(
        backgroundColor: Colors.transparent,
        surfaceTintColor: Colors.transparent,
        elevation: 0,
        scrolledUnderElevation: 0,
        centerTitle: false,
        titleTextStyle: AppTokens.appTitle,
      ),
      dividerTheme: const DividerThemeData(
        color: AppTokens.cardEdge,
        thickness: 1,
        space: 1,
      ),
      cardTheme: CardThemeData(
        color: AppTokens.card1,
        surfaceTintColor: Colors.transparent,
        elevation: 0,
        shape: RoundedRectangleBorder(
          borderRadius: BorderRadius.circular(AppTokens.radiusCard),
          side: const BorderSide(color: AppTokens.cardEdge),
        ),
      ),
      filledButtonTheme: FilledButtonThemeData(
        style: FilledButton.styleFrom(
          shape: RoundedRectangleBorder(
            borderRadius: BorderRadius.circular(AppTokens.radiusCard),
          ),
        ),
      ),
      outlinedButtonTheme: OutlinedButtonThemeData(
        style: OutlinedButton.styleFrom(
          shape: RoundedRectangleBorder(
            borderRadius: BorderRadius.circular(AppTokens.radiusCard),
          ),
        ),
      ),
      inputDecorationTheme: InputDecorationTheme(
        filled: true,
        fillColor: AppTokens.card1,
        hintStyle: AppTokens.auxiliary,
        labelStyle: AppTokens.auxiliary,
        border: OutlineInputBorder(
          borderRadius: BorderRadius.circular(AppTokens.radiusCard),
          borderSide: const BorderSide(color: AppTokens.cardEdge),
        ),
        enabledBorder: OutlineInputBorder(
          borderRadius: BorderRadius.circular(AppTokens.radiusCard),
          borderSide: const BorderSide(color: AppTokens.cardEdge),
        ),
      ),
      // 补齐 M3 组件主题：不补时默认暗色方案会漏出紫灰 secondaryContainer/outline，
      // 与夜航低饱和蓝灰不一致（ChoiceChip / FilterChip / Slider / Switch / Dialog / SnackBar / Tooltip）。
      chipTheme: ChipThemeData(
        backgroundColor: AppTokens.card1,
        selectedColor: AppTokens.selectedFill,
        disabledColor: AppTokens.disabledFill,
        labelStyle: AppTokens.auxiliary.copyWith(color: AppTokens.textPrimary),
        secondaryLabelStyle: AppTokens.auxiliary.copyWith(
          color: AppTokens.selectedText,
        ),
        side: const BorderSide(color: AppTokens.cardEdge),
        shape: RoundedRectangleBorder(
          borderRadius: BorderRadius.circular(AppTokens.radiusPill),
        ),
        checkmarkColor: AppTokens.selectedText,
      ),
      segmentedButtonTheme: SegmentedButtonThemeData(
        style: ButtonStyle(
          backgroundColor: WidgetStateProperty.resolveWith(
            (Set<WidgetState> states) => states.contains(WidgetState.selected)
                ? AppTokens.selectedFill
                : Colors.transparent,
          ),
          foregroundColor: WidgetStateProperty.resolveWith(
            (Set<WidgetState> states) {
              if (states.contains(WidgetState.disabled)) {
                return AppTokens.textSecondary.withValues(
                  alpha: AppTokens.textAlphaTertiary,
                );
              }
              return states.contains(WidgetState.selected)
                  ? AppTokens.selectedText
                  : AppTokens.textPrimary;
            },
          ),
          side: const WidgetStatePropertyAll<BorderSide>(
            BorderSide(color: AppTokens.divider),
          ),
          shape: WidgetStatePropertyAll<OutlinedBorder>(
            RoundedRectangleBorder(
              borderRadius: BorderRadius.circular(AppTokens.radiusCard),
            ),
          ),
        ),
      ),
      sliderTheme: SliderThemeData(
        activeTrackColor: AppTokens.accent,
        inactiveTrackColor: AppTokens.cardEdge,
        disabledActiveTrackColor: AppTokens.disabledFill,
        disabledInactiveTrackColor: AppTokens.disabledFill,
        thumbColor: AppTokens.accent,
        disabledThumbColor: AppTokens.textAt(AppTokens.textAlphaFaint),
        overlayColor: AppTokens.accent.withValues(alpha: 0.10),
        valueIndicatorColor: AppTokens.bgBar,
        valueIndicatorTextStyle: AppTokens.auxiliary.copyWith(
          color: AppTokens.textPrimary,
        ),
      ),
      switchTheme: SwitchThemeData(
        thumbColor: WidgetStateProperty.resolveWith((Set<WidgetState> states) {
          if (states.contains(WidgetState.disabled)) {
            return AppTokens.textAt(AppTokens.textAlphaFaint);
          }
          return states.contains(WidgetState.selected)
              ? AppTokens.bgMain
              : AppTokens.textSecondary;
        }),
        trackColor: WidgetStateProperty.resolveWith((Set<WidgetState> states) {
          if (states.contains(WidgetState.disabled)) {
            return AppTokens.disabledFill;
          }
          return states.contains(WidgetState.selected)
              ? AppTokens.accent
              : AppTokens.card2;
        }),
        trackOutlineColor: const WidgetStatePropertyAll<Color>(
          AppTokens.cardEdge,
        ),
      ),
      dialogTheme: DialogThemeData(
        backgroundColor: AppTokens.bgMain,
        surfaceTintColor: Colors.transparent,
        shape: RoundedRectangleBorder(
          borderRadius: BorderRadius.circular(AppTokens.radiusCard),
          side: const BorderSide(color: AppTokens.cardEdge),
        ),
        titleTextStyle: AppTokens.sectionTitle.copyWith(
          color: AppTokens.textPrimary,
        ),
        contentTextStyle: AppTokens.body.copyWith(color: AppTokens.textPrimary),
      ),
      bottomSheetTheme: const BottomSheetThemeData(
        backgroundColor: AppTokens.bgMain,
        surfaceTintColor: Colors.transparent,
        modalBackgroundColor: AppTokens.bgMain,
      ),
      snackBarTheme: SnackBarThemeData(
        backgroundColor: AppTokens.bgBar,
        contentTextStyle: AppTokens.body.copyWith(color: AppTokens.textPrimary),
        actionTextColor: AppTokens.accentHover,
        behavior: SnackBarBehavior.floating,
        shape: RoundedRectangleBorder(
          borderRadius: BorderRadius.circular(AppTokens.radiusCard),
          side: const BorderSide(color: AppTokens.cardEdge),
        ),
      ),
      tooltipTheme: TooltipThemeData(
        decoration: BoxDecoration(
          color: AppTokens.bgBar,
          borderRadius: BorderRadius.circular(AppTokens.radiusSmall),
          border: Border.all(color: AppTokens.cardEdge),
        ),
        textStyle: AppTokens.auxiliary.copyWith(color: AppTokens.textPrimary),
      ),
      progressIndicatorTheme: const ProgressIndicatorThemeData(
        color: AppTokens.accent,
        linearTrackColor: AppTokens.cardEdge,
        circularTrackColor: AppTokens.cardEdge,
      ),
      textTheme: base.textTheme.apply(
        bodyColor: AppTokens.textPrimary,
        displayColor: AppTokens.textPrimary,
        fontFamily: AppTokens.sansFallback.first,
        fontFamilyFallback: AppTokens.sansFallback,
      ),
      // 涟漪克制：低透明度淡入，不做高亮强闪。
      splashColor: AppTokens.accent.withValues(alpha: 0.08),
      highlightColor: AppTokens.accent.withValues(alpha: 0.04),
      // 焦点环：键盘/可达控件聚焦时的可见反馈（低饱和 accent 环）。
      focusColor: AppTokens.focusRing,
      hoverColor: AppTokens.card2.withValues(alpha: 0.5),
    );
  }
}
