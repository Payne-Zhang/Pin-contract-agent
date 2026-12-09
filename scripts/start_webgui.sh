#!/usr/bin/env bash
# 启动 WebGUI（本机 http://127.0.0.1:8765）
# 用法：bash scripts/start_webgui.sh
set -u
PKG="$(cd "$(dirname "${BASH_SOURCE[0]}")/../src/pin-contract-agent" && pwd)"
cd "$PKG" || exit 1
export PYTHONPATH="$PKG"
PORT="${PCA_WEB_PORT:-8765}"
echo "[WebGUI] 包目录: $PKG"
echo "[WebGUI] 打开浏览器: http://127.0.0.1:${PORT}"
PCA_WEB_PORT="$PORT" python webgui/server.py
