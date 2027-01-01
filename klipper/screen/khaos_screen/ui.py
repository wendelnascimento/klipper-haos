# Pages and knob handling for the Ender 3 V3 SE screen
#
# Copyright (C) 2026  Klipper HAOS contributors
#
# This file may be distributed under the terms of the GNU GPLv3 license.
"""What the screen shows, without anything that talks to Klipper.

Ui reads a Status, turns it into a draw.Page and calls `act(name, value)` when
the user does something. That keeps it testable without a printer.

Knob: turn = next page. Press = go into the page. Turn = choose, press = use.
Hold = leave. "Back" at the bottom also leaves.
"""
import math
import time

from . import draw, model

THEMES = {  # background, accent
    "coral": ("141214", "ff5a4f"),
    "lagoon": ("0c1718", "19c9b5"),
    "iris": ("14121f", "9a86ff"),
    "lime": ("11150c", "b4e33d"),
    "paper": ("ffffff", "1f5eff"),
    "sand": ("f3efe4", "d2460f"),
    "mono": ("000000", "ffffff"),
}
LAYOUTS = ("model", "ring", "rise")
PAGES = ("home", "layers", "temps", "files", "tune", "filament", "move", "mesh")
PRINTING_ONLY = ("layers", "tune")
IDLE_ONLY = ("files", "move", "mesh")
NOTE_TIME = 5.
ROWS = 4  # entries of a list that fit on the screen


class Settings:
    def __init__(self, theme="coral", background=None, accent=None,
                 print_layout="model", pages=PAGES, temperature_bar=True,
                 model_color="accent", page_change="sweep",
                 preheat=("PLA", 220, 55)):
        bg, ac = THEMES[theme]
        self.bg, self.accent = background or bg, accent or ac
        self.layout = print_layout
        self.pages = ["home"] if "home" not in pages else []
        self.pages += list(pages)
        self.bar, self.model_color = temperature_bar, model_color
        self.sweep, self.preheat = page_change == "sweep", preheat
        self.ink = draw.readable_on(self.bg)
        self.on = draw.readable_on(self.accent)
        self.card = draw.mix(self.bg, self.ink, .12)
        self.dim = draw.mix(self.bg, self.ink, .26)
        self.muted = draw.mix(self.bg, self.ink, .66)


class Status:
    """Everything the pages can show. The Klipper side keeps it up to date."""
    mode = "idle"        # idle, print, paused, done, error
    name = message = ""
    progress = 0.        # share of the printing time
    layer = layers = 0
    remaining = None     # seconds
    total = 0.           # seconds from start to end, heating and pauses too
    nozzle = nozzle_target = bed = bed_target = 0.
    nozzle_max, bed_max = 250, 100
    speed = flow = 100
    fan = 0
    z_offset = 0.
    position = (0., 0., 0.)
    limits = ((0., 220.), (0., 220.), (0., 240.))
    homed = False
    model = None
    reading = False      # the 3D view is being worked out
    spool = None         # {"name", "color", "grams"}
    spools = ()          # the same with "id"
    files = ()           # (path, detail), newest first
    mesh = ()
    history = ()         # (nozzle, bed)

    @property
    def printing(self):
        return self.mode in ("print", "paused")


def duration(seconds):
    minutes = int(max(0, seconds) + 30) // 60
    if minutes >= 60:
        return "%d h %02d min" % divmod(minutes, 60)
    return "%d min" % minutes


def big_duration(seconds):
    return "%dh %02dm" % divmod(int(max(0, seconds) + 30) // 60, 60)


def title(path):
    name = path.rsplit("/", 1)[-1]
    return name.rsplit(".", 1)[0]


class Ui:
    def __init__(self, settings, act, clock=time.time):
        self.c, self.act, self.clock = settings, act, clock
        self.s = Status()
        self.page = "home"
        self.focus, self.edit = -1, False
        self.ask = None          # question, detail, label, action, value
        self.choices = None      # list of spools
        self.note, self.note_until = "", 0.
        self.look = None         # layer shown on the layers page
        self.pending = {}        # values being turned, until Klipper has them
        self.top = 0
        self.items = []
        self.direction, self.full = 0, True
        self._mode = None
        self.colors_for = self.colors = None

    # -- what the user does
    def visible(self):
        hidden = IDLE_ONLY if self.s.printing else PRINTING_ONLY
        return [p for p in self.c.pages if p not in hidden]

    def leave(self):
        self.focus, self.edit, self.ask, self.choices = -1, False, None, None
        self.look, self.top, self.full = None, 0, True

    def say(self, text):
        self.note, self.note_until = text, self.clock() + NOTE_TIME

    def turn(self, step, fast=False):
        self.note = ""
        self.build()
        if self.edit:
            self.items[self.focus][1](step * (4 if fast else 1))
        elif self.focus >= 0:
            self.focus = max(0, min(len(self.items) - 1, self.focus + step))
        else:
            pages = self.visible()
            n = pages.index(self.page) + step
            self.page = pages[n % len(pages)]
            self.direction, self.full = step, True
            if self.page == "files":
                self.act("list_files", None)

    def press(self):
        self.note = ""
        self.build()
        if self.focus < 0:
            if self.items:
                self.focus = 0
                self.full = self.page == "home"
            return
        kind, use = self.items[self.focus]
        if kind == "edit":
            self.edit = not self.edit
        else:
            use()

    def hold(self):
        self.leave()

    def question(self, text, detail, label, action, value=None, safe=True):
        self.ask = (text, detail, label, action, value)
        self.focus, self.full = 1 if safe else 0, True

    # -- parts of pages
    def _look(self, index):
        """Card and text color of an item."""
        c = self.c
        if self.focus != index:
            return c.card, c.ink
        return (c.ink, c.bg) if self.edit else (c.accent, c.on)

    def _button(self, x, y, w, h, label, use, icon=None):
        n = len(self.items)
        self.items.append(("press", use))
        card, ink = self._look(n)
        self.p.card("b%d" % n, x, y, w, h, card)
        wide = len(label) * 8 + (18 if icon else 0)
        left = x + (w - wide) // 2
        if icon:
            self.p.icon("bi%d" % n, left, y + (h - 12) // 2, icon, ink, card)
            left += 18
        self.p.text("bt%d" % n, left, y + (h - 16) // 2, label, ink, card)

    def _setting(self, y, label, value, turned):
        n = len(self.items)
        self.items.append(("edit", turned))
        card, ink = self._look(n)
        if self.edit and self.focus == n:
            value = "< %s >" % value
        self.p.card("s%d" % n, 14, y, 212, 40, card)
        self.p.text("sl%d" % n, 24, y + 12, label, ink, card, 10)
        self.p.text("sv%d" % n, 216, y + 12, value, ink, card, 14, "r")

    def _value(self, key, now, step, low, high):
        """Shown value and turn function of something that can be changed."""
        value = self.pending.get(key, now)
        # A value that is already outside the range must not jump
        low, high = min(low, now), max(high, now)

        def turned(steps):
            new = round(self.pending.get(key, now) + steps * step, 3)
            self.pending[key] = max(low, min(high, new))
            self.act(key, self.pending[key])
        return value, turned

    def _head(self, text):
        self.p.text("head", 14, 9, text, self.c.ink, chars=20)
        self.p.text("clock", 226, 9, self._time(), self.c.muted, chars=5, align="r")

    def _time(self, ahead=0):
        return time.strftime("%H:%M", time.localtime(self.clock() + ahead))

    def _list(self, rows, choose):
        """rows: (text, detail). Four at a time, following the choice."""
        first = len(self.items)
        for i in range(len(rows)):
            self.items.append(("press", lambda i=i: choose(i)))
        at = min(max(0, self.focus - first), max(0, len(rows) - 1))
        self.top = max(0, min(self.top, len(rows) - ROWS))
        self.top = min(at, max(self.top, at - ROWS + 1))
        for slot, (text, detail) in enumerate(rows[self.top:self.top + ROWS]):
            y = 36 + slot * 48
            card, ink = self._look(first + self.top + slot)
            soft = self.c.muted if card == self.c.card else ink
            self.p.card("l%d" % slot, 14, y, 212, 43, card)
            self.p.text("lt%d" % slot, 24, y + 5, text, ink, card, 24)
            self.p.text("ld%d" % slot, 24, y + 23, detail, soft, card, 24)
        if len(rows) > ROWS:
            text = "%d-%d of %d" % (self.top + 1, self.top + ROWS, len(rows))
            self.p.text("more", 120, 232, text, self.c.muted, chars=20, align="c")

    def _model_colors(self):
        """The color of every index in Model.cells()."""
        c, mixes = self.c, self.s.model.mixes
        base = c.accent
        if c.model_color == "spool" and self.s.spool:
            base = self.s.spool["color"]
        if self.colors_for == (base, mixes):
            return self.colors
        bed, edge = draw.mix(c.bg, c.ink, .1), draw.mix(c.bg, c.ink, .34)
        printed, waiting = ({0: c.bg, model.BED: bed, model.EDGE: edge}
                            for _ in range(2))
        dark = {n + 1: .62 - .54 * n / (model.WALL_TONES - 1)
                for n in range(model.WALL_TONES)}
        dark.update({model.TOP: -.18, model.INSIDE: .5, model.SUPPORT: .66})
        for shade, amount in dark.items():
            printed[shade] = draw.mix(base, "000000" if amount > 0 else "ffffff",
                                      abs(amount))
            waiting[shade] = draw.mix(c.bg, c.ink, .36 - amount * .28)
        self.colors = [
            draw.mix((waiting if bits & 2 else printed)[a],
                     (waiting if bits & 1 else printed)[b], part / 4.)
            for a, b, part in mixes for bits in range(4)]
        self.colors_for = (base, mixes)
        return self.colors

    def _model(self, layer):
        m = self.s.model
        self.p.art = draw.Art(14, 32, m.cell, m.w, m.h, m.cells(layer),
                              self._model_colors(), m.plain)

    # -- the page as a whole
    def build(self):
        s, c = self.s, self.c
        if s.mode != self._mode:
            if not (s.printing and self._mode in ("print", "paused")):
                self.leave()
                if self._mode is not None or s.mode != "idle":
                    self.page = "home"
            elif self.ask:
                self.leave()
            self._mode = s.mode
        if self.page not in self.visible():
            self.page = "home"
        self.p = draw.Page(c.bg)
        self.items = []
        rise = False
        if self.ask:
            self._question()
        elif self.choices is not None:
            self._head("Choose a spool")
            self._list([(v["name"], "%d g left" % v["grams"]) for v in self.choices],
                       self._choose_spool)
        else:
            rise = (self.page == "home" and c.layout == "rise"
                    and s.mode != "idle")
            getattr(self, "_" + self.page)()
        if self.focus >= 0 and not self.ask:
            self.items.append(("press", self.leave))
        self.focus = min(self.focus, len(self.items) - 1)
        if self.edit and self.items[self.focus][0] != "edit":
            # What was being turned is gone, for example with the 3D view
            self.edit = False
            return self.build()
        if not rise:
            self._bottom()
        return self.p

    def render(self, canvas):
        page = self.build()
        canvas.show(page, self.full, self.c.accent if self.c.sweep else None,
                    self.direction)
        self.direction, self.full = 0, False

    def _bottom(self):
        s, c, p = self.s, self.c, self.p
        if self.note and self.clock() < self.note_until:
            p.text("note", 120, 280, self.note, c.accent, chars=26, align="c")
        elif c.bar and self.page != "temps" and not self.ask:
            p.icon("ni", 14, 282, "nozzle", c.muted)
            p.text("nv", 32, 280, "%d" % s.nozzle, c.ink, chars=4)
            p.icon("ei", 80, 282, "bed", c.muted)
            p.text("ev", 98, 280, "%d" % s.bed, c.ink, chars=4)
            state = "%d%%" % s.speed if s.printing else ""
            if s.nozzle_target and not s.printing:
                state = "Heating" if s.nozzle < s.nozzle_target - 3 else "Hot"
            p.text("sv", 226, 280, state, c.ink, chars=8, align="r")
        if self.ask:
            return
        if self.focus >= 0:
            on = self.focus == len(self.items) - 1
            card = c.accent if on else c.bg
            p.fill("back", 84, 300, 72, 18, card)
            p.text("backt", 120, 301, "Back", c.on if on else c.muted, card, align="c")
            return
        pages = self.visible()
        x = 120 - (len(pages) * 14 - 8) // 2
        for i, name in enumerate(pages):
            p.fill("dot%d" % i, x + i * 14, 307, 6, 6,
                   c.accent if name == self.page else c.dim)

    def _question(self):
        text, detail, label, action, value = self.ask
        c, p = self.c, self.p

        def yes():
            self.leave()
            self.act(action, value)
        lines = wrap(text, 26)[:3]
        for i, line in enumerate(lines):
            p.text("q%d" % i, 120, 70 + 20 * i, line, c.ink, align="c")
        for i, line in enumerate(wrap(detail, 26)[:2]):
            p.text("d%d" % i, 120, 82 + 20 * (len(lines) + i), line, c.muted, align="c")
        self._button(14, 180, 212, 44, label, yes)
        self._button(14, 232, 212, 44, "Keep as it is", self.leave)

    # -- pages
    def _home(self):
        s, c, p = self.s, self.c, self.p
        if s.mode == "idle":
            return self._idle()
        ended = s.mode in ("done", "error")
        percent = 100 if s.mode == "done" else int(min(.99, s.progress) * 100)
        state = {"done": "Finished", "error": "Print failed", "paused": "Paused"}.get(
            s.mode)
        if state is None:
            state = (duration(s.remaining) + " left" if s.remaining is not None
                     else "Starting")
        layers = "Layer %d of %d" % (s.layer, s.layers) if s.layers else ""
        layout = c.layout
        if layout == "rise":
            return self._rise(percent, state, layers, ended)
        self._head(title(s.name))
        if layout == "model" and not s.model:
            layout = "ring"
        if layout == "model":
            self._model(s.model.count if s.mode == "done" else s.layer)
        else:
            self._ring(percent, ended)
        if self.focus >= 0:
            return self._controls(234)
        if s.mode == "error":
            p.text("state", 120, 236, state, c.accent, chars=26, align="c")
            p.text("why", 120, 256, s.message, c.muted, chars=26, align="c")
        elif layout == "ring":
            p.text("state", 120, 238, state, c.accent, chars=26, align="c")
            if s.reading and c.layout == "model" and not s.model:
                layers = "3D view is on its way"
            p.text("layer", 120, 258, layers, c.muted, chars=26, align="c")
        elif ended:
            p.text("state", 14, 229, state, c.accent, chars=12)
            p.text("layer", 226, 229, "Total time", c.muted, chars=10, align="r")
            p.number("big", 120, 247, 27, big_duration(s.total), c.ink, align="c",
                     width=212)
        else:
            p.number("big", 14, 234, 36, "%d%%" % percent, c.ink, width=92)
            p.text("state", 226, 234, state, c.accent, chars=14, align="r")
            p.text("layer", 226, 254, layers, c.muted, chars=16, align="r")
        # Something to go into: the buttons appear on the first press
        self.items.append(("press", None))

    def _controls(self, y):
        s = self.s
        if s.printing:
            if s.mode == "paused":
                self._button(14, y, 102, 40, "Resume", lambda: self._do("resume"), "play")
            else:
                self._button(14, y, 102, 40, "Pause", lambda: self._do("pause"), "pause")
            self._button(124, y, 102, 40, "Stop", lambda: self.question(
                "Stop this print?", "It cannot be continued.", "Stop print",
                "cancel"), "stop")
            return
        self._button(14, y, 126, 40, "Print again", lambda: self.question(
            "Print it again?", "The bed must be empty.", "Start", "print", s.name),
            "play")
        self._button(148, y, 78, 40, "Close", lambda: self._do("close"))

    def _do(self, action, value=None):
        self.leave()
        self.act(action, value)

    def _ring(self, percent, ended):
        s, c, p = self.s, self.c, self.p
        n, r = 48, 88
        for i in range(n):
            a = i * 2 * math.pi / n - math.pi / 2
            p.fill("r%d" % i, round(120 + r * math.cos(a)) - 4,
                   round(130 + r * math.sin(a)) - 4, 9, 9,
                   c.accent if i * 100 < percent * n else c.dim)
        if ended:
            p.number("big", 120, 108, 34, big_duration(s.total), c.ink, align="c",
                     width=142)
            p.text("unit", 120, 154, "Total time", c.muted, chars=12, align="c")
        else:
            p.number("big", 120, 88, 64, "%d" % percent, c.ink, align="c", width=136)
            p.text("unit", 120, 162, "percent", c.muted, chars=12, align="c")

    def _rise(self, percent, state, layers, ended):
        s, c = self.s, self.c
        # Without one background color: what is under a change is drawn again
        p = self.p = draw.Page(None)
        wet = draw.mix(c.accent, c.bg, .42)
        for i in range(80):
            p.fill("w%d" % i, 0, i * 4, 240, 4, wet if (80 - i) * 5 <= percent * 4
                   else c.bg)
        if ended and s.mode == "done":
            p.text("state", 14, 34, state, c.ink, clear=True)
            p.number("big", 14, 62, 44, big_duration(s.total), c.ink, width=212)
            p.text("unit", 14, 118, "Total time", c.ink, clear=True)
        else:
            p.number("big", 14, 34, 76, "%d%%" % percent, c.ink, width=212)
            p.text("state", 14, 130, state, c.ink, clear=True)
            unit = s.message if s.mode == "error" else (
                "Ends at " + self._time(s.remaining) if s.remaining is not None else "")
            p.text("unit", 14, 152, unit, c.ink, chars=26, clear=True)
        p.text("name", 14, 190, title(s.name), c.ink, chars=26, clear=True)
        p.text("layer", 14, 212, layers, c.ink, clear=True)
        if self.focus < 0:
            self.items.append(("press", None))
            return
        self._controls(248)
        on = self.focus == len(self.items)
        if on:
            p.fill("back", 84, 298, 72, 18, c.accent)
        p.text("backt", 120, 299, "Back", c.on if on else c.ink, align="c", clear=True)

    def _idle(self):
        s, c, p = self.s, self.c, self.p
        p.number("clock", 120, 48, 72, self._time(), c.ink, align="c", width=212)
        p.text("ready", 120, 148, "Ready to print", c.accent, align="c")
        if s.spool:
            p.card("sp", 14, 184, 212, 40, c.card)
            p.fill("sw", 24, 194, 20, 20, s.spool["color"], c.card)
            p.text("sn", 54, 196, s.spool["name"], c.ink, c.card, 13)
            p.text("sg", 216, 196, "%d g" % s.spool["grams"], c.muted, c.card, 7, "r")
        if s.files:
            self._button(14, 232, 212, 38, title(s.files[0][0])[:20],
                         lambda: self._ask_print(s.files[0]), "play")

    def _ask_print(self, file):
        self.question("Print %s?" % title(file[0]), "The bed must be empty.", "Start",
                      "print", file[0])

    def _layers(self):
        s, p = self.s, self.p
        self._head("3D layers")
        if not s.model:
            p.text("wait", 120, 120, "Reading the print file" if s.reading
                   else "No 3D view of this file", self.c.muted, align="c")
            return
        count = s.model.count
        shown = max(1, min(count, s.layer if self.look is None else self.look))
        self._model(shown)

        def turned(steps):
            self.look = max(1, min(count, shown + steps * max(1, count // 60)))
        self._setting(234, "Layer", "%d / %d" % (shown, count), turned)

    def _temps(self):
        s, c, p = self.s, self.c, self.p
        self._head("Temperatures")
        rows = (("Nozzle", "nozzle", s.nozzle, s.nozzle_target, s.nozzle_max),
                ("Bed", "bed", s.bed, s.bed_target, s.bed_max))
        for i, (name, icon, now, target, top) in enumerate(rows):
            key = icon + "_target"
            target, turned = self._value(key, target, 5, 0, top)
            self.items.append(("edit", turned))
            card, ink = self._look(i)
            x = 14 + i * 108
            p.card("tc%d" % i, x, 36, 104, 94, card)
            p.icon("ti%d" % i, x + 10, 46, icon, ink, card)
            p.text("tn%d" % i, x + 28, 44, name, ink, card)
            p.number("tv%d" % i, x + 10, 66, 32, "%d'" % now, ink, card, width=84)
            text = "Set %d" % target if target else "Off"
            if self.edit and self.focus == i:
                text = "< %d >" % target
            p.text("tt%d" % i, x + 10, 108, text, ink, card, 10)
        for i in range(3):
            p.fill("g%d" % i, 14, 142 + 35 * i, 212, 1, c.dim)
        high = max(100., s.nozzle_max)
        for i, color in ((1, c.ink), (0, c.accent)):
            values = [v[i] for v in s.history][-27:]
            if len(values) > 1:
                points = [(226 - 8 * (len(values) - 1 - n),
                           211 - round(68 * max(0., min(1., v / high))))
                          for n, v in enumerate(values)]
                p.line("line%d" % i, (14, 142, 213, 71), points, color)
        name, nozzle, bed = c.preheat
        self._button(14, 226, 104, 40, "Heat " + name[:6], lambda: self._idle_only(
            "preheat", (nozzle, bed)))
        self._button(122, 226, 104, 40, "Cool down",
                     lambda: self._idle_only("cool", None))

    def _idle_only(self, action, value):
        if self.s.printing:
            self.say("Not while printing")
        else:
            self.act(action, value)

    def _files(self):
        self._head("Files")
        if not self.s.files:
            self.p.text("none", 120, 120, "No print files yet", self.c.muted, align="c")
            return
        files = self.s.files
        self._list([(title(f[0]), f[1]) for f in files],
                   lambda i: self._ask_print(files[i]))

    def _tune(self):
        s = self.s
        self._head("Tune")
        for y, name, key, now, step, low, high, form in (
                (38, "Speed", "speed", s.speed, 5, 10, 300, "%d%%"),
                (86, "Flow", "flow", s.flow, 1, 75, 125, "%d%%"),
                (134, "Fan", "fan", s.fan, 5, 0, 100, "%d%%"),
                (182, "Z offset", "z_offset", s.z_offset, .01, -.5, .5,
                 "%+.2f")):
            value, turned = self._value(key, now, step, low, high)
            self._setting(y, name, form % (value + 0.), turned)
        self.p.text("tip", 120, 238, "Changes apply right away", self.c.muted, align="c")

    def _filament(self):
        s, c, p = self.s, self.c, self.p
        self._head("Filament")
        if s.spool:
            color = s.spool["color"]
            ink = draw.readable_on(color)
            p.card("sp", 14, 36, 212, 88, color)
            p.text("sn", 26, 46, s.spool["name"], ink, color, 23)
            p.number("sg", 26, 74, 36, "%d" % s.spool["grams"], ink, color)
            p.text("su", 34 + draw.number_width("%d" % s.spool["grams"], 36), 94,
                   "g left", ink, color)
        else:
            p.card("sp", 14, 36, 212, 88, c.card)
            p.text("sn", 26, 72, "No spool selected", c.ink, c.card)

        def run(action, text):
            if s.mode == "print":
                self.say("Pause the print first")
            else:
                self.say(text)
                self.act(action, None)
        self._button(14, 134, 102, 56, "Load", lambda: run("load", "Heating, then loading"),
                     "down")
        self._button(124, 134, 102, 56, "Unload",
                     lambda: run("unload", "Heating, then unloading"), "up")
        self._button(14, 198, 102, 56, "Purge", lambda: run("purge", "Heating, then purging"),
                     "drop")
        if s.spools:
            self._button(124, 198, 102, 56, "Spool", self._pick_spool, "swap")

    def _pick_spool(self):
        self.choices = list(self.s.spools)
        self.focus, self.top, self.full = 0, 0, True

    def _choose_spool(self, n):
        value = self.choices[n]["id"]
        self.leave()
        self.act("spool", value)

    def _move(self):
        s = self.s
        self._head("Move")
        self._button(14, 38, 212, 40, "Home all axes", lambda: self.question(
            "Home all axes?", "The bed must be empty.", "Home", "home"), "home")
        for i, (name, step) in enumerate((("Left/right", 10), ("Front/back", 10),
                                          ("Height", 1))):
            low, high = s.limits[i]
            value, turned = self._value("xyz"[i], s.position[i], step,
                                        max(0., low), high)
            if not s.homed:
                turned = lambda steps: self.say("Home all axes first")
            self._setting(88 + 48 * i, name, "%d mm" % value if s.homed else "?", turned)
        self.p.text("tip", 120, 238, "Moves as you turn the knob", self.c.muted,
                    align="c")

    def _mesh(self):
        s, c, p = self.s, self.c, self.p
        self._head("Bed mesh")
        rows = s.mesh
        if rows and rows[0]:
            low = min(min(r) for r in rows)
            span = max(max(r) for r in rows) - low
            nx, ny = len(rows[0]), len(rows)
            w, h = 212 // nx, 148 // ny
            for j, row in enumerate(reversed(rows)):  # the back of the bed on top
                for i, v in enumerate(row):
                    p.fill("m%d.%d" % (j, i), 14 + i * w, 36 + j * h, w - 3, h - 3,
                           draw.mix(c.card, c.accent, (v - low) / span if span else 0))
            p.text("span", 14, 202, "%.2f mm" % span, c.ink, chars=12)
            p.text("sub", 14, 222, "Low to high", c.muted)
        else:
            p.text("none", 120, 100, "Not measured yet", c.muted, align="c")
        self._button(130, 200, 96, 40, "Measure", lambda: self.question(
            "Measure the bed?", "The bed must be empty.", "Measure", "mesh"))


def wrap(text, width):
    lines = [""]
    for word in text.split():
        if lines[-1] and len(lines[-1]) + 1 + len(word) > width:
            lines.append("")
        lines[-1] = (lines[-1] + " " + word).strip()[:width]
    return lines
