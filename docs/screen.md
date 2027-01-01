# Klipper HAOS screen for the Ender 3 V3 SE (experimental)

> **Status: experimental, tested on one printer** with one short print (see
> the [test report](test-report.md)). Stopping a print and changing the Z
> offset from the screen have not been tested yet, nor has the finer 3D view
> of v0.3.1. The pages below are drawn
> by a simulator from the exact commands the module sends; the letters on the
> real screen can look a little different.

An interface of our own for the printer's original screen and knob, as an
alternative to the menu in [display.md](display.md).

![Pages](images/screen-pages.png)

* **Live 3D view** of the part you are printing, worked out from the print
  file, in the full resolution of the screen. Printed layers have color, the
  rest is gray.
* **Pages** you turn through with the knob: print, 3D layers, temperatures,
  files, tune, filament, move and bed mesh.
* **Your own look:** seven themes or your own colors, three layouts for the
  print page, and you choose the pages and their order.
* When a print ends, the screen shows the **total time** from start to end,
  heating and pauses included.

## Requirements

1. The **`ender3-v3-se-display` firmware variant** on the printer, the same
   as for `display.cfg`. See [display.md](display.md#enable-it), steps 1
   and 2. If `display.cfg` works for you, you already have it.
2. The stock screen and cable. **The screen itself is not flashed.** The
   module uses only basic commands of Creality's screen program (rectangles,
   lines and text). It does not use its stored icons.

## Enable it

In `/config/printer.cfg`, include `screen.cfg` below the profile, and remove
the `display.cfg` line if you have it. Klipper refuses to start with both.

```ini
[include klipper-haos/generated.cfg]
[include profiles/ender3-v3-se/printer.cfg]
[include profiles/ender3-v3-se/screen.cfg]
```

Restart Klipper while nothing is printing. To go back, change the line back
and restart again.

Then work through the [checklist](hardware-validation.md#klipper-haos-screen).

## The knob

| | On a page | Inside a page | Changing a value |
|---|---|---|---|
| Turn | Next or previous page | Choose | Change it (faster turning, larger steps) |
| Press | Go in | Use it | Done |
| Hold | | Leave | Leave |

"Back" at the bottom also leaves a page. Stopping a print asks first, with
"Keep as it is" already chosen.

## Settings

Put your changes in `/config/printer.cfg`, below the include:

```ini
[khaos_screen]
theme: lagoon
print_layout: ring
pages: home, temps, tune, filament
```

| Option | Values | Default |
|---|---|---|
| `theme` | `coral`, `lagoon`, `iris`, `lime`, `paper`, `sand`, `mono` | `coral` |
| `accent`, `background` | Six hex digits **without `#`**, for example `1f5eff` | from the theme |
| `print_layout` | `model` (3D view), `ring`, `rise` | `model` |
| `pages` | Any of `home, layers, temps, files, tune, filament, move, mesh`, in your order. `home` is always there | all |
| `temperature_bar` | `True`, `False` | `True` |
| `model_color` | `accent`, or `spool` for the color of the active spool | `accent` |
| `page_change` | `sweep`, `cut` | `sweep` |
| `preheat` | Name, nozzle and bed temperature | `PLA, 220, 55` |
| `brightness` | 5 to 100 | `100` |
| `reverse_knob` | `True` if the knob goes the wrong way | `False` |
| `model` | `False` turns the 3D view off | `True` |
| `moonraker_url` | Where the spool comes from; `none` turns it off | the app's own Moonraker |

## How it works

* The module sends only what changed, one small command at a time, with
  pauses so that the screen can keep up. During a print it sends more
  slowly. By our calculation a page takes about 0.3 seconds.
* The 3D view appears roughly after about 2 seconds and then gets sharp,
  which takes 10 to 15 seconds during a print (calculated). A new layer only
  redraws the pixels that change, usually in well under a second. Turning to
  another page and back draws the whole view again; the knob keeps working.
* A separate process with the lowest priority reads the print file, so that
  Klipper never waits for it. This takes a few seconds, for very large files
  up to about half a minute. Until it is ready, and for files it cannot
  read, the ring is shown.
* The time left starts from the slicer's estimate and moves towards the
  pace of the current print. It can differ a little from Mainsail, which
  lets you choose how it is calculated.
* An error in the screen module is written to `klippy.log`. It does not stop
  a print; after five errors the screen stays as it is until a restart.
* After an emergency stop or a Klipper error the screen keeps its last
  picture, because the module stops with Klipper. Look at Mainsail.

## License

`klipper/screen/` is licensed under **GPL-3.0**, unlike the rest of this
project's own code: it runs inside Klipper and builds on the display module
by [jpcurti](https://github.com/jpcurti/ender3-v3-se-klipper-with-display).
What is known about the screen's commands comes from the work of that project
and of [Tile UI](https://github.com/laidix/ender3-v3-se-tile-ui) by laidix.
