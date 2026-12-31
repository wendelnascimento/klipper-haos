# Third-party software and licenses

The Klipper HAOS repository's own code and documentation, except `klipper/screen/` (GPL-3.0), are MIT licensed
(see [LICENSE](LICENSE)). The **container image** that this repository
builds and publishes bundles third-party software. Each component keeps its
own license; the MIT license does not replace or override any of them.

## Components bundled in the app image

| Component | Version in this release | License | Source |
|---|---|---|---|
| Klipper (host software, `klippy`) | commit `29d4ec2d6d84` (`v0.13.0-827-g29d4ec2d`) | GPL-3.0 | https://github.com/Klipper3d/klipper |
| Moonraker | `v0.11.0` (commit `985c1d0bbeb9`) | GPL-3.0-only | https://github.com/Arksine/moonraker |
| Mainsail (built from source) | `v2.19.0` (commit `5fb9e77fb9f4`) | GPL-3.0 | https://github.com/mainsail-crew/mainsail |
| Ender 3 V3 SE display modules (`e3v3se_display`, `TJC3224`, `printerInterface`, `serial_bridge` in `klippy/extras`) | commit `d74d36bb69bd` of the fork, files listed with SHA-256 in `klipper/requirements/e3v3se-display.lock`, plus `klipper/e3v3se-display/patches/*.patch` | GPL-3.0 | https://github.com/jpcurti/ender3-v3-se-klipper-with-display |
| mainsail-config (client macros) | `v1.2.1` (commit `e57810d51b5c`) | GPL-3.0 | https://github.com/mainsail-crew/mainsail-config |
| Spoolman (optional, off by default; release archive with its built web client) | `v0.27.1` (archive SHA-256 in `klipper/Dockerfile`) | MIT | https://github.com/Donkie/Spoolman |
| numpy (for accelerometer input shaper calibration; on Klipper's path only with the option `numpy`) | `2.5.5`, musllinux wheel pinned by SHA-256 in `klipper/requirements/numpy.txt` | BSD-3-Clause AND 0BSD AND MIT AND Zlib AND CC0-1.0; the bundled OpenBLAS is BSD-3-Clause, and the bundled GCC runtime libraries (`libgfortran` inside OpenBLAS, `libgcc_s`, `libstdc++`) are GPL-3.0-or-later WITH GCC-exception-3.1. Full texts: `/opt/numpy/numpy-2.5.5.dist-info/licenses/` in the image | https://github.com/numpy/numpy |
| Home Assistant base image (Alpine, s6-overlay, bashio, tempio) | `base-python:3.13-alpine3.23` (digest pinned in the Dockerfile) | Apache-2.0 (image tooling), plus the licenses of the Alpine packages it contains | https://github.com/home-assistant/docker-base |
| nginx | Alpine package (1.28.x) | BSD-2-Clause | https://nginx.org |
| Python packages | exact versions in `klipper/requirements/*.txt`, `klipper/requirements/moonraker-overrides.txt` and Spoolman's own `requirements.txt` | various (MIT, BSD, Apache-2.0, MPL-2.0, LGPL, ...) | PyPI |

The exact versions inside a given image are also recorded in the image at
`/opt/versions.txt`, `/opt/klippy-freeze.txt`, `/opt/moonraker-freeze.txt` and
`/opt/spoolman-freeze.txt`, and printed in the app log at every start.

## GPL-3.0 obligations

Klipper, Moonraker, Mainsail, mainsail-config and the display modules are licensed under the GNU
General Public License version 3. Distributing the app image means
distributing these programs, so the project:

* ships Klipper, Moonraker and mainsail-config **as source code** inside the
  image (Python and configuration files under `/opt`), together with their
  license files (`/opt/klipper/COPYING`, `/opt/moonraker/LICENSE`,
  `/opt/mainsail-config/LICENSE`);
* builds Mainsail from the exact upstream tag listed above with **two
  modifications** in `klipper/mainsail/patches/` (November 2026):
  `0001-spoolman-url.patch` makes the "Open Spoolman" button open the
  Spoolman bundled in this app under the app's own base path instead of
  port 7912 on the Moonraker host, and `0002-spoolman-select-from-macro.patch`
  adds a component that opens Mainsail's spool picker when a macro sends
  `action:khaos_spoolman_select`. The build uses `vite build --base=/__KHAOS_BASE__/` and
  the environment variable `VUE_APP_PATH=/__KHAOS_BASE__` (see
  `klipper/Dockerfile`). The complete corresponding source is the upstream
  tag plus those patches and build settings, which are part of this
  repository. At
  runtime nginx replaces the placeholder string `/__KHAOS_BASE__` in the
  served files with the actual URL prefix;
* ships the display modules with **one modification**,
  `klipper/e3v3se-display/patches/0001-notify-mcu-error-args.patch`
  (November 2026): `e3v3se_display.py` accepts the arguments current
  Klipper passes with `klippy:notify_mcu_error`, so an MCU error during
  connect no longer crashes Klipper. The complete corresponding source is
  the fork commit plus that patch;
* adds its own Klipper module `khaos_screen` (`klipper/screen/`), which runs
  inside Klipper and builds on the display modules above. It is therefore
  licensed under GPL-3.0 (`klipper/screen/LICENSE`), not MIT. Its source is
  part of this repository and of the image;
* pins every component to an exact commit so the corresponding source can
  always be identified;
* keeps the build recipe (`klipper/Dockerfile`) public, which is the
  "scripts used to control compilation and installation".

**Written offer.** For at least three years after the last distribution of
an image version, the maintainers will provide the complete corresponding
source code of the GPL-licensed components contained in that image, on
request through a GitHub issue in this repository, at no charge beyond the
cost of physically performing the transfer (normally: free download).

Klipper HAOS is an independent community project. It is not affiliated with
or endorsed by the Klipper, Moonraker or Mainsail projects, Creality, or Home
Assistant / the Open Home Foundation. Product names are used only to
describe compatibility.

## Firmware binaries

Firmware files attached to GitHub releases (`*-klipper.bin`, and
`fly-adxl345-usb-*-klipper.uf2` for the RP2040 USB accelerometer) are compiled
from the Klipper source at the commit listed above (GPL-3.0) using
`tools/build-firmware.sh` and the configuration in `firmware/`. The source
for every binary is that Klipper commit plus the configuration file.

The `ender3-v3-se-display-*` variant additionally contains the serial bridge
from the ender3-v3-se-klipper-with-display fork (GPL-3.0, by jpcurti, based
on Klipper code by Kevin O'Connor): the `src/` files listed in
`klipper/requirements/e3v3se-display.lock`, at the commit given there, and
the build lines in `firmware/overlays/e3v3se-display.patch` (GPL-3.0). Its
complete corresponding source is the upstream Klipper commit plus those
files and that patch.

## Printer profiles

The printer profiles under
`klipper/rootfs/usr/share/klipper-haos/profiles/` are original work of this
project (MIT). Pin assignments are hardware facts that were cross-checked
against community configurations, which are credited in
[docs/printer-setup.md](docs/printer-setup.md); no text from those
configurations was copied, because they are published without a license.

## Logo and icon

`klipper/icon.png` and `klipper/logo.png` are original artwork generated by
`tools/make-icons.py` (MIT). They do not use the Klipper, Mainsail or Home
Assistant logos.
