#!/usr/bin/env bash
# ESP8266 真机闭环：编译 -> 上传 -> 采集串口 -> 比对契约
# 用法：bash scripts/run_hardware_test.sh [COM口，默认 COM3]
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
CLI="D:/Program Files/Arduino IDE/resources/app/lib/backend/resources/arduino-cli.exe"
PORT="${1:-COM3}"
FQBN="esp8266:esp8266:nodemcu"
SKETCH="$ROOT/sketch"
EXPECTED="$ROOT/build_esp_fixed/firmware/expected.json"
PKG="$ROOT/src/pin-contract-agent"

if [ ! -x "$CLI" ]; then
    echo "[错误] 找不到 arduino-cli: $CLI" >&2
    exit 2
fi
if [ ! -f "$EXPECTED" ]; then
    echo "[错误] 找不到期望表: $EXPECTED" >&2
    exit 2
fi

echo "=== 1/4 编译 sketch ==="
"$CLI" compile --fqbn "$FQBN" "$SKETCH"

echo "=== 2/4 上传固件到 $PORT ==="
"$CLI" upload -p "$PORT" --fqbn "$FQBN" "$SKETCH"

echo "=== 3/4 采集串口日志（15 秒）==="
cd "$PKG"
export PYTHONPATH="$PKG"
mkdir -p reports
python3 scripts/flash_and_capture.py \
    --port "$PORT" --baud 115200 \
    --out reports/serial.log --collect-secs 15

echo "=== 4/4 比对契约 ==="
python3 -m pincontract.cli compare \
    --expected "$EXPECTED" \
    --log reports/serial.log \
    --out reports \
    --board ESP8266_NODEMCU --build-number local-1 --git-commit manual

echo "[完成] 报告在 $PKG/reports/io_test_report.md"
