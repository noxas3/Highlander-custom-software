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
apt-get install -y python3-venv python3-pip git mpv ffmpeg can-utils labwc wlrctl wtype chromium picotool \
  plymouth plymouth-themes \
  udiskie \
  bluez bluez-tools bluez-obexd libspa-0.2-bluetooth playerctl \
  pipewire-bin alsa-utils rtl-sdr rtl-433 sox \
  ddcutil
# udiskie: mounts USB sticks by itself (music + startup picture)
# bluez*/playerctl: the Pi as a Bluetooth speaker with song info + buttons
# bluez-obexd: reads contacts and recent calls from the phone (Phone screen)
# pipewire-bin (pw-loopback): AUX line-in; rtl-sdr + alsa-utils: optional FM radio
# rtl-433: tire pressures from a second radio stick (hamish/tpms.py)
# sox: FM sound when station names are on (with redsea below)
# redsea reads FM station names and song text (RDS). Not every OS version
# packages it; without it the radio still plays, just without names.
apt-get install -y redsea || echo "redsea not packaged here: build it from https://github.com/windytan/redsea for station names"

echo "== 2. program files (as the first installed version)"
# Layout (see hamish/update/layout.py):
#   /opt/hamish/launcher.py, state.json, venv/, current -> releases/<version>/
# On a read-only SD card, /opt/hamish must live on the writable data
# partition (see docs/UPDATES.md), so updates survive a reboot.
BASE=/opt/hamish
VERSION="$(git -C "$HERE" describe --tags --always 2>/dev/null || echo v0.0.0)"
mkdir -p "$BASE/releases/$VERSION"
cp -r "$HERE/hamish" "$HERE/ui" "$HERE/requirements.txt" "$BASE/releases/$VERSION/"
[[ -d "$HERE/firmware/pico_interceptor/release" ]] && \
  mkdir -p "$BASE/releases/$VERSION/firmware/pico_interceptor" && \
  cp -r "$HERE/firmware/pico_interceptor/release" "$BASE/releases/$VERSION/firmware/pico_interceptor/"
ln -sfn "releases/$VERSION" "$BASE/current"
echo "{\"current\": \"$VERSION\"}" > "$BASE/state.json"
install -m 755 "$HERE/deploy/launcher.py" "$BASE/launcher.py"
python3 -m venv "$BASE/venv"
"$BASE/venv/bin/pip" install -r "$HERE/requirements.txt"

# Read-only GitHub "deploy key" so the Pi can download updates
if [[ ! -f "$BASE/deploy_key" ]]; then
  ssh-keygen -t ed25519 -N "" -C "hamish-pi-updates" -f "$BASE/deploy_key"
fi
chown -R pi:pi "$BASE"

echo "== 3. settings and services"
mkdir -p /etc/hamish
[[ -f /etc/hamish/hamish.toml ]] || cp "$HERE/config/hamish.example.toml" /etc/hamish/hamish.toml
cp "$HERE/deploy/80-can0.network" /etc/systemd/network/
systemctl enable systemd-networkd
cp "$HERE/deploy/hamish.service" /etc/systemd/system/
# Crash watchdog: systemd feeds the Pi's hardware watchdog, so a locked-up Pi reboots
mkdir -p /etc/systemd/system.conf.d
cp "$HERE/deploy/systemd/hamish-watchdog.conf" /etc/systemd/system.conf.d/
systemctl daemon-reload
systemctl enable hamish

# Desktop autostart + LIVI window placement for the "pi" user
install -d -o pi -g pi /home/pi/.config/labwc
install -o pi -g pi "$HERE/deploy/labwc/autostart" "$HERE/deploy/labwc/rc.xml" /home/pi/.config/labwc/

# Bluetooth speaker ("Hamish"): phones that paired once reconnect by themselves.
#   bt-agent answers pairing requests with "yes" (no PIN to type in the car;
#   the Pi is only visible for 2 minutes after tapping "Pair a phone").
#   mpris-proxy lets playerctl see the phone's song and send play/pause/skip.
cp "$HERE/deploy/bt-agent.service" /etc/systemd/system/
systemctl enable bluetooth bt-agent
install -d -o pi -g pi /home/pi/.config/systemd/user/default.target.wants
ln -sf /usr/lib/systemd/user/mpris-proxy.service /home/pi/.config/systemd/user/default.target.wants/
# Show up to phones as a car stereo with hands-free calling, rather than a
# keyboard etc. (0x640420 = audio + telephony + "car audio")
sed -i 's/^#\?Class = .*/Class = 0x640420/' /etc/bluetooth/main.conf

# Hands-free phone calls without CarPlay (Phone screen, hamish/phone/).
#   Needs PipeWire 1.4 or newer (Raspberry Pi OS "Trixie" has it): that's
#   the version with the Telephony service used to dial / answer / hang up.
PW_VERSION="$(pipewire --version 2>/dev/null | grep -oE '[0-9]+\.[0-9]+' | tail -1)"
if [[ -n "$PW_VERSION" ]] && ! printf '1.4\n%s\n' "$PW_VERSION" | sort -V -C; then
  echo "WARNING: PipeWire $PW_VERSION is too old for phone calls (needs 1.4+)."
  echo "         Music and everything else still work. Use Raspberry Pi OS Trixie or newer for calls."
fi
install -d -o pi -g pi /home/pi/.config/wireplumber/wireplumber.conf.d
install -o pi -g pi -m 644 "$HERE/deploy/wireplumber/hamish-bluetooth.conf" \
  /home/pi/.config/wireplumber/wireplumber.conf.d/
# Built-in Bluetooth chip: send call audio to Linux instead of the PCM pins
cp "$HERE/deploy/bt-sco-route.service" /etc/systemd/system/
systemctl enable bt-sco-route
# Start the pi user's sound system at boot, even before the desktop logs in,
# so the head unit program can reach it (see Environment= in hamish.service)
loginctl enable-linger pi
# Screen brightness over the HDMI cable (DDC/CI): ddcutil needs i2c-dev
echo i2c-dev > /etc/modules-load.d/hamish-ddc.conf
usermod -aG i2c pi
# Pi 7 inch touchscreen (test screen): let the "pi" user set its backlight
echo 'SUBSYSTEM=="backlight", RUN+="/bin/chmod 666 /sys/class/backlight/%k/brightness"' \
  > /etc/udev/rules.d/90-hamish-backlight.rules
# RTL-SDR radio stick: stop the TV driver grabbing it
echo "blacklist dvb_usb_rtl28xxu" > /etc/modprobe.d/hamish-rtl-sdr.conf

# Equalizer: a PipeWire filter that all sound passes through (Settings > Sound)
install -d -o pi -g pi /home/pi/.config/pipewire/pipewire.conf.d
(cd "$BASE/current" && "$BASE/venv/bin/python" -m hamish.settings.equalizer) \
  > /home/pi/.config/pipewire/pipewire.conf.d/hamish-eq.conf
chown pi:pi /home/pi/.config/pipewire/pipewire.conf.d/hamish-eq.conf
# Echo cancelling + road-noise removal for hands-free calls (the cleaned-up mic becomes the default input)
install -o pi -g pi -m 644 "$HERE/deploy/pipewire/hamish-echo-cancel.conf" /home/pi/.config/pipewire/pipewire.conf.d/

# Boot logo: the HAMISH wordmark on black instead of Linux boot text.
# Undo any time with: sudo plymouth-set-default-theme -R pix
install -d /usr/share/plymouth/themes/hamish
install -m 644 "$HERE"/deploy/plymouth/hamish/* /usr/share/plymouth/themes/hamish/
plymouth-set-default-theme -R hamish   # -R rebuilds the boot image with it

echo "== 4. allow safe shutdown (and setting the clock from GPS) without a password"
cat > /etc/sudoers.d/hamish <<'SUDO'
pi ALL=(root) NOPASSWD: /usr/bin/systemctl poweroff
pi ALL=(root) NOPASSWD: /usr/bin/systemctl --no-block restart hamish
pi ALL=(root) NOPASSWD: /usr/bin/date -u -s @*
SUDO
chmod 440 /etc/sudoers.d/hamish
# Let the pi user flash the Pico with picotool without sudo
echo 'SUBSYSTEM=="usb", ATTRS{idVendor}=="2e8a", MODE="0666"' > /etc/udev/rules.d/99-pico.rules
# Let the head unit join and forget Wi-Fi networks from the screen (Settings > Data).
# Raspberry Pi OS runs Wi-Fi through NetworkManager; this allows the pi user to use it.
install -m 644 "$HERE"/deploy/polkit/50-hamish-wifi.rules /etc/polkit-1/rules.d/50-hamish-wifi.rules

echo
echo "Add this key to GitHub so the Pi can download updates:"
echo "  repo Settings > Deploy keys > Add deploy key (leave 'Allow write access' OFF)"
cat "$BASE/deploy_key.pub"
echo
echo "After the first reboot, make the equalizer the default sound output (once):"
echo "  wpctl status   # find 'Hamish equalizer' under Sinks, then: wpctl set-default <its id>"
echo
echo "For the boot logo, the line in /boot/firmware/cmdline.txt must contain:"
echo "  quiet splash plymouth.ignore-serial-consoles logo.nologo vt.global_cursor_default=0"
echo
echo "Done. Next: add deploy/config.txt.snippet to /boot/firmware/config.txt,"
echo "install LIVI 8.3.0 with: sudo bash deploy/install-livi.sh (it stays locked at 8.3.0),"
echo "enable desktop autologin in raspi-config, then reboot."
