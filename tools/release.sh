#!/bin/bash
# Make a new release that the car can install.
#
#   tools/release.sh v0.2.0
#
# 1. runs all the tests (stops if any fail)
# 2. rebuilds the Pico firmware into firmware/pico_interceptor/release/ (needs PICO_SDK_PATH)
# 3. commits it, tags the version, and pushes to GitHub -> the car sees it under "Check for updates"
# 4. also writes dist/hamish-update-<version>.tar.gz for a USB stick
set -euo pipefail
VERSION="${1:?usage: tools/release.sh v0.2.0}"
[[ "$VERSION" =~ ^v[0-9]+(\.[0-9]+)*$ ]] || { echo "Version must look like v0.2.0"; exit 1; }
cd "$(dirname "$0")/.."

echo "== tests"
python -m pytest -q
make -s -C firmware/pico_interceptor/test

echo "== Pico firmware"
if [[ -n "${PICO_SDK_PATH:-}" ]]; then
  cmake -S firmware/pico_interceptor -B build/pico -DPICO_BOARD=pico >/dev/null
  make -s -C build/pico -j4
  cp build/pico/hamish_interceptor.uf2 firmware/pico_interceptor/release/
  git add firmware/pico_interceptor/release/hamish_interceptor.uf2
  git diff --cached --quiet || git commit -m "Pico firmware for $VERSION"
else
  echo "PICO_SDK_PATH not set: keeping the firmware already in release/"
fi

echo "== tag and push"
git tag -a "$VERSION" -m "Release $VERSION"
git push origin HEAD "$VERSION"

echo "== USB update file"
mkdir -p dist
git archive --format=tar.gz --prefix="hamish-update-$VERSION/" -o "dist/hamish-update-$VERSION.tar.gz" "$VERSION"
echo "Done. Copy dist/hamish-update-$VERSION.tar.gz to a USB stick for offline updates."
