# Klipper

This app runs three programs:

* **Klipper**, the printer host software. It plans motion and talks to the
  printer's controller board over USB.
* **Moonraker**, the API server used by Mainsail, slicers and other clients.
* **Mainsail**, the web interface, shown in the Home Assistant sidebar.

> **Experimental.** This app has passed automated container tests and runs
> on a real Home Assistant OS host, but it has not yet been validated with a
> real printer. Follow the hardware validation checklist before printing.

## First start

1. Start the app with the default options.
2. Open **Mainsail** from the sidebar. Klipper shows
   *"Option 'serial' in section 'mcu' must be specified"*. This is expected:
   no printer is configured yet.
3. The app created a starter `printer.cfg` that is **inert**: it defines no
   motors, heaters or fans, so nothing can move or heat up.

Then:

1. Flash Klipper firmware to the printer's controller board. **This app
   never flashes firmware.** See the project's printer setup guide.
2. Connect the printer by USB. Under **Configuration**, pick the printer's
   `serial_device`. Prefer the `/dev/serial/by-id/...` entry.
3. Restart the app. Mainsail should show Klipper as *ready*.
4. Load a printer profile (see *Printer profiles* below) and complete the
   hardware validation checklist before your first print.

## Options

### `serial_device`

The printer's serial port. The `/dev/serial/by-id/...` names stay the same
across reboots and re-plugging; `/dev/ttyUSB0` style names can change. The
app writes this value into `klipper-haos/generated.cfg`. Leave it empty
until the printer runs Klipper firmware.

### `log_level`

`debug`, `info`, `warning` or `error`. Controls the app's own messages.
`debug` also enables verbose Moonraker logging.

### `trusted_networks`

Addresses that may use the **direct port** without an API key, in CIDR
form, for example `192.168.1.50/32` for a single PC. Leave it empty to
require an API key from every client (recommended).

For safety the app refuses to start if an entry:

* is broader than /16 (IPv4) or /48 (IPv6), or
* overlaps the Home Assistant internal network `172.30.32.0/23`.

Allowing the internal network would trust Home Assistant Core and every
other app on the host.

### `cors_domains`

Extra browser origins, such as `http://my-other-mainsail.local`, that may
call Moonraker from JavaScript. The built-in Mainsail does not need this.

### `export_api_key`

When enabled, the app writes the Moonraker API key to `moonraker.apikey` in
the app config folder (file mode 600) at start-up. Copy the key into your
slicer, then **turn the option off again**: the file is deleted on the next
start. The key is never written to the log.

### `spoolman`

Runs the bundled [Spoolman](https://github.com/Donkie/Spoolman) filament
inventory and connects Moonraker to it. Off by default. See
[Filament tracking (Spoolman)](#filament-tracking-spoolman).

### `numpy`

Lets Klipper use numpy, which `SHAPER_CALIBRATE` and `TEST_RESONANCES`
need for accelerometer input shaper calibration. Off by default. numpy is
always in the image; this option only puts it on Klipper's import path.
Klipper loads it when a resonance test runs. From then until Klipper
restarts, Klipper uses about 22 MB more memory, and the calculation briefly
needs up to about 170 MB. Nothing changes while idle or printing.

### `adxl_serial_device`

The serial port of a USB accelerometer board that runs Klipper firmware,
such as an RP2040 ADXL345 board. The app adds it as a second MCU,
`[mcu adxl]`, in `klipper-haos/generated.cfg`. Pick its
`/dev/serial/by-id/usb-Klipper_rp2040_...` entry. It must not be the
printer's `serial_device`. Klipper waits for every configured MCU at
start-up, so **clear this option when the board is unplugged**. See
[Accelerometer input shaper calibration](#accelerometer-input-shaper-calibration).

## Filament tracking (Spoolman)

With the `spoolman` option on (restart the app after changing it),
Moonraker reports the filament each print uses to Spoolman, and Spoolman
subtracts it from the active spool.

1. In Mainsail, open the **Spoolman** panel on the dashboard and click the
   database icon to open Spoolman's own UI in a new browser tab.
2. Add your filament (Spoolman can import common products from its online
   catalog) and a spool. For a spool you already used, set its used or
   remaining weight.
3. Back in Mainsail's Spoolman panel, select that spool as the active one.
   Mainsail's start-print dialog also shows the active spool and lets you
   change it.

With the Ender 3 V3 SE profile, `UNLOAD_FILAMENT` clears the active spool
and `LOAD_FILAMENT` opens the spool picker in Mainsail, so a filament
change also changes the spool. See `docs/printer-setup.md` in the project
repository; profile copies from 0.2.0 or earlier need the new
`filament.cfg`.

Things to know:

* Spoolman's UI is only available through Home Assistant (ingress), because
  Spoolman has no login of its own. The direct port `7125` answers
  `/spoolman/` with 404. Slicers and other Mainsail instances still see
  spool data through Moonraker, with the same API key rules as before.
* The UI link only works while your Home Assistant session is valid; open
  it from Mainsail again after logging in.
* The database is `/data/spoolman/spoolman.db`, inside the app's private
  data, so it is part of Home Assistant backups. Spoolman keeps its own
  nightly copies in `/data/spoolman/backups`.
* Spoolman checks the online SpoolmanDB catalog once an hour; its update
  check is turned off, because the app release pins the Spoolman version.
* It uses about 75 to 90 MB of extra memory (idle: 75 MB in the test
  container, about 90 MB on a real Home Assistant OS host) and about 1 %
  CPU while idle.
* Turning the option off stops Spoolman but keeps the database, so turning
  it on again brings your spools back.

## Accessing Mainsail and the API

| Path | Who can use it | Authentication |
|---|---|---|
| Sidebar (Ingress) | Home Assistant administrators | Your Home Assistant login |
| Direct port `7125/tcp` (disabled by default) | Slicers, other Moonraker clients, other Mainsail instances | Moonraker API key, or `trusted_networks` |

To enable the direct port, open the app's **Network** section, enter a host
port for `7125/tcp` (for example `7125`) and restart the app. In OrcaSlicer
choose the *Klipper (via Moonraker)* host type, enter
`http://<home-assistant-ip>:7125` and, if your slicer asks for it, the API
key.

## Files and folders

The **app config folder** is mounted at `/config` inside the app. On the
host it is `/addon_configs/<id>_klipper`, which you can reach with the
Samba or File editor apps. You can also edit these files in Mainsail under
*Machine*.

| File | Owner | Notes |
|---|---|---|
| `printer.cfg` | **you** | Created once, never overwritten. Must start with `[include klipper-haos/generated.cfg]`. |
| `moonraker.conf` | **you** | Created once, never overwritten. Must start with `[include klipper-haos/moonraker-generated.conf]`. |
| `profiles/<printer>/` | **you** | Printer profiles, copied once. App updates never change your copy. |
| `klipper-haos/*` | app | Regenerated at every start. Do not edit. |
| `klipper-haos/dist/profiles/` | app | Pristine profile copies from the current app version, for comparison. |
| `klipper-haos-variables.cfg` | Klipper | `SAVE_VARIABLE` storage (validation flag). |

G-code files, the Moonraker database, history and logs are stored in the
app's private `/data/printer_data` folder.

## Printer profiles

### Creality Ender 3 V3 SE (experimental)

Replace the contents of `printer.cfg` with:

```ini
[include klipper-haos/generated.cfg]
[include profiles/ender3-v3-se/printer.cfg]

# Starting values. PID_CALIBRATE / PROBE_CALIBRATE + SAVE_CONFIG
# replace them (SAVE_CONFIG comments these lines out).
[extruder]
control: pid
pid_Kp: 27.142
pid_Ki: 1.371
pid_Kd: 134.351

[heater_bed]
control: pid
pid_Kp: 66.371
pid_Ki: 0.846
pid_Kd: 1301.702

[bltouch]
# SAFETY: 0.0 deliberately leaves the nozzle ABOVE the bed.
z_offset: 0.0

# Your own overrides go here. SAVE_CONFIG appends calibration results below.
```

Keep the PID and Z-offset values in this file: `SAVE_CONFIG` cannot replace
values that are set in an included profile file.

Then complete the hardware validation checklist from the project
documentation. `START_PRINT` refuses to run until you confirm the checklist
with `MARK_HARDWARE_VALIDATED CONFIRM=YES`.

**Original display (experimental, optional).** The printer's own screen and
knob can show a Klipper menu. This needs the `ender3-v3-se-display`
firmware variant from the project's GitHub release and display firmware
1.0.6 on the screen. Then add this line below the profile include:

```ini
[include profiles/ender3-v3-se/display.cfg]
```

Or, with the same firmware, include `screen.cfg` instead for Klipper HAOS's
own interface: a live 3D view of the print, pages you turn through with the
knob, themes and layouts. Use one of the two, not both. The options are
explained in the file and in `docs/screen.md` in the project repository.

### Accelerometer input shaper calibration

`SHAPER_CALIBRATE` with an ADXL345 measures each axis's resonance and
saves the best input shaper with `SAVE_CONFIG`. The Home Assistant host has
no SPI pins, so the sensor needs a USB board with its own Klipper MCU. The
Ender 3 V3 SE profile has `adxl.cfg` for the Mellow FLY ADXL345 USB
(RP2040). In short:

1. Flash the board with the `fly-adxl345-usb` firmware from the matching
   GitHub release. On a PC: hold BOOT, plug in, then copy `klipper.uf2` to
   the `RPI-RP2` drive.
2. Plug it into the Home Assistant host. Turn on `numpy`, set
   `adxl_serial_device`, and restart the app.
3. Add `[include profiles/ender3-v3-se/adxl.cfg]` below the profile
   include.
4. `ACCELEROMETER_QUERY`, then `SHAPER_CALIBRATE AXIS=X` (board on the
   toolhead) and `SHAPER_CALIBRATE AXIS=Y` (board on the bed), each
   followed by `SAVE_CONFIG`.
5. Remove the include and clear `adxl_serial_device` before you unplug
   the board.

The full guide is `docs/input-shaper-calibration.md` in the project
repository.

With the normal firmware, Klipper stops with
`Unknown command: serial_bridge_send` while that line is present. Read the
project's `docs/display.md` before flashing.

## Backups

The app supports hot backups: Home Assistant backups do not stop a running
print. Before each backup the app asks Moonraker for a consistent snapshot
of its database, and, with the `spoolman` option on, takes a consistent copy
of Spoolman's database (`/data/spoolman/backups/klipper-haos-pre-backup.db`).
Logs are excluded from backups.

## Important safety notes

* **Restarting or updating this app, or rebooting Home Assistant, ends a
  running print.** Klipper's MCU safety timeouts turn the heaters off.
  Printing cannot be resumed afterwards.
* Disable *Auto update* for this app, and don't update Home Assistant OS
  while printing.
* Klipper's thermal runaway protection (`verify_heater`) is active for every
  heater. Do not weaken it.
* Never leave a printer unattended until you have validated it.

## Troubleshooting

* **"mcu 'mcu': Unable to connect"**: the printer is off, the USB cable is
  unplugged, the wrong `serial_device` is selected, or the board is not
  running Klipper firmware.
* **Klipper shows an error after editing `printer.cfg`**: fix the file in
  Mainsail and press *Restart*. The app itself keeps running.
* **Klipper does not come back after crashes**: after 5 crashes within 5
  minutes the app stops restarting Klipper to avoid a restart loop. Check
  `klippy.log`, fix the cause, and restart the app.
* **The app does not start**: check the app log. Invalid options, such as an
  unsafe `trusted_networks` entry, stop the app with a clear message.

More help: see the troubleshooting guide in the project repository.
