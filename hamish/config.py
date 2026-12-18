"""
Settings for the head unit.

Settings live in a TOML file (config/hamish.toml on the Pi). Anything not in
the file uses the defaults below, so the program always starts even with an
empty file.

The most important setting is `simulate`:
  * simulate = true  -> no car needed. Fake CAN bus, fake climate board,
                        fake camera and fake music player. Use this on a
                        desktop or laptop.
  * simulate = false -> talk to the real hardware in the car.
"""

from __future__ import annotations

import tomllib
from dataclasses import dataclass, field, fields, is_dataclass
from pathlib import Path


@dataclass
class ObdConfig:
    # python-can "interface" name. "socketcan" for the Waveshare CAN HAT
    # (it shows up in Linux as can0), "virtual" for the simulator.
    interface: str = "socketcan"
    channel: str = "can0"
    bitrate: int = 500_000  # every US car since 2008 uses 500 kbps on OBD2
    # How often to ask the engine computer for live data, in seconds.
    poll_interval: float = 0.25
    # How long to wait for an answer before giving up on one request.
    timeout: float = 0.5
    # What's been looked up about the car's VIN (its engine), kept between drives
    vin_file: str = "/opt/hamish/vin.json"
    # Look the VIN up online (NHTSA's free decoder) when there's internet,
    # to learn the engine and ask for the transmission temperature the right way
    vin_lookup: bool = True


@dataclass
class ClimateConfig:
    # ON-SCREEN CLIMATE CONTROLS ARE SET ASIDE FOR NOW (Trae, 15 Dec 2026):
    # the factory climate panel stays in the dash. The code is kept so it can
    # be switched back on later with  [climate] enabled = true.
    # The USB link to the Pico still runs either way, because the Pico also
    # reports the key position and reverse gear, and handles safe shutdown.
    enabled: bool = False
    # The USB serial port the Pico climate interceptor appears on.
    port: str = "/dev/serial/by-id/usb-Raspberry_Pi_Pico_hamish-climate-if00"
    baud: int = 115200
    # Starting target for the software AUTO mode, degrees F.
    default_setpoint_f: float = 72.0
    # Seconds without a STATUS line before we tell the driver the link is down.
    link_timeout: float = 2.0


@dataclass
class CameraConfig:
    # The USB video capture stick (composite video from the factory camera).
    device: str = "/dev/video0"
    width: int = 720
    height: int = 480
    fps: int = 25
    # Keep showing the camera this many seconds after leaving reverse,
    # like most factory systems do.
    linger_seconds: float = 3.0


@dataclass
class MusicConfig:
    # Folders scanned for music files. USB sticks auto-mount under /media.
    folders: list[str] = field(default_factory=lambda: ["/home/pi/Music", "/media"])
    # mpv's control socket (mpv is the program that actually plays audio).
    mpv_socket: str = "/run/hamish/mpv.sock"
    # AUX input: the PipeWire name of the USB sound card's line-in ("" = default input)
    aux_capture: str = ""
    # FM radio needs an RTL-SDR USB tuner stick; switch on once it's fitted
    radio_enabled: bool = False
    # Even loudness from song to song (hamish/music/player.py):
    #   "live" = mpv evens out every song as it plays (EBU R128 loudnorm). Works
    #            on any file and never writes to the music files (good with a
    #            read-only SD card and other people's USB sticks).
    #   "tags" = use ReplayGain tags already in the files (add them on a PC
    #            with tools/tag-loudness.sh); untagged songs play as they are.
    #   "off"  = play every song as it was made.
    loudness: str = "live"


@dataclass
class PowerConfig:
    # After the key goes off, the drive report shows for this long, then the
    # Pi shuts down (Trae, 15 Dec 2026). "Keep showing" stops the countdown.
    shutdown_delay: float = 30.0
    # "Keep showing" keeps the screen on at most this long (seconds) so it
    # can't flatten the battery. The Pico has the same 15 min limit.
    max_hold: float = 900.0
    # The command that turns the Pi off. Needs a sudoers rule on the Pi.
    poweroff_command: list[str] = field(
        default_factory=lambda: ["sudo", "systemctl", "poweroff"]
    )


@dataclass
class CarPlayConfig:
    # CarPlay itself is handled by LIVI (open-source, talks to the Carlinkit
    # dongle). We start it and place its window over the main screen area.
    enabled: bool = True
    command: list[str] = field(default_factory=lambda: ["/opt/livi/livi"])
    # LIVI is locked to 8.3.0, the last version that drives the stock
    # CPC200-CCPA dongle (deploy/install-livi.sh). We check this file at start-up.
    version_file: str = "/opt/livi/VERSION"
    required_version: str = "8.3.0"
    # labwc's settings file. When the screen layout changes, we rewrite the
    # window rule in it so LIVI's window lines up with the new main area.
    labwc_rc: str = "~/.config/labwc/rc.xml"


@dataclass
class UpdateConfig:
    # Where versions are installed (see hamish/update/layout.py)
    base_dir: str = "/opt/hamish"
    # Your private GitHub repo, read with a read-only "deploy key"
    repo_url: str = "git@github.com:noxas3/Highlander-custom-software.git"
    key_path: str = "/opt/hamish/deploy_key"
    # Update files on USB sticks (Raspberry Pi OS mounts them under /media/<user>/<name>)
    usb_patterns: list[str] = field(default_factory=lambda: ["/media/*/*/hamish-update-*.tar.gz",
                                                             "/media/*/hamish-update-*.tar.gz"])
    check_interval: float = 3600.0  # look for updates once an hour
    picotool: str = "picotool"      # flashes the Pico over USB
    restart_command: list[str] = field(
        default_factory=lambda: ["sudo", "systemctl", "--no-block", "restart", "hamish"]
    )


@dataclass
class SettingsConfig:
    # Where the driver's settings (equalizer, theme, layout) are saved.
    # Must be on the writable data area so they survive restarts and updates.
    path: str = "/opt/hamish/settings.json"
    # What was playing / showing at key-off, so the next drive picks up there
    resume_path: str = "/opt/hamish/resume.json"
    # Where USB drives appear when plugged in (the startup picture is read from here)
    media_root: str = "/media"


@dataclass
class DisplayConfig:
    # How to set the screen brightness: "auto" (a DSI screen's backlight file
    # if there is one, e.g. the Pi 7 inch touchscreen, else ddcutil over HDMI
    # for the Waveshare 10.1 inch), "sysfs" or "ddc"
    backlight: str = "auto"


@dataclass
class FuelConfig:
    # 2019 Highlander tank size (Toyota spec, all trims), in US gallons
    tank_gallons: float = 19.2
    # Hidden reserve: the range shown is this many miles LESS than the real
    # estimate, so "0 mi" still leaves about 20 miles to find a gas station.
    reserve_miles: float = 20.0
    # Starting guess for the average, until Hamish has driven enough to learn
    # its own (roughly the EPA combined figure for the V6)
    default_mpg: float = 22.0
    # The average used for range covers roughly the last this-many miles
    average_over_miles: float = 100.0
    # Towing mode (Fuel page): starting guess for the TOWING average, until
    # Hamish has towed enough to learn its own. Pulling a trailer typically
    # costs a V6 a quarter to a third of its MPG.
    towing_default_mpg: float = 15.0
    # Saved trip and average numbers (must be on the writable data area)
    path: str = "/opt/hamish/fuel.json"


@dataclass
class DataLogConfig:
    # Every drive is saved as a text file here (outbox/ until it reaches the
    # NAS, then sent/). Must be on the writable data area.
    folder: str = "/opt/hamish/drives"
    keep_sent: int = 50          # how many already-uploaded drives to keep on the Pi
    # NAS server, share, folder, user and password (set in Settings > Data)
    nas_settings: str = "/opt/hamish/nas.json"


@dataclass
class TpmsConfig:
    # Tire pressures from the car's tire sensors, heard by a SECOND RTL-SDR
    # USB stick running rtl_433 (hamish/tpms.py). Off until that stick is fitted.
    enabled: bool = False
    device: str = "1"            # rtl_433 -d: stick number (the FM radio stick is 0)
    frequency: str = "315M"      # US tire sensors
    low_psi: float = 30.0        # warn below this (Hamish's door sticker says 36 psi cold)
    path: str = "/opt/hamish/tpms.json"   # the four learned sensor IDs


@dataclass
class RecordConfig:
    # Record every drive's CAN messages and Pico lines, so the drive can be
    # replayed at a desk (python -m hamish --replay FILE). See hamish/replay.py.
    enabled: bool = True
    folder: str = "/opt/hamish/recordings"   # must be on the writable data area
    keep: int = 20                           # newest drives kept
    all_can: bool = False                    # true = every CAN message, not just the ones we use


@dataclass
class GpsConfig:
    # A USB GPS dongle (any that sends standard NMEA, e.g. u-blox 7 or 8 based).
    # "auto" = find it in /dev/serial/by-id by a name with GPS, GNSS or u-blox
    # in it; or give its port, e.g. "/dev/ttyACM1". "" = no GPS.
    device: str = "auto"
    baud: int = 9600
    # The Pi 4 has no clock battery: set its clock from GPS time when it's more
    # than this many seconds out. {epoch} = GPS time in seconds. Needs the
    # sudoers rule that deploy/install.sh adds.
    clock_tolerance_s: float = 120.0
    clock_command: str = "sudo -n /usr/bin/date -u -s @{epoch}"


@dataclass
class TrailerConfig:
    # Trailer light check: true once the hitch inputs are wired (schematic
    # rev F: a plug-in Y-splitter at the trailer plug -> opto board U34 ->
    # Pico GP22/GP4/GP5). Until then the screen has no trailer page and never
    # warns about trailer lights. The simulator always has them.
    enabled: bool = False


@dataclass
class ServerConfig:
    host: str = "127.0.0.1"
    port: int = 8080


@dataclass
class Config:
    simulate: bool = False
    replay: str = ""              # a recorded drive to play back instead of the pretend car (--replay)
    replay_speed: float = 1.0     # 4 = four times faster than real life
    record: RecordConfig = field(default_factory=RecordConfig)
    tpms: TpmsConfig = field(default_factory=TpmsConfig)
    obd: ObdConfig = field(default_factory=ObdConfig)
    climate: ClimateConfig = field(default_factory=ClimateConfig)
    camera: CameraConfig = field(default_factory=CameraConfig)
    music: MusicConfig = field(default_factory=MusicConfig)
    fuel: FuelConfig = field(default_factory=FuelConfig)
    display: DisplayConfig = field(default_factory=DisplayConfig)
    datalog: DataLogConfig = field(default_factory=DataLogConfig)
    gps: GpsConfig = field(default_factory=GpsConfig)
    trailer: TrailerConfig = field(default_factory=TrailerConfig)
    power: PowerConfig = field(default_factory=PowerConfig)
    carplay: CarPlayConfig = field(default_factory=CarPlayConfig)
    server: ServerConfig = field(default_factory=ServerConfig)
    update: UpdateConfig = field(default_factory=UpdateConfig)
    settings: SettingsConfig = field(default_factory=SettingsConfig)


def _apply(target, values: dict) -> None:
    """Copy values from the TOML dictionary onto a dataclass, recursively."""
    known = {f.name for f in fields(target)}
    for key, value in values.items():
        if key not in known:
            raise ValueError(f"Unknown setting '{key}' in config file")
        current = getattr(target, key)
        if is_dataclass(current) and isinstance(value, dict):
            _apply(current, value)  # a [section] in the TOML file
        else:
            setattr(target, key, value)


def load_config(path: str | Path | None = None, simulate: bool | None = None) -> Config:
    """Load settings from a TOML file (if given) on top of the defaults."""
    config = Config()
    if path:
        with open(path, "rb") as fh:
            _apply(config, tomllib.load(fh))
    if simulate is not None:
        config.simulate = simulate
    if config.simulate:
        # In simulation mode the "CAN bus" lives inside this program.
        config.obd.interface = "virtual"
        config.obd.channel = "hamish-sim"
        # On a desk, "install" versions into a scratch folder, not /opt
        import tempfile

        if config.update.base_dir == UpdateConfig.base_dir:
            config.update.base_dir = str(Path(tempfile.gettempdir()) / "hamish-sim-install")
        if config.settings.path == SettingsConfig.path:
            config.settings.path = str(Path(tempfile.gettempdir()) / "hamish-sim-settings.json")
        if config.datalog.folder == DataLogConfig.folder:
            config.datalog.folder = str(Path(tempfile.gettempdir()) / "hamish-sim-drives")
        if config.datalog.nas_settings == DataLogConfig.nas_settings:
            config.datalog.nas_settings = str(Path(tempfile.gettempdir()) / "hamish-sim-nas.json")
        if config.obd.vin_file == ObdConfig.vin_file:
            config.obd.vin_file = str(Path(tempfile.gettempdir()) / "hamish-sim-vin.json")
            config.obd.vin_lookup = False   # no internet look-ups from the simulator
        if config.tpms.path == TpmsConfig.path:
            config.tpms.path = str(Path(tempfile.gettempdir()) / "hamish-sim-tpms.json")
        if config.fuel.path == FuelConfig.path:
            config.fuel.path = str(Path(tempfile.gettempdir()) / "hamish-sim-fuel.json")
        config.music.radio_enabled = True   # the pretend car has the optional radio stick
        config.trailer.enabled = True       # ...and the trailer plug inputs
        if config.settings.media_root == SettingsConfig.media_root:
            # Pretend USB drive: put a startup.png in this folder to try it out
            config.settings.media_root = str(Path(tempfile.gettempdir()) / "hamish-sim-usb")
        if config.settings.resume_path == SettingsConfig.resume_path:
            config.settings.resume_path = str(Path(tempfile.gettempdir()) / "hamish-sim-resume.json")
    return config
