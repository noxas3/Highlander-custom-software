# Software updates

## In the car

Tap the **gear** button on the bottom bar. A blue dot on it means an update
is waiting.

* **Check for updates** looks at GitHub (over Wi-Fi) and at any USB stick
  with a `hamish-update-vX.Y.Z.tar.gz` file on it. It also checks by itself
  once an hour.
* **Install** only works while parked. The screen restarts after about a
  minute. If the update includes new Pico firmware, the key must be in
  ACC/ON, because the Pico briefly reboots.
* **Go back to previous version** does what it says.

If a new version keeps crashing at start-up, the previous version comes
back by itself after 3 tries, and the gear screen tells you it happened.

## Making a release (on a computer)

```bash
tools/release.sh v0.2.0
```

This runs every test, rebuilds the Pico firmware (if `PICO_SDK_PATH` is
set), tags the version, pushes it to GitHub, and writes
`dist/hamish-update-v0.2.0.tar.gz` for a USB stick. Only tagged versions
reach the car, so work in progress on `main` never does.

## How it stays safe

```
/opt/hamish/
    launcher.py        starts "current"; rolls back if a new version keeps failing
    state.json         current / previous version, "pending" until proven
    current -> releases/v0.2.0
    releases/v0.1.0/   the previous version, untouched
    releases/v0.2.0/
    venv/              Python packages (a version gets its own if requirements change)
    deploy_key         read-only GitHub key
```

1. The new version is downloaded into `releases/v0.2.0.partial`.
2. It must compile and import before anything is switched.
3. Switching only changes the `current` shortcut, in a single step that a
   power cut can't leave half-done.
4. The launcher gives a new version 3 starts. After 30 seconds running
   normally it's marked as good.
5. The 3 most recent versions are kept; older ones are deleted.

## One-time setup on the Pi

1. **GitHub key**: `deploy/install.sh` makes a key and prints it. On GitHub
   go to the repo's **Settings > Deploy keys > Add deploy key**, paste it,
   and leave **Allow write access** off. That key can only read this one repo.
2. **Wi-Fi**: add your home Wi-Fi (and phone hotspot, if you like) with
   `sudo nmtui`. The Pi connects when it's in range.
3. **Writable space on a read-only SD card**: the plan makes the system
   read-only, so power cuts can't corrupt it. Updates still need somewhere
   to write, so give `/opt/hamish` its own small partition that stays writable:
   * Before turning on read-only mode, make a 2 GB ext4 partition labelled
     `data` (easiest from another computer with GParted, or the Pi Imager's
     advanced options when flashing).
   * Add to `/etc/fstab`: `LABEL=data  /data  ext4  defaults,noatime  0  2`
   * `sudo mkdir /data && sudo mount /data && sudo mv /opt/hamish /data/ && sudo ln -s /data/hamish /opt/hamish`
   * Then turn on read-only mode: `raspi-config` > Performance > Overlay File System.
