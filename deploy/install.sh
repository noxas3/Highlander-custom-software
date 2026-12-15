#!/bin/bash
# One-time setup of the head unit on Raspberry Pi OS (Bookworm/Trixie, 64-bit).
# Run from the project folder:   sudo bash deploy/install.sh
#
# What it does:
#   1. installs the programs we need (Python, mpv, ffmpeg, the labwc desktop, Chromium...)
#   2. copies the project to /opt/hamish and makes a Python environment
#   3. installs the settings file, CAN bus setup and systemd service
#   4. lets the head unit run "systemctl poweroff" without a password
# It does NOT touch /boot/firmware/config.txt: add deploy/config.txt.snippet by hand.
set -euo pipefail   # stop at the first error

if [[ $EUID -ne 0 ]]; then echo "Run with sudo"; exit 1; fi
HERE="$(cd "$(dirname "$0")/.." && pwd)"

echo "== 1. packages"
apt-get update
apt-get install -y python3-venv python3-pip mpv ffmpeg can-utils labwc wlrctl chromium

echo "== 2. program files"
mkdir -p /opt/hamish
cp -r "$HERE/hamish" "$HERE/ui" "$HERE/requirements.txt" /opt/hamish/
python3 -m venv /opt/hamish/venv
/opt/hamish/venv/bin/pip install -r /opt/hamish/requirements.txt

echo "== 3. settings and services"
mkdir -p /etc/hamish
[[ -f /etc/hamish/hamish.toml ]] || cp "$HERE/config/hamish.example.toml" /etc/hamish/hamish.toml
cp "$HERE/deploy/80-can0.network" /etc/systemd/network/
systemctl enable systemd-networkd
cp "$HERE/deploy/hamish.service" /etc/systemd/system/
systemctl daemon-reload
systemctl enable hamish

# Desktop autostart + LIVI window placement for the "pi" user
install -d -o pi -g pi /home/pi/.config/labwc
install -o pi -g pi "$HERE/deploy/labwc/autostart" "$HERE/deploy/labwc/rc.xml" /home/pi/.config/labwc/

echo "== 4. allow safe shutdown without a password"
echo "pi ALL=(root) NOPASSWD: /usr/bin/systemctl poweroff" > /etc/sudoers.d/hamish-poweroff
chmod 440 /etc/sudoers.d/hamish-poweroff

echo "Done. Next: add deploy/config.txt.snippet to /boot/firmware/config.txt,"
echo "install LIVI (https://github.com/f-io/LIVI/releases), set its path in"
echo "/etc/hamish/hamish.toml, enable desktop autologin in raspi-config, then reboot."
