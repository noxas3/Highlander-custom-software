# Released Pico firmware

`hamish_interceptor.uf2` is the built firmware that goes out with each
release. The Pi's updater flashes it onto the Pico (with `picotool`) when it
differs from what was flashed last time. `tools/release.sh` rebuilds it
before tagging a release.
