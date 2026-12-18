#!/bin/bash
# Add ReplayGain loudness tags to a music folder or USB stick, so every song
# plays at the same loudness with [music] loudness = "tags".
# (The default, "live", evens songs out while playing and needs no tags.)
#
#   bash tools/tag-loudness.sh /media/pi/MYSTICK
#
# Uses rsgain (https://github.com/complexlogic/rsgain; "sudo apt install rsgain"
# on Debian/Raspberry Pi OS, or the Windows/Mac download). "easy" mode works
# out each song's and album's loudness and writes the tags; -S skips files
# that already have them, so running it again on a stick is quick.
set -euo pipefail
if [[ $# -ne 1 || ! -d "$1" ]]; then echo "Use: $0 <music folder>"; exit 1; fi
if ! command -v rsgain >/dev/null; then echo "Install rsgain first (sudo apt install rsgain)"; exit 1; fi
rsgain easy -S "$1"
