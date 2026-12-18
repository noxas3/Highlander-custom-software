#!/bin/bash
# Read-only SD card: protects the card from the corruption that kills most
# Pi car screens (power lost while Linux is writing).
#
#   sudo bash deploy/readonly-sd.sh status     # what's on now
#   sudo bash deploy/readonly-sd.sh enable     # protect the card (reboot after)
#   sudo bash deploy/readonly-sd.sh disable    # make it writable again, e.g. for
#                                              #   "apt upgrade" (reboot after)
#
# HOW IT WORKS
#   * The system part of the card (Linux and the programs) becomes read-only.
#     Changes made while running go to RAM and vanish at the next boot
#     (Raspberry Pi OS's "overlay file system", the same switch as in
#     raspi-config > Performance > Overlay File System).
#   * Things that MUST be kept go on a small separate partition labelled
#     HAMISHDATA, mounted at /data, and appear in their usual places:
#        /opt/hamish                             program versions, settings, drives, recordings
#        /var/lib/bluetooth                      paired phones
#        /etc/NetworkManager/system-connections  saved Wi-Fi networks
#        /home/pi/.local/state/wireplumber       chosen sound output
#   * System logs are kept in RAM only (they are lost at shutdown, which is
#     what we want: no constant writing).
#
# BEFORE "enable": the card needs a HAMISHDATA partition. Easiest on a PC
# with GParted: shrink the big "rootfs" partition by about 8 GB and make a
# new ext4 partition in the space, label HAMISHDATA. If the card already has
# free space after the last partition, this script can make it for you:
#   sudo bash deploy/readonly-sd.sh make-partition
# See docs/READONLY_SD.md for the full walk-through.
set -euo pipefail

if [[ $EUID -ne 0 ]]; then echo "Run with sudo"; exit 1; fi

LABEL=HAMISHDATA
DATA=/data
# Folders to keep: "name on /data" and "where it appears"
KEEP=(
  "hamish:/opt/hamish"
  "bluetooth:/var/lib/bluetooth"
  "wifi:/etc/NetworkManager/system-connections"
  "wireplumber:/home/pi/.local/state/wireplumber"
)

overlay_on() {
  # raspi-config's own check: 0 = overlay is on (as set for the next boot)
  [[ "$(raspi-config nonint get_overlay_now 2>/dev/null || echo 1)" == "0" ]]
}

status() {
  if overlay_on; then echo "System part: READ-ONLY (protected)"; else echo "System part: writable"; fi
  if blkid -L "$LABEL" >/dev/null 2>&1; then
    echo "Data partition: $(blkid -L "$LABEL")"
    if mountpoint -q "$DATA"; then echo "  mounted at $DATA ($(df -h --output=avail "$DATA" | tail -1 | tr -d ' ') free)"; fi
  else
    echo "Data partition: not found (needs a partition labelled $LABEL, see the top of this file)"
  fi
}

make_partition() {
  # Only uses free space AFTER the last partition; never resizes anything
  ROOT_PART="$(findmnt -no SOURCE /)"
  DISK="/dev/$(lsblk -no PKNAME "$ROOT_PART")"
  FREE="$(parted -sm "$DISK" unit MiB print free | awk -F: '$5=="free;" {print $2" "$3" "$4}' | tail -1)"
  read -r START END SIZE <<<"${FREE//MiB/}"
  if [[ -z "${SIZE:-}" ]] || (( ${SIZE%.*} < 1024 )); then
    echo "Less than 1 GB free after the last partition on $DISK."
    echo "Make the partition on a PC with GParted instead (see the top of this file)."
    exit 1
  fi
  echo "Making a ${SIZE%.*} MiB partition on $DISK from the free space at the end..."
  parted -s "$DISK" mkpart primary ext4 "${START}MiB" "${END}MiB"
  partprobe "$DISK"; sleep 2
  NEW="$(lsblk -lnpo NAME "$DISK" | tail -1)"
  mkfs.ext4 -F -L "$LABEL" "$NEW"
  echo "Done: $NEW is $LABEL. Now run: sudo bash $0 enable"
}

enable() {
  if ! blkid -L "$LABEL" >/dev/null 2>&1; then
    echo "No partition labelled $LABEL. See the top of this file."; exit 1
  fi
  if overlay_on; then echo "Already read-only. (disable first to change anything)"; exit 0; fi

  echo "== 1. mount the data partition at $DATA (every boot)"
  mkdir -p "$DATA"
  # commit=5: write the journal every 5 s; noatime: don't write just because a file was read
  grep -q "LABEL=$LABEL" /etc/fstab || echo "LABEL=$LABEL $DATA ext4 defaults,noatime,commit=5 0 2" >> /etc/fstab
  mountpoint -q "$DATA" || mount "$DATA"

  echo "== 2. move the folders that must be kept onto it"
  for pair in "${KEEP[@]}"; do
    name="${pair%%:*}"; place="${pair#*:}"
    mkdir -p "$DATA/$name" "$place"
    if [[ -z "$(ls -A "$DATA/$name")" ]]; then
      cp -a "$place/." "$DATA/$name/"    # first time: copy what's there now
    fi
    # A "bind mount" makes $DATA/$name appear at $place
    grep -q " $place none bind" /etc/fstab || \
      echo "$DATA/$name $place none bind,x-systemd.requires-mounts-for=$DATA 0 0" >> /etc/fstab
  done

  echo "== 3. keep system logs in RAM"
  mkdir -p /etc/systemd/journald.conf.d
  printf '[Journal]\nStorage=volatile\nRuntimeMaxUse=30M\n' > /etc/systemd/journald.conf.d/hamish-ram.conf

  echo "== 4. switch the system part to read-only (from the next boot)"
  raspi-config nonint do_overlayfs 0
  # The boot partition (config.txt) read-only too
  raspi-config nonint do_boot_ro 0 2>/dev/null || true

  echo
  echo "Done. Reboot to start protected:  sudo reboot"
  echo "To install system updates later:  sudo bash $0 disable, reboot, update, enable, reboot."
}

disable() {
  raspi-config nonint do_overlayfs 1
  raspi-config nonint do_boot_ro 1 2>/dev/null || true
  echo "The system part will be writable after a reboot:  sudo reboot"
  echo "(The data partition and its folders stay as they are.)"
}

case "${1:-status}" in
  status) status ;;
  enable) enable ;;
  disable) disable ;;
  make-partition) make_partition ;;
  *) echo "Use: $0 status | enable | disable | make-partition"; exit 1 ;;
esac
