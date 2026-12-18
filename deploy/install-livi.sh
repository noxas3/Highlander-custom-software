#!/bin/bash
# Install LIVI (the CarPlay program) at EXACTLY version 8.3.0, and lock it there.
#
#   sudo bash deploy/install-livi.sh
#
# Why 8.3.0: it is the last LIVI that drives the stock Carlinkit CPC200-CCPA
# dongle. LIVI 9.0.0 (30 Sep 2026) dropped that and needs the dongle
# re-flashed to "LIVI Link", plus a newer OS. So:
#   * this script downloads 8.3.0 only, never "latest";
#   * the file is owned by root and read-only, so LIVI can't replace itself;
#   * the first download's checksum is saved, and every later run checks
#     the file still matches it;
#   * hamish reads /opt/livi/VERSION at start-up and warns if it isn't 8.3.0.
#
# DON'T: run LIVI's own setup-pi.sh (it fetches the newest version), run
# livi-link-provision (it re-flashes the dongle), or update the dongle with
# Carlinkit's AutoKit app or web page. Any of these can break CarPlay.
set -euo pipefail
if [[ $EUID -ne 0 ]]; then echo "Run with sudo"; exit 1; fi

VERSION=8.3.0
DIR=/opt/livi
FILE="$DIR/LIVI-$VERSION-arm64.AppImage"
mkdir -p "$DIR"

if [[ ! -f "$FILE" ]]; then
  echo "== downloading LIVI $VERSION (arm64 AppImage) from GitHub"
  # Ask GitHub for the files attached to the v8.3.0 release, pick the arm64 AppImage
  URL="$(curl -fsSL "https://api.github.com/repos/f-io/LIVI/releases/tags/v$VERSION" \
        | grep -o '"browser_download_url": *"[^"]*\(arm64\|aarch64\)[^"]*\.AppImage"' \
        | head -1 | sed 's/.*"\(https[^"]*\)"/\1/')"
  if [[ -z "$URL" ]]; then
    echo "Couldn't find an arm64 AppImage on the v$VERSION release page."
    echo "Download it by hand from https://github.com/f-io/LIVI/releases/tag/v$VERSION"
    echo "and save it as $FILE, then run this script again."
    exit 1
  fi
  curl -fL "$URL" -o "$FILE.part"
  mv "$FILE.part" "$FILE"
fi

echo "== checking the file"
if [[ -f "$DIR/SHA256" ]]; then
  # Not the first time: the file must match what was installed before
  (cd "$DIR" && sha256sum -c SHA256) || { echo "LIVI file has CHANGED since it was installed!"; exit 1; }
else
  (cd "$DIR" && sha256sum "$(basename "$FILE")" > SHA256)
  echo "Saved its checksum to $DIR/SHA256 (later runs check against it)"
fi

echo "$VERSION" > "$DIR/VERSION"
ln -sfn "$FILE" "$DIR/livi"          # hamish.toml: command = ["/opt/livi/livi"]
# Owned by root, not writable by the pi user: LIVI can't update itself
chown -R root:root "$DIR"
chmod 755 "$DIR" "$FILE"
chmod 644 "$DIR/VERSION" "$DIR/SHA256"

echo "LIVI $VERSION installed and locked at $FILE"
