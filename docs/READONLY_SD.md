# Read-only SD card

Most Pi car screens die the same way: the power goes while Linux is writing
to the SD card, and the card is corrupted. With the card read-only, there
is nothing to corrupt.

## What stays writable

A small partition labelled `HAMISHDATA` (mounted at `/data`) holds the few
things that must be kept, shown in their usual places:

| Kept | Where it appears |
|---|---|
| program versions, settings, drive files, recordings | `/opt/hamish` |
| paired phones | `/var/lib/bluetooth` |
| saved Wi-Fi networks | `/etc/NetworkManager/system-connections` |
| chosen sound output | `/home/pi/.local/state/wireplumber` |

Software updates from the gear screen still work (they go to `/opt/hamish`).
System logs live in RAM and are gone after a shutdown.

## Setting it up (once)

1. Make the `HAMISHDATA` partition. On a PC with GParted: shrink `rootfs`
   by about 8 GB and make a new ext4 partition labelled `HAMISHDATA` in the
   gap. Or, if the card has free space at the end:
   `sudo bash deploy/readonly-sd.sh make-partition`.
2. `sudo bash deploy/readonly-sd.sh enable`, then `sudo reboot`.
3. Check: `sudo bash deploy/readonly-sd.sh status` says READ-ONLY.

## Changing system things later

`apt upgrade`, config.txt edits and the like need the card writable:
`sudo bash deploy/readonly-sd.sh disable`, reboot, make the change,
`enable`, reboot.

## Also worth doing

* Use an industrial or "high endurance" microSD card (rated for heat and
  many writes).
* Keep a spare card with the same setup in the glovebox. The data partition
  can be copied across with `sudo rsync -a /data/ /media/pi/HAMISHDATA/`.
