# ELEGOO V4.0 Direct Home 2.4 GHz Wi-Fi Firmware

Replaces the stock `ELEGOO-XXXXXXXXXXXX` hotspot-only firmware so your rover joins your **home 2.4 GHz Wi-Fi** directly (`ramdeck-rover.local` or DHCP IP) — no more switching your laptop Wi-Fi, and ready for remote **Tailscale** patrols from your phone.

## What Changes (and What Stays Safe)
- **Dual-board support:** Automatically compiles for **ESP32-S3-WROOM-1** (`RXD2=3, TXD2=40, LED=46`) or **ESP32-WROVER** (`RXD2=33, TXD2=4, LED=13`).
- **100% stock protocol kept:** TCP `:100` JSON + `{Heartbeat}` dead-man brake (`N=100`), HTTP `:80 /Test`, `:80 /capture`, and `:81 /stream`.
- **Fixes the STA disconnect bug:** Stock firmware stops the car every 1s whenever `WiFi.softAPgetStationNum() == 0`. This firmware checks `WiFi.status() == WL_CONNECTED` instead.
- **Anti-sleep Wi-Fi:** Calls `WiFi.setSleep(false)` so the rover never drops off 2.4 GHz Wi-Fi due to power-save ARP timeouts.
- **Zero-brick AP fallback:** If your home 2.4 GHz Wi-Fi is unreachable for 15s (or `wifi_secrets.h` is blank), it automatically boots back into stock `ELEGOO-XXXXXXXXXXXX` AP mode (`192.168.4.1`).

## 3-Step Flash Guide
1. **Copy credentials** (never commit `wifi_secrets.h` — it is gitignored):
   ```bash
   cp wifi_secrets.h.example wifi_secrets.h
   ```
   Edit `wifi_secrets.h` with your **2.4 GHz** router SSID and password (use the same LAN as your RAMDeck Hub).
2. **Unclip the camera module** from the car and connect a **USB-C data cable** directly to the ESP32 camera board (power off the car).
3. **Run the safe one-command flasher** (automatically backs up full stock flash first):
   ```bash
   chmod +x flash_home_wifi.sh
   ./flash_home_wifi.sh
   ```
4. Re-attach the camera module, set the board switch back to **`Cam`**, power on, and run:
   ```bash
   python3 ../../rover_server.py --driver elegoo --elegoo-host ramdeck-rover.local --hub http://ramdeck.local:8420 --port 8772
   ```

## Restore Stock Firmware Anytime
If you ever want to go back to the exact factory firmware, flash the auto-saved backup:
```bash
esptool.py --port /dev/cu.usbserial-* --baud 460800 write_flash 0x0 stock_backup_*.bin
```
If reading the full `8 MB` stock backup drops at `460800` baud on USB-Serial/JTAG, `flash_home_wifi.sh` automatically retries at `115200` baud.

### Manual `ESP32-S3` FQBN
For manual `arduino-cli` builds on the newer `ESP32-S3` camera module, use:
```bash
esp32:esp32:esp32s3:CDCOnBoot=cdc,FlashSize=8M,PartitionScheme=default_8MB,PSRAM=opi
```

— The TradeMAV Team
