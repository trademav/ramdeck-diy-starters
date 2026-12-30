#!/usr/bin/env bash
set -euo pipefail

# One-command safe flasher for ELEGOO V4.0 Home 2.4 GHz Wi-Fi firmware.
# 1. Detects USB-C serial port & chip (ESP32-S3 vs ESP32-WROVER)
# 2. Backs up full stock flash BEFORE writing anything
# 3. Compiles matching FQBN and flashes
# 4. Monitors Serial (115200) for 12s to print the rover's new home LAN IP

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
SECRETS="$SCRIPT_DIR/wifi_secrets.h"

if [[ ! -f "$SECRETS" ]]; then
  echo "ERROR: Missing $SECRETS"
  echo "Copy wifi_secrets.h.example to wifi_secrets.h and fill in your 2.4 GHz Wi-Fi credentials."
  exit 1
fi

PORT="${1:-}"
if [[ -z "$PORT" ]]; then
  shopt -s nullglob
  PORTS=(/dev/cu.usb* /dev/cu.wchusb* /dev/cu.SLAB* /dev/ttyUSB* /dev/ttyACM*)
  shopt -u nullglob
  PORT="${PORTS[0]:-}"
fi
if [[ -z "$PORT" ]]; then
  echo "ERROR: No ESP32 USB-C serial port detected."
  echo "Unclip the camera module from the car and plug its USB-C port into your computer."
  exit 1
fi
echo "[1/5] Using serial port: $PORT"

ESPTOOL="$(command -v esptool.py || command -v esptool || find "${ARDUINO_DIRECTORIES_DATA:-$HOME/Library/Arduino15}" "$HOME/.arduino15" -name 'esptool*' -type f 2>/dev/null | head -n 1 || true)"
if [[ -z "$ESPTOOL" ]]; then
  echo "ERROR: esptool not found. Install arduino-cli + esp32:esp32 core first."
  exit 1
fi

echo "[2/5] Detecting ESP32 chip..."
CHIP_OUT="$("$ESPTOOL" --port "$PORT" chip-id 2>&1 || "$ESPTOOL" --port "$PORT" chip_id 2>&1)"
echo "$CHIP_OUT" | grep -E 'Chip type:|Chip is|Features:|MAC:' || true
if echo "$CHIP_OUT" | grep -qi 'ESP32-S3'; then
  CHIP="esp32s3"
  FQBN="esp32:esp32:esp32s3:CDCOnBoot=cdc,FlashSize=8M,PartitionScheme=default_8MB,PSRAM=opi"
  FLASH_SIZE="0x800000"
else
  CHIP="esp32wrover"
  FQBN="esp32:esp32:esp32wrover:PartitionScheme=huge_app"
  FLASH_SIZE="0x400000"
fi
echo "Detected target: $CHIP ($FQBN)"

BACKUP_FILE="$SCRIPT_DIR/stock_backup_${CHIP}_$(date +%Y%m%d_%H%M%S).bin"
echo "[3/5] Backing up stock flash to $BACKUP_FILE..."
"$ESPTOOL" --port "$PORT" --baud 460800 read-flash 0x0 "$FLASH_SIZE" "$BACKUP_FILE" \
  || "$ESPTOOL" --port "$PORT" --baud 115200 read-flash 0x0 "$FLASH_SIZE" "$BACKUP_FILE" \
  || "$ESPTOOL" --port "$PORT" --baud 460800 read_flash 0x0 "$FLASH_SIZE" "$BACKUP_FILE" \
  || "$ESPTOOL" --port "$PORT" --baud 115200 read_flash 0x0 "$FLASH_SIZE" "$BACKUP_FILE"

echo "[4/5] Compiling & flashing $CHIP firmware..."
arduino-cli compile --fqbn "$FQBN" "$SCRIPT_DIR"
arduino-cli upload -p "$PORT" --fqbn "$FQBN" "$SCRIPT_DIR"

echo "[5/5] Reading boot log (12s) for assigned LAN IP..."
python3 - <<PY
import time, sys
try:
    import serial
except ImportError:
    print("Install pyserial to auto-read boot IP, or run: arduino-cli monitor -p $PORT -c baudrate=115200")
    sys.exit(0)
with serial.Serial("$PORT", 115200, timeout=0.5) as ser:
    t0 = time.time()
    while time.time() - t0 < 12.0:
        line = ser.readline().decode("utf-8", errors="replace").strip()
        if line:
            print("  ", line)
PY
echo "Done! Re-attach the camera module to the car with the switch on 'Cam' and power on."
