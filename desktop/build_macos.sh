#!/bin/bash
# MBDSDR macOS 一键打包脚本（产出 dist/MBDSDR.app + dist/MBDSDR/）
set -e
cd "$(dirname "$0")"
PYTHON="${PYTHON:-python3}"
"$PYTHON" -m pip install -r requirements.txt pyinstaller
"$PYTHON" -m PyInstaller MBDSDR.spec --clean --noconfirm "$@"
echo ""
echo "打包完成：dist/MBDSDR.app（拖进「应用程序」即可；首次打开如被 Gatekeeper 拦截，右键→打开）"
