# Own user interface for the original Ender 3 V3 SE screen
#
# Copyright (C) 2026  Klipper HAOS contributors
#
# This file may be distributed under the terms of the GNU GPLv3 license.
"""Klipper module [khaos_screen].

draw.py    sends the least possible to the screen, at the pace it can take
ui.py      pages, knob and settings
model.py   works out the 3D view in a separate, low priority process

The knob and the serial connection through the mainboard come from the
e3v3se_display module by jpcurti and need the same "ender3-v3-se-display"
firmware. Use one or the other, not both.
"""
import json
import logging
import os
import queue
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request

from ..e3v3se_display import E3V3SEMenuKeys, E3V3SEPrinterSerialBridge
from . import draw, model, ui

START_DELAY = 2.      # the screen needs a moment after power on
COMMIT_DELAY = .2     # wait for the knob to stop before sending a value
MAX_FAULTS = 5
MAX_FILES = 60
EXTENSIONS = (".gcode", ".g", ".gco")
MODES = {"printing": "print", "paused": "paused", "complete": "done",
         "error": "error"}
MACROS = {"load": "LOAD_FILAMENT", "unload": "UNLOAD_FILAMENT", "purge": "PURGE"}


class Spools(threading.Thread):
    """Reads the active spool from Moonraker, if it has Spoolman.

    In a thread because a web request may never hold up Klipper.
    """
    INTERVAL = 20.

    def __init__(self, url):
        super().__init__(daemon=True, name="khaos_screen spools")
        self.url = url.rstrip("/")
        self.active, self.spools = None, ()
        self.wanted = queue.Queue()
        # Moonraker is in the same container: never ask a proxy
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def ask(self, path, body=None):
        request = urllib.request.Request(
            self.url + path, json.dumps(body).encode() if body else None,
            {"Content-Type": "application/json"})
        with self.opener.open(request, timeout=5) as reply:
            return json.load(reply)["result"]

    @staticmethod
    def describe(spool):
        filament = spool.get("filament") or {}
        color = str(filament.get("color_hex") or "")[:6].lower()
        name = filament.get("name") or filament.get("material") or "Spool"
        return {"id": spool["id"], "name": name,
                "color": color if re.fullmatch("[0-9a-f]{6}", color) else "9a9a9a",
                "grams": max(0, spool.get("remaining_weight") or 0)}

    def refresh(self):
        status = self.ask("/server/spoolman/status")
        if not status.get("spoolman_connected"):
            self.active, self.spools = None, ()
            return
        spools = [self.describe(s) for s in self.ask(
            "/server/spoolman/proxy", {"request_method": "GET", "path": "/v1/spool"})]
        self.active = next((s for s in spools if s["id"] == status.get("spool_id")),
                           None)
        self.spools = spools

    def run(self):
        wanted = None
        while True:
            try:
                if wanted is not None:
                    self.ask("/server/spoolman/spool_id", {"spool_id": wanted})
                self.refresh()
            except (OSError, ValueError, KeyError, TypeError, AttributeError):
                # Not running yet, no Spoolman, or an answer we do not know
                self.active, self.spools = None, ()
            try:
                wanted = self.wanted.get(timeout=self.INTERVAL)
            except queue.Empty:
                wanted = None
            if wanted == "stop":
                return


class ModelReader:
    """Runs model.py for the file that is printing."""

    def __init__(self):
        self.key = self.process = self.model = self.folder = None

    @property
    def reading(self):
        return self.process is not None

    def follow(self, path):
        try:
            info = os.stat(path)
        except OSError:
            return
        key = (path, info.st_mtime, info.st_size)
        if key == self.key:
            return
        self.stop()
        self.key = key
        self.folder = self.folder or tempfile.mkdtemp(prefix="khaos_screen-")
        self.target = os.path.join(self.folder, "model.json")
        self.errors = open(os.path.join(self.folder, "errors.txt"), "w+")
        self.process = subprocess.Popen(
            [sys.executable, "-I", model.__file__, path, self.target],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=self.errors)

    def poll(self):
        if self.process is None or self.process.poll() is None:
            return
        code, self.process = self.process.returncode, None
        if code == 0:
            self.model = model.Model(self.target)
        else:
            self.errors.seek(0)
            logging.warning("khaos_screen: no 3D view of %s: %s", self.key[0],
                            self.errors.read()[-300:].strip().split("\n")[-1])
        self.errors.close()

    def stop(self):
        if self.process is not None:
            self.process.kill()
            self.process.wait()
            self.errors.close()
        self.key = self.process = self.model = None

    def close(self):
        self.stop()
        if self.folder:
            shutil.rmtree(self.folder, ignore_errors=True)
            self.folder = None


def read_settings(config):
    def color(name):
        value = config.get(name, None)
        if value is not None and not re.fullmatch("[0-9a-fA-F]{6}", value):
            raise config.error(
                "Option '%s' in section '%s' must be six hex digits without '#', "
                "for example 1f5eff" % (name, config.get_name()))
        return value and value.lower()
    pages = config.getlist("pages", ui.PAGES)
    for page in pages:
        if page not in ui.PAGES or pages.count(page) > 1:
            raise config.error("Option 'pages' in section '%s': '%s' is unknown or "
                               "given twice. Pages: %s" % (
                                   config.get_name(), page, ", ".join(ui.PAGES)))
    preheat = config.getlist("preheat", ("PLA", "220", "55"))
    try:
        name, nozzle, bed = preheat
        preheat = (name, int(nozzle), int(bed))
    except ValueError:
        raise config.error("Option 'preheat' in section '%s' must be a name, a nozzle "
                           "and a bed temperature: PLA, 220, 55" % config.get_name())
    return ui.Settings(
        theme=config.getchoice("theme", {t: t for t in ui.THEMES}, "coral"),
        background=color("background"), accent=color("accent"),
        print_layout=config.getchoice("print_layout", {t: t for t in ui.LAYOUTS},
                                      "model"),
        pages=pages, temperature_bar=config.getboolean("temperature_bar", True),
        model_color=config.getchoice(
            "model_color", {"accent": "accent", "spool": "spool"}, "accent"),
        page_change=config.getchoice(
            "page_change", {"sweep": "sweep", "cut": "cut"}, "sweep"),
        preheat=preheat)


class KhaosScreen:
    def __init__(self, config):
        self.printer = config.get_printer()
        self.reactor = self.printer.get_reactor()
        if (config.has_section("e3v3se_display")
                or config.get_prefix_sections("e3v3se_display ")):
            raise config.error("[khaos_screen] and [e3v3se_display] cannot be used "
                               "together: include screen.cfg or display.cfg, not both")
        self.gcode = self.printer.lookup_object("gcode")
        self.print_stats = self.printer.load_object(config, "print_stats")
        self.ui = ui.Ui(read_settings(config), self.act)
        self.canvas = draw.Canvas()
        self.brightness = config.getint("brightness", 100, minval=5, maxval=100)
        self.step = -1 if config.getboolean("reverse_knob", False) else 1
        self.show_model = config.getboolean("model", True)
        url = config.get("moonraker_url", "http://127.0.0.1:7126")
        self.spools = Spools(url) if url.lower() != "none" else None
        self.models = ModelReader()
        self.bridge = E3V3SEPrinterSerialBridge(config)
        self.keys = E3V3SEMenuKeys(config, self.key)
        self.ready, self.faults, self.sending = False, 0, False
        self.wanted, self.committing = {}, False
        self.history, self.history_time = [], 0.
        self.pump_timer = self.reactor.register_timer(self._pump)
        self.tick_timer = self.reactor.register_timer(self._tick)
        self.commit_timer = self.reactor.register_timer(self._commit_due)
        self.printer.register_event_handler("klippy:ready", self._ready)
        self.printer.register_event_handler("klippy:shutdown", self._stop)
        self.printer.register_event_handler("klippy:disconnect", self._disconnect)

    # -- life cycle
    def _ready(self):
        lookup = self.printer.lookup_object
        self.sdcard = lookup("virtual_sdcard", None)
        self.toolhead, self.gcode_move = lookup("toolhead"), lookup("gcode_move")
        self.fan, self.mesh = lookup("fan", None), lookup("bed_mesh", None)
        heaters = lookup("heaters").heaters
        self.nozzle, self.bed = heaters.get("extruder"), heaters.get("heater_bed")
        self.ready = True
        if self.spools and not self.spools.is_alive():
            self.spools.start()
        self.list_files()
        self.canvas.reset()
        self.canvas.brightness(max(1, self.brightness * 64 // 100))
        self.reactor.update_timer(self.tick_timer,
                                  self.reactor.monotonic() + START_DELAY)

    def _stop(self):
        self.ready = False
        for timer in (self.pump_timer, self.tick_timer, self.commit_timer):
            self.reactor.update_timer(timer, self.reactor.NEVER)

    def _disconnect(self):
        self._stop()
        self.models.close()
        if self.spools:
            self.spools.wanted.put("stop")

    def _fault(self):
        """A mistake in here must never stop a print."""
        self.faults += 1
        logging.exception("khaos_screen: error %d", self.faults)
        if self.faults >= MAX_FAULTS:
            logging.error("khaos_screen: too many errors, screen is off until restart")
            self._stop()
        else:
            self.canvas.reset()
            self.ui.leave()

    # -- timers
    def _tick(self, eventtime):
        try:
            self.update(eventtime)
            if not self.sending:
                self.draw()
        except Exception:
            self._fault()
        return eventtime + 1. if self.ready else self.reactor.NEVER

    def draw(self):
        self.ui.render(self.canvas)
        if not self.sending:
            self.sending = True
            self.reactor.update_timer(self.pump_timer, self.reactor.NOW)

    def _pump(self, eventtime):
        try:
            item = self.canvas.pump()
            if item is not None and self.ready:
                self.bridge.write(item[0])
                return self.reactor.monotonic() + item[1]
        except Exception:
            self._fault()
        self.sending = False
        return self.reactor.NEVER

    def key(self, key, eventtime):
        if not self.ready:
            return
        try:
            if key == "click":
                self.ui.press()
            elif key == "long_click":
                self.ui.hold()
            elif key.endswith(("up", "down")):
                step = self.step if key.endswith("down") else -self.step
                self.ui.turn(step, key.startswith("fast"))
            self.draw()
        except Exception:
            self._fault()

    # -- status
    def update(self, eventtime):
        s = self.ui.s
        stats = self.print_stats.get_status(eventtime)
        before, s.mode = s.mode, MODES.get(stats["state"], "idle")
        s.name, s.message = stats["filename"], stats["message"]
        s.total = stats["total_duration"]
        self.canvas.slow = s.mode == "print"
        for name, heater in (("nozzle", self.nozzle), ("bed", self.bed)):
            if heater is not None:
                now, target = heater.get_temp(eventtime)
                setattr(s, name, now)
                setattr(s, name + "_target", target)
                setattr(s, name + "_max", heater.max_temp - 10)
        move = self.gcode_move.get_status(eventtime)
        s.speed = round(move["speed_factor"] * 100)
        s.flow = round(move["extrude_factor"] * 100)
        s.z_offset = move["homing_origin"].z
        s.position = tuple(move["gcode_position"][:3])
        head = self.toolhead.get_status(eventtime)
        s.homed = all(axis in head["homed_axes"] for axis in "xyz")
        s.limits = tuple(zip(head["axis_minimum"][:3], head["axis_maximum"][:3]))
        if self.fan is not None:
            s.fan = round(self.fan.get_status(eventtime)["speed"] * 100)
        if self.mesh is not None:
            s.mesh = self.mesh.get_status(eventtime)["probed_matrix"]
        if self.spools:
            s.spool, s.spools = self.spools.active, self.spools.spools
        if eventtime >= self.history_time:
            self.history_time = eventtime + 10.
            self.history = self.history[-26:] + [(s.nozzle, s.bed)]
            s.history = tuple(self.history)
        if s.mode == "idle" and before != "idle":
            self.list_files()
        self._progress(s, stats, eventtime)
        # A value stays as turned until Klipper reports it
        for name in list(self.ui.pending):
            if name not in self.wanted and not self.committing:
                del self.ui.pending[name]

    def _progress(self, s, stats, eventtime):
        if s.mode == "idle" or self.sdcard is None:
            self.models.stop()
            s.model, s.reading = None, False
            return
        if s.printing:
            path = self.sdcard.file_path()
            if path and self.show_model:
                self.models.follow(path)
        self.models.poll()
        m = s.model = self.models.model
        s.reading = self.models.reading
        if not s.printing:
            return
        place = self.sdcard.get_status(eventtime)
        spent = stats["print_duration"]
        info = stats["info"]
        s.progress = place["progress"]
        s.layer, s.layers = info["current_layer"] or 0, info["total_layer"] or 0
        estimate = 0
        if m:
            s.progress = m.fraction(place["file_position"])
            s.layer, s.layers = m.layer_at(place["file_position"]), m.count
            estimate = m.estimate
        s.remaining = remaining(s.progress, spent, estimate)

    def list_files(self):
        found = []
        root = self.sdcard and self.sdcard.sdcard_dirname
        for folder, folders, names in os.walk(root or "", followlinks=True):
            folders[:] = [f for f in folders if not f.startswith(".")]
            for name in names:
                if name.lower().endswith(EXTENSIONS) and not name.startswith("."):
                    path = os.path.join(folder, name)
                    try:
                        info = os.stat(path)
                    except OSError:
                        continue
                    found.append((info.st_mtime, os.path.relpath(path, root),
                                  info.st_size))
        found.sort(reverse=True)
        self.ui.s.files = tuple(
            (path, "%.1f MB, %s" % (size / 1e6, time.strftime(
                "%d %b", time.localtime(when)))) for when, path, size in found[:MAX_FILES])

    # -- actions
    VALUES = {
        "speed": "M220 S%d", "flow": "M221 S%d",
        "nozzle_target": "M104 S%d", "bed_target": "M140 S%d",
        "z_offset": "SET_GCODE_OFFSET Z=%.3f MOVE=1",
        "x": "G1 X%.2f F6000", "y": "G1 Y%.2f F6000", "z": "G1 Z%.2f F600",
    }

    def script(self, name, value):
        if name == "fan":
            return "M106 S%d" % round(value * 2.55)
        script = self.VALUES[name] % value
        if name in "xyz":
            return ("SAVE_GCODE_STATE NAME=khaos_screen\nG90\n%s\n"
                    "RESTORE_GCODE_STATE NAME=khaos_screen" % script)
        if name == "z_offset" and not self.ui.s.homed:
            script = script.replace(" MOVE=1", "")
        return script

    def act(self, name, value):
        if name in self.VALUES or name == "fan":
            self.wanted[name] = value
            self.reactor.update_timer(self.commit_timer,
                                      self.reactor.monotonic() + COMMIT_DELAY)
        elif name == "list_files":
            self.list_files()
        elif name == "spool":
            self.spools.wanted.put(value)
        elif name == "print":
            if '"' in value or "\n" in value:
                self.ui.say("Rename this file first")
            else:
                self.run('SDCARD_PRINT_FILE FILENAME="%s"' % value)
        elif name == "preheat":
            self.run("M104 S%d\nM140 S%d" % value)
        elif name == "mesh":
            self.run(("" if self.ui.s.homed else "G28\n") + "BED_MESH_CALIBRATE")
        elif name in MACROS:
            if MACROS[name] in self.gcode.ready_gcode_handlers:
                self.run(MACROS[name])
            else:
                self.ui.say("No %s macro" % MACROS[name])
        else:
            self.run({"pause": "PAUSE", "resume": "RESUME", "cancel": "CANCEL_PRINT",
                      "close": "SDCARD_RESET_FILE", "home": "G28",
                      "cool": "TURN_OFF_HEATERS"}[name])

    def run(self, script):
        # From a callback: commands wait for their turn, the knob must not
        self.reactor.register_callback(lambda eventtime: self._run(script))

    def _run(self, script):
        if not self.ready:
            return
        try:
            self.gcode.run_script(script)
        except self.gcode.error as e:
            self.ui.say(str(e))
        except Exception:
            self._fault()

    def _commit_due(self, eventtime):
        if not self.committing:
            self.committing = True
            self.reactor.register_callback(self._commit)
        return self.reactor.NEVER

    def _commit(self, eventtime):
        while self.wanted:
            name = next(iter(self.wanted))
            self._run(self.script(name, self.wanted.pop(name)))
        self.committing = False


def remaining(progress, spent, estimate):
    """Seconds left: the slicer's estimate at first, then more and more what
    this print has shown."""
    if progress <= 0.:
        return estimate or None
    if estimate:
        trust = min(1., 2. * progress)
        whole = (1. - trust) * estimate + trust * spent / progress
    elif progress > .02:
        whole = spent / progress
    else:
        return None
    return max(0., whole * (1. - progress))


def load_config(config):
    return KhaosScreen(config)
