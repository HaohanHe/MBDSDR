#!/bin/bash
# MBDSDR macOS 原生端（C++/Qt）打包脚本：把已构建的 mbdsdr/mbdsdr_mcp 收成
# 可双击运行的 dist/MBDSDR.app（Qt 框架经 macdeployqt 随包，librtlsdr/libusb
# 一并捆绑并改 @rpath，最后 ad-hoc 签名）。
#
# 前置：已完成 C++ 构建（见 README 的 macOS 一节），且 PATH 里有 macdeployqt
# （brew install qtbase 自带，/opt/homebrew/opt/qtbase/bin 或 /opt/homebrew/bin）。
# 用法：
#   ./scripts/package_macos.sh [build_dir] [dist_dir]
# 默认 build_dir=../build（相对 cpp/），dist_dir=../dist（相对 cpp/）。
set -euo pipefail

here="$(cd "$(dirname "$0")" && pwd)"
cpp_dir="$(dirname "$here")"
build_dir="${1:-$cpp_dir/build}"
dist_dir="${2:-$cpp_dir/dist}"
version="$(tr -d '[:space:]' < "$cpp_dir/../mbdsdr_ai/VERSION")"
app="$dist_dir/MBDSDR.app"

fail() { echo "错误：$*" >&2; exit 1; }

[[ "$(uname -s)" == "Darwin" ]] || fail "本脚本只用于 macOS"
[[ -x "$build_dir/mbdsdr" ]] || fail "找不到 $build_dir/mbdsdr，请先构建 mbdsdr 目标"
command -v macdeployqt >/dev/null 2>&1 || fail "找不到 macdeployqt（brew install qtbase）"

rm -rf "$app"
mkdir -p "$app/Contents/MacOS" "$app/Contents/Resources" "$app/Contents/Frameworks"

cp "$build_dir/mbdsdr" "$app/Contents/MacOS/MBDSDR"
if [[ -x "$build_dir/mbdsdr_mcp" ]]; then
  cp "$build_dir/mbdsdr_mcp" "$app/Contents/MacOS/mbdsdr_mcp"
fi
# 资源放 Contents/Resources（放 MacOS/ 会让 codesign 把数据文件当嵌套代码而失败）；
# 运行时 l10n.cpp / spectrum_render.h 在 macOS 上会回退到 ../Resources 查找。
[[ -d "$build_dir/i18n" ]] && cp -R "$build_dir/i18n" "$app/Contents/Resources/i18n"
cp -R "$cpp_dir/res/colormaps" "$app/Contents/Resources/colormaps"

icon_src="$cpp_dir/../desktop/assets/icon.icns"
if [[ -f "$icon_src" ]]; then
  cp "$icon_src" "$app/Contents/Resources/AppIcon.icns"
fi

cat > "$app/Contents/Info.plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>CFBundleDevelopmentRegion</key><string>zh_CN</string>
  <key>CFBundleExecutable</key><string>MBDSDR</string>
  <key>CFBundleIdentifier</key><string>app.mbdsdr.desktop</string>
  <key>CFBundleName</key><string>MBDSDR</string>
  <key>CFBundleDisplayName</key><string>MBDSDR</string>
  <key>CFBundleIconFile</key><string>AppIcon.icns</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleShortVersionString</key><string>${version}</string>
  <key>CFBundleVersion</key><string>${version}</string>
  <key>LSMinimumSystemVersion</key><string>12.0</string>
  <key>NSHighResolutionCapable</key><true/>
</dict>
</plist>
PLIST

# 1) Qt 框架 + 平台插件随包（macdeployqt 同时给可执行文件加 @executable_path/../Frameworks rpath）
#    imageformats 的 SVG 插件依赖 QtSvg；Homebrew 分开装，需显式加搜索路径。
deploy_args=("$app" -always-overwrite -verbose=1)
if command -v brew >/dev/null 2>&1; then
  qtsvg_lib="$(brew --prefix qtsvg 2>/dev/null || true)/lib"
  [[ -d "$qtsvg_lib" ]] && deploy_args+=("-libpath=$qtsvg_lib")
fi
macdeployqt "${deploy_args[@]}" >/dev/null || true

# 1b) macdeployqt 只收 cocoa 平台插件；无显示/CI 还需要 offscreen。
qt_prefix="$(brew --prefix qtbase 2>/dev/null || true)"
for plugin in libqoffscreen.dylib libqminimal.dylib; do
  src="$qt_prefix/share/qt/plugins/platforms/$plugin"
  if [[ -f "$src" ]]; then
    mkdir -p "$app/Contents/PlugIns/platforms"
    cp -L "$src" "$app/Contents/PlugIns/platforms/$plugin"
  fi
done

# 1c) imageformats 的 SVG 插件依赖 QtSvg 框架；macdeployqt 在 Homebrew 布局下
#     可能解析不到，手动把框架收进 Frameworks 并改 id。
qtsvg_fw="$(brew --prefix qtsvg 2>/dev/null || true)/lib/QtSvg.framework"
if [[ -d "$qtsvg_fw" ]]; then
  mkdir -p "$app/Contents/Frameworks/QtSvg.framework"
  cp -R "$qtsvg_fw/Versions" "$app/Contents/Frameworks/QtSvg.framework/"
  ln -sfn A "$app/Contents/Frameworks/QtSvg.framework/Versions/Current"
  ln -sfn Versions/Current/QtSvg "$app/Contents/Frameworks/QtSvg.framework/QtSvg"
  svg_bin="$app/Contents/Frameworks/QtSvg.framework/Versions/A/QtSvg"
  chmod u+w "$svg_bin"
  install_name_tool -id "@rpath/QtSvg.framework/Versions/A/QtSvg" "$svg_bin" >/dev/null 2>&1 || true
fi

# 2) librtlsdr / libusb 一并捆绑（否则目标机没装 Homebrew librtlsdr 时只能走 stub）
rtl_line="$(otool -L "$build_dir/mbdsdr" | awk '/librtlsdr.*dylib/ {print $1; exit}')"
if [[ -n "$rtl_line" && -f "$rtl_line" ]]; then
  rtl_name="$(basename "$rtl_line")"
  rtl_dir="$(dirname "$rtl_line")"
  cp -L "$rtl_line" "$app/Contents/Frameworks/$rtl_name"
  chmod u+w "$app/Contents/Frameworks/$rtl_name"
  install_name_tool -id "@rpath/$rtl_name" "$app/Contents/Frameworks/$rtl_name"

  usb_line="$(otool -L "$rtl_line" | awk '/libusb-1\.0.*dylib/ {print $1; exit}')"
  if [[ -n "$usb_line" && -f "$usb_line" ]]; then
    usb_name="$(basename "$usb_line")"
    cp -L "$usb_line" "$app/Contents/Frameworks/$usb_name"
    chmod u+w "$app/Contents/Frameworks/$usb_name"
    install_name_tool -id "@rpath/$usb_name" "$app/Contents/Frameworks/$usb_name"
    install_name_tool -change "$usb_line" "@rpath/$usb_name" "$app/Contents/Frameworks/$rtl_name"
  fi

  for bin in "$app/Contents/MacOS/MBDSDR" "$app/Contents/MacOS/mbdsdr_mcp"; do
    [[ -f "$bin" ]] || continue
    install_name_tool -change "$rtl_line" "@rpath/$rtl_name" "$bin"
  done
fi

# 3) 确保两个可执行文件都有 ../Frameworks rpath（macdeployqt 只处理主可执行文件）
for bin in "$app/Contents/MacOS/MBDSDR" "$app/Contents/MacOS/mbdsdr_mcp"; do
  [[ -f "$bin" ]] || continue
  if ! otool -l "$bin" | grep -q "@executable_path/../Frameworks"; then
    install_name_tool -add_rpath "@executable_path/../Frameworks" "$bin"
  fi
done

# 4) arm64 要求签名：ad-hoc 签名让本机/Mac 直接可启动
codesign --force --deep --sign - "$app" >/dev/null 2>&1 || true

echo "打包完成：$app（v$version）"
echo "启动：open \"$app\"   或  \"$app/Contents/MacOS/MBDSDR\"（ControlHub 127.0.0.1:50732）"
